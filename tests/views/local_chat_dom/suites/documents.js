"use strict";
// Ledger documents: the shared paper, the print sheet's lifetime, and the shared document editor. Synthetic kinds only.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, content, find, findAll, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");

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
  run(`hc.meta = Object.assign({}, hc.meta, {write_level: "clinical_confirm", drafters: {"${KIND}": "合成の記録書"}})`);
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
    // A title that reads the same as the kind's name (the visit report without insurance) is still the title: it
    // names the paper and is not repeated as a row above the body.
    const sameName = run("documentPaper")(synthetic({status: "confirmed", confirmed_version: 1, current: true,
      form: [{...FORM[1], item: "title", label: "題", group: ""}, FORM[1]], values: {title: "合成の記録書", observed: "合成の所見"}}));
    assert.equal(sameName.querySelector("h1").textContent, "合成の記録書");
    assert.doesNotMatch(content(sameName.querySelector("tbody")), /題/);
  });
}

// A lead item opens the body as a heading row and its text across the whole width, and is left out while blank; an
// operation item (paper "none") never reaches paper.
function checkDocumentPaperLeadAndOperationItems() {
  withMeta(() => {
    const lead = {item: "message", label: "一番伝えたいこと", group: "", type: "multiline", required: false, choices: [],
      max_length: 1000, method: "manual", paper: "lead", qualification: ""};
    const operation = {item: "left_out", label: "載せない処方", group: "合意", type: "lines", required: false, choices: [],
      max_length: 20, method: "manual", paper: "none", qualification: ""};
    const form = [lead, FORM[0], operation, FORM[2]];
    const values = {message: "合成の<伝えたいこと>", visit_day: "2026-06-10", left_out: ["9"], agreed: true};
    const paper = run("documentPaper")(synthetic({form, values}));
    const rows = paper.querySelectorAll("tr").filter(row => row.parentNode.tagName === "tbody");
    assert.deepEqual(rows.map(row => [row.className, row.children.map(cell => cell.textContent).join("|")]), [
      ["paper-group paper-lead", "一番伝えたいこと"], ["paper-lead-body", "合成の<伝えたいこと>"],
      ["paper-group", "訪問"], ["", "訪問日|2026-06-10"], ["paper-group", "合意"], ["", "同意|はい"]]);
    assert.doesNotMatch(content(paper), /載せない処方|\b9\b/);
    const blank = run("documentPaper")(synthetic({form, values: {...values, message: "  "}}));
    assert.doesNotMatch(content(blank), /一番伝えたいこと/);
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
    // A postal code alone is not an address: the address still reads 「未登録」.
    const postalOnly = run("documentPaper")(synthetic({status: "confirmed", confirmed_version: 1, current: true,
      confirmed_at: 1781049600, header: {...PAPER_HEADER, patient: {...PAPER_HEADER.patient, address: ""}}}));
    assert.ok(headingOf(postalOnly).patient.includes("住所　〒000-0000 未登録"));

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
    // The sheet gives back only what it took: a dialog an earlier suite left open would keep the page inert.
    run("for (const panel of [...activeDialogs.keys()]) setModal(panel, false)");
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

const confirmedVersion = (overrides = {}) => synthetic({status: "confirmed", confirmed_version: 1, version: 3, current: true,
  digest: "合成の確定の照合値", confirmed_by: 1, confirmed_at: 1781049600, reason: "", ...overrides});

// ---------- The shared editor ----------
// A harness around documentEditor: the answers come from `answers`, writes are recorded, and every global it replaces
// is put back, because later checks run on the same page.
async function withEditor(test) {
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction, showNotice: sandbox.showNotice};
  const before = run("({patient: hc.patient, actor: hc.actor, scope: hc.scope})");
  const h = {reads: 0, posts: [], reviews: [], answers: [], pending: null, review: () => true};
  const next = () => h.answers.length > 1 ? h.answers.shift() : h.answers[0];
  // Neither the provision history nor the confirmed copy advances the editor's answer queue.
  // Check the calls here, outside the page's error handlers, even when a read was refused.
  const versions = [], provisions = [], checks = [], failures = [];
  h.readFailures = failures;
  h.checks = checks;
  let current;
  const read = async (path, params) => {
    assert.equal(params.id, 12);
    if (path === "hc/document-review") {
      const confirmed = params.confirmed_version != null;
      if (confirmed) checks.push([structuredClone(params), run("hc.patient")]);
      else {
        assert.ok(Number.isSafeInteger(params.expected_version) && params.expected_version > 0);
        assert.equal(params.expected_version, current.version);
      }
      return {issues: [], notices: confirmed ? ["合成の確定版の点検"] : [], digest: "a".repeat(64)};
    }
    if (path === "hc/document-version") {
      const record = confirmedVersion({kind: current.kind, status: current.status, version: current.version, confirmed_version: current.confirmed_version});
      versions.push([structuredClone(params), run("hc.patient"), record.confirmed_version]);
      return {record: structuredClone(record)};
    }
    if (path === "hc/document-provisions") {
      provisions.push([structuredClone(params), run("hc.patient")]);
      return {provisions: [], methods: {hand: "手渡し"}, note_limit: 200};
    }
    if (path === "hc/document-versions") {
      return {versions: Array.from({length: current.confirmed_version || 0}, (_, index) => ({confirmed_version: index + 1,
        digest: "合成の確定の照合値", confirmed_by: 1, confirmed_at: 1781049600, reason: "",
        current: index + 1 === current.confirmed_version}))};
    }
    assert.equal(path, "hc/document");
    h.reads++;
    if (h.pending) await h.pending;
    if (h.readError) {
      const error = h.readError;
      h.readError = null;
      throw error;
    }
    current = next();
    return {record: structuredClone(current)};
  };
  sandbox.api = (path, params) => {
    const answer = read(path, params);
    answer.catch(error => failures.push(error));
    return answer;
  };
  h.checkDelivery = (box, mainReads, versionReads, edition = 1) => {
    assert.equal(h.reads, mainReads);
    // A correction needs a separate copy for the review, in addition to the one for provisions.
    assert.deepEqual(versions.splice(0), Array(versionReads).fill([{id: 12}, 3, edition]));
    assert.deepEqual(provisions.splice(0), [[{id: 12}, 3]]);
    assert.deepEqual(checks.splice(0), [[{id: 12, confirmed_version: edition}, 3]]);
    const delivery = box.querySelector(".document-delivery");
    assert.ok(delivery);
    assert.ok(delivery.querySelector(".read-problem") === null, "the confirmed copy, check and provision history must load");
    const check = delivery.querySelector(".document-checks");
    assert.ok(check);
    assert.match(content(check), /合成の確定版の点検/);
    assert.match(content(delivery), /提供の記録はまだありません/);
  };
  sandbox.hcPost = async (op, body, options = {}) => {
    h.posts.push([op, JSON.parse(JSON.stringify(body))]);
    const answer = h.write ? await h.write(op, body) : {record: structuredClone(next())};
    if (answer?.record?.document_id === 12) current = answer.record;
    if (options.verify && !options.verify(answer)) throw Object.assign(new Error("確認できません"), {code: "outcome_unknown", fields: []});
    return answer;
  };
  sandbox.reviewAction = async review => {h.reviews.push(review); return h.review(review);};
  sandbox.showNotice = () => {};
  run("hc.patient = 3; hc.actor = 1; hc.scope = 'all'");
  try {
    await withMeta(() => test(h));
    assert.deepEqual(failures, [], "editor reads must not fail silently");
    assert.deepEqual([...versions, ...provisions, ...checks], [], "unexpected reads outside a confirmed editor");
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

async function checkDocumentFieldOrigins() {
  await withEditor(async h => {
    const evidence = {visit_day: [["nursing.visit", 40]], observed: [["nursing.note", 42]], count: [["nursing.note", 43]]};
    const initial = synthetic({evidence, changed: [["nursing.visit", 40]], problems: ["evidence_corrected"]});
    h.answers = [initial];
    const box = await open(h);
    const sources = box.querySelector(".document-materials");
    assert.match(content(box), /書面に反映するには「変更を保存」を押してください。/);
    assert.match(content(box), /記録から転記[\s\S]*元の記録に変更あり/);
    const marks = findAll(sources, node => node.textContent === "見比べた印を付ける");
    assert.equal(marks.length, 2, "only the affected source is unavailable");
    for (const mark of marks) mark.onclick();
    type(box, "observed", "合成の追記です。".repeat(20));
    assert.deepEqual(marks.map(mark => mark.getAttribute("aria-pressed")), ["false", "true"]);
    assert.match(content(named(box, "observed").parentNode), /変更・未保存/);
    type(box, "level", "0");
    assert.match(content(named(box, "level").parentNode), /新規入力・未保存/);
    button(named(box, "observed").parentNode, "元の記録").onclick();
    button(sources, "欄へ戻る").onclick();
    assert.equal(document.activeElement, named(box, "observed"));
    assert.equal(sources.open, false);
    assert.equal(h.posts.length, 0);
    assert.equal(h.reads, 1);
    box.remove();
    h.answers = [{...initial, changed: null}];
    const unknown = await open(h);
    assert.equal(button(unknown, "見比べた印を付ける"), null);
    assert.match(content(unknown), /根拠を確認できません/);
    unknown.remove();
  });
}

async function checkDocumentEvidenceChangesBeforeConfirm() {
  await withEditor(async h => {
    const evidence = {visit_day: [["nursing.visit", 40]], observed: [["nursing.note", 42]]};
    const draft = synthetic({evidence, changed: []});
    h.answers = [draft];
    const box = await open(h);
    const sources = box.querySelector(".document-materials");
    for (const mark of findAll(sources, node => node.textContent === "見比べた印を付ける")) mark.onclick();
    h.answers = [{...draft, changed: [["nursing.visit", 40]], problems: ["evidence_corrected"]}];
    await button(box, "確定する").onclick();
    await settle();
    assert.equal(h.posts.length + h.reviews.length, 0);
    assert.match(content(sources), /元の記録に変更あり/);
    assert.equal(findAll(sources, node => node.textContent === "見比べ済み").length, 1);
    assert.ok(button(box, "画面を更新する"));
    box.remove();
  });
}

async function checkDocumentBatchStopsAtScopeChange() {
  for (const change of ["hc.patient = 4", "hc.actor = 2", "++scopeRequest"]) await withCandidates(async h => {
    h.record.evidence.kept = [["nursing.visit", 40]];
    h.value = {held: {kept: heldBack("合成の候補。", "ambiguous_source")}};
    const box = await open(h);
    await button(box, "候補を作る").onclick();
    const sources = box.querySelector(".document-materials");
    assert.match(content(sources), /未採用の候補[\s\S]*合成の候補。[\s\S]*2か所以上/);
    named(box, "kept").value = "shorten";
    let finish;
    h.write = () => new Promise(resolve => {finish = resolve;});
    const sending = button(box, "選択をまとめて保存").onclick();
    run(change);
    finish({record: {...h.record, version: 3}});
    await sending;
    assert.deepEqual(h.posts.map(([op]) => op), ["document.suggest", "document.save"], change);
    assert.equal(h.reviews.length, 0);
    box.remove();
  });
}

async function checkDocumentSaveDoesNotReviveEditor() {
  for (const fault of [false, true]) await withEditor(async h => {
    let finish;
    h.answers = [synthetic()];
    h.write = () => new Promise((resolve, reject) => {
      finish = () => fault ? reject({code: "version_conflict"}) : resolve({record: synthetic({version: 3})});
    });
    const box = await open(h);
    type(box, "observed", "合成の書きかけ");
    const saving = button(box, "変更を保存").onclick();
    run("++scopeRequest");
    finish();
    await saving;
    assert.equal(named(box, "observed").value, "合成の書きかけ");
    assert.equal(named(box, "observed").inert, false);
    assert.equal(button(box, "最新の記録と比べる"), null);
    assert.equal(button(box, "変更を保存").disabled, true);
    assert.equal(h.reads, 1);
    assert.equal(h.posts.length, 1);
    box.remove();
  });
}

async function checkDocumentTargetsBeforeEditing() {
  await withList(async h => {
    h.rows = [summary({visit_date: "2026-06-10"}), summary({document_id: 13, visit_id: 41, visit_date: "2026-06-10"})];
    for (const override of [{visit_id: 41}, {kind: "other.note"}, {schema_version: 2},
      {period: ["2026-06-01", "2026-06-30"]}, {recipient: {relation: "physician", organization_id: 7}}]) {
      h.override = override;
      const box = await list({visitId: 40});
      button(rows(box)[0], "開く").onclick();
      await settle();
      assert.equal(named(box, "observed"), null, JSON.stringify(override));
      assert.ok(button(box, "もう一度読み込む"));
      box.remove();
    }
    h.override = {};
    const box = await list();
    let finish;
    h.pending = new Promise(resolve => {finish = resolve;});
    button(rows(box)[0], "開く").onclick();
    run("++scopeRequest");
    finish();
    await settle();
    assert.equal(named(box, "observed"), null);
    const retry = button(box, "もう一度読み込む");
    assert.ok(retry);
    await retry.onclick();
    await settle();
    assert.ok(named(box, "observed"));
    box.remove();
    h.rows = [summary(), summary()];
    const duplicate = await list();
    assert.equal(rows(duplicate).length, 0);
    assert.match(content(duplicate), /患者と文書を照合できませんでした/);
    duplicate.remove();
  });
}

async function checkDocumentSwitchUsesOneLeaveReview() {
  await withList(async h => {
    const hc = run("hc"), before = {page: hc.page, review: sandbox.reviewAction, write: sandbox.hcPost};
    const reviews = [], writes = [];
    let finish;
    sandbox.reviewAction = review => new Promise(resolve => {reviews.push(review); finish = resolve;});
    sandbox.hcPost = op => {writes.push(op);};
    const box = await list();
    hc.page = box;
    const pending = run("scopeLeaveReviews");
    const review = {page: box, current: () => true};
    try {
      button(rows(box)[0], "開く").onclick();
      await settle();
      type(box, "observed", "合成の未保存。");
      const move = button(rows(box)[1], "開く");
      pending.add(review);
      move.onclick();
      assert.equal(reviews.length, 0);
      pending.delete(review);
      move.onclick();
      move.onclick();
      assert.equal(reviews.length, 1);
      run("++scopeRequest");
      finish(true);
      await settle();
      assert.equal(named(box, "observed").value, "合成の未保存。");
      assert.equal(run("hasEditors")(box), true);
      assert.equal(h.reads.filter(path => path === "hc/document").length, 1);
      assert.equal(writes.length, 0);
    } finally {
      pending.delete(review);
      hc.page = before.page;
      sandbox.reviewAction = before.review;
      sandbox.hcPost = before.write;
      box.remove();
    }
  });
}

async function checkReportOutputReturnScopeAndPage() {
  await withList(async () => {
    const saved = {openRegisterSearchHit: sandbox.openRegisterSearchHit, setScreen: sandbox.setScreen};
    const focus = document.activeElement, scroller = run("scroller()"), top = scroller.scrollTop;
    const row = {visit_date: "2026-12-10", patient_id: 3, visit_id: 41, document_id: 13, status: "draft",
      organization_id: 5, contact_id: null, recipient_kind: "caremanager"};
    const answers = Array.from({length: 20}, (_, index) => ({...row, document_id: index + 20})).concat(row);
    const host = document.createElement("div");
    document.body.append(host);
    try {
      let back, restored, reads = 0;
      sandbox.openRegisterSearchHit = (item, section, options) => {back = options.workTarget.back;};
      sandbox.setScreen = (screen, options) => {assert.equal(screen, "office"); restored = options.reportTarget;};
      sandbox.api = async (path, {from, to}) => {
        assert.equal(path, "hc/pharmacy/report-status");
        reads++;
        return {from, to, items: answers, missing_visit_count: 0};
      };
      const panel = run("pharmacyReportOutputs")("2026-12");
      host.append(panel);
      await settle();
      const all = find(panel, node => node.tagName === "input" && node.type === "checkbox");
      assert.ok(all, content(panel));
      all.checked = true;
      all.onchange();
      assert.equal(button(panel, "文書 13 を開く"), null);
      button(panel, "続きを表示（残り1行）").onclick();
      button(panel, "文書 13 を開く").onclick();
      assert.ok(back.current());
      back.open();
      assert.equal(restored.showAll, true);
      const next = run("pharmacyReportOutputs")("2026-12", restored);
      scroller.scrollTop = 0;
      document.activeElement = document.body;
      host.replaceChildren(next);
      await settle();
      assert.equal(reads, 2);
      assert.ok(button(next, "文書 13 を開く"));
      assert.equal(document.activeElement, button(next, "文書 13 を開く"));
      run("++scopeRequest");
      assert.equal(back.current(), false);
      restored = null;
      back.open();
      assert.equal(restored, null);
    } finally {
      host.remove();
      scroller.scrollTop = top;
      document.activeElement = focus;
      Object.assign(sandbox, saved);
    }
  });
}

async function checkReportDestinationRejectsAnotherVisit() {
  await withList(async h => {
    const hc = run("hc"), before = {page: hc.page, mode: hc.mode, patientIdentity: hc.patientIdentity};
    const setScreen = sandbox.setScreen, focus = document.activeElement;
    const item = {patient_id: 3, document_id: 13, visit_id: 41, organization_id: 5, contact_id: null, recipient_kind: "caremanager"};
    h.rows[1].kind = "pharmacy.visit_report";
    Object.assign(hc, {mode: "patients", patientIdentity: {patient_id: 3}});
    try {
      let opened;
      sandbox.setScreen = (screen, options) => {opened = options;};
      for (const change of [{visit_id: 40}, {visit_id: null}, {contact_id: 8}, {organization_id: 7},
        {recipient_kind: "physician"}, {document_id: 12}, "noMatcher", "cancelled"]) {
        await run("reportDocumentLink")({...item, ...(typeof change === "string" ? {} : change)}).onclick();
        assert.equal(opened.workTarget.visit, undefined, "document selection does not start a visit");
        const card = showReportsForSearch(hc, opened);
        await card.registerReady;
        if (change === "noMatcher") delete rows(card)[0].firstChild.matchesWorkTarget;
        if (change === "cancelled") run("++scopeRequest");
        await opened.onShown("edit");
        await settle();
        assert.equal(h.reads.includes("hc/document"), false, JSON.stringify(change));
        if (change !== "cancelled") assert.match(content(card), /現在の一覧で確認できませんでした/);
        hc.page.remove();
      }
    } finally {
      if (hc.page !== before.page) hc.page?.remove();
      Object.assign(hc, before);
      sandbox.setScreen = setScreen;
      document.activeElement = focus;
    }
  });
}

async function checkVisitReportRejectsChangedContact() {
  await withReportMaker(async h => {
    h.status = [setRow()];
    const box = await reportSet();
    h.drafts[16] = {recipient: {organization_id: 5, contact_id: 99, relation: "physician"}};
    await button(box, "確定前に確認（1通）").onclick();
    await settle();
    assert.equal(h.reviews.length, 0);
    assert.equal(h.posts.length, 0);
    assert.equal(box.querySelector(".visit-report-set-tools").hidden, true);
    assert.match(content(box), /下書きを照合できませんでした/);
    box.remove();
  });
}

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

// The head names the approved ways of writing a draft was made with (#1114), and a draft whose rule no longer applies
// says so without marking an item.
async function checkEditorShowsTheWaysOfWriting() {
  await withEditor(async h => {
    h.answers = [synthetic()];
    const plain = await open(h);
    assert.doesNotMatch(content(plain.querySelector(".document-head")), /表し方/);
    plain.remove();
    h.answers = [synthetic({problems: ["adaptation_changed"], adaptations: [
      {label: "文末", value_label: "敬体", conflict: false, versions: [1, 3]},
      {label: "行の数", value_label: "1", conflict: true, versions: []}]})];
    const box = await open(h);
    assert.match(content(box.querySelector(".document-head")),
      /表し方[\s\S]*文末は敬体（規則の版 1・3）、行の数は標準の1（適用中の値が食い違うため）/);
    assert.match(content(box.querySelector(".document-notice")), /使った表し方が、今は使われていません。「下書きを作り直す」/);
    assert.equal(find(box, node => node["aria-invalid"] === "true"), null, "a document-wide problem marks no item");
    box.remove();
  });
}

// An item that needs a qualification is read, not typed, by staff without it, and says who writes it; staff with the
// qualification, or a screen that has not read the staff list, get the input.
async function checkReportSuggestion() {
  const staff = run("hc.staff");
  try {
    await withEditor(async h => {
      run('hc.staff = [{staff_id:1, qualifications:["pharmacy.pharmacist"]}]; hc.meta.ready_inferences = ["pharmacy.report_shorten"]');
      const entry = {item: "points_excerpt", method: "llm_candidate", type: "multiline", paper: "none", label: "残す文"};
      const report = synthetic({kind: "pharmacy.visit_report", form: [...FORM, entry]});
      h.answers = [report];
      const read = sandbox.api;
      sandbox.api = async (path, params) => path === "hc/inference-run" ?
        {state: "done", request: 4, run: "sample", value: {document: report, candidates: {points_excerpt: "合成の文。"}}} :
        read(path, params);
      h.write = async op => op === "document.suggest" ? {state: "running", request: 4, run: "sample"} :
        {record: {...report, version: 3}};
      const box = await open(h);
      assert.equal(h.posts.length, 0);
      await button(box, "短縮案を作る").onclick();
      await settle();
      assert.match(content(box), /合成の文。/);
      assert.equal(h.posts.length, 1);
      named(box, "points_excerpt").value = "shorten";
      await button(box, "選択をまとめて保存").onclick();
      assert.deepEqual(h.posts, [["document.suggest", {id: 12}],
        ["document.save", {id: 12, expected_version: 2, values: {points_excerpt: "合成の文。"}}],
        ["document.generate", {id: 12}]]);
      box.remove();
    });
  } finally {
    sandbox.savedStaff = staff;
    run("hc.staff = savedStaff");
  }
}

async function checkReportSuggestionRetryAndBatch() {
  const staff = run("hc.staff");
  try {
    await withEditor(async h => {
      run('hc.staff = [{staff_id:1, qualifications:["pharmacy.pharmacist"]}]; hc.meta.ready_inferences = ["pharmacy.report_shorten"]');
      const fields = ["points_excerpt", "guidance_excerpt", "consultation_excerpt"].map(item =>
        ({item, method: "llm_candidate", type: "multiline", paper: "none", label: "合成の欄"}));
      const report = synthetic({kind: "pharmacy.visit_report", form: [...FORM, ...fields],
        values: {...synthetic().values, consultation_excerpt: "合成の保存済みの文。"}});
      const candidates = {points_excerpt: "合成の案一。", guidance_excerpt: "合成の案二。"};
      h.answers = [report];
      const read = sandbox.api;
      let fail = true;
      sandbox.api = async (path, params) => {
        if (path === "hc/inference-run") return {state: "done", request: 4, run: "sample", value: {document: report, candidates}};
        if (path === "hc/document" && h.posts.length && fail) {fail = false; throw new Error("合成の読取り失敗");}
        return read(path, params);
      };
      h.write = async op => {
        if (op === "document.suggest") return {state: "running", request: 4, run: "sample"};
        h.answers = [{...report, version: 3}];
        return {record: h.answers[0]};
      };
      const box = await open(h);
      await button(box, "短縮案を作る").onclick();
      await button(box, "もう一度読み込む").onclick();
      assert.match(content(box), /合成の案一。[\s\S]*合成の案二。/);
      await button(box, "選択をまとめて保存").onclick();
      assert.equal(h.posts.length, 1);
      named(box, "points_excerpt").value = "shorten";
      named(box, "guidance_excerpt").value = "shorten";
      named(box, "consultation_excerpt").value = "full";
      await button(box, "選択をまとめて保存").onclick();
      assert.deepEqual(h.posts.slice(1), [["document.save", {id: 12, expected_version: 2, values: {...candidates, consultation_excerpt: ""}}],
        ["document.generate", {id: 12}]]);
      await button(box, "短縮案を作る").onclick();
      assert.doesNotMatch(content(box), /合成の案一。|合成の案二。/);
      assert.match(content(box), /文書が変わりました。短縮案を作り直してください/);
      box.remove();
    });
  } finally {
    sandbox.savedStaff = staff;
    run("hc.staff = savedStaff");
  }
}

async function checkReportSuggestionNonBlockingCancelAndStates() {
  const staff = run("hc.staff");
  try {
    await withEditor(async h => {
      run('hc.staff = [{staff_id:1, qualifications:["pharmacy.pharmacist"]}]; hc.meta.ready_inferences = ["pharmacy.report_shorten"]');
      const entry = {item: "points_excerpt", method: "llm_candidate", type: "multiline", paper: "none", label: "残す文"};
      const report = synthetic({kind: "pharmacy.visit_report", form: [...FORM, entry]});
      h.answers = [report];
      const read = sandbox.api;
      let releasePoll;
      let pollAnswer = null;
      sandbox.api = async (path, params) => {
        if (path === "hc/inference-run") {
          if (pollAnswer) return pollAnswer;
          return await new Promise(resolve => {releasePoll = resolve;});
        }
        return read(path, params);
      };
      h.write = async op => op === "document.suggest" ? {state: "running", request: 4, run: "sample"} : {state: "gone"};
      const box = await open(h);
      const start = button(box, "短縮案を作る");
      const stop = button(box, "やめる");
      const pending = start.onclick();
      await settle();
      assert.equal(box.querySelector("form").inert, false, "waiting never locks the form");
      assert.equal(stop.hidden, false);
      stop.onclick();
      releasePoll({state: "done", request: 4, run: "sample", value: {document: report, candidates: {points_excerpt: "合成"}}});
      await pending;
      assert.match(content(box), /短縮案の作成をやめました。/);
      assert.deepEqual(h.posts.at(-1), ["inference.cancel", {patient: 3, run: "sample"}]);

      const poll = sandbox.api;
      sandbox.api = async path => {
        assert.equal(path, "hc/inference-run");
        throw new Error("合成の照会失敗");
      };
      await start.onclick();
      assert.deepEqual(h.posts.slice(-2), [["document.suggest", {id: 12}], ["inference.cancel", {patient: 3, run: "sample"}]]);
      assert.equal(start.disabled, false);
      let rejectOld;
      sandbox.api = () => new Promise((resolve, reject) => {rejectOld = reject;});
      const old = start.onclick();
      await settle();
      stop.onclick();
      sandbox.api = poll;
      const fresh = start.onclick();
      await settle();
      const writes = h.posts.length;
      rejectOld(new Error("合成の古い照会失敗"));
      await old;
      assert.equal(h.posts.length, writes);
      assert.equal(start.disabled, true);
      stop.onclick();
      releasePoll({state: "gone"});
      await fresh;

      const revision = run("hc.assignmentRevision");
      try {
        const moved = start.onclick();
        await settle();
        run("hc.assignmentRevision = (hc.assignmentRevision || 0) + 1");
        releasePoll({state: "done", request: 4, run: "sample", value: {document: report, candidates: {points_excerpt: "合成の旧案"}}});
        await moved;
        assert.doesNotMatch(content(box), /合成の旧案/);
        assert.deepEqual(h.posts.at(-1), ["inference.cancel", {patient: 3, run: "sample"}]);
      } finally {
        sandbox.savedRevision = revision;
        run("hc.assignmentRevision = savedRevision");
      }

      // Editing while waiting discards the late suggestion instead of overwriting or showing stale candidates.
      const pendingEdit = start.onclick();
      await settle();
      type(box, "observed", "合成の編集");
      releasePoll({state: "done", request: 4, run: "sample", value: {document: report, candidates: {points_excerpt: "合成"}}});
      await pendingEdit;
      assert.match(content(box), /書面が変わったので、もう一度作ってください。/);
      assert.equal(named(box, "observed").value, "合成の編集");
      box.remove();

      pollAnswer = {state: "done", request: 4, run: "sample", value: {document: report, candidates: {points_excerpt: "合成の案"}}};
      const retry = await open(h);
      await button(retry, "短縮案を作る").onclick();
      pollAnswer = null;
      const select = named(retry, "points_excerpt"), apply = button(retry, "選択をまとめて保存");
      select.value = "shorten";
      const another = button(retry, "短縮案を作る").onclick();
      await settle();
      assert.ok(select.disabled && apply.disabled);
      assert.ok(!button(retry, "変更を保存").disabled && !retry.querySelector("form").inert);
      await apply.onclick();
      assert.equal(h.posts.at(-1)[0], "document.suggest");
      button(retry, "やめる").onclick();
      assert.ok(!select.disabled && !apply.disabled);
      releasePoll({state: "gone"});
      await another;
      retry.remove();

      // Distinguish unavailable/invalid candidates, empty none, busy and daily_limit.
      for (const [reply, expected] of [
        [{state: "done", request: 4, run: "sample", value: {document: report, candidates: {}, candidate_state: "unavailable"}}, /今は短縮案を作れません。/],
        [{state: "done", request: 4, run: "sample", value: {document: report, candidates: {}, candidate_state: "invalid"}}, /今は短縮案を作れません。/],
        [{state: "done", request: 4, run: "sample", value: {document: report, candidates: {}, candidate_state: "none"}}, /短縮案はありません。/],
      ]) {
        pollAnswer = reply;
        const b = await open(h);
        await button(b, "短縮案を作る").onclick();
        await settle();
        assert.match(content(b), expected);
        b.remove();
      }
      pollAnswer = null;
      for (const [state, expected] of [["busy", /混み合っています/], ["daily_limit", /上限に達しました/]]) {
        h.write = async () => ({state});
        const b = await open(h);
        await button(b, "短縮案を作る").onclick();
        await settle();
        assert.match(content(b), expected);
        b.remove();
      }
    });
  } finally {
    sandbox.savedStaff = staff;
    run("hc.staff = savedStaff");
  }
}

async function checkReportSuggestionVisibility() {
  const {listeners} = require("../runtime");
  const saved = {AbortController: sandbox.AbortController, MutationObserver: sandbox.MutationObserver, setTimeout: sandbox.setTimeout};
  const original = new Set(listeners.visibilitychange), hidden = document.hidden, hc = run("hc"), staff = hc.staff;
  const watchers = new Set(), timers = [], polls = [];
  const mine = () => listeners.visibilitychange.filter(listener => !original.has(listener));
  const tab = value => {document.hidden = value; for (const f of mine()) f();};
  const observe = () => {for (const f of watchers) f();};
  const released = () => {
    assert.equal(watchers.size, 0);
    assert.deepEqual(mine(), []);
    polls.length = 0;
  };
  try {
    document.hidden = false;
    sandbox.AbortController = AbortController;
    sandbox.MutationObserver = class {
      constructor(fn) {this.fn = fn;}
      observe() {watchers.add(this.fn);}
      disconnect() {watchers.delete(this.fn);}
    };
    sandbox.setTimeout = (fn, delay) => delay === 2000 ? timers.push(fn) : saved.setTimeout(fn, delay);
    await withEditor(async h => {
      hc.staff = [{staff_id: 1, qualifications: ["pharmacy.pharmacist"]}];
      hc.meta.ready_inferences = ["pharmacy.report_shorten"];
      const entry = {item: "points_excerpt", method: "llm_candidate", type: "multiline", paper: "none", label: "残す文"};
      const report = synthetic({kind: "pharmacy.visit_report", form: [...FORM, entry]});
      const job = {state: "running", request: 4, run: "sample"};
      const done = text => ({...job, state: "done", value: {document: report, candidates: {points_excerpt: text}}});
      h.answers = [report];
      h.write = async () => job;
      const read = sandbox.api;
      sandbox.api = (path, params, options) => path !== "hc/inference-run" ? read(path, params) :
        new Promise((resolve, reject) => polls.push({params: {...params}, signal: options?.signal, resolve, reject}));
      const box = await open(h);
      const pending = button(box, "短縮案を作る").onclick();
      tab(true); // The start reply arrives after the tab is hidden.
      await settle();
      assert.equal(polls.length, 0, "no read of a new run in a hidden tab");
      tab(false);
      await settle();
      assert.equal(polls.length, 1);
      tab(true);
      assert.ok(polls[0].signal.aborted);
      polls[0].resolve(done("合成の旧案"));
      await settle();
      assert.equal(h.reads, 1);
      assert.doesNotMatch(content(box), /合成の旧案/);
      tab(false);
      await settle();
      polls[1].resolve(job);
      await settle();
      box.hidden = true;
      observe();
      timers.shift()();
      await settle();
      assert.equal(polls.length, 2, "a hidden ancestor pauses the next read");
      box.hidden = false;
      observe();
      await settle();
      polls[2].resolve(done("合成の新案"));
      await pending;
      assert.deepEqual(polls.map(p => p.params), Array(3).fill({patient: 3, actor: 1, run: "sample"}));
      assert.deepEqual(h.posts, [["document.suggest", {id: 12}]]);
      assert.match(content(box), /合成の新案/);
      released();
      box.remove();

      // A hidden reader must not strand a manual cancellation or revive it on return.
      const stopped = await open(h);
      const wait = button(stopped, "短縮案を作る").onclick();
      await settle();
      tab(true);
      polls[0].reject(new Error("照会の中断"));
      await settle();
      assert.equal(h.posts.length, 2);
      button(stopped, "やめる").click();
      await wait;
      tab(false);
      assert.equal(polls.length, 1);
      released();
      assert.deepEqual(h.posts.slice(2), [["inference.cancel", {patient: 3, run: job.run}]]);
      stopped.remove();

      // The document version is checked after a completed run. A hidden response cannot draw an old choice.
      const final = await open(h);
      const verify = button(final, "短縮案を作る").onclick();
      await settle();
      let release;
      h.pending = new Promise(resolve => {release = resolve;});
      const before = h.reads;
      polls[0].resolve(done("前の書面の案"));
      await settle();
      assert.equal(h.reads, before + 1);
      tab(true);
      release();
      await settle();
      assert.doesNotMatch(content(final), /前の書面の案/);
      h.answers = [{...report, version: report.version + 1}];
      tab(false);
      await verify;
      assert.equal(h.reads, before + 2);
      assert.match(content(final), /文書が変わりました/);
      assert.doesNotMatch(content(final), /前の書面の案/);
      released();
      final.remove();

      // Even if an abandoned request delivers a late success, it used one of the 110 reads.
      const limit = await open(h);
      const untilLimit = button(limit, "短縮案を作る").onclick();
      await settle();
      tab(true);
      tab(false);
      polls[0].resolve(done("表示してはいけない案"));
      await settle();
      for (let i = 1; i < 110; i++) {
        polls[i].resolve(job);
        await settle();
        assert.equal(timers.length, 1);
        timers.shift()();
        await settle();
      }
      assert.equal(polls.length, 110);
      await untilLimit;
      assert.deepEqual(h.posts.slice(3).map(([op]) => op), ["document.suggest", "document.suggest", "inference.cancel"]);
      assert.doesNotMatch(content(limit), /表示してはいけない案/);
      released();
      limit.remove();
    });
  } finally {
    document.hidden = hidden;
    hc.staff = staff;
    Object.assign(sandbox, saved);
    for (const fn of mine()) document.removeEventListener("visibilitychange", fn);
  }
}

// The shared candidate part, on a synthetic kind: an item kept off paper and one with an input of its own.
const OFF_PAPER = {item: "kept", label: "残す文", group: "", type: "multiline", required: false, choices: [], max_length: 200,
  method: "llm_candidate", paper: "none"};
const ON_PAPER = {item: "summary", label: "まとめ", group: "", type: "multiline", required: false, choices: [], max_length: 200,
  method: "llm_candidate", paper: "row"};
async function withCandidates(test) {
  const kinds = run("documentKinds"), before = kinds[KIND], staff = run("hc.staff");
  kinds[KIND] = {suggestion: {purpose: "nursing.summary", qualification: "nursing.synthetic"}};
  try {
    await withEditor(async h => {
      run('hc.staff = [{staff_id: 1, qualifications: ["nursing.synthetic"]}]; hc.meta.ready_inferences = ["nursing.summary"]');
      h.record = synthetic({form: [...FORM, OFF_PAPER, ON_PAPER]});
      h.answers = [h.record];
      const read = sandbox.api;
      sandbox.api = async (path, params) => path === "hc/inference-run" ?
        h.poll || {state: "done", request: 4, run: "sample", value: {document: h.record, candidate_state: "ok", ...h.value}} :
        read(path, params);
      h.write = async op => op === "document.suggest" ? {state: "running", request: 4, run: "sample"} :
        {record: {...h.answers[0], version: h.answers[0].version + 1}};
      await test(h);
    });
  } finally {
    if (before === undefined) delete kinds[KIND]; else kinds[KIND] = before;
    sandbox.savedStaff = staff;
    run("hc.staff = savedStaff");
  }
}
const heldBack = (value, reason) => ({value, reason});

// A held candidate says why, is never chosen in advance, and is saved only when the person picks it.
async function checkHeldCandidateIsAdoptedOrPassed() {
  await withCandidates(async h => {
    h.value = {candidates: {}, held: {kept: heldBack("合成の保留。", "ambiguous_source")}, dropped: {summary: "not_in_source"}};
    const box = await open(h);
    await button(box, "候補を作る").onclick();
    await settle();
    assert.match(content(box), /使う候補を欄ごとに選んでください。確かめられない候補 1件は出していません。/);
    assert.match(content(box), /合成の保留。[\s\S]*元の記録の2か所以上に同じ文があります。/);
    assert.doesNotMatch(content(box), /ambiguous_source|not_in_source/);
    const select = named(box, "kept");
    assert.equal(select.value, "");
    assert.deepEqual(select.options.map(option => option.textContent), ["変更しない", "原文と見比べて採用する"]);
    await button(box, "選択をまとめて保存").onclick();
    assert.deepEqual(h.posts.map(([op]) => op), ["document.suggest"], "passing it over saves nothing");
    select.value = "shorten";
    await button(box, "選択をまとめて保存").onclick();
    assert.deepEqual(h.posts.slice(1), [["document.save", {id: 12, expected_version: 2, values: {kept: "合成の保留。"}}],
      ["document.generate", {id: 12}]]);
    box.remove();
    h.value = {held: {kept: heldBack("用紙を整理。", "medication_omitted")},
      held_sources: {kept: "合成薬A錠。用紙を整理。"}};
    const medication = await open(h);
    await button(medication, "候補を作る").onclick();
    await settle();
    assert.match(content(medication), /薬の名前や用量に関する文が原文と異なります。[\s\S]*照合した原文[\s\S]*合成薬A錠。/);
    assert.equal(named(medication, "kept").value, "");
    medication.remove();
    // A reason this screen does not know still reads as unverified, without its code.
    h.value = {candidates: {}, held: {kept: heldBack("合成の保留。", "nursing_hold")}};
    const other = await open(h);
    await button(other, "候補を作る").onclick();
    await settle();
    assert.match(content(other), /元の記録と照合しきれませんでした。/);
    assert.doesNotMatch(content(other), /nursing_hold/);
    other.remove();
  });
}

// A candidate for an item with an input goes into that input as unsaved text; the person saves it as any other input.
async function checkCandidateIsCopiedIntoItsInput() {
  await withCandidates(async h => {
    h.value = {candidates: {summary: "合成のまとめ。"}, held: {}};
    const box = await open(h);
    await button(box, "候補を作る").onclick();
    await settle();
    const copy = button(box, "入力欄に写す");
    assert.equal(named(box, "summary").value, "", "nothing is written before the press");
    type(box, "summary", "合成の手入力");
    copy.onclick();
    assert.equal(named(box, "summary").value, "合成の手入力", "typed text is never replaced");
    assert.match(content(box), /「まとめ」に入力した文があります。/);
    type(box, "summary", "");
    copy.onclick();
    assert.equal(named(box, "summary").value, "合成のまとめ。");
    assert.equal(document.activeElement, named(box, "summary"));
    assert.equal(box.querySelector("form").dataset.unsaved, "true");
    assert.ok(button(box, "確定する").disabled, "an unsaved candidate cannot be confirmed");
    assert.equal(h.posts.length, 1);
    h.answers = [{...h.record, version: 3, values: {...h.record.values, summary: "合成のまとめ。"}}];
    await button(box, "変更を保存").onclick();
    await settle();
    assert.deepEqual(h.posts.slice(1), [["document.save", {id: 12, expected_version: 2, values: {summary: "合成のまとめ。"}}]]);
    box.remove();

    h.answers = [h.record];
    h.value = {candidates: {}, held: {summary: heldBack("合成の保留。", "partial_sentence")}};
    const held = await open(h);
    await button(held, "候補を作る").onclick();
    await settle();
    assert.match(content(held), /文の一部だけか、すぐ後ろに注記があります。/);
    button(held, "原文と見比べて入力欄に写す").onclick();
    assert.equal(named(held, "summary").value, "合成の保留。");
    held.remove();
    // Someone who may not ask for candidates is shown none.
    run("hc.staff = [{staff_id: 1, qualifications: []}]");
    const reader = await open(h);
    assert.equal(button(reader, "候補を作る"), null);
    reader.remove();
  });
}

// Keep the original pinned to this particular answer. A later correction can leave the document digest unchanged.
async function checkHeldSourceAndReviewExpire() {
  for (const change of ["actor", "source", "recipient", "version"]) await withCandidates(async h => {
    h.record.evidence.kept = [["nursing.visit", 40]];
    h.record.changed = [];
    h.value = {held: {kept: heldBack("合成の保留。", "label_before")}, held_sources: {kept: "合成の原文。合成の保留。"},
      candidates: {summary: "合成の棄却済み。"}, dropped: {summary: "not_in_source"}};
    const box = await open(h);
    await button(box, "候補を作る").onclick();
    await settle();
    assert.match(content(box), /同じ行の手前に見出しがあります。[\s\S]*照合した原文[\s\S]*合成の原文。/);
    assert.doesNotMatch(content(box), /合成の棄却済み/);
    assert.equal(named(box, "kept").value, "");
    assert.equal(button(box, "入力欄に写す"), null);
    button(box, "見比べた印を付ける").onclick();
    if (change === "actor") {
      type(box, "observed", "合成の手入力。");
      run("hc.actor = 2");
      box.refreshActor();
      assert.equal(named(box, "observed").value, "合成の手入力。");
    } else {
      h.answers = [{...h.record, ...(change === "version" ? {version: 3} : change === "recipient" ?
        {recipient: {relation: "physician", organization_id: 8}} :
        {changed: [["nursing.visit", 40]], problems: ["evidence_corrected"]})}];
      await button(box, "確定する").onclick();
      await settle();
    }
    assert.equal(button(box, "見比べ済み"), null, change);
    assert.equal(named(box, "kept"), null, change);
    assert.doesNotMatch(content(box), /合成の原文。|合成の保留。/, change);
    assert.deepEqual(h.posts.map(([op]) => op), ["document.suggest"]);
    assert.equal(h.reviews.length, 0);
    box.remove();
  });
}

// Candidates made from an older version are dropped, held ones included.
async function checkCandidatesOfAnOlderVersionAreDropped() {
  await withCandidates(async h => {
    h.value = {candidates: {summary: "合成の旧案。"}, held: {kept: heldBack("合成の旧い保留。", "label_before")}};
    const box = await open(h);
    h.answers = [{...h.record, version: 3}];
    await button(box, "候補を作る").onclick();
    await settle();
    assert.match(content(box), /文書が変わりました。候補を作り直してください。/);
    assert.doesNotMatch(content(box), /合成の旧/);
    assert.equal(button(box, "入力欄に写す"), null);
    assert.equal(named(box, "kept"), null);
    box.remove();
  });
}

// A comparison can move the draft on without redrawing the editor. The candidates of the older version leave then.
async function checkComparisonDropsTheCandidates() {
  await withCandidates(async h => {
    h.record.evidence.kept = [["nursing.visit", 40]];
    h.value = {candidates: {summary: "合成のまとめ。"}, held: {kept: heldBack("合成の保留。", "label_before")}};
    const box = await open(h);
    await button(box, "候補を作る").onclick();
    await settle();
    assert.ok(named(box, "kept"));
    assert.ok(button(box, "入力欄に写す"));
    type(box, "observed", "合成の自分の所見");
    h.write = async () => {throw Object.assign(new Error("更新済み"), {code: "version_conflict", fields: []});};
    await button(box, "変更を保存").onclick();
    await settle();
    assert.ok(named(box, "kept"), "the draft on screen has not moved yet");
    h.answers = [{...h.record, version: 5, values: {...h.record.values, tasks: ["合成の別の人の作業"]}}];
    await button(box, "最新の記録と比べる").onclick();
    await settle();
    assert.equal(named(box, "observed").value, "合成の自分の所見", "the editor was not redrawn");
    assert.equal(box.querySelector("form").dataset.unsaved, "true");
    assert.equal(named(box, "kept"), null);
    assert.equal(button(box, "入力欄に写す"), null);
    assert.equal(button(box, "選択をまとめて保存"), null);
    assert.doesNotMatch(content(box), /合成の保留。/);
    box.remove();
  });
}

// Escape stops the request and returns to its button; Enter in a field never submits the form; confirming returns the
// focus to the heading.
async function checkCandidateKeyboard() {
  await withCandidates(async h => {
    let release;
    h.poll = new Promise(resolve => {release = resolve;});
    const box = await open(h);
    const request = button(box, "候補を作る"), stop = button(box, "やめる");
    const press = (target, key, extra = {}) => {
      const event = Object.assign(new sandbox.Event("keydown", {bubbles: true, cancelable: true}), {key}, extra);
      target.dispatchEvent(event);
      return event;
    };
    assert.equal(press(request, "Escape").defaultPrevented, false, "nothing runs: Escape is left to the page");
    request.focus();
    const pending = request.onclick();
    await settle();
    assert.equal(document.activeElement, stop);
    press(stop, "Escape", {isComposing: true});
    assert.equal(stop.hidden, false);
    assert.equal(press(stop, "Escape").defaultPrevented, true);
    assert.equal(document.activeElement, request);
    assert.equal(stop.hidden, true);
    assert.match(content(box), /候補の作成をやめました。/);
    release({state: "gone"});
    await pending;
    assert.deepEqual(h.posts.at(-1), ["inference.cancel", {patient: 3, run: "sample"}]);

    let stopped = false;
    box.querySelector("form").onsubmit({preventDefault() {stopped = true;}});
    assert.ok(stopped);
    assert.ok(!h.posts.some(([op]) => op === "document.save"));

    const confirmed = {...h.record, version: 3, status: "confirmed", confirmed_version: 1};
    h.write = async () => {h.answers = [confirmed]; return {record: confirmed};};
    await button(box, "確定する").onclick();
    await settle();
    assert.equal(document.activeElement, box.querySelector("h3"));
    h.checkDelivery(box, h.reads, 1);
    box.remove();
  });
}

async function checkEditorKeepsQualifiedItemsToQualifiedStaff() {
  const savedStaff = run("hc.staff");
  const item = {item: "message", label: "一番伝えたいこと", group: "", type: "multiline", required: false, choices: [],
    max_length: 1000, method: "manual", paper: "lead", qualification: "nursing.synthetic"};
  try {
    await withEditor(async h => {
      h.answers = [synthetic({form: [item, ...FORM], values: {message: "合成の一言"}})];
      for (const [staff, typed] of [[[{staff_id: 1, active: true, qualifications: []}], false],
        [[{staff_id: 1, active: true, qualifications: ["nursing.synthetic"]}], true], [[], true]]) {
        sandbox.savedStaff = staff;
        run("hc.staff = savedStaff");
        const box = await open(h);
        assert.equal(Boolean(named(box, "message")), typed);
        assert.equal(/が書く欄です。/.test(content(box)), !typed);
        if (!typed) assert.match(content(box), /合成の一言/);
        box.remove();
      }
    });
  } finally {
    sandbox.savedStaff = savedStaff;
    run("hc.staff = savedStaff");
  }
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
    button(box, "変更を保存").focus();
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

// Preparing a new report for the next contact can retarget the same document ID while somebody is editing it.
async function checkEditorRechecksRecipientOnConflict() {
  await withEditor(async h => {
    const report = (version, contact_id, contact) => synthetic({version,
      recipient: {relation: "physician", organization_id: 5, contact_id},
      header: {patient: {name: "合成 花子"}, recipient: {organization: "合成 診療所", contact}}});
    h.answers = [report(2, 8, "合成 前任")];
    h.write = async () => {throw Object.assign(new Error("更新済み"), {code: "version_conflict"});};
    const box = await open(h);
    type(box, "observed", "合成の自分の所見");
    await button(box, "変更を保存").onclick();
    const latest = report(3, 9, "合成 後任");
    const compare = async record => {
      h.answers = [record];
      await button(box, "最新の記録と比べる").onclick();
      assert.equal(named(box, "observed").value, "合成の自分の所見");
      assert.ok(run("hasEditors")(box));
    };
    h.review = () => false;
    await compare(latest);
    const review = h.reviews.at(-1).controls[0];
    assert.match(content(review), /文書 12[\s\S]*訪問番号 40[\s\S]*合成 前任[\s\S]*合成 後任/);
    assert.equal(button(box, "変更を保存").hidden, true);
    assert.match(content(box), /合成 前任/);
    h.review = () => true;
    await compare(latest);
    assert.equal(button(box, "変更を保存").hidden, true, "accepting the comparison alone never accepts a new recipient");
    h.review = review => {
      const check = find(review.controls[0], node => node.type === "checkbox");
      assert.ok(check?.required && !check.checked, "each comparison needs fresh consent, even for equal display names");
      check.checked = true;
      return review.collect();
    };
    await compare(latest);
    assert.match(content(box), /合成 後任/);
    assert.doesNotMatch(content(box), /合成 前任/);
    assert.equal(button(box, "確定する").disabled, true);
    assert.equal(h.posts.length, 1);
    await button(box, "変更を保存").onclick();
    assert.deepEqual(h.posts.at(-1), ["document.save", {id: 12, expected_version: 3, values: {observed: "合成の自分の所見"}}]);
    await compare(report(4, 10, "合成 後任"));
    assert.match(content(h.reviews.at(-1).controls[0]), /担当者ID 9[\s\S]*担当者ID 10/);
    assert.equal(button(box, "最新の記録と比べる"), null);
    box.remove();
  });
}

async function checkEditorRefusesAnotherTargetAfterLostSave() {
  await withEditor(async h => {
    h.answers = [synthetic()];
    h.write = async () => {throw Object.assign(new Error("不明"), {code: "outcome_unknown"});};
    const box = await open(h);
    type(box, "observed", "合成の入力");
    await button(box, "変更を保存").onclick();
    for (const change of [{document_id: 13}, {patient_id: 4}, {visit_id: 41}, {kind: "other"}, {schema_version: 2},
      {period: ["2026-06-01", "2026-06-30"]}, {recipient: {relation: "caremanager", organization_id: 6, contact_id: 9}}]) {
      h.answers = [synthetic({version: 3, ...change})];
      await button(box, "最新の記録と比べる").onclick();
      assert.equal(h.reviews.length, 0);
      assert.equal(named(box, "observed").value, "合成の入力");
      assert.equal(button(box, "変更を保存").hidden, true);
      assert.equal(h.posts.length, 1);
    }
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

const confirmedAfterInput = (values = {}, overrides = {}) => synthetic({status: "confirmed", confirmed_version: 1, version: 3,
  digest: "合成の確定後の照合値", values: {...synthetic().values, ...values}, ...overrides});
const correctingAfterInput = (record, reason = "合成の訂正理由") => synthetic({status: "correcting", confirmed_version: record.confirmed_version,
  version: record.version + 1, digest: "合成の訂正下書きの照合値", values: structuredClone(record.values), correction_reason: reason});

async function openConfirmedComparison(h, typed, latest, {ime = false} = {}) {
  h.answers = [synthetic()];
  const box = await open(h);
  const input = named(box, "observed");
  input.value = typed;
  box.querySelector("form").listeners.input({target: input, isComposing: ime});
  assert.equal(run("hasEditors")(box.querySelector("form")), true);
  if (ime) {
    input.focus();
    input.dispatchEvent({type: "compositionstart", bubbles: true});
  }
  box.refreshConfirmed();
  assert.equal(input.value, typed);
  if (!ime) assert.equal(input.readOnly, true, "confirmed paper no longer takes input");
  if (ime) {
    assert.equal(Boolean(input.readOnly), false, "an IME composition already under way may finish first");
    assert.equal(document.activeElement, input, "opening the comparison does not commit an active IME composition");
    input.dispatchEvent({type: "compositionend", bubbles: true});
    assert.equal(input.readOnly, true);
  }
  assert.equal(button(box, "変更を保存").hidden, true);
  assert.ok(button(box, "確定内容と照合"));
  h.answers = [latest];
  const reads = h.reads, posts = h.posts.length, reviews = h.checks.length;
  await button(box, "確定内容と照合").onclick();
  await settle();
  assert.equal(document.activeElement?.textContent, "確定内容との照合", "the comparison keeps a readable return position");
  assert.equal(h.reads, reads + 1);
  assert.equal(h.posts.length, posts, "comparison itself writes nothing");
  assert.equal(h.checks.length, reviews, "comparison alone adds no document review confirmation");
  return box;
}

// A paper confirmed elsewhere is compared in the same editor. Zero differences say so, a local-only change is kept,
// and a field changed on both sides waits for a choice instead of joining the texts. Only the explicit correction
// procedure writes; the compared values are still unsaved input after it starts.
async function checkEditorComparesConfirmedInput() {
  for (const mode of ["same", "local", "both", "ime"]) await withEditor(async h => {
    const typed = mode === "ime" ? "合成の変換中の入力" : "合成のこの画面の所見";
    const remote = mode === "same" ? typed : mode === "both" ? "合成の確定側の所見" : synthetic().values.observed;
    const latest = confirmedAfterInput({observed: remote});
    const box = await openConfirmedComparison(h, typed, latest, {ime: mode === "ime"});
    const panel = box.querySelector(".document-confirmed-compare");
    assert.match(content(panel), /確定 第1版とこの画面の未保存入力を比べました/);
    if (mode === "same") {
      assert.match(content(panel), /差分はありません/);
      assert.equal(find(panel, node => node.className === "patient-difference"), null);
      assert.equal(button(panel, "訂正する"), null);
      assert.equal(h.reviews.length + h.posts.length, 0);
      box.remove();
      return;
    }
    assert.equal(h.reviews.length, 0, "comparison stays in the editor instead of opening a save review");
    assert.match(content(panel), /観察/);
    assert.match(content(panel), mode === "both" ? /選択必須/ : /入力を残す/);
    if (mode === "both") {
      assert.match(content(panel), /保存済み[\s\S]*合成の確定側の所見[\s\S]*この画面の入力[\s\S]*合成のこの画面の所見/);
      await button(panel, "訂正する").onclick();
      assert.match(content(panel), /両方で変更した欄は、使う内容を選んでください/);
      assert.equal(h.reviews.length + h.posts.length, 0, "an undecided field is never joined or sent");
      for (const radio of findAll(panel, node => node.name === "compare-observed")) radio.checked = radio.value === "draft";
    }
    h.review = review => review.reason ? "合成の訂正理由" : true;
    const correcting = correctingAfterInput(latest);
    h.write = async () => ({record: structuredClone(correcting)});
    const writes = h.posts.length;
    await button(panel, "訂正する").onclick();
    await settle();
    assert.deepEqual(h.posts.slice(writes), [["document.correct", {id: 12, expected_version: 3, reason: "合成の訂正理由"}]]);
    assert.equal(h.posts.some(([op]) => ["document.save", "document.confirm", "document.output", "document.provide"].includes(op)), false);
    assert.equal(named(box, "observed").value, typed);
    assert.equal(run("hasEditors")(box.querySelector("form")), true, "the compared choice remains an explicit unsaved edit");
    h.checkDelivery(box, 2, 2);
    box.remove();
  });
}

// The same text can be addressed to two offices. Neither an edition change nor a provision in one editor
// authorizes changing the other. A comparison never transfers a pending date to the new edition.
async function checkConfirmedComparisonByRecipient() {
  await withDelivery(async h => {
    const docs = {}, boxes = {}, holders = [], history = [];
    h.routes["hc/document"] = ({id}) => ({record: docs[id]});
    h.routes["hc/document-version"] = ({id}) => ({record: h.version(docs[id])});
    h.routes["hc/document-versions"] = () => ({versions: []});
    h.routes["hc/document-provisions"] = ({id}) => ({methods: {hand: "手渡し"}, note_limit: 200,
      provisions: history.filter(row => row.document_id === id)});
    for (const id of [12, 13]) {
      const recipient = {relation: "physician", organization_id: id, contact_id: null};
      docs[id] = synthetic({document_id: id, recipient, status: "correcting", confirmed_version: 1, version: 4,
        header: {patient: {name: "合成 花子"}, recipient: {organization: "合成医院" + id}}});
      const holder = document.createElement("div");
      holder.dataset.editingDocument = String(id);
      boxes[id] = run("documentEditor")(id, {patientId: 3});
      holder.append(boxes[id]);
      document.body.append(holder);
      holders.push(holder);
    }
    await settle();
    const date = named(boxes[13], "provided_on"), initial = date.value;
    const changeDate = value => {
      date.value = value;
      date.dispatchEvent({type: "input", bubbles: true});
    };
    changeDate("2026-06-12");
    const confirm = id => {
      docs[id] = {...docs[id], status: "confirmed", confirmed_version: 2, version: 5,
        values: {...docs[id].values, observed: "合成の確定所見", count: 9}};
      run("refreshDocumentConfirmation")(docs[id]);
    };
    for (const id of [12, 13]) type(boxes[id], "observed", "合成の未保存所見");
    confirm(12);
    assert.equal(button(boxes[13], "確定内容と照合"), null);
    assert.equal(Boolean(named(boxes[13], "observed").readOnly), false);
    assert.equal(date.value, "2026-06-12");
    history.push({document_id: 12, confirmed_version: 2, provision_id: 42, provided_on: "2026-06-11", method: "hand", reversed: true});
    confirm(13);
    const panels = [];
    for (const id of [12, 13]) {
      await button(boxes[id], "確定内容と照合").onclick();
      const panel = boxes[id].querySelector(".document-confirmed-compare");
      panels.push(panel);
      assert.doesNotMatch(content(panel), /回数|保存済みの内容に更新/);
      assert.equal(named(boxes[id], "agreed").disabled, true);
      const radio = find(panel, node => node.name === "compare-observed" && node.value === "draft");
      assert.ok(radio.closest("form"));
      radio.checked = true;
    }
    assert.notEqual(panels[0].querySelector("form"), panels[1].querySelector("form"));
    await button(panels[1], "訂正する").onclick();
    assert.match(content(panels[1]), /前の版の提供記録/);
    assert.equal(date.value, "2026-06-12");
    assert.equal(h.posts.length + h.reviews.length + h.printed.length, 0);
    h.review = () => {document.body.focus(); return false;};
    button(panels[0], "訂正する").focus();
    await button(panels[0], "訂正する").onclick();
    assert.equal(document.activeElement, button(panels[0], "訂正する"));
    const fields = Object.fromEntries(h.reviews.at(-1).fields);
    assert.equal(fields["宛先"], "合成医院12");
    assert.equal(fields["文書番号"], "12");
    assert.equal(h.posts.length, 0);
    h.review = () => "合成の訂正理由";
    h.write = async (op, {id}) => {
      docs[id] = {...docs[id], status: "correcting", version: 6};
      return {record: docs[id]};
    };
    await button(panels[0], "訂正する").onclick();
    await settle();
    assert.deepEqual(h.posts, [["document.correct", {id: 12, expected_version: 5, reason: "合成の訂正理由"}]]);
    assert.equal(named(boxes[12], "count").value, "9", "remote-only edits stay on the new edition");
    assert.match(content(boxes[12]), /打ち消し済み/);
    assert.doesNotMatch(content(boxes[13]), /打ち消し済み/);
    assert.equal(named(boxes[13], "provided_on"), date);
    assert.equal(date.value, "2026-06-12");
    changeDate(initial);
    for (const holder of holders) holder.remove();
  });
}

async function checkComparedCorrectionLocksChoices() {
  await withEditor(async h => {
    const latest = confirmedAfterInput({observed: "合成の確定所見"});
    const box = await openConfirmedComparison(h, "合成の未保存入力", latest);
    const panel = box.querySelector(".document-confirmed-compare");
    const radios = findAll(panel, node => node.name === "compare-observed");
    assert.equal(radios.length, 2);
    const choose = value => {for (const radio of radios) radio.checked = radio.value === value;};
    choose("saved");
    h.review = () => false;
    await button(panel, "訂正する").onclick();
    assert.ok(radios.every(radio => !radio.disabled), "cancelling reopens the choices");
    choose("draft");
    let release;
    h.review = () => "合成の理由";
    h.write = () => new Promise(resolve => {release = () => resolve({record: correctingAfterInput(latest)});});
    const sending = button(panel, "訂正する").onclick();
    await settle();
    assert.ok(radios.every(radio => radio.disabled), "neither choice can change while the correction is in flight");
    release();
    await sending;
    await settle();
    assert.equal(named(box, "observed").value, "合成の未保存入力");
    assert.equal(h.posts.length, 1);
    h.checkDelivery(box, 2, 2);
    box.remove();
  });
}

async function checkComparedCorrectionProtectsProvision() {
  await withDelivery(async h => {
    const header = {patient: {name: "合成 花子"}, recipient: {organization: "合成医院"}};
    let doc = synthetic({header, status: "correcting", confirmed_version: 1, version: 4});
    h.routes["hc/document"] = () => ({record: doc});
    h.routes["hc/document-version"] = () => ({record: h.version(doc)});
    const box = await open(h);
    type(box, "observed", "合成の訂正入力");
    doc = {...doc, status: "confirmed", confirmed_version: 2, version: 5};
    box.refreshConfirmed(doc);
    await button(box, "確定内容と照合").onclick();
    const panel = box.querySelector(".document-confirmed-compare"), correct = button(panel, "訂正する");
    const provisions = box.querySelector(".document-provisions"), method = named(provisions, "method");
    h.review = () => false;
    await correct.onclick();
    assert.equal(provisions.inert, false, "cancelling leaves the original provision available");
    let release;
    h.review = () => "合成の理由";
    h.write = () => new Promise(resolve => {release = () => resolve({record: {...doc, status: "correcting", version: 6}});});
    const sending = correct.onclick();
    await settle();
    assert.equal(provisions.inert, true);
    // A late programmatic update can still reach inert controls. Never move that input or resend the correction.
    const setMethod = value => {
      method.value = value;
      method.dispatchEvent({type: "input", bubbles: true});
    };
    setMethod("hand");
    release();
    await sending;
    assert.equal(provisions.inert, false);
    assert.equal(named(box, "method").value, "hand");
    assert.equal(named(box, "observed").value, "合成の訂正入力");
    assert.match(content(panel), /訂正を開始しました/);
    setMethod("");
    assert.equal(correct.disabled, true);
    await correct.onclick();
    assert.deepEqual(h.posts, [["document.correct", {id: 12, expected_version: 5, reason: "合成の理由"}]]);
    box.remove();
  });
}

async function checkComparedCorrectionAfterCancelledScope() {
  await withEditor(async h => {
    const latest = confirmedAfterInput();
    const box = await openConfirmedComparison(h, "合成の照合中の入力", latest);
    const panel = box.querySelector(".document-confirmed-compare");
    run("++scopeRequest");
    await button(panel, "訂正する").onclick();
    assert.equal(h.reviews.length + h.posts.length, 0);
    assert.equal(button(panel, "訂正する"), null);
    let release;
    h.pending = new Promise(resolve => {release = resolve;});
    const reading = button(panel, "確定内容をもう一度読む").onclick();
    run("++scopeRequest");
    release();
    await reading;
    assert.equal(button(panel, "訂正する"), null);
    await button(panel, "確定内容をもう一度読む").onclick();
    assert.equal(h.posts.length, 0);
    assert.match(content(panel), /合成の照合中の入力/);
    h.review = () => "合成の理由";
    h.write = async () => ({record: correctingAfterInput(latest)});
    await button(panel, "訂正する").onclick();
    await settle();
    assert.deepEqual(h.posts, [["document.correct", {id: 12, expected_version: 3, reason: "合成の理由"}]]);
    assert.equal(named(box, "observed").value, "合成の照合中の入力");
    h.checkDelivery(box, 4, 2);
    box.remove();
  });
}

async function checkConfirmedComparisonSuperseded() {
  await withEditor(async h => {
    const first = confirmedAfterInput({observed: "合成の第1版"});
    const box = await openConfirmedComparison(h, "合成の入力", first);
    const next = confirmedAfterInput({observed: "合成の入力", count: 8}, {version: 5, confirmed_version: 2});
    const panel = box.querySelector(".document-confirmed-compare");
    const radio = find(panel, node => node.name === "compare-observed" && node.value === "draft");
    radio.checked = true;
    box.refreshConfirmed(first);
    assert.ok(panel.contains(radio), "duplicate notices retain the choice");
    h.review = () => {box.refreshConfirmed(next); return "合成の理由";};
    await button(panel, "訂正する").onclick();
    assert.equal(h.posts.length, 0, "a later confirmation invalidates even an open correction decision");
    assert.doesNotMatch(content(panel), /合成の第1版/);
    h.answers = [first, next];
    await button(panel, "確定内容と照合").onclick();
    await button(panel, "確定内容をもう一度読む").onclick();
    assert.match(content(panel), /確定 第2版[\s\S]*差分はありません/);
    assert.equal(button(panel, "訂正する"), null);
    const third = confirmedAfterInput({observed: "合成の第3版"}, {version: 7, confirmed_version: 3});
    const fourth = confirmedAfterInput({observed: "合成の第4版"}, {version: 9, confirmed_version: 4});
    h.answers = [third, fourth];
    let release;
    h.pending = new Promise(resolve => {release = resolve;});
    box.refreshConfirmed(third);
    const pending = button(panel, "確定内容と照合").onclick();
    box.refreshConfirmed(fourth);
    release();
    await pending;
    assert.doesNotMatch(content(panel), /合成の第3版/);
    await button(panel, "確定内容と照合").onclick();
    assert.match(content(panel), /確定 第4版[\s\S]*合成の第4版/);
    assert.equal(named(box, "observed").value, "合成の入力");
    assert.equal(h.posts.length, 0);
    box.remove();
  });
}

// A second confirmation is compared against the version then confirmed. The correction starts from that newer
// version, never from the draft this editor first showed.
async function checkEditorComparesConfirmedRecorrection() {
  await withEditor(async h => {
    const initial = synthetic({status: "correcting", confirmed_version: 1, version: 4, correction_reason: "前の訂正"});
    h.answers = [initial];
    const box = await open(h);
    h.checkDelivery(box, 1, 2);
    type(box, "observed", "合成の再訂正の入力");
    box.refreshConfirmed();
    const latest = confirmedAfterInput({observed: "合成の再訂正の確定"}, {confirmed_version: 2, version: 5});
    h.answers = [latest];
    await button(box, "確定内容と照合").onclick();
    await settle();
    const panel = box.querySelector(".document-confirmed-compare");
    assert.match(content(panel), /確定 第2版とこの画面の未保存入力を比べました/);
    h.review = review => review.reason ? "合成の再訂正理由" : true;
    h.write = async () => ({record: correctingAfterInput(latest, "合成の再訂正理由")});
    for (const radio of findAll(panel, node => node.name === "compare-observed")) radio.checked = radio.value === "draft";
    await button(panel, "訂正する").onclick();
    await settle();
    assert.deepEqual(h.posts.at(-1), ["document.correct", {id: 12, expected_version: 5, reason: "合成の再訂正理由"}]);
    assert.equal(named(box, "observed").value, "合成の再訂正の入力");
    h.checkDelivery(box, 2, 2, 2);
    box.remove();
  });
}

// A failed reread keeps the same input and offers a retry. A changed operator does not read at all, and a document of
// another visit on the same day is not comparable. Neither path writes nor copies the input anywhere.
async function checkEditorConfirmedComparisonGuards() {
  await withEditor(async h => {
    const latest = confirmedAfterInput({observed: "合成の確定側の所見"});
    const box = await openConfirmedComparison(h, "合成の自分の所見", latest);
    box.remove();

    h.answers = [synthetic()];
    const failed = await open(h);
    type(failed, "observed", "合成の再読前の入力");
    failed.refreshConfirmed();
    h.readError = Object.assign(new Error("合成の読み込み失敗"), {code: "unavailable"});
    await button(failed, "確定内容と照合").onclick();
    await settle();
    assert.match(content(failed), /確定内容を読み込めませんでした。入力は残っています/);
    assert.equal(named(failed, "observed").value, "合成の再読前の入力");
    h.answers = [latest];
    await button(failed, "確定内容をもう一度読む").onclick();
    await settle();
    assert.match(content(failed), /確定内容との照合/);
    assert.equal(named(failed, "observed").value, "合成の再読前の入力");
    h.readFailures.length = 0;
    failed.remove();

    const recipient = {relation: "caremanager", organization_id: 6, contact_id: 9};
    for (const [name, change] of [["another-visit", {visit_id: 41}], ["schema", {schema_version: 2}], ["recipient", {recipient}],
      ["correcting", {status: "correcting"}], ["same-version", {version: 2}], ["same-edition", {confirmed_version: 0}]]) {
      h.answers = [synthetic()];
      const mismatched = await open(h);
      type(mismatched, "observed", "合成の別対象の入力");
      mismatched.refreshConfirmed();
      h.answers = [confirmedAfterInput({}, change)];
      await button(mismatched, "確定内容と照合").onclick();
      await settle();
      assert.match(content(mismatched), /確定内容と照合できません/, name);
      assert.equal(button(mismatched, "訂正する"), null, name);
      assert.equal(named(mismatched, "observed").value, "合成の別対象の入力", name);
      mismatched.remove();
    }

    h.answers = [synthetic()];
    const scoped = await open(h);
    type(scoped, "observed", "合成の範囲変更前の入力");
    scoped.refreshConfirmed();
    const scopedReads = h.reads;
    run("hc.patient = 4");
    await button(scoped, "確定内容と照合").onclick();
    await settle();
    assert.equal(h.reads, scopedReads, "a patient outside the current range must not be read or compared");
    assert.equal(named(scoped, "observed").value, "合成の範囲変更前の入力");
    scoped.remove();
    run("hc.patient = 3");

    h.answers = [synthetic()];
    const switched = await open(h);
    type(switched, "observed", "合成の職員交代前の入力");
    switched.refreshConfirmed();
    const reads = h.reads;
    run("hc.actor = 2");
    await button(switched, "確定内容と照合").onclick();
    await settle();
    assert.equal(h.reads, reads, "a different operator must not read or compare this input");
    assert.equal(named(switched, "observed").value, "合成の職員交代前の入力");
    switched.remove();
    assert.equal(h.posts.length, 0);
  });
}

// A staged quotation removal is visible as a warning, but neither its use IDs nor its rewritten text is carried into
// the correction. The person checks the quotation again in the correcting draft.
async function checkEditorConfirmedComparisonDoesNotCarryQuoteRemoval() {
  await withEditor(async h => {
    const beforeModule = run("hc.modules.nursing");
    let selectRemoval = null;
    sandbox.savedRemovalModule = {editorRemovals(form, record, field) {
      const input = field("observed"), markerInput = document.createElement("input");
      markerInput.type = "hidden";
      form.append(markerInput);
      let selected = false;
      selectRemoval = () => {
        selected = true;
        input.hidden = true;
        markerInput.value = "99";
        form.listeners.input({target: markerInput});
      };
      return {text: (key, control) => selected && key === "observed" ? "合成の引用を外した文" : control.value,
        fields: () => selected ? new Set(["observed"]) : new Set(),
        request: () => selected ? {uses: [99], current: () => true, fields: new Set(["observed"])} : {}};
    }};
    run("hc.modules.nursing = savedRemovalModule");
    try {
      h.answers = [synthetic()];
      const box = await open(h);
      selectRemoval();
      assert.equal(run("hasEditors")(box.querySelector("form")), true);
      box.refreshConfirmed();
      const latest = confirmedAfterInput();
      h.answers = [latest];
      await button(box, "確定内容と照合").onclick();
      await settle();
      const panel = box.querySelector(".document-confirmed-compare");
      assert.match(content(panel), /文字の内容は同じです/);
      assert.match(content(panel), /引用を外す指定は訂正へ引き継ぎません/);
      h.review = review => review.reason ? "合成の訂正理由" : true;
      h.write = async () => ({record: correctingAfterInput(latest)});
      await button(panel, "訂正する").onclick();
      await settle();
      assert.deepEqual(h.posts.at(-1), ["document.correct", {id: 12, expected_version: 3, reason: "合成の訂正理由"}]);
      assert.equal(h.posts.some(([, body]) => body.removed_hearing_uses), false);
      assert.equal(named(box, "observed").value, synthetic().values.observed);
      h.checkDelivery(box, 2, 2);
      box.remove();
    } finally {
      if (beforeModule === undefined) run("delete hc.modules.nursing");
      else {sandbox.savedBeforeModule = beforeModule; run("hc.modules.nursing = savedBeforeModule");}
      delete sandbox.savedRemovalModule;
    }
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

async function checkReportMissingFinding() {
  await withEditor(async h => {
    const staff = run("hc.staff"), page = run("hc.page"), opener = sandbox.openRegisterSearchHit;
    const reached = [], field = {item: "patient_specific", method: "rule", required: true, label: "患者個別の確認結果"};
    const ref = ["pharmacy.visit_record", 43];
    const draft = synthetic({kind: "pharmacy.visit_report", form: [...FORM, field], changed: [],
      missing: [field.item], evidence: {[field.item]: [ref]}});
    const action = "訪問記録を確認する";
    run('hc.staff = [{staff_id: 1, active: true, qualifications: ["pharmacy.pharmacist"]}]');
    sandbox.openRegisterSearchHit = (hit, target) => reached.push([{...hit}, target]);
    try {
      h.answers = [draft];
      const box = await open(h);
      run("hc").page = box;
      const go = button(box, action);
      const hint = box.querySelector(".document-rule-help");
      assert.match(content(hint), /患者個別の確認結果.*空欄/);
      assert.match(content(hint), /聞き取り.*下書きを作り直す/);
      assert.equal(h.reads, 1);
      const paper = run("documentPaper")(draft);
      assert.match(content(paper), /患者個別の確認結果[\s\S]*記載なし/);
      assert.doesNotMatch(content(paper), /聞き取り|記録なし|訪問記録を確認する/);
      assert.match(run("visitReportSetReasons")({}, draft).join(""), /患者個別の確認結果/);
      assert.equal(h.posts.length + h.reviews.length, 0);
      await go.onclick();
      assert.deepEqual(reached, [[{source: "records", patient_id: 3, record_id: 43}, "records"]]);
      await button(box, "確定する").onclick();
      await settle();
      assert.equal(document.activeElement, go);
      assert.equal(h.posts.length + h.reviews.length, 0);
      type(box, "observed", "合成の編集中");
      h.review = () => false;
      await go.onclick();
      assert.equal(h.reviews.length, 1);
      assert.equal(named(box, "observed").value, "合成の編集中");
      h.review = () => {run("hc.actor = 2"); return true;};
      await go.onclick();
      assert.equal(reached.length, 1);
      assert.equal(run("hasEditors")(box), true);
      run("hc.actor = 1");
      box.remove();

      const current = await open(h);
      run("hc").page = current;
      const previous = button(current, action);
      h.answers = [{...draft, changed: [ref], problems: ["evidence_corrected"]}];
      await button(current, "確定する").onclick();
      await settle();
      assert.ok(!current.contains(previous));
      assert.match(content(current), /元の記録に変更あり/);
      await previous.onclick();
      assert.equal(reached.length, 1);
      assert.equal(h.posts.length, 0);
      current.remove();
      h.review = () => true;
      for (const [change, message] of [[{problems: ["link_changed"]}, /対応付けが変わりました/],
        [{problems: ["unlinked_recipient"]}, /宛先の関係が変わりました/],
        [{evidence: {[field.item]: [["pharmacy.visit_record", 55]]}}, /文書が変わりました/],
        [{generated: false}, /文書が変わりました/]]) {
        h.answers = [draft];
        const stale = await open(h);
        run("hc").page = stale;
        const was = button(stale, action);
        h.answers = [{...draft, ...change}];
        await button(stale, "確定する").onclick();
        await settle();
        assert.equal(button(stale, action), null);
        assert.match(content(stale), message);
        assert.ok(button(stale, "画面を更新する"));
        assert.notEqual(document.activeElement, was);
        await was.onclick();
        assert.equal(reached.length, 1);
        assert.equal(h.posts.length, 0);
        stale.remove();
      }
      for (const latest of [draft, {...draft, version: draft.version + 1, digest: "合成の次版"}]) {
        const visits = reached.length, posts = h.posts.length;
        h.answers = [draft, latest];
        const compared = await open(h);
        run("hc").page = compared;
        h.write = async () => {throw Object.assign(new Error("不明"), {code: "outcome_unknown", fields: []});};
        type(compared, "observed", "合成の記入途中");
        await button(compared, "変更を保存").onclick();
        await settle();
        await button(compared, "最新の記録と比べる").onclick();
        await settle();
        const restored = button(compared, action);
        assert.ok(restored);
        assert.equal(button(compared, "確定する").disabled, true);
        h.review = () => false;
        const decisions = h.reviews.length;
        await restored.onclick();
        assert.equal(h.reviews.length, decisions + 1);
        assert.equal(run("hasEditors")(compared), true);
        assert.equal(named(compared, "observed").value, "合成の記入途中");
        assert.equal(reached.length, visits);
        h.review = () => true;
        await restored.onclick();
        assert.equal(reached.length, visits + 1);
        assert.equal(h.posts.length, posts + 1);
        compared.remove();
      }
      for (const change of [{changed: [ref]}, {changed: null}, {generated: false}, {missing: ["observed"]},
        {evidence: {}}, {evidence: {[field.item]: [ref, ref]}}, {evidence: {[field.item]: [["pharmacy.prescription", 43]]}},
        {evidence: {[field.item]: [["pharmacy.visit_record", 0]]}}, {values: {[field.item]: "合成の記載"}}]) {
        assert.equal(run("visitReportMissingFinding")({...draft, ...change}), null);
      }
    } finally {
      Object.assign(run("hc"), {staff, page});
      sandbox.openRegisterSearchHit = opener;
    }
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
    button(again, "確定する").focus();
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
    h.checkDelivery(again, 6, 1);
    again.remove();
  });
}

// The review can stop before sending, or the answer can be lost. Either way the form accepts new input.
async function checkEditorProtectsInputBeforeReadBack() {
  await withEditor(async h => {
    for (const stale of [true, false]) {
      h.answers = [synthetic()];
      const box = await open(h);
      const elsewhere = {pending: true};
      run("trackPageDraft")(elsewhere, true, "別画面の入力");
      try {
        if (stale) h.answers = [synthetic({version: 3})];
        h.write = () => {throw Object.assign(new Error("合成の応答なし"), {code: "outcome_unknown"});};
        h.review = () => true;
        await button(box, "確定する").onclick();
        type(box, "observed", "合成の追記");
        const before = h.reads;
        h.review = () => false;
        await button(box, "画面を更新する").onclick();
        assert.equal(h.reviews.at(-1)?.title, "未保存の入力があります");
        assert.equal(h.reviews.at(-1)?.accept, "入力を破棄して更新");
        assert.equal(h.reads, before);
        assert.equal(named(box, "observed").value, "合成の追記");
        assert.equal(run("hasEditors")(box), true);
        h.review = () => true;
        await button(box, "画面を更新する").onclick();
        assert.equal(h.reads, before + 1);
        assert.equal(run("pageDrafts").has(elsewhere), true);
        assert.equal(run("hasEditors")(box), false);
        assert.equal(named(box, "observed").value, synthetic().values.observed);
      } finally {
        run("trackPageDraft")(elsewhere, false);
        box.remove();
      }
    }
    assert.deepEqual(h.posts.map(([op]) => op), ["document.confirm"], "a read-back never resends a confirmation");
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
    h.checkDelivery(box, 1, 1);
    h.answers = [synthetic({status: "correcting", confirmed_version: 1, version: 4, correction_reason: "合成の訂正理由",
      problems: ["evidence_corrected"]})];
    h.write = async () => ({record: structuredClone(h.answers[0])});
    await button(box, "訂正する").onclick();
    await settle();
    assert.deepEqual(h.posts.at(-1), ["document.correct", {id: 12, expected_version: 3, reason: "合成の訂正理由"}]);
    assert.match(content(box), /訂正中[\s\S]*訂正の理由　合成の訂正理由/);
    assert.match(content(box), /元の記録が変わりました。「下書きを作り直す」/);
    assert.equal(find(box, node => node["aria-invalid"] === "true"), null, "a document-wide problem marks no item");
    h.checkDelivery(box, 2, 2);
    h.answers = [confirmed];
    await button(box, "訂正をやめる").onclick();
    await settle();
    assert.deepEqual(h.posts.at(-1), ["document.correct-cancel", {id: 12, expected_version: 4}]);
    h.checkDelivery(box, 3, 1);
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

// Confirming, withdrawing and correcting appear only for a change the server's table lists. Without tables (an older
// server) all of them stay; leaving a correction is not a change of the table and always stays.
async function checkEditorFollowsTheStateTable() {
  await withEditor(async h => {
    const offered = async (transitions, status) => {
      sandbox.savedTable = transitions;
      run("hc.meta.transitions = savedTable");
      h.answers = [synthetic({status, confirmed_version: status === "draft" ? 0 : 1})];
      const box = await open(h);
      const names = ["確定する", "取り下げる", "訂正する", "訂正をやめる"].filter(name => button(box, name));
      // A confirmed copy is read with its check and provisions whatever the table offers.
      if (status !== "draft") h.checkDelivery(box, h.reads, status === "correcting" ? 2 : 1);
      box.remove();
      return names;
    };
    const states = ["draft", "confirmed", "correcting"];
    const usual = [["確定する", "取り下げる"], ["訂正する"], ["確定する", "訂正をやめる"]];
    const table = {draft: ["confirmed", "discarded"], confirmed: ["correcting"], correcting: ["confirmed"], discarded: []};
    const none = {draft: [], confirmed: [], correcting: [], discarded: []};
    for (const [transitions, expected] of [[undefined, usual], [{"core.document": table}, usual],
      [{"core.document": none}, [[], [], ["訂正をやめる"]]]]) {
      for (const [index, status] of states.entries()) {
        assert.deepEqual(await offered(transitions, status), expected[index], `${status} ${JSON.stringify(transitions)}`);
      }
    }
    delete sandbox.savedTable;
  });
}

// A session with permission to edit a draft can still be unable to confirm or cancel a correction.
async function checkDocumentLaunchLevels() {
  await withEditor(async h => {
    h.answers = [synthetic()];
    for (const level of ["nonclinical_write", "read_only"]) {
      run("hc").meta.write_level = level;
      const box = await open(h);
      assert.match(content(box), /合成の所見/);
      assert.match(content(box), level === "read_only" ? /閲覧のみ/ : /ログイン/);
      assert.equal(named(box, "observed"), null);
      for (const name of ["変更を保存", "確定する", "下書きを作り直す", "取り下げる"]) assert.equal(button(box, name), null);
      box.remove();
    }
    run('hc.meta.write_level = "clinical_draft"');
    const draft = await open(h);
    assert.ok(named(draft, "observed") && button(draft, "変更を保存") && button(draft, "取り下げる"));
    assert.ok(button(draft, "下書きを作り直す"));
    assert.equal(button(draft, "確定する"), null);
    assert.match(content(draft), /確定するには、常駐モード/);
    draft.remove();
    h.answers = [synthetic({status: "correcting", confirmed_version: 1})];
    const correction = await open(h);
    assert.ok(button(correction, "変更を保存"));
    assert.equal(button(correction, "訂正をやめる"), null);
    assert.equal(button(correction, "確定する"), null);
    h.checkDelivery(correction, 4, 2);
    correction.remove();
    assert.deepEqual(h.posts, []);
  });
}

async function checkReportConfirmationNeedsPharmacist() {
  const hc = run("hc"), staff = hc.staff;
  try {
    await withEditor(async h => {
      h.answers = [synthetic({kind: "pharmacy.visit_report"})];
      hc.staff = [{staff_id: 1, active: true, qualifications: []},
        {staff_id: 2, active: true, qualifications: ["pharmacy.pharmacist"]}];
      const box = await open(h);
      assert.ok(button(box, "変更を保存"));
      assert.match(content(box), /確定は薬剤師/);
      assert.equal(button(box, "確定する"), null);
      hc.actor = 2;
      box.refreshActor();
      await settle();
      assert.ok(button(box, "確定する"));
      box.remove();
      hc.actor = 1;
      h.answers = [synthetic({kind: "pharmacy.visit_report", status: "confirmed", confirmed_version: 1})];
      const confirmed = await open(h);
      assert.ok(button(confirmed, "訂正する"), "confirmation qualification is not required to start a correction");
      h.checkDelivery(confirmed, 3, 1);
      confirmed.remove();
      assert.deepEqual(h.posts, []);
    });
  } finally {hc.staff = staff;}
}

// ---------- Output and provision ----------
// A harness around the output parts: reads answer by route, writes are recorded and answered by `h.write`, the
// review answers with `h.review`, and the print sheet is captured instead of opened.
async function withDelivery(test) {
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction,
    showPrintPreview: sandbox.showPrintPreview, showNotice: sandbox.showNotice};
  const before = run("({patient: hc.patient, actor: hc.actor, scope: hc.scope})");
  const h = {posts: [], reviews: [], printed: [], version: confirmedVersion, review: () => true,
    routes: {"hc/document-version": params => ({record: confirmedVersion({document_id: params.id})}),
      "hc/document-review": () => ({issues: [], notices: [], digest: "a".repeat(64)}),
      "hc/document-provisions": () => ({provisions: [], methods: {hand: "手渡し", fax: "FAX"}, note_limit: 200})}};
  sandbox.api = async (path, params) => {
    if (!h.routes[path]) throw new Error(`unexpected read ${path}`);
    return structuredClone(await h.routes[path](params));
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
  run("hc.patient = 3; hc.actor = 1; hc.scope = 'all'");
  try {
    await withMeta(() => test(h));
  } finally {
    Object.assign(sandbox, saved);
    sandbox.savedState = before;
    run("hc.patient = savedState.patient; hc.actor = savedState.actor; hc.scope = savedState.scope; changedEditors.clear(); syncUnloadGuard()");
  }
}

// The missing edit tab must not take the supporting records with it. A preview is a read, even without an actor.
async function checkCarePlanReferencesAndPreview() {
  await withDelivery(async h => {
    const hc = run("hc"), before = hc.readOnly;
    const plan = {patient_id: 3, plan_id: 2, version: 1, status: "confirmed", updated_at: 1796000000};
    h.routes["hc/pharmacy/care-plan-review"] = params => {
      assert.deepEqual({...params}, {patient_id: 3, id: 2, version: 1});
      return {base: plan, prescription_diff: "合成の処方比較", record_highlights: [
        {record_id: 5, visit_date: "2026-12-05", status: "confirmed", summary: "合成の訪問要点"}]};
    };
    h.routes["hc/pharmacy/prep-changes"] = params => {
      assert.equal(params.patient_id, 3);
      return {items: [{date: "2026-12-06", kind: "default", text: "合成の調剤変更", reason: "合成の理由"}]};
    };
    const expand = async (entry, label) => {
      const row = find(entry, node => node.tagName === "summary" && node.textContent === label)?.parentNode;
      assert.ok(row, label);
      row.open = true;
      await row.ontoggle();
      return row;
    };
    for (const [level, readOnly] of [["nonclinical_write", false], ["clinical_draft", false],
      ["read_only", false], ["clinical_confirm", true]]) {
      hc.meta.write_level = level;
      hc.readOnly = readOnly;
      const previewOnly = readOnly || level === "read_only";
      const draft = level === "read_only";
      const row = {...plan, status: draft ? "draft" : "confirmed"};
      const entry = run("planEntry")(row, true, {}, () => {});
      document.body.append(entry);
      try {
        if (previewOnly) hc.actor = null;
        let reads = 0;
        h.routes["hc/pharmacy/care-plan-document"] = params => {
          assert.deepEqual({...params}, {patient_id: 3, plan_id: 2, version: 1, draft: draft ? "1" : "0"});
          return {document: {patient_id: ++reads === 1 ? 3 : 4, plan_id: 2, version: 1, confirmed: !draft,
            watermark: draft ? "下書き" : "", digest: "合成の照合値", fields: [["保険の別", "合成の保険"]]}};
        };
        entry.open = true;
        entry.ontoggle();
        assert.equal(button(entry, draft ? "下書きを編集" : "見直す"), null);
        const sources = await expand(entry, "処方の違いと訪問記録を参照");
        assert.match(content(sources), /合成の処方比較[\s\S]*合成の訪問要点/);
        const originalReview = h.routes["hc/pharmacy/care-plan-review"];
        for (const [state, reason] of [
          ["unreadable_targets", "前回の処方で指示の対象の薬を特定できません。原本を確認してください。"],
          ["unreadable_direction", "今回の処方に読めない行があります。原本を確認してください。"],
          ["first", "比べる前回の処方はありません。"],
        ]) {
          h.routes["hc/pharmacy/care-plan-review"] = params => ({...originalReview(params),
            prescription: {issued_on: "2026-12-04", institution: "合成診療所"}, previous: null,
            comparison_state: state, prescription_diff: reason});
          sources.open = false;
          await sources.ontoggle();
          await expand(entry, "処方の違いと訪問記録を参照");
          assert.ok(content(sources).includes("合成診療所") && content(sources).includes(reason));
          if (state === "first") assert.match(content(sources), /比較元/);
          else assert.doesNotMatch(content(sources), /比べる前回の処方はありません|比較元/);
        }
        h.routes["hc/pharmacy/care-plan-review"] = originalReview;
        const changes = await expand(entry, "調剤方法の変更（日付・理由）");
        assert.match(content(changes), /2026-12-06.*合成の調剤変更.*合成の理由/);
        assert.equal(button(changes, "管理方法に追記"), null);
        assert.equal(reads, 0, "the paper is read only on demand");
        if (!previewOnly) {assert.ok(button(entry, "書面を確認")); continue;}
        const label = draft ? "下書きの書面を確認" : "書面を確認";
        assert.equal(button(entry, label), null);
        assert.match(content(entry), /閲覧のみ/);
        const paper = await expand(entry, label);
        assert.match(content(paper), /保険の別[\s\S]*合成の保険/);
        assert.equal(paper.querySelector("button"), null);
        paper.open = false;
        await paper.ontoggle();
        assert.doesNotMatch(content(paper), /合成の保険/);
        await expand(entry, label);
        assert.match(content(paper), /記録が変わりました/);
        assert.doesNotMatch(content(paper), /合成の保険/, "another patient's paper must not be displayed");
      } finally {entry.remove(); hc.readOnly = before;}
    }
    assert.deepEqual([h.reviews, h.posts, h.printed], [[], [], []]);
  });
}

// 「印刷内容を確認」 shows the latest confirmed version whole, records its output and opens the paper of exactly the
// version recorded, as a confirmed version even while the document is being corrected. A changed version prints nothing.
async function checkDocumentPrintRecordsThenOpens() {
  await withDelivery(async h => {
    const shown = synthetic({status: "correcting", confirmed_version: 1, version: 4});
    h.routes["hc/document-version"] = () => ({record: h.version({status: "correcting", version: 4})});
    h.write = async (op, body) => ({record: {...h.version({status: "correcting", version: 4}), output_id: 7}});
    const box = run("documentPrint")(shown);
    document.body.append(box);
    await button(box, "印刷内容を確認").onclick();
    await settle();
    assert.deepEqual(Array.from(h.reviews[0].fields, ([label, value]) => `${label}|${value}`),
      ["患者|合成 花子", "文書|合成の記録書", "版|確定 第1版"]);
    assert.equal(h.reviews[0].controls[0].className, "care-paper");
    assert.match(h.reviews[0].description, /印刷を取り消しても記録は残ります[\s\S]*PDF に保存/);
    assert.deepEqual(h.posts, [["document.output", {id: 12, confirmed_version: 1, expected_version: 4,
      expected_digest: "合成の確定の照合値", expected_check: "a".repeat(64)}]]);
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
    const fresh = run("documentPrint")(shown);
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
    const rows = [12, 13].map(document_id => summary({document_id, status: "confirmed", confirmed_version: 1, version: 3}));
    h.routes["hc/document-version"] = params => ({record: h.version({document_id: params.id, confirmed_version: 1,
      version: 3, status: params.id === 13 ? "correcting" : "confirmed"})});
    const box = run("documentBundlePrint")(rows, {load: () => {}});
    document.body.append(box);
    await button(box, "確定した2件をまとめて印刷").onclick();
    assert.match(content(box), /表示の後に文書が変わりました/);
    assert.deepEqual(h.posts, []);
    assert.deepEqual(h.printed, []);
    box.remove();
  });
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
      {id: 12, confirmed_version: 1, expected_version: 3, expected_digest: "合成の確定の照合値", expected_check: "a".repeat(64)},
      {id: 13, confirmed_version: 2, expected_version: 5, expected_digest: "合成の確定の照合値", expected_check: "a".repeat(64)}]}]]);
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

// 確定した文書が31件以上でも、対象を選べばまとめて印刷できる。選ぶまでは何も読まず、選んでいない文書は最後まで読まない。
async function checkDocumentPrintChoice() {
  await withList(async h => {
    const hc = run("hc"), listApi = sandbox.api;
    const saved = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction,
      showPrintPreview: sandbox.showPrintPreview, showNotice: sandbox.showNotice};
    // ブラウザーと同じく、入れ替えで外れた部品は切り離された状態になる。
    const proto = Object.getPrototypeOf(document.createElement("div")), replaceChildren = proto.replaceChildren;
    const drop = node => {node.isConnected = false; for (const child of node.children || []) drop(child);};
    proto.replaceChildren = function(...nodes) {for (const child of this.children) drop(child); return replaceChildren.apply(this, nodes);};
    const row = id => summary({document_id: id, status: "confirmed", confirmed_version: 1, version: 3,
      visit_id: 100 + id, visit_date: "2026-12-01"});
    let calls, posts, papers, reviews, active, peak, answer, checkSheet;
    const paths = path => calls.filter(([name]) => name === path).map(([, params]) => params.id);
    sandbox.api = async (path, params) => {
      if (!["hc/document-version", "hc/document-review"].includes(path)) return listApi(path, params);
      calls.push([path, {...params}]);
      peak = Math.max(peak, ++active);
      try {
        await new Promise(resolve => setImmediate(resolve));
        if (params.bundle) return {digests: params.bundle.split(",").map(() => "a".repeat(64))};
        const special = answer?.(path, params);
        if (special) return special;
        if (path === "hc/document-review") return {issues: [], notices: [], digest: "a".repeat(64)};
        const item = h.rows.find(entry => entry.document_id === params.id);
        return {record: confirmedVersion({document_id: params.id, confirmed_version: item.confirmed_version, version: item.version})};
      } finally {active--;}
    };
    let refuse = null, postWait = null;
    sandbox.hcPost = async (op, body) => {
      posts.push([op, JSON.parse(JSON.stringify(body))]);
      if (postWait) await postWait;
      if (refuse) {
        const error = refuse;
        refuse = null;
        throw error;
      }
      return {records: body.documents.map(entry => confirmedVersion({document_id: entry.id,
        confirmed_version: entry.confirmed_version, version: entry.expected_version, output_id: entry.id}))};
    };
    sandbox.reviewAction = async review => {reviews.push(review); return checkSheet;};
    sandbox.showPrintPreview = (title, trigger, ...sheets) => {
      const sheet = {title, sheets, requirePrintCheck(check) {this.check = check;}};
      papers.push(sheet);
      return sheet;
    };
    sandbox.showNotice = () => {};
    const start = async (count, options) => {
      Object.assign(h, {rows: Array.from({length: count}, (_, i) => row(i + 1))});
      calls = []; posts = []; papers = []; reviews = []; active = peak = 0; answer = null; checkSheet = true;
      return list(options);
    };
    const boxes = view => findAll(view.querySelector(".document-bundle") || view, node => node.type === "checkbox");
    const pick = (view, id, checked = true) => {
      const box = boxes(view)[id - 1];
      box.checked = checked;
      box.onchange();
    };
    const buttons = view => findAll(view, node => /^button$/i.test(node.tagName) && /まとめて印刷|件を印刷/.test(content(node))).map(node => content(node).trim());
    const wrong = async (name, check) => {
      try {await check();}
      catch (error) {failures.push(`${name}: ${error.message}`);}
      finally {for (const node of [...document.body.querySelectorAll(".patient-documents")]) node.remove();}
    };
    const failures = [];
    try {
      await wrong("件数ごとの入口", async () => {
        for (const [count, names] of [[1, []], [2, ["確定した2件をまとめて印刷"]], [30, ["確定した30件をまとめて印刷"]], [31, []]]) {
          const view = await start(count);
          assert.deepEqual(buttons(view), names, `${count}件`);
          assert.equal(Boolean(button(view, "対象を選ぶ")), count === 31, `${count}件の「対象を選ぶ」`);
          if (count === 31) assert.match(content(view), /確定した文書は31件です。まとめて印刷できるのは1回に30件までです。/);
          view.remove();
        }
      });
      await wrong("30件は同時に3件まで読む", async () => {
        const view = await start(30);
        checkSheet = false;
        await button(view, "確定した30件をまとめて印刷").onclick();
        const all = Array.from({length: 30}, (_, i) => i + 1);
        assert.deepEqual([paths("hc/document-version"), paths("hc/document-review")], [all, all]);
        assert.equal(peak, 3);
        assert.deepEqual([reviews.length, posts.length, papers.length], [1, 0, 0], "取り消すと記録も印刷もしない");
      });
      await wrong("選んだ2件だけ", async () => {
        const view = await start(31);
        const choose = button(view, "対象を選ぶ");
        choose.onclick();
        assert.equal(choose.getAttribute("aria-expanded"), "true");
        assert.equal(boxes(view).length, 31);
        assert.equal(boxes(view).filter(box => box.checked).length, 0, "先頭から勝手に選ばない");
        assert.deepEqual([calls.length, buttons(view)], [0, []], "選ぶ前は何も読まない");
        assert.match(content(view), /0件を選択中（1回に1〜30件）/);
        pick(view, 2); pick(view, 31);
        assert.match(content(view), /2件を選択中/);
        assert.equal(calls.length, 0);
        checkSheet = false;
        await button(view, "選んだ2件を印刷").onclick();
        assert.deepEqual([paths("hc/document-version"), paths("hc/document-review")], [[2, 31], [2, 31]], "選んでいない文書は読まない");
        assert.deepEqual([posts.length, papers.length], [0, 0]);
        assert.equal(boxes(view).filter(box => box.checked).length, 2, "取り消しても選択を保つ");
        checkSheet = true;
        await button(view, "選んだ2件を印刷").onclick();
        assert.equal(reviews.at(-1).title, "2件をまとめて印刷しますか");
        assert.deepEqual(posts.map(([op, body]) => [op, body.documents.map(entry => entry.id)]), [["document.output-bundle", [2, 31]]]);
        assert.equal(papers[0].sheets.length, 2);
        calls = [];
        assert.equal(await papers[0].check(), true);
        assert.deepEqual(calls, [["hc/document-review", {bundle: "2.1,31.1"}]], "印刷の直前は1回で照合する");
        assert.equal(posts.length, 1);
      });
      await wrong("31件目と選択の取消", async () => {
        const view = await start(31);
        button(view, "対象を選ぶ").onclick();
        for (let id = 1; id <= 30; id++) pick(view, id);
        assert.deepEqual(buttons(view), ["選んだ30件を印刷"]);
        pick(view, 31);
        assert.deepEqual(buttons(view), []);
        assert.match(content(view), /31件を選択中。30件以下にしてください。/);
        assert.equal(boxes(view).filter(box => box.checked).length, 31, "印を勝手に外さない");
        button(view, "選択をやめる").onclick();
        assert.ok(button(view, "対象を選ぶ"));
        assert.deepEqual(buttons(view), []);
        button(view, "対象を選ぶ").onclick();
        assert.equal(boxes(view).filter(box => box.checked).length, 0);
        assert.deepEqual([calls.length, posts.length, papers.length], [0, 0, 0]);
      });
      await wrong("準備中に選び直す", async () => {
        const view = await start(31);
        button(view, "対象を選ぶ").onclick();
        for (let id = 1; id <= 10; id++) pick(view, id);
        const preparing = button(view, "選んだ10件を印刷").onclick();
        pick(view, 10, false);
        await preparing;
        await settle();
        assert.ok(calls.length <= 3, `始めた読取だけで止める（${calls.length}件）`);
        assert.deepEqual([reviews.length, posts.length, papers.length], [0, 0, 0]);
        assert.deepEqual(buttons(view), ["選んだ9件を印刷"]);
      });
      await wrong("準備中に選択をやめる", async () => {
        const view = await start(31);
        button(view, "対象を選ぶ").onclick();
        pick(view, 2); pick(view, 31);
        const preparing = button(view, "選んだ2件を印刷").onclick();
        button(view, "選択をやめる").onclick();
        await preparing;
        assert.ok(button(view, "対象を選ぶ"));
        assert.deepEqual([reviews.length, posts.length, papers.length], [0, 0, 0]);
      });
      for (const code of ["record_refused", "outcome_unknown", null]) {
        await wrong(`出力記録の応答待ちと選択の保護（${code || "成功"}）`, async () => {
          const view = await start(31);
          button(view, "対象を選ぶ").onclick();
          pick(view, 2); pick(view, 31);
          const pair = () => boxes(view).flatMap((box, i) => box.checked ? [i + 1] : []);
          const cancel = button(view, "選択をやめる"), print = button(view, "選んだ2件を印刷");
          let release;
          postWait = new Promise(done => {release = done;});
          if (code) refuse = Object.assign(new Error("合成の出力記録の応答"), {code});
          const recording = print.onclick();
          try {
            await settle();
            assert.deepEqual(posts.map(([, body]) => body.documents.map(doc => doc.id)), [[2, 31]]);
            assert.ok(cancel.disabled && boxes(view).every(box => box.disabled));
            pick(view, 2, false); pick(view, 3); cancel.onclick();
            assert.deepEqual(pair(), [2, 31]);
            assert.equal(button(view, "選んだ2件を印刷"), print);
            assert.match(content(view), /出力を記録しています/);
            assert.equal(papers.length, 0);
          } finally {
            release();
            await recording;
            postWait = refuse = null;
          }
          assert.deepEqual(pair(), [2, 31]);
          assert.deepEqual([reviews.length, posts.length, papers.length], [1, 1, code ? 0 : 1]);
          if (code) assert.match(content(view), /合成の出力記録の応答/);
          if (code === "outcome_unknown") {
            pick(view, 3); cancel.onclick(); await print.onclick();
            assert.deepEqual(pair(), [2, 31]);
            assert.equal(posts.length, 1);
            await button(view, "画面を更新する").onclick();
            await settle();
            assert.deepEqual(pair(), [2, 31]);
          }
          assert.ok(boxes(view).every(box => !box.disabled));
          pick(view, 2, false);
          assert.deepEqual(pair(), [31]);
          button(view, "選択をやめる").onclick();
          assert.ok(button(view, "対象を選ぶ"));
          assert.equal(posts.length, 1);
        });
      }
      await wrong("別文書の提供記録による一覧更新中も印刷の送信と選択を維持", async () => {
        (await start(31)).remove();
        const part = run("patientDocuments")(3), view = part.node;
        document.body.append(view);
        await part.ready;
        button(view, "対象を選ぶ").onclick();
        pick(view, 2); pick(view, 31);
        const print = button(view, "選んだ2件を印刷");
        const preview = sandbox.showPrintPreview;
        sandbox.showPrintPreview = (...args) => Object.assign(preview(...args), {
          addEventListener(event, close) {assert.equal(event, "close"); this.close = close;},
        });
        let release;
        postWait = new Promise(done => {release = done;});
        const recording = print.onclick();
        try {
          await settle();
          assert.equal(posts.length, 1);
          await part.moved({documentId: 4});
          pick(view, 3);
          button(view, "選択をやめる").onclick();
          assert.ok(print.isConnected && boxes(view).every(box => box.disabled));
          assert.deepEqual(boxes(view).flatMap((box, i) => box.checked ? [i + 1] : []), [2, 31]);
          await button(view, "選んだ2件を印刷").onclick();
        } finally {
          release();
          await recording;
          postWait = null;
          sandbox.showPrintPreview = preview;
        }
        assert.deepEqual([reviews.length, posts.length, papers.length], [1, 1, 1]);
        assert.equal(await papers[0].check(), true);
        papers[0].close();
        assert.ok(boxes(view).every(box => !box.disabled));
        assert.equal(print.isConnected, false, "印刷画面を閉じたら保留した更新を反映する");
      });
      await wrong("準備後に1件更新", async () => {
        const view = await start(31);
        button(view, "対象を選ぶ").onclick();
        pick(view, 4); pick(view, 7);
        h.rows[6] = {...h.rows[6], version: 5, confirmed_version: 2};
        await button(view, "選んだ2件を印刷").onclick();
        assert.match(content(view), /表示の後に文書が変わりました/);
        assert.deepEqual([reviews.length, posts.length, papers.length], [0, 0, 0]);
        const again = button(view, "画面を更新する");
        document.activeElement = again;
        await again.onclick();
        await settle();
        assert.deepEqual(boxes(view).flatMap((box, i) => box.checked ? [i + 1] : []), [4], "変わった文書だけ選択から外す");
        assert.match(content(view), /内容が変わった1件を選択から外しました。/);
        assert.deepEqual(buttons(view), ["選んだ1件を印刷"]);
        assert.match(content(document.activeElement), /1件を選択中/, "選択を消すボタンへ移さない");
        pick(view, 5);
        assert.doesNotMatch(content(view), /選択から外しました/);
      });
      await wrong("確認画面の後に1件更新", async () => {
        const view = await start(31);
        button(view, "対象を選ぶ").onclick();
        pick(view, 4); pick(view, 7);
        refuse = Object.assign(new Error("合成の競合"), {code: "version_conflict", fields: [], batchIndex: 2});
        sandbox.reviewAction = async review => {
          reviews.push(review);
          h.rows[6] = {...h.rows[6], version: 5, confirmed_version: 2};
          return true;
        };
        await button(view, "選んだ2件を印刷").onclick();
        sandbox.reviewAction = async review => {reviews.push(review); return checkSheet;};
        assert.deepEqual([reviews.length, posts.length, papers.length], [1, 1, 0], "1件でも変われば全件を印刷しない");
        assert.match(content(view), /確認中に内容が変わりました。出力していません。/);
        assert.equal(boxes(view).filter(box => box.checked).length, 2);
        await button(view, "選んだ2件を印刷").onclick();
        assert.match(content(view), /表示の後に文書が変わりました/);
        await button(view, "画面を更新する").onclick();
        await settle();
        assert.deepEqual(boxes(view).flatMap((box, i) => box.checked ? [i + 1] : []), [4]);
        assert.deepEqual([posts.length, papers.length], [1, 0]);
      });
      await wrong("記録後、印刷の直前に1件更新", async () => {
        const view = await start(31);
        button(view, "対象を選ぶ").onclick();
        pick(view, 4); pick(view, 7);
        await button(view, "選んだ2件を印刷").onclick();
        const read = sandbox.api;
        sandbox.api = async (path, params) => params.bundle ? {digests: ["a".repeat(64), "b".repeat(64)]} : read(path, params);
        assert.equal(await papers[0].check(), false);
        sandbox.api = read;
        assert.equal(posts.length, 1);
      });
      await wrong("読み直しても選択中の場所に残る", async () => {
        const view = await start(31);
        view.remove();
        const part = run("patientDocuments")(3);
        document.body.append(part.node);
        await part.ready;
        button(part.node, "対象を選ぶ").onclick();
        await part.refresh();
        assert.ok(button(part.node, "選択をやめる"), "選ぶ前でも開いたままにする");
        pick(part.node, 9);
        document.activeElement = boxes(part.node)[8];
        await part.refresh();
        assert.equal(document.activeElement, boxes(part.node)[8]);
        assert.equal(boxes(part.node)[8].checked, true);
        const all = h.rows;
        h.rows = [all[8]];
        await part.refresh();
        h.rows = all;
        await part.refresh();
        assert.equal(boxes(part.node).filter(box => box.checked).length, 0, "印刷の欄が消えたら選択も終える");
      });
      await wrong("画面が残ったまま操作者が変わる", async () => {
        hc.actor = null;
        const view = await start(31);
        button(view, "対象を選ぶ").onclick();
        pick(view, 4);
        const choice = findAll(view, node => node.refreshActor && /確定した文書は/.test(content(node))).at(-1);
        assert.match(choice.className, /actor-restricted/);
        hc.actor = 1;
        choice.refreshActor();
        assert.deepEqual(buttons(view), ["選んだ1件を印刷"], "操作者を選ぶ前の選択は、選んだ人が引き継ぐ");
        hc.actor = 2;
        choice.refreshActor();
        assert.deepEqual([buttons(view), Boolean(button(view, "対象を選ぶ"))], [[], true]);
        assert.equal(boxes(view).filter(box => box.checked).length, 0);
        hc.actor = 1;
      });
      await wrong("ほかの場所でまとめて印刷する文書", async () => {
        const view = await start(31, {covered: () => true});
        assert.equal(button(view, "対象を選ぶ"), null);
      });
      await wrong("30件に減っても選択を保つ", async () => {
        const view = await start(31);
        button(view, "対象を選ぶ").onclick();
        pick(view, 4);
        h.rows[30] = {...h.rows[30], status: "correcting", version: 4};
        answer = path => path === "hc/document-version" ? {record: null} : null;
        await button(view, "選んだ1件を印刷").onclick();
        answer = null;
        await button(view, "画面を更新する").onclick();
        await settle();
        assert.deepEqual(buttons(view), ["選んだ1件を印刷"], "選んだ1件が30件すべての印刷に変わらない");
        await button(view, "選択をやめる").onclick();
        await settle();
        assert.deepEqual(buttons(view), ["確定した30件をまとめて印刷"]);
      });
      await wrong("操作者が変わったら選択を残さない", async () => {
        const view = await start(31);
        button(view, "対象を選ぶ").onclick();
        pick(view, 4);
        answer = path => path === "hc/document-version" ? {record: null} : null;
        await button(view, "選んだ1件を印刷").onclick();
        const again = button(view, "画面を更新する");
        hc.actor = 2;
        await again.onclick();
        await settle();
        assert.equal(boxes(view).filter(box => box.checked).length, 0);
        assert.ok(button(view, "対象を選ぶ"));
        hc.actor = 1;
      });
      await wrong("個別の要確認", async () => {
        const view = await start(31);
        button(view, "対象を選ぶ").onclick();
        pick(view, 1); pick(view, 2); pick(view, 3);
        answer = (path, {id}) => path === "hc/document-review" && id === 2 ?
          {issues: [{kind: "date", item: "memo", found: "12/1", against: "12/2"}], notices: [], digest: "b".repeat(64)} : null;
        await button(view, "選んだ3件を印刷").onclick();
        assert.equal(reviews[0].title, "個別に確かめる1件を外して印刷しますか");
        assert.deepEqual(posts[0][1].documents.map(entry => entry.id), [1, 3]);
      });
      for (const stage of ["hc/document-version", "hc/document-review"]) {
        await wrong(`途中の拒否 ${stage}`, async () => {
          const view = await start(31);
          button(view, "対象を選ぶ").onclick();
          for (let id = 1; id <= 12; id++) pick(view, id);
          answer = (path, {id}) => {
            if (path === stage && id === 2) throw Object.assign(new Error("合成の拒否"), {status: 403, code: "project_not_allowed"});
          };
          await button(view, "選んだ12件を印刷").onclick();
          await settle();
          assert.ok(paths(stage).length <= 5, `拒否の後は新しく読まない（${paths(stage).length}件）`);
          assert.deepEqual([reviews.length, posts.length, papers.length], [0, 0, 0]);
          assert.doesNotMatch(content(view), /文書 2|件を選択中/, "見られなくなった文書を残さない");
        });
      }
      await wrong("一時的な失敗は後の拒否を隠さない", async () => {
        const view = await start(12);
        answer = (path, {id}) => {
          if (id <= 3) throw new Error("合成の一時的な失敗");
          if (id === 11) throw Object.assign(new Error("合成の拒否"), {status: 403, code: "project_not_allowed"});
        };
        await button(view, "確定した12件をまとめて印刷").onclick();
        for (let i = 0; i < 20; i++) await settle();
        assert.equal(rows(view).length, 0);
        assert.deepEqual([posts.length, papers.length], [0, 0]);
      });
      await wrong("閲覧だけ", async () => {
        run('hc.meta.write_level = "read_only"');
        const view = await start(31);
        assert.equal(button(view, "対象を選ぶ"), null);
        assert.equal(rows(view).length, 31);
        run('hc.meta.write_level = "clinical_confirm"');
      });
      assert.equal(failures.join("\n"), "");
    } finally {
      proto.replaceChildren = replaceChildren;
      Object.assign(sandbox, saved);
    }
  });
}

// Provisions list each record by day, method name and version; a wrong one is reversed. Recording asks for the method
// and a day up to today, and sends the confirmed version shown.
async function checkLegacyReportPrint() {
  const preview = sandbox.showPrintPreview, prior = {window: sandbox.window, location: sandbox.location};
  await withDelivery(async h => {
    const hc = run("hc"), actor = hc.actor;
    const report = {patient_id: 3, report_id: 7, version: 2, record_id: 8, visit_id: 5, status: "confirmed"};
    const visit = {visit_id: 5, created_at: 123, visit_date: "2026-12-15", status: "done", version: 1};
    const doc = {...report, title: "合成の報告", fields: [["患者", "合成 花子"]], source_version: 3,
      source_changed: false, digest: "a".repeat(64), visit};
    const host = sandbox.reportDetails(report, {}, doc, () => {});
    document.body.append(host);
    const notices = [];
    let prints = 0, reads = 0, answer;
    h.routes["hc/pharmacy/report-document"] = params => {
      reads++;
      assert.deepEqual({...params}, {id: 7, version: 2, patient_id: 3});
      return answer();
    };
    const open = async () => {
      answer = () => ({document: doc});
      await button(host, "書面を確認").onclick();
      assert.equal(hc.printSheet.dataset.printAllowed, "no");
      return button(hc.printSheet, "印刷する");
    };
    try {
      sandbox.window = {print() {prints++;}, addEventListener() {}, removeEventListener() {}};
      sandbox.location = {};
      sandbox.showPrintPreview = preview;
      sandbox.showNotice = text => notices.push(text);
      const again = await open();
      await again.onclick();
      await again.onclick();
      assert.equal(reads, 3);
      assert.equal(prints, 2);
      assert.equal(hc.printSheet.dataset.printAllowed, "no");
      answer = () => {throw Object.assign(new Error(), {code: "evidence_missing"});};
      await again.onclick();
      assert.equal(hc.printSheet, null);
      assert.match(notices.at(-1), /印刷を中止/);
      assert.doesNotMatch(notices.at(-1), /出力の記録/);
      for (const change of [{digest: ""}, {digest: "b".repeat(64)}, {source_version: 4}, {version: 3},
        {patient_id: 2}, {visit: {...visit, version: 2}}, {visit: {...visit, created_at: 124}}, {fields: [["患者", "合成の変更"]]}]) {
        const print = await open();
        answer = () => ({document: {...doc, ...change}});
        await print.onclick();
        assert.equal(hc.printSheet, null);
      }
      const print = await open();
      answer = () => {hc.actor = 2; return {document: doc};};
      await print.onclick();
      assert.equal(hc.printSheet, null);
      assert.equal(prints, 2);
      assert.deepEqual(h.posts, []);
    } finally {
      hc.actor = actor;
      hc.printSheet?.shut({navigating: true});
      host.remove();
      Object.assign(sandbox, prior);
    }
  });
}

async function checkWithdrawnReport() {
  const preview = sandbox.showPrintPreview, prior = {window: sandbox.window, location: sandbox.location};
  await withDelivery(async h => {
    const header = {patient: {name: "合成患者"}, recipient: {organization: "合成医院"}};
    const rows = [12, 13].map(document_id => h.version({document_id, header, kind: "pharmacy.visit_report"}));
    const reject = () => {throw Object.assign(new Error(), {code: "evidence_missing", fields: []});};
    h.routes["hc/document-version"] = ({id}) => ({record: rows.find(row => row.document_id === id)});
    const host = document.createElement("div");
    document.body.append(host);
    let prints = 0;
    const hc = run("hc");
    try {
      sandbox.window = {print() {prints++;}, addEventListener() {}, removeEventListener() {}};
      sandbox.location = {};
      sandbox.showPrintPreview = preview;
      for (const bundle of [false, true]) {
        const item = bundle ? sandbox.documentBundlePrint(rows, {load() {}}) : sandbox.documentPrint(rows[0]);
        host.replaceChildren(item);
        const trigger = button(item, bundle ? "確定した2件をまとめて印刷" : "印刷内容を確認");
        h.routes["hc/document-review"] = () => ({issues: [], notices: [], digest: "a".repeat(64)});
        h.write = reject;
        await trigger.onclick();
        assert.match(content(host), /共有できません/);
        assert.ok(!hc.printSheet);
        h.write = () => bundle ? {records: rows.map(row => ({...row, output_id: row.document_id}))} :
          {record: {...rows[0], output_id: 7}};
        await trigger.onclick();
        const sheet = hc.printSheet, writes = h.posts.length;
        assert.equal(sheet.dataset.printAllowed, "no");
        h.routes["hc/document-review"] = reject;
        await button(sheet, "印刷する").onclick();
        assert.equal(hc.printSheet, null);
        assert.equal(prints, 0);
        assert.equal(h.posts.length, writes);
        await trigger.onclick();
        assert.equal(h.posts.length, writes);
      }
      const expected = ["a".repeat(64), "b".repeat(64)];
      const trigger = document.createElement("button");
      host.replaceChildren(trigger);
      let reads = 0;
      for (const reply of [[], [...expected, expected[1]], expected.slice().reverse(), [expected[0], [expected[1]]], expected]) {
        h.routes["hc/document-review"] = params => {
          reads++;
          assert.deepEqual({...params}, {bundle: "12.1,13.1"});
          return {digests: reply};
        };
        const sheet = sandbox.documentPrintPreview("合成の報告書", trigger, rows, expected);
        await button(sheet, "印刷する").onclick();
        assert.equal(prints, reply === expected ? 1 : 0);
        if (reply === expected) {
          assert.equal(sheet.dataset.printAllowed, "no");
          h.routes["hc/document-review"] = reject;
          await button(sheet, "印刷する").onclick();
          assert.equal(prints, 1);
        }
        assert.equal(hc.printSheet, null);
      }
      assert.equal(reads, 5);
      const provision = sandbox.documentProvisions(rows[0], {});
      host.replaceChildren(provision);
      await settle();
      const form = provision.querySelector("form");
      form.querySelector('[name="method"]').value = "hand";
      h.write = reject;
      await form.onsubmit({preventDefault() {}});
      assert.equal(h.posts.at(-1)[0], "document.provided");
      assert.match(content(provision), /共有できません/);
      assert.equal(form.querySelector('[name="method"]').value, "hand");
      assert.equal(prints, 1);
    } finally {
      hc.printSheet?.shut({navigating: true});
      host.remove();
      Object.assign(sandbox, prior);
    }
  });
}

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
        reverses: null, reversed: true, superseded: false, provided_date_state: "before_visit", provision_target_date: "2026-06-10"},
      {provision_id: 2, document_id: 12, confirmed_version: 1, method: "fax", provided_on: "2026-06-11", note: "記録 1 の打ち消し",
        reverses: 1, reversed: false, superseded: false, recipient: null},
      {provision_id: 3, document_id: 12, confirmed_version: 1, method: "hand", provided_on: "2026-06-12", note: "合成のメモ",
        reverses: null, reversed: false, superseded: false,
        recipient: {organization: "合成 前の名前の居宅", contact: "合成 担当", contact_role: "ケアマネジャー"}},
      {provision_id: 4, document_id: 12, confirmed_version: 1, method: "fax", provided_on: "2026-02-30", note: "",
        reverses: null, reversed: false, superseded: false, provided_date_state: "unknown", provision_target_date: null}]});
    const box = run("documentProvisions")(record);
    document.body.append(box);
    await settle();
    const items = findAll(box, node => node.className === "document-provision");
    assert.equal(items.length, 4);
    assert.match(content(items[0]), /FAX ・ 確定 第1版[\s\S]*対象の訪問日　2026年6月10日[\s\S]*日付の確認が必要[\s\S]*打ち消し済み/);
    assert.match(content(items[1]), /宛先　確かめられません[\s\S]*打ち消しの記録/);
    // Each row names the recipient in the heading of the version it handed over, as that version was confirmed.
    assert.match(content(items[2]), /手渡し ・ 確定 第1版 ・ 宛先　合成 前の名前の居宅（合成 担当・ケアマネジャー）/);
    assert.match(content(items[3]), /2026-02-30（不正な日付）[\s\S]*対象の訪問日　確認できません[\s\S]*日付の確認が必要/);
    assert.doesNotMatch(content(items[3]), /2026年3月2日/);
    assert.doesNotMatch(content(items[0]), /宛先/, "a row without a recipient names none");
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

    assert.equal(method.value, "", "a recorded provision empties the form");
    assert.equal(document.activeElement, find(box, node => node.className === "document-provision-items"),
      "the focus moves to the list where the record now stands");

    // A provision before the visit is refused at the date field; the method and note remain exactly as typed.
    h.write = async () => {throw Object.assign(new Error("合成の日付拒否"), {code: "provision_before_visit",
      fields: ["provided_on"], provisionTargetDate: "2026-06-10"});};
    method.value = "fax";
    find(form, node => node.name === "note").value = "  合成の拒否後に残す備考  ";
    form.onsubmit({preventDefault() {}});
    await settle();
    assert.match(content(form), /訪問日は6\/10です。提供日を確認してください。/);
    assert.equal(find(form, node => node.name === "provided_on")["aria-invalid"], "true");
    assert.equal(method.value, "fax");
    assert.equal(find(form, node => node.name === "note").value, "  合成の拒否後に残す備考  ");

    // Another confirmed version arrived meanwhile: the refusal keeps the input, reading again names the new version,
    // and the next review is for it.
    h.write = async () => {throw Object.assign(new Error("版が違います"), {code: "version_conflict", fields: []});};
    method.value = "fax";
    find(form, node => node.name === "note").value = "  合成の備考  ";
    form.onsubmit({preventDefault() {}});
    await settle();
    confirmed = h.version({status: "confirmed", confirmed_version: 2, version: 5, digest: "合成の別の照合値",
      header: {patient: {name: "合成 花子"}, recipient}});
    assert.match(content(form), /「確定版の表示を更新する」を押してください。入力は残ります。/);
    await button(form, "確定版の表示を更新する").onclick();
    await settle();
    assert.match(content(box), /文書の確定版が変わりました/);
    assert.match(content(form), /確定 第2版（宛先　合成 居宅（合成 担当・ケアマネジャー））を実際に渡した方法と日付を選びます/);
    assert.equal(find(form, node => node.name === "note").value, "  合成の備考  ", "the input stays");
    h.write = async () => ({record: {}});
    form.onsubmit({preventDefault() {}});
    await settle();
    assert.deepEqual(h.posts.at(-1)[1].confirmed_version, 2);
    assert.equal(h.posts.at(-1)[1].expected_version, 5);
    assert.equal(Object.fromEntries(h.reviews.at(-1).fields)["版"], "確定 第2版");

    // The screen moves to another patient while the review is open: nothing is recorded.
    const sent = h.posts.length;
    let asked = 0;
    h.review = () => {asked += 1; run("hc.patient = 4"); return true;};
    method.value = "fax";
    form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(asked, 1, "the review was reached");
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

// A provision being typed survives the editor reading the document again after a save of the body: while the read
// runs, after it, and when the read fails. (The editor shows 「読み込んでいます」 first, so the part is taken out before.)
async function checkDeliveryRefusesStaleAccess() {
  for (const point of ["initial", "print", "save", "provide", "read-after-switch"]) {
    await withDelivery(async h => {
      const header = {patient: {name: "合成 花子"}, recipient: {organization: "合成 居宅"}};
      const record = synthetic({status: "correcting", confirmed_version: 1, version: 3, header});
      const refusal = {status: 403, code: "project_not_allowed"};
      const rejected = [];
      h.routes["hc/document"] = () => ({record});
      let reject = point === "initial", finish;
      h.routes["hc/document-version"] = async () => {
        if (reject && point === "read-after-switch") await new Promise(done => {finish = done;});
        if (reject) throw refusal;
        return {record: h.version({status: "correcting", header})};
      };
      h.write = () => {throw refusal;};
      const box = run("documentEditor")(12, {patientId: 3, onDenied: issue => rejected.push(issue.code)});
      document.body.append(box);
      try {
        await settle();
        if (point !== "initial") {
          assert.match(content(box), /合成 居宅/);
          reject = point !== "save";
          if (point === "provide" || point === "save") {
            const form = box.querySelector(".document-provision-form");
            named(form, "method").value = "hand";
            named(form, "note").value = "合成の提供メモ";
            await form.onsubmit({preventDefault() {}});
          } else {
            const pending = button(box, "印刷内容を確認").onclick();
            if (point === "read-after-switch") {
              run("hc.actor = 2");
              finish();
            }
            await pending;
          }
          await settle();
        }
        if (point === "read-after-switch") assert.deepEqual(rejected, []);
        else {
          assert.deepEqual(rejected, ["project_not_allowed"], point);
          assert.doesNotMatch(content(box), /合成 (花子|居宅)|合成の提供メモ/);
          assert.equal(box.querySelector(".document-delivery"), null);
        }
        assert.equal(h.posts.length, point === "save" ? 1 : 0);
        assert.deepEqual(h.printed, []);
      } finally {box.remove();}
    });
  }
}

async function checkEditorKeepsProvisionInputAcrossReads() {
  await withDelivery(async h => {
    const recipient = {organization: "合成 居宅", contact: "合成 担当", contact_role: "ケアマネジャー"};
    const header = {patient: {name: "合成 花子"}, recipient};
    let doc = synthetic({status: "correcting", confirmed_version: 1, version: 3, header});
    let gate = null;
    h.routes["hc/document"] = async () => {if (gate) await gate.promise; return {record: doc};};
    h.routes["hc/document-version"] = () => ({record: h.version({status: "correcting", header})});
    const box = run("documentEditor")(12, {patientId: 3});
    document.body.append(box);
    await settle();
    const sheet = find(box, node => node.className === "document-provision-form");
    const note = find(sheet, node => node.name === "note");
    note.value = "合成の書きかけ";
    sheet.listeners.input({target: note});
    assert.ok(run("hasEditors")(sheet), "the provision counts as unsaved input");

    // The body is saved; the editor reads the document again.
    let release;
    gate = {promise: new Promise(resolve => {release = resolve;})};
    h.write = async () => ({record: {...doc, version: 4}});
    const body = box.querySelector("form");
    const observed = find(body, node => node.name === "observed");
    observed.value = "合成の新しい所見";
    body.listeners.input({target: observed});
    const saving = button(box, "変更を保存").onclick();
    await settle();
    assert.match(content(box), /文書を読み込んでいます/);
    assert.ok(box.contains(sheet), "the provision stays on screen while the read runs");
    doc = {...doc, version: 4};
    release();
    await saving;
    await settle();
    assert.ok(box.contains(sheet) && note.value === "合成の書きかけ", "the provision is put back after the read");
    assert.equal(findAll(box, node => node.className === "document-provision-form").length, 1);

    // The next read fails: the problem is shown and the provision stays.
    gate = null;
    h.routes["hc/document"] = () => {throw new Error("合成の読取りの失敗");};
    const redrawn = box.querySelector("form"), again = find(redrawn, node => node.name === "observed");
    again.value = "合成のさらに新しい所見";
    redrawn.listeners.input({target: again});
    h.write = async () => ({record: {...doc, version: 5}});
    await button(box, "変更を保存").onclick();
    await settle();
    assert.match(content(box), /文書を読み込めませんでした/);
    assert.ok(box.contains(sheet) && note.value === "合成の書きかけ", "a failed read keeps the provision");
    box.remove();
  });
}

// Confirming a correction keeps only the provision input. Every surrounding part now describes the new edition.
async function checkProvisionFollowsConfirmation() {
  await withDelivery(async h => {
    let doc = synthetic({status: "correcting", confirmed_version: 1, version: 4});
    let changed = 0, provided = false;
    h.routes["hc/document"] = () => ({record: doc});
    h.routes["hc/document-version"] = () => ({record: h.version({...doc, header: {recipient: {organization: "合成 居宅"}}})});
    h.routes["hc/document-review"] = params => ({issues: [], notices: ["合成の点検" + params.confirmed_version], digest: "a".repeat(64)});
    h.routes["hc/document-versions"] = () => ({versions: [{confirmed_version: 1, current: false, confirmed_at: 1781049600}]});
    h.routes["hc/document-provisions"] = () => ({methods: {fax: "FAX"}, note_limit: 200, provisions: doc.confirmed_version === 1 ? [] :
      [{provision_id: 1, document_id: 12, confirmed_version: 1, method: "fax", provided_on: "2026-06-11",
        note: provided ? "合成の記録済み" : "合成の旧版の記録", reversed: false, superseded: true}]});
    h.write = async op => {
      if (op === "document.confirm") doc = {...doc, version: 5, status: "confirmed", confirmed_version: 2};
      if (op === "document.provided") provided = true;
      return {record: doc};
    };
    const box = run("documentEditor")(12, {patientId: 3, onChanged: () => changed++});
    document.body.append(box);
    await settle();
    const form = box.querySelector(".document-provision-form");
    named(form, "method").value = "fax";
    named(form, "note").value = "合成の書きかけ";
    form.listeners.input({target: named(form, "note")});
    await button(box, "確定する").onclick();
    await settle();
    assert.equal(box.querySelector(".document-provision-form"), form);
    assert.equal(named(form, "note").value, "合成の書きかけ");
    assert.match(content(form), /文書の確定版が変わりました/);
    assert.match(content(box.querySelector(".document-delivery")), /合成の点検2[\s\S]*合成の旧版の記録[\s\S]*第1版（/);
    h.review = () => false;
    await form.onsubmit({preventDefault() {}});
    assert.match(h.reviews.at(-1).title, /第2版/);
    assert.equal(h.posts.length, 1, "the changed target must be accepted");
    h.review = () => true;
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.posts.at(-1)[1].confirmed_version, 2);
    assert.match(content(box), /合成の記録済み/);
    assert.equal(changed, 2);
    await button(box, "この記録を打ち消す").onclick();
    assert.equal(changed, 3);
    const current = box.querySelector(".document-provision-form");
    named(current, "note").value = "合成の次の入力";
    current.listeners.input({target: named(current, "note")});
    doc = {...doc, version: 7, status: "confirmed", confirmed_version: 3};
    await box.refreshConfirmed();
    await settle();
    assert.match(content(box.querySelector(".document-head")), /確定 第3版/);
    assert.equal(box.querySelector(".document-provision-form"), current);
    assert.equal(named(current, "note").value, "合成の次の入力");
    const preview = document.createElement("section");
    sandbox.showPrintPreview = () => preview;
    h.write = async () => ({record: {...h.routes["hc/document-version"]().record, output_id: 9}});
    await button(box, "印刷内容を確認").onclick();
    assert.equal(changed, 3);
    preview.dispatchEvent({type: "close"});
    assert.equal(changed, 4);
    box.remove();
  });
}

async function checkPendingProvisionRefreshesNewList() {
  await withDelivery(async h => {
    let doc = synthetic({status: "correcting", confirmed_version: 1, version: 4});
    const header = {recipient: {organization: "合成 居宅"}};
    let finish, recorded = false;
    h.routes["hc/document"] = () => ({record: doc});
    h.routes["hc/document-version"] = () => ({record: h.version({...doc, header})});
    h.routes["hc/document-provisions"] = () => ({methods: {fax: "FAX"}, note_limit: 200, provisions: recorded ?
      [{provision_id: 1, document_id: 12, confirmed_version: 1, method: "fax", provided_on: "2026-06-11"}] : []});
    h.write = async op => {
      if (op === "document.provided") {
        await new Promise(resolve => {finish = resolve;});
        recorded = true;
      } else doc = {...doc, version: 5};
      return {record: doc};
    };
    const box = await open(h);
    const form = box.querySelector(".document-provision-form");
    named(form, "method").value = "fax";
    const pending = form.onsubmit({preventDefault() {}});
    await settle();
    type(box, "observed", "合成の訂正");
    await button(box, "変更を保存").onclick();
    await settle();
    assert.equal(box.querySelector(".document-provision-form"), form);
    finish();
    await pending;
    assert.match(content(box.querySelector(".document-provision-items")), /FAX ・ 確定 第1版/);
    assert.equal(named(form, "method").value, "");
    box.remove();
  });
}

async function checkCorrectionSurvivesPrintReadBack() {
  await withDelivery(async h => {
    const doc = synthetic({status: "correcting", confirmed_version: 1, version: 4, values: {observed: "下書き10mg"}});
    h.routes["hc/document"] = () => ({record: doc});
    h.routes["hc/document-version"] = () => ({record: h.version({values: {observed: "確定の10mg"}})});
    h.routes["hc/document-review"] = () => ({issues: [{kind: "amount", item: "observed", found: "10mg", start: 3, end: 7,
      against: "5mg"}], notices: [], digest: "a".repeat(64)});
    h.write = async () => {throw Object.assign(new Error("合成の応答不明"), {code: "outcome_unknown"});};
    const box = await open(h);
    const output = box.querySelector(".document-delivery");
    const excerpt = content(output.querySelector(".document-checks"));
    assert.match(excerpt, /確定の\s+10mg/);
    assert.doesNotMatch(excerpt, /下書き/);
    type(box, "observed", "合成の未保存の訂正");
    await button(box, "印刷内容を確認").onclick();
    await button(output, "画面を更新する").onclick();
    assert.equal(named(box, "observed").value, "合成の未保存の訂正");
    assert.equal(run("hasEditors")(box), true);
    assert.equal(h.posts.length, 1);
    type(box, "observed", doc.values.observed);
    box.remove();
  });
}

// The patient shown changes while input is kept (a change of the assignment keeps it): saving, confirming, making the
// draft again, withdrawing and correcting send nothing, and the input stays.
async function checkEditorStopsWritesForAnotherPatient() {
  await withEditor(async h => {
    h.answers = [synthetic()];
    const typed = await open(h);
    type(typed, "observed", "合成の書きかけ");
    run("hc.patient = 4");
    await button(typed, "変更を保存").onclick();
    await settle();
    assert.equal(h.posts.length, 0);
    assert.match(content(typed), /表示する患者や範囲が変わったため、操作を止めました/);
    assert.equal(named(typed, "observed").value, "合成の書きかけ", "the input stays");
    run("hc.patient = 3");
    typed.remove();

    const draft = await open(h);
    run("hc.patient = 4");
    for (const label of ["確定する", "下書きを作り直す", "取り下げる"]) {
      await button(draft, label).onclick();
      await settle();
      assert.equal(h.posts.length, 0, label);
      assert.equal(h.reviews.length, 0, label);
      assert.match(content(draft), /表示する患者や範囲が変わったため、操作を止めました/, label);
    }
    run("hc.patient = 3");
    draft.remove();

    h.answers = [synthetic({status: "confirmed", confirmed_version: 1, version: 3})];
    const confirmed = await open(h);
    h.checkDelivery(confirmed, 3, 1);
    run("hc.patient = 4");
    await button(confirmed, "訂正する").onclick();
    await settle();
    assert.equal(h.posts.length, 0);
    assert.equal(h.reviews.length, 0);
    run("hc.patient = 3");
    confirmed.remove();
  });
}

async function checkReadOnlyDocumentDelivery() {
  await withDelivery(async h => {
    const hc = run("hc"), before = hc.readOnly;
    let versionReads = 0;
    h.routes["hc/document"] = () => ({record: synthetic({status: "correcting", confirmed_version: 1,
      confirmed: {confirmed_version: 1, confirmed_at: 1781049600}, correction_reason: "合成の訂正"})});
    h.routes["hc/document-provisions"] = () => ({methods: {hand: "手渡し"}, provisions: [
      {document_id: 12, provision_id: 4, method: "hand", provided_on: "2026-06-12", confirmed_version: 1, note: "合成の提供メモ"}]});
    h.routes["hc/document-version"] = params => {
      versionReads++;
      assert.equal(params.confirmed_version, 1);
      return {record: h.version({values: {observed: "合成の確定済みの所見"}})};
    };
    try {
      for (const [readOnly, level] of [[true, "clinical_confirm"], [false, "read_only"]]) {
        hc.readOnly = readOnly;
        hc.meta.write_level = level;
        const beforeRead = versionReads;
        const box = await open(h);
        assert.match(content(box), /合成の提供メモ/);
        assert.match(content(box), /合成の訂正/);
        assert.equal(versionReads, beforeRead, "no write-only version check");
        for (const name of ["印刷内容を確認", "この記録を打ち消す", "記録内容を確認", "訂正をやめる", "変更を保存"]) {
          assert.equal(button(box, name), null);
        }
        const sheet = find(box, node => node.className === "document-earlier-version");
        sheet.open = true;
        await sheet.listeners.toggle({type: "toggle"});
        await settle();
        assert.equal(versionReads, beforeRead + 1);
        assert.match(content(sheet), /合成の確定済みの所見/);
        box.remove();
      }
      assert.deepEqual(h.posts, []);
      assert.deepEqual(h.printed, []);
    } finally {hc.readOnly = before;}
  });
}

// An earlier confirmed version opens to read its paper, as it was confirmed; nothing is recorded or printed, it is
// read once, and a document with only one version offers none.
async function checkEarlierVersionsAreReadOnly() {
  await withDelivery(async h => {
    let reads = 0;
    h.routes["hc/document-versions"] = () => ({versions: [
      {confirmed_version: 1, digest: "x", confirmed_by: 1, confirmed_at: 1781049600, reason: "", current: false},
      {confirmed_version: 2, digest: "合成の確定の照合値", confirmed_by: 1, confirmed_at: 1781107200, reason: "合成の理由", current: true}]});
    h.routes["hc/document-version"] = params => {
      if (params.confirmed_version === 1) reads += 1;
      return {record: params.confirmed_version === 1
        ? h.version({confirmed_version: 1, current: false, digest: "x", values: {observed: "合成の前の所見"}})
        : h.version({confirmed_version: 2})};
    };
    const record = synthetic({status: "confirmed", confirmed_version: 2, version: 5});
    const part = run("documentEarlierVersions")(record);
    document.body.append(part);
    await settle();
    const sheets = findAll(part, node => node.className === "document-earlier-version");
    assert.equal(sheets.length, 1, "only the earlier version is listed");
    assert.match(content(sheets[0].querySelector("summary")), /第1版（2026年6月10日 確定）を見る/);
    assert.match(content(part), /前の版は見るだけです/);
    sheets[0].open = true;
    await sheets[0].listeners.toggle({type: "toggle"});
    await settle();
    const paper = find(sheets[0], node => node.className === "care-paper");
    assert.equal(paper.querySelector("thead").querySelector("th").textContent, "合成 花子　文書 12・確定 第1版");
    assert.deepEqual(headingOf(paper).meta, ["確定日　2026年6月10日"], "the day that version was confirmed");
    assert.match(content(paper), /合成の前の所見/);
    assert.equal(find(sheets[0], node => node.tagName === "button"), null, "nothing to print or record here");
    sheets[0].open = false;
    await sheets[0].listeners.toggle({type: "toggle"});
    sheets[0].open = true;
    await sheets[0].listeners.toggle({type: "toggle"});
    await settle();
    assert.equal(reads, 1, "the version is read once");
    assert.deepEqual(h.posts, []);
    assert.deepEqual(h.printed, []);
    part.remove();

    const single = run("documentDelivery")(synthetic({status: "confirmed", confirmed_version: 1, version: 3}));
    document.body.append(single);
    await settle();
    assert.equal(find(single, node => node.className === "document-earlier"), null);
    single.remove();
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
  const before = run("({patient: hc.patient, actor: hc.actor, meta: hc.meta, scope: hc.scope})");
  const h = {rows: [summary(), summary({document_id: 13, visit_id: 41, status: "confirmed", confirmed_version: 1,
    recipient: {organization_id: 5, contact_id: null, relation: "caremanager"}})], reads: [], pending: null};
  sandbox.api = async (path, params) => {
    h.reads.push(path);
    if (h.pending) await h.pending;
    if (path === "hc/documents") {assert.equal(params.patient_id, 3); return {documents: structuredClone(h.rows)};}
    if (path === "hc/organizations") {
      return {items: [{organization_id: 5, name: "合成 居宅"}], relations: {caremanager: "ケアマネジャー"}};
    }
    if (path === "hc/document") return {record: synthetic({...h.rows.find(item => item.document_id === params.id),
      document_id: params.id, ...h.override})};
    throw new Error(`unexpected read ${path}`);
  };
  run("hc.patient = 3; hc.actor = 1; hc.scope = 'all'");
  run(`hc.meta = Object.assign({}, hc.meta, {write_level: "clinical_confirm", drafters: {"${KIND}": "合成の記録書"}, documents: {"${KIND}": [1]}})`);
  try {
    await test(h);
  } finally {
    sandbox.api = saved.api;
    sandbox.savedKind = saved.kind;
    run(`if (savedKind) documentKinds["${KIND}"] = savedKind; else delete documentKinds["${KIND}"]`);
    sandbox.savedState = before;
    run("hc.patient = savedState.patient; hc.actor = savedState.actor; hc.meta = savedState.meta; hc.scope = savedState.scope; changedEditors.clear(); syncUnloadGuard()");
  }
}
const list = async (options = {}) => {
  const part = run("patientDocuments")(3, options);
  document.body.append(part.node);
  await settle();
  return part.node;
};
const rows = box => findAll(box, node => node.className === "document-row");

function showReportsForSearch(hc, opened) {
  const kind = "pharmacy.visit_report";
  hc.meta.documents = {[kind]: [1]};
  const current = run("careScopeGuard")();
  current.workTarget = opened.workTarget;
  const old = {report_id: 13, patient_id: 3, record_id: 71, recipient_kind: "caremanager", visit_id: 41, version: 1,
    status: "confirmed", created_at: 1719990000};
  const {node} = sandbox.pharmacyReports(3, current, async () => ({records: []}),
    async () => ({reports: [old], kinds: {caremanager: "ケアマネジャー"}}));
  node.dataset.registerSection = "reports";
  hc.page = run("el")("div", null, "hc-register", node);
  document.body.append(hc.page);
  node.querySelector("h3").focus();
  return node;
}

// Both report formats can have the same number and now share a single patient page.
async function checkReportSearchDestination() {
  await withList(async h => {
    const hc = run("hc"), before = {page: hc.page, mode: hc.mode, patientIdentity: hc.patientIdentity};
    const setScreen = sandbox.setScreen, focus = document.activeElement;
    const search = document.getElementById("open-search-all");
    const kind = "pharmacy.visit_report";
    Object.assign(hc.meta, {documents: {[kind]: [1]}, drafters: {[kind]: "訪問報告書"}});
    h.rows[1].kind = kind;
    const item = {source: "reports", patient_id: 3, document_id: 13};
    const previous = {source: "reports", patient_id: 3, report_id: 13};
    const key = run("searchHitKey"), choose = run("searchHitAction");
    try {
      run("installCareSearch()");
      Object.assign(hc, {mode: "patients", patientIdentity: {patient_id: 3}});
      let opened;
      sandbox.setScreen = (screen, options) => {opened = options; assert.equal(screen, "patients");};
      await choose(previous)();
      assert.deepEqual([opened.tab, opened.section, key(previous)], ["edit", "reports", "3:report_id:13"]);
      await choose(item)();
      assert.deepEqual([opened.patient, opened.tab, opened.section, key(item)], [3, "edit", "reports", "3:document_id:13"]);
      assert.equal(key({...previous, ...item}), null);
      const show = () => {
        showReportsForSearch(hc, opened);
        return opened.onShown("edit");
      };
      let release;
      h.pending = new Promise(resolve => {release = resolve;});
      search.rememberSearch("合成", "reports", "relevance", key(item));
      const pending = show();
      assert.doesNotMatch(content(hc.page), /特定できませんでした/);
      release();
      await pending;
      const [target] = rows(hc.page);
      assert.equal(rows(hc.page).length, 1, "exclude other professions' documents");
      const other = hc.page.querySelector(".report-entry");
      assert.ok(other && !other.open);
      assert.doesNotMatch(content(other), /検索した/);
      assert.equal(target.dataset.documentId, "13");
      assert.ok(target.contains(document.activeElement));
      assert.match(content(target), /訪問報告書/);
      assert.match(content(target), /検索した報告書/);
      assert.match(content(target), /検索結果に戻る/);
      assert.deepEqual(h.reads, ["hc/documents", "hc/organizations"]);
      assert.equal(button(target, "開く").getAttribute("aria-expanded"), "false");
      hc.page.remove();
      // The report checklist explicitly asks to open the document. Search only highlights its row.
      search.takeSearch();
      const link = run("reportDocumentLink")({...item, visit_id: 41, organization_id: 5, contact_id: null, recipient_kind: "caremanager"});
      await link.onclick();
      assert.deepEqual([opened.patient, opened.tab, opened.section], [3, "edit", "reports"]);
      await show();
      await settle();
      assert.equal(hc.page.querySelector(".document-detail").dataset.editingDocument, "13");
      assert.equal(document.activeElement, hc.page.querySelector(".document-detail"));
      assert.equal(h.reads.filter(path => path === "hc/document").length, 1);
      hc.page.remove();
      h.pending = new Promise(resolve => {release = resolve;});
      const delayed = show();
      search.focus();
      release();
      await delayed;
      assert.equal(document.activeElement, search);
      assert.equal(h.reads.filter(path => path === "hc/document").length, 1);
      hc.page.remove();
      await choose(item)();
      h.pending = new Promise(resolve => {release = resolve;});
      const moved = show();
      search.focus();
      release();
      await moved;
      assert.equal(document.activeElement, search);
      assert.doesNotMatch(content(hc.page), /検索した報告書/);
      hc.page.remove();
      h.rows[1].patient_id = 4;
      await show();
      assert.match(content(hc.page), /患者と文書を照合できませんでした/);
      assert.doesNotMatch(content(hc.page), /検索した報告書/);
      hc.page.remove();
      h.rows.pop();
      await show();
      assert.match(content(hc.page), /特定できませんでした/);
      assert.doesNotMatch(content(hc.page.querySelector(".report-entry")), /検索した/);
      hc.page.remove();
      h.pending = new Promise(resolve => {release = resolve;});
      const later = show();
      hc.actor = 2;
      release();
      await later;
      assert.doesNotMatch(content(hc.page), /特定できませんでした|検索した/);
    } finally {
      if (hc.page !== before.page) hc.page?.remove();
      search.takeSearch?.();
      document.activeElement = focus;
      sandbox.setScreen = setScreen;
      Object.assign(hc, before);
    }
  });
}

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
    assert.equal(opener.textContent, "閉じる");
    assert.equal(opener.getAttribute("aria-label"), "合成の記録書（文書 12）を閉じる");
    assert.equal(document.activeElement, box.querySelector(".document-detail"));
    const editor = find(box, node => node.className?.startsWith("document-editor"));
    assert.ok(editor);
    assert.match(content(editor), /訪問番号 40/);
    assert.equal(named(editor, "observed").value, "<b>合成の所見</b>");
    button(box, "文書 12 の行に戻る").click();
    assert.equal(document.activeElement, opener);
    assert.ok(editor.isConnected);
    opener.onclick();
    await settle();
    assert.equal(opener.textContent, "開く");
    assert.equal(opener.getAttribute("aria-expanded"), "false");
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

// Returning to the list after saving wins over both the editor and the list being read again, in either order.
async function checkDocumentListKeepsReturnFocus() {
  await withList(async h => {
    const saved = {api: sandbox.api, hcPost: sandbox.hcPost, showNotice: sandbox.showNotice};
    const prior = document.activeElement;
    try {
      sandbox.hcPost = async op => {assert.equal(op, "document.save"); return {record: synthetic({version: 3})};};
      sandbox.showNotice = () => {};
      for (const first of ["hc/documents", "hc/document"]) {
        const box = await list({read: (...args) => sandbox.api(...args)});
        button(rows(box)[0], "開く").click();
        await settle();
        const waiting = {};
        sandbox.api = async (path, params) => {
          if (path === "hc/document" || path === "hc/documents") await new Promise(resolve => {waiting[path] = resolve;});
          return saved.api(path, params);
        };
        type(box, "observed", "合成の追記");
        const save = button(box, "変更を保存");
        save.focus();
        const writing = save.onclick();
        await settle();
        assert.deepEqual(Object.keys(waiting).sort(), ["hc/document", "hc/documents"]);
        button(box, "文書 12 の行に戻る").click();
        assert.equal(document.activeElement, button(rows(box)[0], "閉じる"));
        h.rows.reverse();
        for (const route of [first, first === "hc/document" ? "hc/documents" : "hc/document"]) {
          waiting[route]();
          await settle();
          const target = rows(box).find(row => row.dataset.documentId === "12");
          assert.equal(document.activeElement === button(target, "閉じる"), true, "keep row focus after " + route);
        }
        await writing;
        sandbox.api = saved.api;
        h.rows.reverse();
        box.remove();
      }
    } finally {
      document.activeElement = prior;
      Object.assign(sandbox, saved);
    }
  });
}

// A confirmation can finish after the operator has explicitly closed the editor and started typing elsewhere.
async function checkDocumentListGuardsPendingConfirmation() {
  await withList(async h => {
    const saved = {hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction, showNotice: sandbox.showNotice};
    const reviews = [], posts = [];
    let leave = false, finish, told = 0;
    sandbox.reviewAction = async review => {reviews.push(review); return review.accept === "確定する" || leave;};
    sandbox.hcPost = async op => {
      posts.push(op);
      return new Promise(resolve => {finish = resolve;});
    };
    sandbox.showNotice = () => {};
    h.rows = [summary(), summary({document_id: 13})];
    const box = await list({onChanged: () => {told++;}});
    try {
      button(rows(box)[0], "開く").onclick();
      await settle();
      const confirming = button(box, "確定する").onclick();
      await settle();
      button(box, "文書 12 の行に戻る").onclick();
      button(rows(box)[0], "閉じる").onclick();
      await settle();
      assert.equal(reviews.at(-1).title, "保存結果を確認しています");
      assert.equal(box.querySelector(".document-detail").dataset.editingDocument, "12");
      leave = true;
      button(rows(box)[1], "開く").onclick();
      await settle();
      assert.equal(reviews.at(-1).accept, "結果を待たずに閉じる");
      const editor = box.querySelector(".document-editor");
      type(editor, "observed", "合成の別文書の追記");
      const before = h.reads.filter(path => path === "hc/documents").length;
      h.rows[0] = summary({status: "confirmed", confirmed_version: 1, version: 3});
      finish({record: synthetic(h.rows[0])});
      await confirming;
      await settle();
      assert.equal(h.reads.filter(path => path === "hc/documents").length, before + 1);
      assert.equal(told, 1);
      assert.match(content(rows(box)[0]), /確定 第1版/);
      assert.equal(box.querySelector(".document-detail").dataset.editingDocument, "13");
      assert.equal(named(editor, "observed").value, "合成の別文書の追記");
      assert.equal(run("hasEditors")(box), true);
      assert.deepEqual(posts, ["document.confirm"]);
    } finally {
      box.remove();
      Object.assign(sandbox, saved);
    }
  });
}

async function checkDocumentListIgnoresDetachedAnswerOutsideScope() {
  await withList(async h => {
    const saved = {hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
    sandbox.reviewAction = async () => true;
    try {
      for (const change of ["hc.actor = 2", "hc.patient = 4", "hc.scope = 'mine'"]) {
        let finish, told = 0;
        sandbox.hcPost = () => new Promise(resolve => {finish = resolve;});
        const box = await list({onChanged: () => {told++;}});
        try {
          button(rows(box)[0], "開く").onclick();
          await settle();
          const confirming = button(box, "確定する").onclick();
          await settle();
          button(rows(box)[0], "閉じる").onclick();
          await settle();
          assert.equal(box.querySelector(".document-detail").children.length, 0);
          run(change);
          const before = h.reads.length;
          finish({record: synthetic({status: "confirmed", confirmed_version: 1, version: 3})});
          await confirming;
          assert.equal(told, 0, change);
          assert.equal(h.reads.length, before, change);
        } finally {
          box.remove();
          run("hc.patient = 3; hc.actor = 1; hc.scope = 'all'");
        }
      }
    } finally {Object.assign(sandbox, saved);}
  });
}

// What the editor changes reaches the list beside it: after confirming and after starting a correction the list reads
// again and the row shows the new stage. The visit report list also follows output and provision changes.
async function checkDocumentListFollowsTheEditor() {
  await withList(async h => {
    const saved = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction, showNotice: sandbox.showNotice};
    let doc = synthetic();
    const base = sandbox.api;
    // The confirmed document draws its printing and provisions; they read their own routes.
    const delivery = {
      "hc/document-version": () => ({record: synthetic({...doc, current: true, digest: "合成の確定の照合値", confirmed_at: 1781049600})}),
      "hc/document-review": () => ({issues: [], notices: [], digest: "a".repeat(64)}),
      "hc/document-provisions": () => ({provisions: [], methods: {hand: "手渡し"}, note_limit: 200}),
    };
    sandbox.api = async (path, params) => path === "hc/document" ? {record: structuredClone(doc)} :
      delivery[path] ? structuredClone(delivery[path]()) : base(path, params);
    sandbox.hcPost = async op => {
      if (op === "document.confirm") doc = synthetic({status: "confirmed", confirmed_version: 1, version: 3});
      if (op === "document.correct") doc = synthetic({status: "correcting", confirmed_version: 1, version: 4});
      return {record: structuredClone(doc)};
    };
    sandbox.reviewAction = async review => review.reason ? "合成の訂正理由" : true;
    sandbox.showNotice = () => {};
    try {
      h.rows = [summary()];
      let told = 0;
      const box = await list({onChanged: () => {told++;}});
      button(rows(box)[0], "開く").onclick();
      await settle();
      const editor = () => find(box, node => node.className?.startsWith("document-editor"));
      const listReads = () => h.reads.filter(path => path === "hc/documents").length;
      let before = listReads();
      h.rows = [summary({status: "confirmed", confirmed_version: 1, version: 3})];
      await button(editor(), "確定する").onclick();
      await settle();
      assert.equal(listReads(), before + 1, "confirming reads the list again");
      assert.equal(told, 1, "and tells whoever shows the same documents beside the list");
      assert.match(content(rows(box)[0]), /確定 第1版/);

      before = listReads();
      h.rows = [summary({status: "correcting", confirmed_version: 1, version: 4})];
      await button(editor(), "訂正する").onclick();
      await settle();
      assert.equal(listReads(), before + 1, "starting a correction reads the list again");
      assert.match(content(rows(box)[0]), /訂正中/);
      box.remove();
    } finally {
      Object.assign(sandbox, saved);
    }
  });
}

// Printing together is not offered twice: documents a set beside the list already prints (covered) are left to it,
// until the visit has another confirmed document of its own.
async function checkDocumentListLeavesCoveredPrinting() {
  await withList(async h => {
    h.rows = [12, 13].map(document_id => summary({document_id, status: "confirmed", confirmed_version: 1}));
    const covered = item => item.document_id < 14;
    h.rows[1].status = "correcting";
    const correcting = await list();
    assert.equal(button(correcting, "確定した2件をまとめて印刷"), null);
    assert.match(content(correcting), /訂正中/);
    correcting.remove();
    h.rows.push(summary({document_id: 14, status: "confirmed", confirmed_version: 1}));
    const two = await list();
    assert.ok(button(two, "確定した2件をまとめて印刷"));
    assert.equal(button(two, "確定した3件をまとめて印刷"), null);
    two.remove();
    h.rows.pop();
    h.rows[1].status = "confirmed";
    const alone = await list();
    assert.ok(button(alone, "確定した2件をまとめて印刷"));
    alone.remove();
    const beside = await list({covered});
    assert.equal(button(beside, "確定した2件をまとめて印刷"), null);
    beside.remove();
    h.rows.push(summary({document_id: 14, status: "confirmed", confirmed_version: 1}));
    const mixed = await list({covered});
    assert.ok(button(mixed, "確定した3件をまとめて印刷"));
    mixed.remove();
    run('hc.meta.write_level = "read_only"');
    const readOnly = await list();
    assert.equal(rows(readOnly).length, 3);
    assert.equal(button(readOnly, "確定した3件をまとめて印刷"), null);
    readOnly.remove();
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
    run('hc.meta.write_level = "nonclinical_write"');
    const locked = await list({visitId: 40});
    assert.equal(button(locked, "＋ 合成の記録書を作る"), null);
    assert.match(content(locked), /常駐モードでログイン/);
    locked.remove();
    run('hc.meta.write_level = "clinical_draft"');
    const box = await list({visitId: 40});
    assert.match(content(box), /合成の注意/);
    button(box, "＋ 合成の記録書を作る").onclick();
    assert.deepEqual(opened, [[3, 40]]);
    const reads = h.reads.length;
    button(box, "合成で作る").onclick();
    await settle();
    assert.ok(h.reads.length > reads, "the list reads again");
    assert.equal(button(box, "合成で作る"), null, "the form closes once the document exists");
    assert.equal(button(rows(box)[0], "閉じる").getAttribute("aria-expanded"), "true");
    box.remove();
    // The reader can move on before the refreshed list of the newly created document arrives.
    const next = await list();
    button(next, "＋ 合成の記録書を作る").onclick();
    let release;
    h.pending = new Promise(resolve => {release = resolve;});
    button(next, "合成で作る").onclick();
    button(rows(next)[1], "開く").onclick();
    release();
    await settle();
    assert.ok(button(rows(next)[1], "閉じる"), "keep the document opened during refresh");
    assert.ok(button(rows(next)[0], "開く"));
    next.remove();
    const absent = await list();
    button(absent, "＋ 合成の記録書を作る").onclick();
    h.rows = h.rows.slice(1);
    const requests = h.reads.filter(path => path === "hc/document").length;
    button(absent, "合成で作る").onclick();
    await settle();
    assert.equal(h.reads.filter(path => path === "hc/document").length, requests, "only open a matching row");
    absent.remove();
    // Not enabled: the opener alone offers nothing.
    run(`hc.meta = Object.assign({}, hc.meta, {documents: {}})`);
    assert.equal(run(`documentOpener("${KIND}")`), null);
    delete sandbox.openSynthetic;
  });
}

// Starts from a period: the list shows only that period's documents, and the opener receives the period untouched (the
// server alone judges it). A kind is offered only where it is about what the screen starts from.
const JUNE = ["2026-06-01", "2026-06-30"];
async function checkPeriodDocumentsStartFromTheirPeriod() {
  await withList(async h => {
    const opened = [];
    sandbox.openSynthetic = options => {
      opened.push(JSON.parse(JSON.stringify(options)));
      return run("el")("button", "合成で作る", "", {type: "button", onclick: () => options.done(14)});
    };
    run(`documentKinds["${KIND}"] = {open: openSynthetic}`);
    run(`hc.meta.open_documents = ["${KIND}"]`);
    const make = "＋ 合成の記録書を作る", backwards = ["2026-06-30", "2026-06-01"];
    const offered = async options => {
      const box = await list(options), shown = Boolean(button(box, make));
      box.remove();
      return shown;
    };
    const starts = [{}, {visitId: 40}, {period: JUNE}, {visitId: 40, period: JUNE}];
    for (const [subjects, expected] of [[null, [true, true, false, false]], [["patient"], [true, false, false, false]],
      [["encounter"], [true, true, false, false]], [["patient", "period"], [true, false, true, false]],
      [["encounter", "period"], [true, true, true, true]]]) {
      sandbox.savedSubjects = subjects && {[KIND]: subjects};
      run("hc.meta.document_subjects = savedSubjects");
      const shown = [];
      for (const options of starts) shown.push(await offered(options));
      assert.deepEqual(shown, expected, JSON.stringify(subjects));
    }
    sandbox.savedSubjects = {[KIND]: ["patient", "period"]};
    run("hc.meta.document_subjects = savedSubjects");
    h.rows = [summary({document_id: 14, visit_id: null, period: JUNE}), summary({document_id: 15, visit_id: null,
      period: ["2026-07-01", "2026-07-31"]}), summary({document_id: 16, visit_id: null}), summary()];
    const box = await list({period: JUNE});
    assert.deepEqual(rows(box).map(row => row.dataset.documentId), ["14"]);
    assert.match(content(rows(box)[0]), /対象期間　.+〜.+/);
    assert.doesNotMatch(content(rows(box)[0]), /訪問番号/);
    button(box, make).onclick();
    assert.deepEqual(opened.pop(), {patientId: 3, visitId: null, period: JUNE});
    button(box, "合成で作る").onclick();
    await settle();
    assert.equal(button(rows(box)[0], "閉じる").getAttribute("aria-expanded"), "true", "the new document opens");
    box.remove();
    const odd = await list({period: backwards});
    assert.match(content(odd), /この期間の文書はまだありません。/);
    button(odd, make).onclick();
    assert.deepEqual(opened.pop().period, backwards, "the screen does not judge the period");
    odd.remove();
    const all = await list();
    assert.equal(rows(all).length, 4);
    button(all, make).onclick();
    assert.deepEqual(opened.pop(), {patientId: 3, visitId: null}, "a start without a period passes none");
    all.remove();
    delete sandbox.openSynthetic;
    delete sandbox.savedSubjects;
  });
}

// The period lives only inside the mounted card or list started with it, never in the URL or browser storage.
// An answer that arrives after the patient, the operator or the range changed draws nothing, and the next patient
// or screen never inherits a prior chosen period.
async function checkPeriodStartLeavesNothingBehind() {
  await withList(async h => {
    const opened = [];
    sandbox.openSynthetic = options => {
      opened.push(JSON.parse(JSON.stringify(options)));
      return run("el")("p", "合成の前の候補");
    };
    run(`documentKinds["${KIND}"] = {open: openSynthetic}`);
    run(`hc.meta.open_documents = ["${KIND}"]`);
    run(`hc.meta.document_subjects = {"${KIND}": ["patient", "period"]}`);
    h.rows = [summary({visit_id: null, period: JUNE}), summary({document_id: 13, visit_id: null})];
    for (const change of ["hc.patient = 4", "hc.actor = 2", "hc.scope = 'mine'", "null"]) {
      let release;
      h.pending = new Promise(resolve => {release = resolve;});
      const box = await list({period: JUNE});
      button(box, "＋ 合成の記録書を作る").onclick();
      assert.match(content(box), /合成の前の候補/);
      run(change);
      if (change === "null") box.remove();  // the page was read again
      release();
      h.pending = null;
      await settle();
      assert.equal(rows(box).length, 0, change);
      box.remove();
      run("hc.patient = 3; hc.scope = 'all'");
      const next = await list();
      assert.deepEqual(rows(next).map(row => row.dataset.documentId), ["12", "13"], change);
      assert.doesNotMatch(content(next), /合成の前の候補/);
      button(next, "＋ 合成の記録書を作る").onclick();
      assert.deepEqual(opened.at(-1), {patientId: 3, visitId: null}, change);
      next.remove();
      run("hc.actor = 1");
    }
    delete sandbox.openSynthetic;
  });
}

// Real screen entries: the patient sheet's document card holds a chosen month period with leave-editor protection,
// and the monthly recipient schedule launches the patient's document card carrying that month's period.
async function checkPatientSheetPeriodDocumentLaunch() {
  await withList(async h => {
    const opened = [], navigations = [], posts = [];
    const savedOpen = sandbox.openPatient, savedPost = sandbox.hcPost, savedLeave = sandbox.leaveEditors;
    sandbox.openSynthetic = options => {
      opened.push(JSON.parse(JSON.stringify(options)));
      const maker = run("el")("form", null, "hc-form");
      maker.append(run("el")("p", "合成の期間文書下書き"));
      run("guardForm")(maker, "合成の期間文書");
      return maker;
    };
    sandbox.hcPost = async (...args) => {posts.push(args); return {};};
    sandbox.openPatient = (...args) => navigations.push(args);
    run(`documentKinds["${KIND}"] = {open: openSynthetic}`);
    run(`hc.meta.open_documents = ["${KIND}"]`);
    run(`hc.meta.document_subjects = {"${KIND}": ["patient", "period"]}`);
    h.rows = [summary({document_id: 14, visit_id: null, period: JUNE}), summary({document_id: 15, visit_id: null})];
    try {
      // 1. From the patient sheet card, picking a month filters to that period and passes it into the maker.
      const card = run("patientDocumentsCard")(3);
      document.body.append(card);
      await settle();
      assert.equal(rows(card).length, 2);
      const monthInput = find(card, node => node.tagName === "input" && node.type === "month");
      assert.ok(monthInput, "period-capable document kinds show the month selector on the patient sheet");
      monthInput.value = "2026-06";
      monthInput.onchange();
      await settle();
      assert.deepEqual(rows(card).map(row => row.dataset.documentId), ["14"]);
      assert.match(content(card), /対象期間　2026-06-01 〜 2026-06-30/);
      assert.equal(posts.length, 0, "launching and switching periods writes nothing");

      // Opening the maker carries the chosen month's [start, end] period.
      button(card, "＋ 合成の記録書を作る").onclick();
      assert.deepEqual(opened.pop(), {patientId: 3, visitId: null, period: JUNE});

      // Cancelling a period switch while an editor is open restores the selector and discards the stale switch.
      sandbox.leaveEditors = async () => false;
      monthInput.value = "2026-07";
      monthInput.onchange();
      await settle();
      assert.equal(monthInput.value, "2026-06", "cancelled switch restores previous month");
      assert.deepEqual(rows(card).map(row => row.dataset.documentId), ["14"]);
      sandbox.leaveEditors = savedLeave;

      // Returning to all periods shows every document again and clears the period argument.
      button(card, "全期間に戻す").onclick();
      await settle();
      assert.equal(rows(card).length, 2);
      assert.equal(monthInput.value, "");
      card.remove();

      // 2. When no period-capable kind is declared, opening with a period hides creation buttons.
      run(`hc.meta.document_subjects = {"${KIND}": ["patient"]}`);
      const restricted = run("patientDocumentsCard")(3, {period: JUNE});
      document.body.append(restricted);
      await settle();
      assert.equal(button(restricted, "＋ 合成の記録書を作る"), null, "unregistered period kind hides create button");
      assert.deepEqual(rows(restricted).map(row => row.dataset.documentId), ["14"]);
      restricted.remove();

      // 3. The monthly recipient schedule opens the patient's sheet documents section carrying that month's period.
      run(`hc.meta.document_subjects = {"${KIND}": ["patient", "period"]}`);
      const scheduleView = document.createElement("div");
      document.body.append(scheduleView);
      sandbox.buildRecipientOutput(scheduleView, {recipient_type: "patient", recipient_id: 3, month: "2026-06", name: "合成 花子"},
        {recipient: {name: "合成 花子", active: 1}, fields: ["date"], schedule: [{visit_id: 2, date: "2026-06-10", time_band: "午前", cancelled: false}],
          handovers: [], revision: "rev-june", issued_at: null}, () => {});
      const launch = button(scheduleView, "この月の文書を開く");
      assert.ok(launch, "patient monthly schedule provides a period document launch");
      launch.onclick();
      assert.equal(navigations.length, 1);
      assert.equal(navigations[0][0], 3);
      assert.equal(navigations[0][1].tab, "sheet");
      assert.equal(navigations[0][1].workTarget.section, "documents");
      assert.deepEqual([...navigations[0][1].workTarget.period], JUNE);
      assert.equal(navigations[0][1].workTarget.current(), true);
      scheduleView.remove();
      assert.equal(posts.length, 0, "no write occurs from opening or navigating to period documents");
    } finally {
      sandbox.openPatient = savedOpen;
      sandbox.hcPost = savedPost;
      sandbox.leaveEditors = savedLeave;
      delete sandbox.openSynthetic;
    }
  });
}

// A period document and one tied to neither a visit nor a period use the same editor and paper as a visit's document.
async function checkDocumentsWithoutAVisitUseTheSharedEditorAndPaper() {
  await withEditor(async h => {
    for (const [period, facts] of [[JUNE, /期間[\s\S]*2026-06-01 〜 2026-06-30/], [null, null]]) {
      const record = synthetic({visit_id: null, period, evidence: {visit_day: [["core.visit", 40], ["core.visit", 41]]}});
      h.answers = [record];
      const box = await open(h), head = find(box, node => node.className === "document-head");
      if (facts) assert.match(content(head), facts); else assert.doesNotMatch(content(head), /期間/);
      assert.doesNotMatch(content(head), /訪問番号/);
      assert.match(content(find(box, node => node.className === "document-materials")), /記録 40[\s\S]*記録 41/);
      assert.ok(named(box, "observed") && button(box, "変更を保存") && button(box, "確定する"));
      box.remove();
      const paper = run("documentPaper")({...record, status: "confirmed", confirmed_version: 1});
      assert.match(content(paper), /合成の記録書[\s\S]*合成 花子　文書 12・確定 第1版/);
      assert.match(content(paper), /合成の所見/);
    }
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
    evidence["pharmacy.coverage"].open(5, {patient_id: 3});
    const record = {patient_id: 3, values: {visit_date: "2026-12-10"}};
    evidence["pharmacy.visit_day"].open(11, record);
    evidence["pharmacy.visit_purpose"].open(11, record);
    evidence["pharmacy.visit_day"].open(11, {patient_id: 3, values: {}});  // the day is not on the document: the tab only
    const visit = ["patients", {patient: 3, tab: "visits", section: {visit: 11, date: "2026-12-10"}, onShown: "undefined"}];
    assert.equal(JSON.stringify(moves), JSON.stringify([
      ["patients", {patient: 3, tab: "edit", section: "records", onShown: "function"}],
      ["patients", {patient: 3, tab: "edit", section: "prescriptions", onShown: "function"}],
      ["patients", {patient: 3, tab: "edit", section: "coverage", onShown: "function"}],
      visit, visit, ["patients", {patient: 3, tab: "visits", onShown: "undefined"}]]));
  } finally {sandbox.setScreen = saved;}
}
async function checkUnifiedReportEntry() {
  await withList(async () => {
    const shown = async () => {
      const {node} = run("pharmacyReports")(3, () => true, async () => ({records: []}),
        async () => ({reports: [], methods: {}}));
      document.body.append(node);
      await node.registerReady;
      await settle();
      return node;
    };
    run('hc.meta.write_level = "nonclinical_write"');
    const restricted = await shown();
    assert.equal(button(restricted, "＋ 訪問の報告書を作る"), null);
    assert.match(content(restricted), /報告の下書き.*ログイン/);
    restricted.remove();
    run('hc.meta.write_level = "clinical_draft"');
    const before = await shown();
    assert.ok(button(before, "＋ 訪問の報告書を作る"));
    before.remove();
    const current = sandbox.careScopeGuard();
    current.workTarget = {patient: 3, visit: 11, created: 125, section: "reports", current};
    const draft = {patient_id: 3, visit_id: 11, visit_created_at: 125, visit_date: "2026-12-10", start_time: "11:00",
      report_id: 31, record_id: 22, recipient_kind: "physician", created_at: 140, version: 1, status: "draft"};
    const reports = [{...draft, visit_id: 12, report_id: 34}, {...draft, report_id: 33, visit_created_at: 124},
      {...draft, report_id: 32, status: "confirmed", provided_on: "2026-12-12"}, draft];
    const {node} = sandbox.pharmacyReports(3, current, async () => ({records: []}),
      async () => ({reports, kinds: {physician: "医師"}}));
    document.body.append(node);
    await node.registerReady;
    const selected = node.querySelector(".pharmacy-selected");
    assert.match(content(selected), /この訪問の報告 2件/);
    assert.match(content(selected), /提供を記録済み/);
    assert.match(content(selected), /下書き/);
    assert.doesNotMatch(content(selected), /報告 3[34]/);
    assert.equal(node.querySelectorAll(".report-entry").length, 4);
    const filter = button(node, "下書き・訂正中のみ");
    filter.click();
    assert.match(content(selected), /この訪問の報告 1件 \/ 全2件/);
    filter.click();
    assert.match(content(selected), /この訪問の報告 2件/);
    button(node, "＋ 訪問の報告書を作る").click();
    await settle();
    assert.ok(button(node, "訪問記録を開く"));
    node.remove();
    run(`hc.meta = Object.assign({}, hc.meta, {documents: {"pharmacy.visit_report": [1]}})`);
    const saved = run(`documentKinds["pharmacy.visit_report"].open`);
    run(`documentKinds["pharmacy.visit_report"].open = () => el("p", "合成")`);
    try {
      assert.equal(run('documentOpener("pharmacy.visit_report")'), null);
      run('hc.meta.open_documents = ["pharmacy.visit_report"]');
      const after = await shown();
      assert.equal(button(after, "＋ 報告を作る"), null);
      const only = "＋ 訪問の報告書を作る";
      assert.equal(after.querySelectorAll("button").filter(b => b.textContent === only).length, 1);
      button(after, only).click();
      await settle();
      assert.match(content(after), /確定した訪問記録がありません/);
      assert.ok(button(after, "訪問記録を開く"));
      after.remove();
    } finally {
      sandbox.savedOpen = saved;
      run(`if (savedOpen) documentKinds["pharmacy.visit_report"].open = savedOpen; else delete documentKinds["pharmacy.visit_report"].open`);
    }
  });
}

// ---------- Making the visit reports of one confirmed visit record (W7) ----------
function reportMaterials(overrides = {}) {
  return {record: {record_id: 70, patient_id: 3, version: 3, status: "confirmed"},
    visit: {visit_id: 40, version: 5, created_at: 123.25, visit_date: "2026-06-10", status: "done", kind: "pharmacy_home"},
    coverage: {coverage_id: 9, kind: "care", care_level: "要介護1"}, selection_reason: "care_insurance",
    recipients: [
      {organization_id: 5, contact_id: 8, relation: "physician", organization: "合成 診療所", contact: "合成 医師",
        selected: true, former: [], document: null, old_reports: [{report_id: 31, status: "confirmed"}]},
      {organization_id: 6, contact_id: 9, relation: "caremanager", organization: "合成 居宅", contact: "合成 後任",
        selected: false, former: [{document_id: 14, status: "confirmed", contact: "合成 担当"}],
        document: {document_id: 15, status: "draft", version: 2, generated: true, problems: [], key_message: "合成の先頭の文"},
        old_reports: []},
    ],
    unsupported: [{recipient: "nurse", label: "訪問看護", code: "recipient_unsupported"}],
    prescriptions: {state: "since_previous", previous_visit_on: "2026-05-27",
      items: [{prescription_id: 21, issued_on: "2026-06-01", institution: "合成 診療所", department: "内科", prescription_kind: "regular"}]},
    prep_changes: {since: "2026-05-27", items: [{kind: "prescription", date: "2026-06-01", prescription_id: 21,
      text: "合成の一包化", reason: "合成の理由"}], more: false, unreadable: 0},
    blockers: [], office_missing: [], ...overrides};
}
// A harness around visitReportMaker: reads answer by route, prepare is recorded, and every global it replaces is put back.
const reportSubject = id => ({document_id: id, kind: "pharmacy.visit_report", recipient: id === 15 ?
  {relation: "caremanager", organization_id: 6, contact_id: 9} : {relation: "physician", organization_id: 5, contact_id: 8}});
async function withReportMaker(test) {
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, setScreen: sandbox.setScreen, showHcPatient: sandbox.showHcPatient,
    reviewAction: sandbox.reviewAction};
  const before = run("({patient: hc.patient, actor: hc.actor, scope: hc.scope, meta: hc.meta, staff: hc.staff, request: scopeRequest})");
  const h = {records: [{record_id: 70, patient_id: 3, visit_id: 40, status: "confirmed", visit_date: "2026-06-10", start_time: "10:00",
    visit_status: "done", version: 3, visit_version: 5, visit_created_at: 123.25},
    {record_id: 71, patient_id: 3, visit_id: 41, status: "draft", visit_date: "2026-06-17", start_time: null},
    {record_id: 72, patient_id: 4, visit_id: 42, status: "confirmed", visit_date: "2026-06-10", start_time: null}],
  materials: reportMaterials(), reads: [], posts: [], pending: null, opened: [], screens: [], status: [], drafts: {},
  issues: {}, checkFails: false, reviews: [], review: () => true};
  sandbox.api = async (path, params) => {
    h.reads.push([path, params]);
    if (h.pending) await h.pending;
    if (path === "hc/pharmacy/visit-records") {assert.equal(params.patient_id, 3); return {records: structuredClone(h.records), limits: {}};}
    if (path === "hc/pharmacy/visit-report-materials") {
      if (h.readFails) throw Object.assign(new Error("合成の読み込みの失敗"), {code: "unavailable"});
      return structuredClone({...h.materials, record: {...h.materials.record, record_id: params.record_id}});
    }
    if (path === "hc/document") {
      if (h.failDocumentRead) throw new Error("合成の文書取得失敗");
      return {record: synthetic({...reportSubject(params.id), ...h.drafts[params.id]})};
    }
    if (path === "hc/document-review") {
      if (h.checkFails) throw new Error("合成の照合の失敗");
      return {issues: structuredClone(h.issues[params.id] || []), notices: [], digest: "a".repeat(64)};
    }
    if (path === "hc/pharmacy/report-status") return {from: params.from, to: params.to, items: structuredClone(h.status)};
    if (path === "hc/document-provisions") return {provisions: [], methods: {hand: "手渡し", fax: "FAX"}, note_limit: 200};
    if (path === "hc/document-version") return {record: null};
    if (path === "hc/sheet") return {patient: {patient_id: 3}, mcs: {project_id: null}};
    throw new Error(`unexpected read ${path}`);
  };
  sandbox.hcPost = async (op, body, options = {}) => {
    h.posts.push([op, JSON.parse(JSON.stringify(body))]);
    const answer = await h.write(op, body);
    if (options.verify && !options.verify(answer)) throw Object.assign(new Error("確認できません"), {code: "outcome_unknown"});
    return answer;
  };
  sandbox.reviewAction = async review => {h.reviews.push(review); return h.review(review);};
  sandbox.setScreen = (...args) => h.screens.push(["screen", ...args]);
  sandbox.showHcPatient = (...args) => h.screens.push(["patient", ...args]);
  run("hc.patient = 3; hc.actor = 1; hc.scope = 'all'");
  run(`hc.staff = [{staff_id: 1, active: true, qualifications: ["pharmacy.pharmacist"]}, {staff_id: 2, active: true, qualifications: []}]`);
  run(`hc.meta = Object.assign({}, hc.meta, {write_level: "clinical_confirm", visit_kinds: {pharmacy_home: "合成の訪問"}, drafters: {"${KIND}": "合成の記録書"}})`);
  try {
    await test(h);
  } finally {
    Object.assign(sandbox, saved);
    sandbox.savedState = before;
    run("hc.patient = savedState.patient; hc.actor = savedState.actor; hc.scope = savedState.scope; hc.meta = savedState.meta; hc.staff = savedState.staff; scopeRequest = savedState.request; changedEditors.clear(); syncUnloadGuard()");
  }
}
const maker = async (h, visitId = 40) => {
  const box = run("visitReportMaker")({patientId: 3, visitId, done: id => h.opened.push(id)});
  document.body.append(box);
  await settle();
  return box;
};
const reportForm = box => find(box, node => node.tagName === "form");
const reportChanges = box => find(box, node => node.tagName === "details" && node.firstChild?.textContent === "変えた調剤方法（書面には入りません）");
const boxes = box => findAll(box, node => node.tagName === "input" && node.name === "recipient");
const madeAnswer = body => ({record: {record_id: body.record_id, old_reports: [], results: [
  {organization_id: 5, contact_id: 8, relation: "physician", document_id: 16, state: "created", status: "draft"},
  {organization_id: 6, contact_id: 9, relation: "caremanager", document_id: 15, state: "kept", status: "draft"}]}});

// Only a complete, comparable result over a known period can say there are no recorded changes.
async function checkVisitReportPrepChanges() {
  await withReportMaker(async h => {
    const sample = h.materials.prep_changes, empty = {...sample, items: []};
    const show = async prep => {
      h.materials.prep_changes = prep;
      const box = await maker(h);
      try {
        const detail = reportChanges(box);
        assert.ok(detail && button(box, "下書きを作る") && named(box, "key_message"), "only the reference section can fail");
        assert.equal(detail.querySelector("button, input, select, textarea"), null);
        const text = content(detail);
        assert.match(text, /薬剤師が訪問記録か「一番伝えたいこと」に/);
        assert.doesNotMatch(text, /すべて|全期間|変更履歴で/);
        return text;
      } finally {box.remove();}
    };
    const none = /この間の変更の記録はありません/;
    assert.match(await show(empty), none);
    const first = await show({...empty, since: null});
    assert.match(first, /今回の訪問日まで/);
    assert.doesNotMatch(first, /前回の訪問|対象期間を確認できません/);
    assert.match(first, none);
    const unreadable = await show({...empty, unreadable: 1});
    assert.match(unreadable, /読み取れない処方が1件/);
    assert.doesNotMatch(unreadable, none);
    for (const prep of [undefined, null, {}, {items: {}}, {items: [null]}]) {
      const text = await show(prep);
      assert.match(text, /変更記録を取得できませんでした/);
      assert.doesNotMatch(text, none);
    }
    for (const since of [undefined, "", " ", "2026-02-31", 0]) {
      const text = await show({...empty, since});
      assert.match(text, /対象期間を確認できません/);
      assert.doesNotMatch(text, /今回の訪問日まで|変更の記録はありません/);
    }
    for (const prep of [{items: [], since: null, more: false}, {items: [], since: null, unreadable: 0},
      {...empty, more: true}, {...empty, more: "false"}, {...empty, unreadable: "0"}]) {
      const text = await show(prep);
      assert.match(text, /取得範囲を確認できません/);
      assert.doesNotMatch(text, /変更の記録はありません|ほかにも/);
    }
    const partial = await show({items: sample.items, unreadable: 1});
    for (const part of [/対象期間を確認できません/, /取得範囲を確認できません/, /読み取れない処方が1件/, /合成の一包化　理由　合成の理由/]) {
      assert.match(partial, part);
    }
    const items = Array.from({length: 20}, (_, i) => ({kind: "default", date: "2026-06-01", revision: 20 - i,
      text: "合成変更" + (20 - i), reason: "合成の理由"}));
    const exact = await show({...sample, items});
    assert.match(exact, /この期間の記録を新しい順に20件まで/);
    assert.doesNotMatch(exact, /ほかにも/);
    const extra = await show({...sample, items, unreadable: 1, more: true});
    assert.match(extra, /前回の訪問（2026-05-27）の後から今回の訪問日まで/);
    assert.match(extra, /読み取れない処方が1件/);
    assert.match(extra, /この期間の新しい20件.*ほかにも記録があります/);
    assert.equal((extra.match(/合成変更/g) || []).length, 20);
    assert.match(extra, /2026-06-01　いつもの調剤方法　合成変更20　理由　合成の理由[\s\S]*合成変更1　理由　合成の理由/);
    assert.match(await show({...sample, more: true}), /新しい1件.*ほかにも記録があります/);
    assert.deepEqual(h.posts, []);
  });
}

async function openLiveReport(h, changes = {}) {
  h.drafts[16] = {...visitFirstPaper(16), ...changes};
  const box = run("documentEditor")(16, {patientId: 3});
  document.body.append(box);
  await settle();
  return box;
}

async function checkReportPaperAfterConflict() {
  await withReportMaker(async h => {
    for (const change of [{recipient: {...reportSubject(16).recipient, contact_id: 12}}, {digest: "合成の更新"},
      {changed: [["pharmacy.visit_record", 70]]}, {problems: ["evidence_missing"]}, {generated: false}]) {
      const box = await openLiveReport(h);
      const sheet = box.querySelector(".live-paper-sheet");
      assert.match(content(sheet), /合成の経過/);
      h.drafts[16] = {...h.drafts[16], ...change};
      await button(box, "確定する").onclick();
      assert.ok(button(box, "画面を更新する"));
      assert.doesNotMatch(content(sheet), /合成の経過|合成 医師/);
      type(box, "observed", "合成の手入力");
      assert.equal(named(box, "observed").value, "合成の手入力");
      assert.equal(sheet.querySelector(".care-paper"), null);
      box.remove();
    }
    assert.deepEqual(h.reviews, []);
    assert.deepEqual(h.posts, []);
    const box = await openLiveReport(h);
    h.write = async () => {throw {code: "version_conflict"};};
    await button(box, "確定する").onclick();
    assert.equal(box.querySelector(".live-paper-sheet").querySelector(".care-paper"), null);
    assert.ok(button(box, "画面を更新する"));
    assert.equal(h.reviews.length, 1);
    assert.equal(h.posts.length, 1);
    box.remove();
  });
}

async function checkReportPaperAfterSave() {
  await withReportMaker(async h => {
    for (const code of ["version_conflict", "outcome_unknown"]) {
      const box = await openLiveReport(h);
      const sheet = () => box.querySelector(".live-paper-sheet");
      type(box, "key_message", "合成の手入力");
      h.write = async () => {throw {code};};
      await button(box, "変更を保存").onclick();
      assert.equal(sheet().querySelector(".care-paper"), null);
      if (code === "version_conflict") h.drafts[16].version = 3;
      h.review = () => false;
      await button(box, "最新の記録と比べる").onclick();
      type(box, "key_message", "合成の編集を継続");
      assert.equal(sheet().querySelector(".care-paper"), null);
      assert.equal(named(box, "key_message").value, "合成の編集を継続");
      h.review = () => true;
      await button(box, "最新の記録と比べる").onclick();
      assert.match(content(sheet()), /合成の編集を継続/);
      assert.equal(button(box, "確定する").disabled, true);
      box.remove();
    }
    assert.deepEqual(h.posts.map(([op]) => op), ["document.save", "document.save"]);
  });
}

async function checkReportPaperBeforeGeneration() {
  await withReportMaker(async h => {
    const box = await openLiveReport(h, {generated: false, values: {}, form: [FORM[1], FORM[6]]});
    assert.match(content(box.querySelector(".live-paper-sheet")), /未作成|まだ作/);
    assert.doesNotMatch(content(box), /記載なし/);
    assert.ok(button(box, "記録から下書きを作る"));
    await button(box, "確定する").onclick();
    assert.deepEqual(h.reviews, []);
    type(box, "observed", "合成の手入力");
    assert.equal(box.querySelector(".live-paper-sheet").querySelector(".care-paper"), null);
    assert.equal(named(box, "observed").value, "合成の手入力");
    box.remove();
    for (const status of ["confirmed", "correcting"]) {
      const saved = await openLiveReport(h, {status, generated: false, confirmed_version: 1});
      assert.match(content(saved.querySelector(".live-paper-sheet")), /合成の経過/);
      saved.remove();
    }
    assert.deepEqual(h.posts, []);
  });
}

async function checkReportPaperAccessLoss() {
  await withReportMaker(async h => {
    const api = sandbox.api;
    let refusal;
    sandbox.api = async (path, ...args) => {
      if (refusal?.path === path) throw refusal.error;
      return api(path, ...args);
    };
    for (const error of [{status: 401}, {status: 403}, {code: "project_not_allowed"}]) {
      const box = await openLiveReport(h);
      refusal = {path: "hc/document", error};
      await button(box, "確定する").onclick();
      assert.doesNotMatch(content(box), /合成の経過|合成 医師|合成 花子/);
      assert.equal(box.querySelector(".document-form"), null);
      box.remove();
      refusal = null;
    }
    refusal = {path: "hc/document-review", error: {status: 403}};
    const denied = await openLiveReport(h);
    assert.equal(denied.querySelector(".document-form"), null);
    denied.remove();
    refusal = {path: "hc/document-review", error: {code: "version_conflict"}};
    const stale = await openLiveReport(h);
    assert.equal(stale.querySelector(".live-paper-sheet").querySelector(".care-paper"), null);
    assert.ok(named(stale, "observed"));
    stale.remove();
    refusal = null;
    h.issues[16] = [{kind: "source_changed", found: "元の記録を確かめてください。"}];
    const changed = await openLiveReport(h);
    type(changed, "observed", "合成の手入力");
    assert.equal(changed.querySelector(".live-paper-sheet").querySelector(".care-paper"), null);
    assert.equal(named(changed, "observed").value, "合成の手入力");
    changed.remove();
    h.issues[16] = [];
    assert.deepEqual(h.posts, []);
    const allowed = await openLiveReport(h);
    type(allowed, "observed", "合成の手入力");
    h.write = async () => {throw {status: 403, code: "not_qualified"};};
    await button(allowed, "変更を保存").onclick();
    assert.equal(named(allowed, "observed").value, "合成の手入力");
    assert.equal(h.posts.length, 1);
    allowed.remove();
  });
}

// Cancelling a range change invalidates the request, but the same patient is still on screen.
async function checkReportPaperDelayedReview() {
  await withReportMaker(async h => {
    const api = sandbox.api;
    let finish;
    sandbox.api = (path, ...args) => path === "hc/document-review" ? new Promise((resolve, reject) => {
      finish = (issues, error) => error ? reject(error) : resolve({issues, notices: [], digest: "a".repeat(64)});
    }) : api(path, ...args);
    for (const cause of ["source_changed", "version_conflict", "success", "moved"]) {
      const box = await openLiveReport(h);
      const sheet = box.querySelector(".live-paper-sheet");
      assert.match(content(sheet), /合成の経過/);
      type(box, "observed", "合成の編集中");
      run("++scopeRequest");
      if (cause === "moved") run("hc.actor = 2");
      if (cause === "moved") finish(null, {status: 403});
      else if (cause === "version_conflict") finish(null, {code: cause});
      else finish([{kind: cause === "success" ? "amount" : cause, found: "合成の遅い照合結果"}]);
      await settle();
      run("hc.actor = 1");
      assert.doesNotMatch(content(box), /合成の遅い照合結果/);
      type(box, "observed", "合成の追記");
      assert.equal(named(box, "observed").value, "合成の追記");
      if (["source_changed", "version_conflict"].includes(cause)) assert.equal(sheet.querySelector(".care-paper"), null);
      else assert.match(content(sheet), /合成の追記/);
      box.remove();
    }
    assert.deepEqual(h.posts, []);
  });
}

async function checkReportPaperDelayedDenial() {
  await withReportMaker(async h => {
    const api = sandbox.api;
    const refused = [];
    let reject;
    const pending = run("documentEditor")(16, {patientId: 3, read: () => new Promise((_, fail) => {reject = fail;}),
      onDenied: error => refused.push(error.status)});
    document.body.append(pending);
    run("++scopeRequest");
    reject({status: 403});
    await settle();
    assert.deepEqual(refused, [403]);
    assert.equal(button(pending, "もう一度読み込む"), null);
    pending.remove();
    const correcting = sandbox.documentPrint({...visitFirstPaper(16), document_id: 16, status: "correcting", confirmed_version: 1},
      {read: async () => {throw {status: 401};}, onReadError: error => refused.push(error.status)});
    document.body.append(correcting);
    await settle();
    assert.deepEqual(refused, [403, 401], "the confirmed version reader already reported its own failure");
    correcting.remove();
    for (const status of ["confirmed", "draft"]) {
      let deny;
      sandbox.api = (path, ...args) => path === "hc/document-review" ?
        new Promise((_, reject) => {deny = reject;}) : api(path, ...args);
      const box = await openLiveReport(h, {status, confirmed_version: status === "draft" ? 0 : 1});
      assert.match(content(box), /合成の経過/);
      run("++scopeRequest");
      deny({status: 403});
      await settle();
      assert.doesNotMatch(content(box), /合成の経過|合成 花子|合成 医師/, status);
      assert.equal(box.querySelector(".document-form"), null);
      box.remove();
    }
    assert.deepEqual(h.posts, []);
  });
}

async function checkReportPaperDelayedConfirmation() {
  await withReportMaker(async h => {
    const api = sandbox.api;
    for (const cause of ["denied", "changed", "same"]) {
      const box = await openLiveReport(h);
      let finish;
      sandbox.api = (path, ...args) => path === "hc/document" ? new Promise((resolve, reject) => {
        finish = () => cause === "denied" ? reject({status: 401}) : resolve(api(path, ...args));
      }) : api(path, ...args);
      const reading = button(box, "確定する").onclick();
      if (cause === "changed") h.drafts[16].version = 3;
      run("++scopeRequest");
      finish();
      await reading;
      if (cause === "denied") assert.equal(box.querySelector(".document-form"), null);
      else {
        type(box, "observed", "合成の追記");
        const sheet = box.querySelector(".live-paper-sheet");
        if (cause === "changed") assert.equal(sheet.querySelector(".care-paper"), null);
        else assert.match(content(sheet), /合成の追記/);
      }
      sandbox.api = api;
      box.remove();
    }
    assert.deepEqual(h.reviews, []);
    assert.deepEqual(h.posts, []);
  });
}

async function checkReportPaperDelayedBundle() {
  await withReportMaker(async h => {
    const print = document.createElement("button"), refused = [];
    document.body.append(print);
    let deny;
    const read = async (_, {id}) => {
      if (id === 15) throw new Error("合成の一時的な読取失敗");
      return new Promise((_, reject) => {deny = reject;});
    };
    const versions = [15, 16].map(document_id => ({document_id, patient_id: 3, confirmed_version: 1}));
    const answer = await run("documentReview").bundle(versions, read, print,
      () => assert.fail("a failed review cannot issue a bundle"), error => {
        if (run("patientReadDenied")(error)) refused.push(error.status);
      });
    assert.ok(answer.notice);
    run("++scopeRequest");
    deny({status: 403});
    await settle();
    assert.deepEqual(refused, [403]);
    assert.deepEqual(h.posts, []);
    print.remove();
  });
}

async function checkReportPaperScope() {
  await withReportMaker(async h => {
    const hc = run("hc"), page = hc.page, invalidate = sandbox.invalidatePatient, api = sandbox.api;
    let denied = 0, failRead;
    sandbox.invalidatePatient = () => {denied++;};
    sandbox.api = (path, ...args) => path === "hc/document" && failRead ? failRead() : api(path, ...args);
    try {
      const box = hc.page = await openLiveReport(h);
      let reject;
      failRead = () => new Promise((_, fail) => {reject = fail;});
      const late = button(box, "確定する").onclick();
      hc.patient = 4;
      reject({status: 403});
      await late;
      assert.equal(denied, 0);
      hc.patient = 3;
      failRead = async () => {throw {status: 403};};
      await button(box, "確定する").onclick();
      assert.equal(denied, 1);
      assert.doesNotMatch(content(box), /合成 医師|合成の経過/);
      box.remove();
      const refused = [];
      const nested = hc.page = run("documentEditor")(16, {patientId: 3, onDenied: error => refused.push(error.status)});
      document.body.append(nested);
      await settle();
      failRead = null;
      nested.refreshConfirmed();
      await settle();
      assert.deepEqual(refused, [403]);
      assert.equal(denied, 1);
      assert.equal(nested.querySelector(".document-form"), null);
      nested.remove();
      assert.deepEqual(h.posts, []);
    } finally {
      hc.page = page;
      sandbox.invalidatePatient = invalidate;
    }
  });
}

function visitFirstPaper(id) {
  const {kind, recipient} = reportSubject(id);
  const person = id === 15 ? "合成 後任" : "合成 医師";
  return {kind, schema_version: 1, status: "draft", patient_id: 3, visit_id: 40, recipient,
    values: {observed: "合成の経過", source: "記載対象外"},
    form: [{...FORM[1], item: "key_message", label: "先頭", paper: "lead"}, FORM[1], {...FORM[6], paper: "none"}],
    header: {patient: {name: "合成 花子"}, recipient: {organization: "合成 事業所", contact: person}}};
}

async function checkVisitReportLivePaper() {
  await withReportMaker(async h => {
    const candidates = h.materials.recipients;
    candidates.forEach((row, i) => Object.assign(row, {selected: true, former: [], document: null, old_reports: [],
      preview: visitFirstPaper(i ? 15 : 16)}));
    const page = await maker(h);
    const paper = () => content(page.querySelector(".live-paper-sheet"));
    assert.deepEqual({...h.reads[1][1]}, {record_id: 70, actor: 1, preview: "1"});
    assert.match(paper(), /合成 医師/);
    assert.doesNotMatch(paper(), /記載対象外|合成 後任|undefined/);
    const key = named(page, "key_message"), select = page.querySelector(".live-paper-heading").querySelector("select");
    const toggle = page.querySelector(".live-paper-toggle"), sheet = page.querySelector(".live-paper-sheet");
    let narrow = false;
    toggle.getClientRects = () => narrow ? [{}] : [];
    sheet.getClientRects = () => [{}];
    select.dispatchEvent({type: "focusin", bubbles: true});
    assert.equal(toggle.getAttribute("aria-expanded"), "true", "the focused recipient stays available on narrowing");
    select.dispatchEvent({type: "focusout", bubbles: true, relatedTarget: key});
    assert.equal(toggle.getAttribute("aria-expanded"), "false", "leaving before reflow keeps the collapsed preference");
    sheet.dispatchEvent({type: "focusin", bubbles: true});
    narrow = true;
    sheet.dispatchEvent({type: "focusout", bubbles: true, relatedTarget: toggle});
    assert.equal(toggle.getAttribute("aria-expanded"), "true");
    toggle.click();
    toggle.focus();
    narrow = false;
    toggle.onblur({relatedTarget: null});
    assert.equal(document.activeElement, sheet, "widening returns focus to the visible preview");
    key.focus();
    toggle.onblur({relatedTarget: key});
    assert.equal(document.activeElement, key, "a deliberate move to the form takes priority");
    const write = value => {key.value = value; key.dispatchEvent({type: "input", bubbles: true});};
    write("合成の先頭 <1>");
    assert.match(paper(), /合成の先頭 <1>/);
    select.value = "1";
    select.onchange();
    assert.match(paper(), /合成 後任/);
    assert.doesNotMatch(paper(), /合成 医師/);
    write("");
    assert.doesNotMatch(paper(), /合成の先頭/);
    for (const box of boxes(page).reverse()) {
      box.checked = false;
      box.dispatchEvent({type: "change", bubbles: true});
    }
    assert.doesNotMatch(paper(), /合成の経過|合成 後任|合成 医師/);
    boxes(page)[0].checked = true;
    boxes(page)[0].dispatchEvent({type: "change", bubbles: true});
    assert.match(paper(), /合成 医師/);
    run("hc.actor = 2");
    reportForm(page).refreshActor();
    assert.doesNotMatch(paper(), /合成 医師|合成の経過/);
    assert.equal(h.reads.length, 2);
    assert.deepEqual(h.posts, []);
    page.remove();
  });
  await withReportMaker(async h => {
    const entry = h.materials.recipients[0];
    for (const mismatch of [{visit_id: 41}, {patient_id: 4}, {status: "confirmed"},
      {recipient: {...reportSubject(16).recipient, contact_id: 10}}]) {
      Object.assign(entry, {old_reports: [], preview: {...visitFirstPaper(16), ...mismatch}});
      const box = await maker(h);
      assert.equal(box.querySelector(".care-paper"), null);
      box.remove();
    }
    h.records[0].visit_created_at = 123;
    h.materials.visit.created_at = 124;
    const box = await maker(h);
    assert.equal(reportForm(box), null);
    assert.match(content(box), /選んだ訪問記録と合いません/);
    assert.deepEqual(h.posts, []);
    box.remove();
  });
}

async function checkVisitReportSourceChanges() {
  await withReportMaker(async h => {
    const base = h.materials;
    for (const [record, visit] of [[{version: 4}, {}], [{status: "draft"}, {}], [{}, {version: 6}],
      [{}, {visit_date: "2026-06-11"}], [{}, {created_at: undefined}]]) {
      h.materials = {...base, record: {...base.record, ...record}, visit: {...base.visit, ...visit}};
      const box = await maker(h);
      assert.equal(Boolean(reportForm(box)), false, "a stale row cannot prepare a draft");
      assert.match(content(box), /選んだ訪問記録と合いません/);
      box.remove();
    }
    h.materials = base;
    delete h.materials.visit.created_at;
    delete h.records[0].visit_created_at;
    const box = await maker(h);
    assert.equal(reportForm(box), null, "both timestamps missing cannot identify the appointment");
    assert.deepEqual(h.posts, []);
    box.remove();
  });
  await withReportMaker(async h => {
    const other = {...h.records[0], record_id: 73, visit_id: 43, visit_created_at: 234, visit_date: "2026-06-24", start_time: "14:30"};
    h.records.push(other);
    const prepared = [], opened = [];
    const box = run("visitReportMaker")({patientId: 3, grouped: true, onPrepared: row => prepared.push(row),
      done: (id, row) => opened.push([id, row])});
    document.body.append(box);
    await settle();
    const first = named(box, "record_id");
    Object.assign(h.materials.visit, {visit_id: 43, created_at: 234, version: 6, visit_date: "2026-06-25"});
    first.value = "73";
    await first.onchange();
    await settle();
    assert.equal(reportForm(box), null);
    assert.doesNotMatch(content(box), /合成 診療所/);
    Object.assign(other, {visit_date: "2026-06-25", visit_version: 6, start_time: "15:30"});
    await button(box, "もう一度読み込む").onclick();
    await settle();
    const refreshed = named(box, "record_id");
    assert.equal(refreshed.value, "", "a corrected visit needs an explicit new choice");
    assert.equal(reportForm(box), null);
    refreshed.value = "73";
    await refreshed.onchange();
    await settle();
    assert.match(content(box), /2026年6月25日/);
    assert.deepEqual(h.posts, []);
    h.write = (op, body) => madeAnswer(body);
    named(box, "old_report_seen").checked = true;
    await reportForm(box).onsubmit({preventDefault() {}});
    assert.equal(h.posts[0][1].expected_visit_created_at, 234);
    assert.equal(h.posts[0][1].expected_visit_version, 6);
    assert.deepEqual(prepared, [other]);
    await button(box, "文書一覧で開く").onclick();
    await settle();
    assert.deepEqual(opened, [[16, other]]);
    box.remove();
  });
}

async function checkVisitReportCorrectedSourcePreservesInput() {
  await withReportMaker(async h => {
    const box = await maker(h);
    named(box, "key_message").value = "合成の元の入力";
    named(box, "old_report_seen").checked = true;
    h.write = () => {throw Object.assign(new Error("合成の競合"), {code: "version_conflict"});};
    h.materials.visit.version++;
    h.materials.visit.visit_date = "2026-06-12";
    await reportForm(box).onsubmit({preventDefault() {}});
    await settle();
    assert.equal(reportForm(box), null);
    assert.match(content(box), /合成の元の入力/);
    Object.assign(h.records[0], {visit_version: 6, visit_date: "2026-06-12"});
    await button(box, "もう一度読み込む").onclick();
    await settle();
    const select = named(box, "record_id");
    assert.equal(select.value, "");
    select.value = "70";
    await select.onchange();
    await settle();
    assert.equal(named(box, "key_message").value, "合成の元の入力");
    assert.equal(named(box, "old_report_seen").checked, false);
    assert.equal(reportForm(box).dataset.unsaved, "true");
    assert.equal(h.posts.length, 1);
    box.remove();
  });
}

async function checkVisitReportFirstActorAndCancelledScope() {
  await withReportMaker(async h => {
    run("hc.actor = null");
    Object.assign(h.materials.recipients[0], {old_reports: [], preview: visitFirstPaper(16)});
    const box = await maker(h);
    assert.equal(reportForm(box), null);
    assert.match(content(box), /操作者を選/);
    assert.equal(h.reads.length, 1);
    run("hc.actor = 1");
    for (const control of box.querySelectorAll(".actor-restricted")) control.refreshActor();
    await settle();
    assert.deepEqual({...h.reads[1][1]}, {record_id: 70, actor: 1, preview: "1"});
    const form = reportForm(box), key = named(box, "key_message");
    assert.equal(key.readOnly, false);
    run("++scopeRequest");
    key.value = "合成の初回入力";
    key.dispatchEvent({type: "input", bubbles: true});
    assert.match(content(box.querySelector(".live-paper-sheet")), /合成の初回入力/);
    assert.equal(h.reads.length, 2);
    h.write = (op, body) => madeAnswer(body);
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.posts.length, 1);
    assert.equal(h.posts[0][1].key_message, key.value);
    box.remove();
  });
  await withReportMaker(async h => {
    Object.assign(h.materials.recipients[0], {old_reports: [], preview: visitFirstPaper(16)});
    const box = await maker(h);
    run("++scopeRequest");
    reportForm(box).refreshActor();
    assert.match(content(box.querySelector(".live-paper-sheet")), /合成の経過/);
    run("hc.scope = 'mine'");
    reportForm(box).refreshActor();
    assert.doesNotMatch(content(box), /合成の経過/);
    await reportForm(box).onsubmit({preventDefault() {}});
    assert.deepEqual(h.posts, []);
    box.remove();
  });
}

async function checkVisitReportPendingSelection() {
  await withReportMaker(async h => {
    run("hc.actor = null");
    let release;
    h.pending = new Promise(resolve => {release = resolve;});
    const box = await maker(h);
    run("hc.actor = 1");
    release();
    await settle();
    assert.deepEqual({...h.reads[1][1]}, {record_id: 70, actor: 1, preview: "1"});
    assert.ok(reportForm(box));
    box.remove();
  });
  await withReportMaker(async h => {
    const prior = sandbox.api;
    let release;
    sandbox.api = async (path, ...params) => {
      if (path.endsWith("visit-report-materials")) await new Promise(resolve => {release = resolve;});
      return prior(path, ...params);
    };
    const box = await maker(h);
    run("++scopeRequest");
    release();
    await settle();
    assert.equal(reportForm(box), null);
    assert.doesNotMatch(content(box), /合成 診療所/);
    sandbox.api = prior;
    await button(box, "もう一度読み込む").onclick();
    await settle();
    assert.ok(reportForm(box));
    assert.deepEqual(h.posts, []);
    box.remove();
  });
}

async function checkExcludedPrescriptionDenial() {
  await withReportMaker(async h => {
    const read = sandbox.api;
    let refuse;
    sandbox.api = (path, ...params) => path.endsWith("visit-report-materials")
      ? new Promise((_, reject) => {refuse = reject;}) : read(path, ...params);
    const paper = visitFirstPaper(16);
    const box = await openLiveReport(h, {form: [...paper.form, {...FORM[1], item: "prescription_excluded",
      type: "lines", label: "載せない処方", max_length: 20}], evidence: {observed: [["pharmacy.visit_record", 70]]}});
    try {
      assert.ok(box.querySelector(".care-paper"));
      run("++scopeRequest");
      refuse({code: "project_not_allowed"});
      await settle();
      assert.equal(box.querySelector(".document-form"), null);
      assert.doesNotMatch(content(box), /合成 花子|合成の経過/);
      assert.deepEqual(h.posts, []);
    } finally {box.remove(); sandbox.api = read;}
  });
}

async function checkVisitReportRevokedAccess() {
  for (const [code, reason] of [["not_qualified", /書けるのは薬剤師だけ/], ["pharmacist_required", /訪問した職員/],
    ["auth_required", /ログイン/]]) {
    await withReportMaker(async h => {
      const denied = [];
      const box = run("visitReportMaker")({patientId: 3, onDenied: error => denied.push(error.code)});
      document.body.append(box);
      await settle();
      named(box, "old_report_seen").checked = true;
      type(box, "key_message", "合成の未保存入力");
      h.write = () => {throw {status: 403, code};};
      await reportForm(box).onsubmit({preventDefault() {}});
      await settle();
      assert.equal(h.posts.length, 1);
      assert.deepEqual(denied, []);
      assert.equal(named(box, "key_message").value, "合成の未保存入力");
      assert.match(content(box), reason);
      box.remove();
    });
  }
  for (const failure of ["records", "materials", "submit", "retry"]) await withReportMaker(async h => {
    const prior = sandbox.api, denied = [], problem = Object.assign(new Error("合成の拒否"), {code: "project_not_allowed"});
    sandbox.api = async (path, ...args) => {
      if (failure === "records" && path.endsWith("visit-records") ||
          failure === "materials" && path.endsWith("visit-report-materials") || failure === "retry" && h.posts.length) throw problem;
      return prior(path, ...args);
    };
    const box = run("visitReportMaker")({patientId: 3, onDenied: error => denied.push(error.code)});
    document.body.append(box);
    await settle();
    if (["submit", "retry"].includes(failure)) {
      named(box, "old_report_seen").checked = true;
      named(box, "key_message").value = "合成の未保存入力";
      h.write = () => {throw failure === "submit" ? problem : Object.assign(new Error("合成の競合"), {code: "version_conflict"});};
      await reportForm(box).onsubmit({preventDefault() {}});
      await settle();
    }
    assert.deepEqual(denied, ["project_not_allowed"]);
    assert.doesNotMatch(content(box), /合成 診療所|合成の未保存入力|合成の拒否|合成 居宅/);
    assert.equal(reportForm(box), null);
    assert.equal(named(box, "record_id"), null);
    assert.equal(button(box, "もう一度読み込む"), null);
    box.remove();
  });
}

async function checkVisitReportPreparedSelection() {
  for (const outcome of ["created", "failed", "moved"]) await withReportMaker(async h => {
    const initial = h.records[0];
    const second = {...initial, record_id: 73, visit_id: 43, visit_created_at: 234, start_time: "14:30"};
    const third = {...initial, record_id: 74, visit_id: 44, visit_created_at: 345, start_time: "15:45"};
    const later = {...initial, record_id: 75, visit_id: 45, visit_created_at: 456, visit_date: "2026-06-11", start_time: "09:45"};
    const records = [initial, second, third, later], current = () => true;
    const target = row => ({patient: 3, visit: row.visit_id, created: row.visit_created_at, date: row.visit_date,
      time: row.start_time, section: "reports", current});
    current.workTarget = {...target(initial), prescription: 9, order: 11};
    const list = (row, id) => summary({...reportSubject(id), visit_id: row.visit_id,
      visit_date: row.visit_date, visit_created_at: row.visit_created_at});
    const history = [list(initial, 14), list(third, 17)], api = sandbox.api;
    sandbox.api = async (path, ...args) => {
      if (path === "hc/documents") return {documents: structuredClone(history)};
      if (path === "hc/organizations") return {items: []};
      return api(path, ...args);
    };
    run('hc.meta.documents = {"pharmacy.visit_report": [1]}; hc.meta.open_documents = ["pharmacy.visit_report"]');
    let changed = 0;
    const {node: page} = sandbox.pharmacyReports(3, current, async () => ({records}), async () => ({reports: []}),
      () => {changed++;});
    sandbox.pharmacyRegisterFlow(page, 3, current, "reports");
    document.body.append(page);
    await page.registerReady;
    const verify = row => {
      assert.equal(current.workTarget.visit, row.visit_id);
      assert.equal(current.workTarget.created, row.visit_created_at);
      assert.equal(current.workTarget.time, row.start_time);
      assert.equal(current.workTarget.date, row.visit_date);
      const menu = content(page.querySelector(".pharmacy-flow"));
      assert.ok(menu.includes("訪問ID " + row.visit_id) && menu.includes(row.start_time));
      const selected = page.querySelector(".report-history").querySelectorAll(".pharmacy-selected");
      assert.equal(selected.length, 1);
      assert.match(content(selected[0]), new RegExp("この訪問の報告[\\s\\S]*訪問番号 " + row.visit_id));
    };
    verify(initial);
    button(page, "＋ 訪問の報告書を作る").click();
    await settle();
    const select = named(page, "record_id");
    assert.equal(select.value, "70");
    Object.assign(h.materials.visit, {visit_id: 43, created_at: 234});
    Object.assign(h.materials.recipients[0], {old_reports: [], preview: {...visitFirstPaper(16), visit_id: 43}});
    select.value = "73";
    await select.onchange();
    await settle();
    verify(initial);
    let finish;
    h.write = (op, body) => new Promise(resolve => {
      finish = () => {
        const result = madeAnswer(body).record.results[0];
        if (outcome === "failed") Object.assign(result, {state: "failed", code: "version_conflict"});
        else history.push(list(second, result.document_id));
        resolve({record: {record_id: body.record_id, results: [result]}});
      };
    });
    const sent = reportForm(page).onsubmit({preventDefault() {}});
    assert.equal(h.posts[0][1].record_id, 73);
    assert.equal(h.posts[0][1].expected_visit_created_at, 234);
    if (outcome === "moved") sandbox.pharmacySelectWork(current, target(third));
    finish();
    await sent;
    await settle();
    verify(outcome === "created" ? second : outcome === "moved" ? third : initial);
    assert.equal(changed, outcome === "created" ? 1 : 0);
    if (outcome === "created") {
      assert.doesNotMatch(content(page.querySelector(".pharmacy-flow")), /処方ID 9|指図 11/);
      // A second success from this open maker owns its previous selection, unlike a choice in a sibling card.
      Object.assign(h.materials.visit, {visit_id: later.visit_id, created_at: later.visit_created_at, visit_date: later.visit_date});
      h.materials.recipients[0].preview.visit_id = later.visit_id;
      select.value = "75";
      await select.onchange();
      await settle();
      verify(second);
      h.write = (op, body) => {
        const result = {...madeAnswer(body).record.results[0], document_id: 18};
        const saved = list(later, result.document_id);
        history.push(saved);
        h.drafts[18] = saved;
        return {record: {record_id: body.record_id, results: [result]}};
      };
      await reportForm(page).onsubmit({preventDefault() {}});
      await settle();
      assert.equal(h.posts[1][1].record_id, 75);
      verify(later);
      assert.equal(changed, 2);
      const menu = page.querySelector(".pharmacy-flow");
      button(page, "文書一覧で開く").click();
      await settle();
      verify(later);
      assert.equal(changed, 2);
      assert.ok(menu === page.querySelector(".pharmacy-flow"), "opening the completed report keeps the same visit");
    }
    if (outcome === "failed") assert.equal(current.workTarget.prescription, 9);
    page.remove();
  });
}

async function checkVisitReportMixedHistory() {
  await withReportMaker(async h => {
    const api = sandbox.api;
    const paper = {...visitFirstPaper(16), document_id: 16, updated_at: 200, visit_date: "2026-06-10", version: 1};
    const older = {report_id: 16, record_id: 70, patient_id: 3, recipient_kind: "physician", recipient: "合成の別宛先",
      visit_id: 40, visit_date: paper.visit_date, status: "confirmed", version: 1, created_at: 120};
    const calls = [];
    sandbox.api = async (path, ...args) => {
      calls.push(path);
      if (path === "hc/documents") return {documents: [paper, {...paper, document_id: 20, kind: KIND}]};
      if (path === "hc/organizations") return {items: []};
      return api(path, ...args);
    };
    run('hc.meta.documents = {"pharmacy.visit_report": [1]}; hc.meta.open_documents = ["pharmacy.visit_report"]');
    h.drafts[16] = paper;
    const {node: page} = sandbox.pharmacyReports(3, () => true, async () => ({records: h.records}),
      async () => ({reports: [older, {...older, report_id: 17, patient_id: 4}], kinds: {physician: "医師"}}));
    document.body.append(page);
    await page.registerReady;
    const history = page.querySelector(".report-history");
    assert.equal(history.querySelectorAll(".report-visit").length, 1);
    assert.equal(history.querySelectorAll(".document-row").length, 1);
    assert.equal(history.querySelectorAll(".report-entry").length, 1);
    assert.equal(history.querySelectorAll(".report-set-panel").length, 1);
    assert.deepEqual(calls, ["hc/documents", "hc/organizations"]);
    const filter = button(page, "下書き・訂正中のみ");
    filter.click();
    assert.ok(history.querySelector(".report-history-row").hidden);
    assert.equal(history.querySelector(".document-row").hidden, false);
    filter.click();
    const toggle = history.querySelector(".document-row").querySelector("button");
    toggle.click();
    await settle();
    const editor = page.querySelector(".document-editor"), field = named(editor, "key_message");
    const sheet = editor.querySelector(".live-paper-sheet");
    const readCount = calls.length;
    for (const value of ["合成の追記", "", "合成の復元"]) {
      sheet.scrollTop = 25;
      field.value = value;
      field.dispatchEvent({type: "input", bubbles: true});
      assert.equal(content(sheet).includes("合成の追記"), value === "合成の追記");
      assert.equal(content(sheet).includes("合成の復元"), value === "合成の復元");
      assert.doesNotMatch(content(sheet), /記載対象外|合成の別宛先/);
      assert.equal(sheet.scrollTop, 25);
    }
    filter.click();
    assert.equal(history.querySelector(".report-history-row").hidden, false);
    assert.equal(field.value, "合成の復元");
    assert.equal(calls.length, readCount);
    assert.deepEqual(h.posts, []);
    page.remove();
  });
}

async function withReportHistory(test) {
  await withReportMaker(async h => {
    const api = sandbox.api, visit_date = "2026-06-10";
    const older = {report_id: 31, record_id: 70, patient_id: 3, recipient_kind: "physician", recipient: "合成の別宛先",
      visit_id: 40, visit_date, status: "confirmed", version: 1, created_at: 120};
    h.status = [setRow({status: "confirmed", version: 3, confirmed_version: 1, digest: "合成1", message: ""}),
      setRow({document_id: 15, recipient_kind: "caremanager", recipient: "合成 居宅", organization_id: 6})];
    for (const row of h.status) h.drafts[row.document_id] = {...visitFirstPaper(row.document_id),
      document_id: row.document_id, visit_date, version: row.version, status: row.status, confirmed_version: row.confirmed_version};
    run('hc.meta.documents = {"pharmacy.visit_report": [1]}; hc.meta.open_documents = ["pharmacy.visit_report"]');
    h.lists = 0;
    sandbox.api = async (path, ...args) => {
      if (path === "hc/organizations") return {items: []};
      if (path !== "hc/documents") return api(path, ...args);
      ++h.lists;
      if (h.wait) await h.wait;
      if (h.error) throw Object.assign(new Error("合成の取得失敗"), {code: h.error});
      return {documents: structuredClone(Object.values(h.drafts))};
    };
    h.write = (op, body) => {
      assert.equal(op, "document.save");
      assert.equal(body.id, 15);
      const record = h.drafts[15];
      Object.assign(record.values, body.values);
      h.status[1].version = ++record.version;
      return {record: synthetic(record)};
    };
    const {node: page} = sandbox.pharmacyReports(3, () => true, async () => ({records: h.records}),
      async () => ({reports: [older], kinds: {physician: "医師"}}));
    document.body.append(page);
    h.save = async error => {
      page.querySelector('button[data-document="15"]').click();
      await settle();
      const editor = page.querySelector(".document-editor");
      type(editor, "key_message", "合成の追記");
      assert.match(content(editor.querySelector(".live-paper-sheet")), /合成の追記/);
      h.error = error;
      await button(editor, "変更を保存").onclick();
      await settle();
      assert.equal(h.lists, 2);
      assert.deepEqual(h.posts.map(([op]) => op), ["document.save"]);
    };
    try {await test(h, page);} finally {page.remove();}
  });
}

async function checkReportHistoryAccessLoss() {
  const remaining = [];
  for (const initial of [true, false]) await withReportHistory(async (h, page) => {
    if (initial) h.error = "project_not_allowed";
    await page.registerReady;
    if (!initial) {
      assert.ok(page.querySelector(".report-entry"));
      await h.save("project_not_allowed");
    }
    assert.equal(h.lists, initial ? 1 : 2);
    assert.ok(page.querySelector(".read-problem"));
    const stage = initial ? "initial" : "refresh";
    for (const selector of [".report-entry", ".document-editor", ".report-set-panel", ".document-row"]) {
      if (page.querySelector(selector)) remaining.push([stage, selector]);
    }
    if (button(page, "＋ 訪問の報告書を作る")) remaining.push([stage, "maker"]);
    if (/合成の別宛先|合成の追記|合成の経過/.test(content(page))) remaining.push([stage, "text"]);
  });
  assert.deepEqual(remaining, []);
}

async function checkReportHistoryVisitIdentity() {
  await withReportHistory(async (h, page) => {
    for (const paper of Object.values(h.drafts)) paper.visit_created_at = 125;
    for (const row of h.status) row.visit_created_at = 124;
    await page.registerReady;
    const panel = page.querySelector(".report-set-panel");
    panel.open = true;
    panel.ontoggle();
    await settle();
    assert.match(content(panel), /対象の訪問が変わりました/);
    assert.equal(panel.querySelector(".document-provision-sheet"), null);
    assert.equal(h.reads.filter(([path]) => path === "hc/document").length, 0);
    for (const row of h.status) row.visit_created_at = 125;
    await button(panel, "もう一度読み込む").onclick();
    await settle();
    assert.ok(panel.querySelector(".document-provision-sheet"));
    assert.deepEqual(h.posts, []);
  });
}

async function checkReportHistoryProvisionRetry() {
  await withReportHistory(async (h, page) => {
    await page.registerReady;
    const panel = page.querySelector(".report-set-panel");
    panel.open = true;
    panel.ontoggle();
    await settle();
    const sheet = panel.querySelector(".document-provision-sheet");
    sheet.open = true;
    await sheet.ontoggle();
    const method = named(sheet, "method");
    method.value = "hand";
    method.dispatchEvent({type: "input", bubbles: true});
    const kept = () => {
      assert.ok(find(page, node => node === method), "the original input remains in the displayed list");
      assert.equal(method.value, "hand");
      assert.ok(run("hasEditors")(sheet));
    };
    kept();
    await h.save("connection_failed");
    assert.ok(page.querySelector(".read-problem"));
    kept();
    h.error = null;
    await button(page, "もう一度読み込む").onclick();
    await settle();
    assert.equal(h.lists, 3);
    assert.equal(h.posts.length, 1);
    assert.ok(!page.querySelector(".read-problem"));
    kept();
  });
}

async function checkReportHistoryActorRetry() {
  await withReportHistory(async (h, page) => {
    let finish;
    h.wait = new Promise(resolve => {finish = resolve;});
    await settle();
    assert.equal(h.lists, 1);
    run("hc.actor = 2");
    finish();
    await page.registerReady;
    assert.doesNotMatch(content(page), /読み込んでいます/);
    assert.ok(!page.querySelector(".document-row"));
    assert.deepEqual(h.posts, []);
    await button(page, "もう一度読み込む").onclick();
    await settle();
    assert.equal(h.lists, 2);
    assert.equal(page.querySelectorAll(".document-row").length, 2);
    assert.deepEqual(h.posts, []);
  });
}

// The form shows the visit, the insurance, the key message, the recipients with their first choice and why, what
// already exists (its text stays) and the prescriptions; an old-form report has to be marked as seen before it sends.
async function checkVisitReportMakerDrawsAndSends() {
  await withReportMaker(async h => {
    let changes = 0;
    const box = run("visitReportMaker")({patientId: 3, visitId: 40, grouped: true, onChanged: () => changes++});
    document.body.append(box);
    await settle();
    h.write = (op, body) => madeAnswer(body);
    find(box, node => node.name === "old_report_seen").checked = true;
    boxes(box)[1].checked = true;
    await reportForm(box).onsubmit({preventDefault() {}});
    await settle();
    assert.match(content(box), /作成しました/);
    assert.equal(changes, 1, "the visit list learns of new drafts before closing the form");
    assert.equal(box.querySelector(".visit-report-set"), null, "the visit already has its own controls");
    box.remove();
  });
  await withReportMaker(async h => {
    const box = run("visitReportMaker")({patientId: 3, visitId: 40, done: id => h.opened.push(id)});
    document.body.append(box);
    box.focusEntry();
    await settle();
    assert.equal(document.activeElement, boxes(box)[0], "opening focuses the first recipient once it is drawn");
    assert.deepEqual(h.reads.map(([path]) => path), ["hc/pharmacy/visit-records", "hc/pharmacy/visit-report-materials"]);
    assert.equal(h.reads[1][1].record_id, 70);
    assert.equal(box.querySelector('[name="record_id"]'), null, "one confirmed record of this visit: no record picker");
    const text = content(box);
    for (const part of [/2026年6月10日[\s\S]*合成の訪問[\s\S]*訪問番号 40/, /介護保険（要介護1）/, /一番伝えたいこと（任意）/,
      /新しい下書きすべての先頭に入ります/, /介護保険のため、主治医とケアマネジャーを選んでいます。/, /主治医　合成 診療所（合成 医師）/,
      /下書きの文書が既にあります（文書 15）。この下書きを使います。人が書いた欄（「一番伝えたいこと」を含む）は変えません。/, /先頭の文　合成の先頭の文/,
      /前の担当（合成 担当）あての確定済みの文書があります（文書 14）/, /旧い様式で作った主治医あての報告があります: 報告 31（確定）/,
      /訪問看護あての報告書は、この版では作れません。/, /前の訪問（2026-05-27）の後に出た処方/, /2026-06-01 ・ 合成 診療所 ・ 内科 ・ 定期/]) {
      assert.match(text, part);
    }
    assert.deepEqual(boxes(box).map(input => input.checked), [true, false]);
    // What changed in preparing the medicine and the patient context are read here and never reach the paper.
    assert.match(text, /前回の訪問（2026-05-27）の後から[\s\S]*2026-06-01　処方　合成の一包化　理由　合成の理由/);
    const changes = reportChanges(box), message = named(box, "key_message");
    assert.ok(!changes.open);
    assert.equal(message.value, "");
    message.value = "合成の書きかけ";
    message.dispatchEvent({type: "input", bubbles: true});
    for (const open of [true, false, true]) {
      changes.open = open;
      await changes.ontoggle?.();
    }
    assert.equal(h.reads.length, 2, "the changes are part of the materials and opening them never reads the history");
    assert.equal(named(box, "key_message").value, "合成の書きかけ");
    assert.equal(reportForm(box).dataset.unsaved, "true");
    assert.deepEqual(boxes(box).map(input => input.checked), [true, false]);
    const context = find(box, node => node.tagName === "details" && /患者コンテキスト/.test(content(node.children[0])));
    assert.equal(h.reads.some(([path]) => path === "hc/sheet"), false, "the context is read only when opened");
    context.open = true;
    await context.ontoggle();
    await settle();
    assert.match(content(context), /MCS の患者と対応付けていないか閲覧範囲の外のため、患者コンテキストは読めません。/);
    const form = reportForm(box);
    const make = button(form, "下書きを作る");
    let answered;
    h.write = (op, body) => new Promise(resolve => {answered = () => resolve(madeAnswer(body));});
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.posts.length, 0, "the old-form report is not marked as seen yet");
    assert.match(content(form), /旧い様式の報告を確かめてから、印を付けてください。/);
    find(form, node => node.name === "old_report_seen").checked = true;
    boxes(box)[1].checked = true;
    find(form, node => node.name === "key_message").value = "合成の伝えたいこと";
    const first = form.onsubmit({preventDefault() {}});
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.posts.length, 1, "a second press while sending sends nothing");
    assert.equal(make.disabled, true);
    assert.deepEqual(h.posts[0], ["pharmacy/visit-report.prepare", {record_id: 70, expected_record_version: 3,
      expected_visit_version: 5, expected_visit_created_at: 123.25, key_message: "合成の伝えたいこと",
      recipients: [{organization_id: 5, contact_id: 8, relation: "physician"}, {organization_id: 6, contact_id: 9, relation: "caremanager"}],
      seen_old_reports: [31]}]);
    answered();
    await first;
    await settle();
    const results = find(box, node => node.className === "visit-report-results");
    assert.match(content(results), /主治医　合成 診療所：作成しました/);
    assert.match(content(results), /ケアマネジャー　合成 居宅：既にあります[\s\S]*中身は変えていません[\s\S]*先頭の文　合成の先頭の文/);
    assert.equal(document.activeElement?.textContent, "作成の結果");
    assert.equal(make.hidden, true);
    assert.equal(find(form, node => node.className === "visit-report-result-list"), null,
      "the results, their editors and the set sit outside the making form");
    // A document opens inside its line, the other lines stay, and closing returns focus to the button.
    const paper = button(findAll(results, node => node.className === "visit-report-result")[1], "書面を開く");
    paper.onclick();
    await settle();
    assert.equal(paper.getAttribute("aria-expanded"), "true");
    assert.match(paper.getAttribute("aria-label"), /の書面を閉じる$/);
    assert.ok(find(results, node => node.className?.startsWith("document-editor")));
    assert.match(content(results), /主治医　合成 診療所：作成しました/);
    paper.onclick();
    await settle();
    assert.equal(find(results, node => node.className?.startsWith("document-editor")), null);
    assert.equal(document.activeElement, paper);
    assert.match(paper.getAttribute("aria-label"), /の書面を開く$/);
    // Recording a provision from the set under the results sends only the provision, never prepare again.
    h.status = [setRow({status: "confirmed", version: 3, confirmed_version: 1, digest: "合成1", state: "unrecorded"})];
    await find(box, node => node.className === "visit-report-set").refresh();
    const sheet = find(box, node => node.className === "document-provision-sheet");
    sheet.open = true;
    await sheet.ontoggle();
    await settle();
    find(sheet, node => node.name === "method").value = "hand";
    h.write = (op, body) => ({record: {document_id: body.id, confirmed_version: body.confirmed_version}});
    const sent = h.posts.length;
    await find(sheet, node => node.tagName === "form").onsubmit({preventDefault() {}});
    await settle();
    assert.deepEqual(h.posts.slice(sent).map(([op]) => op), ["document.provided"]);
    assert.equal(h.posts.filter(([op]) => op === "pharmacy/visit-report.prepare").length, 1);
    button(box, "文書一覧で開く").onclick();
    await settle();
    assert.deepEqual(h.opened, [16]);
    box.remove();
  });
}

// A changed record or visit reads again and keeps the typed text; a failed recipient shows why; an answer that comes
// after the patient changed is dropped; a non-pharmacist cannot write the key message; nothing confirmed, a blocker
// and a failed read each say what to do.
async function checkVisitReportMakerScopeAndPending() {
  await withReportMaker(async h => {
    h.materials.recipients[0].old_reports = [];
    h.records.push({...h.records[0], record_id: 73, visit_id: 43});
    const box = await maker(h, null);
    const form = reportForm(box);
    const key = find(form, node => node.name === "key_message");
    const select = find(box, node => node.tagName === "select");
    key.value = "合成の入力";
    key.dispatchEvent({type: "input", bubbles: true});
    run("hc.patient = null");
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.posts.length, 0, "a retained form cannot submit after the patient leaves the assigned scope");
    assert.match(content(form), /表示する患者や範囲が変わった/);
    assert.equal(key.value, "合成の入力");
    assert.equal(form.dataset.unsaved, "true");
    run('hc.patient = 3; hc.meta.write_level = "nonclinical_write"');
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.posts.length, 0, "recheck the current session before preparing");
    run('hc.meta.write_level = "clinical_confirm"');
    key.value = "";
    key.dispatchEvent({type: "input", bubbles: true});
    let finish;
    h.write = (op, body) => new Promise(resolve => {finish = () => resolve(madeAnswer(body));});
    const sent = form.onsubmit({preventDefault() {}});
    h.review = () => false;
    select.value = "73";
    await select.onchange();
    assert.equal(h.reviews.at(-1)?.title, "保存結果を確認しています");
    assert.equal(select.value, "70");
    finish();
    await sent;
    assert.notEqual(form.getAttribute("aria-busy"), "true");
    assert.equal(key.readOnly, true);
    assert.equal(run("changedEditors.size"), 0);
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.posts.length, 1, "an already completed form cannot resubmit");
    box.remove();

    const lost = await maker(h, null);
    const pending = reportForm(lost);
    find(pending, node => node.name === "key_message").value = "合成の結果待ち";
    h.write = () => {throw Object.assign(new Error("合成の応答不明"), {code: "outcome_unknown"});};
    await pending.onsubmit({preventDefault() {}});
    await pending.onsubmit({preventDefault() {}});
    assert.equal(h.posts.length, 2, "do not repeat a preparation whose result is unknown");
    let arrived;
    h.pending = new Promise(resolve => {arrived = resolve;});
    const before = h.reads.length;
    h.materials.prep_changes = {since: null, items: [], more: false, unreadable: 1};
    h.materials.recipients[1].selected = true; // A new default must not change the kept selection.
    const reread = button(pending, "作成状況を更新する").onclick();
    const picker = named(lost, "record_id");
    picker.value = "73";
    await picker.onchange();
    assert.equal(h.reviews.at(-1)?.title, "未保存の入力があります");
    assert.equal(picker.value, "70");
    arrived();
    await reread;
    await settle();
    assert.equal(find(lost, node => node.name === "key_message").value, "合成の結果待ち");
    assert.equal(reportForm(lost).dataset.unsaved, "true");
    assert.equal(h.reads.length, before + 1);
    assert.equal(h.posts.length, 2);
    assert.deepEqual(boxes(lost).map(input => input.checked), [true, false]);
    assert.match(content(reportChanges(lost)), /読み取れない処方が1件/);
    assert.doesNotMatch(content(reportChanges(lost)), /変更の記録はありません/);
    lost.remove();
  });
}

// A re-read must never apply a physician-only message to a different contact or to a default care manager.
async function checkVisitReportMakerKeepsRecipientChoices() {
  await withReportMaker(async h => {
    const [doctor, manager] = h.materials.recipients;
    Object.assign(manager, {selected: true, document: null, former: []});
    const box = await maker(h);
    boxes(box)[1].checked = false;
    named(box, "key_message").value = "合成の主治医だけに伝える文";
    const submit = async code => {
      named(box, "old_report_seen").checked = true;
      h.write = () => {throw Object.assign(new Error("合成の競合"), {code});};
      await reportForm(box).onsubmit({preventDefault() {}});
      await settle();
    };
    h.materials.recipients.reverse();
    await submit("version_conflict");
    assert.deepEqual(boxes(box).map(input => input.checked), [false, true], "selection follows the recipient, not its position");
    assert.equal(named(box, "old_report_seen").checked, false);
    assert.equal(named(box, "key_message").value, "合成の主治医だけに伝える文");
    await submit("outcome_unknown");
    assert.deepEqual(h.posts.at(-1)[1].recipients, [{organization_id: 5, contact_id: 8, relation: "physician"}]);
    doctor.contact_id = 10;
    h.materials.visit.visit_id = 41;
    run("++scopeRequest"); // Cancelling a range change keeps the form. Read afresh, never submit again.
    const writes = h.posts.length;
    await button(box, "作成状況を更新する").onclick();
    assert.equal(h.posts.length, writes);
    await settle();
    assert.match(content(box), /選んだ訪問記録と合いません[\s\S]*合成の主治医だけに伝える文/);
    assert.equal(reportForm(box), null);
    h.materials.visit.visit_id = 40;
    await button(box, "もう一度読み込む").onclick();
    await settle();
    assert.deepEqual(boxes(box).map(input => input.checked), [false, false]);
    assert.equal(named(box, "old_report_seen").checked, false);
    assert.equal(named(box, "key_message").value, "合成の主治医だけに伝える文");
    await reportForm(box).onsubmit({preventDefault() {}});
    assert.equal(h.posts.length, 2, "no retry until a recipient is chosen");
    box.remove();
  });
}

async function checkVisitReportMakerEdges() {
  await withReportMaker(async h => {
    const box = await maker(h);
    const form = reportForm(box);
    find(form, node => node.name === "old_report_seen").checked = true;
    find(form, node => node.name === "key_message").value = "合成の残す文";
    h.write = () => {throw Object.assign(new Error("競合"), {code: "version_conflict"});};
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.match(content(box), /訪問か記録が変わりました。最新の内容を表示したので/);
    assert.equal(find(box, node => node.name === "key_message").value, "合成の残す文");
    assert.equal(reportForm(box).dataset.unsaved, "true", "the kept text was never sent, so it counts as unsaved");
    assert.equal(h.reads.filter(([path]) => path === "hc/pharmacy/visit-report-materials").length, 2);

    const again = reportForm(box);
    find(again, node => node.name === "old_report_seen").checked = true;
    h.write = (op, body) => ({record: {record_id: body.record_id, old_reports: [], results: [
      {organization_id: 5, contact_id: 8, relation: "physician", document_id: 16, state: "failed", status: "draft", code: "selection_changed"}]}});
    await again.onsubmit({preventDefault() {}});
    await settle();
    // A recipient's line says what changed without claiming a re-read, and how to go on; going on reads again.
    const failedLine = content(find(box, node => node.className === "visit-report-results"));
    assert.match(failedLine, /主治医　合成 診療所：作れませんでした（下書きを作った後に、書面に載せる内容の選び方が変わりました。）/);
    assert.match(failedLine, /下書きは残っています。下の「最新の材料で続きを作る」/);
    assert.doesNotMatch(failedLine, /表示したので/);
    const readsBefore = h.reads.filter(([path]) => path === "hc/pharmacy/visit-report-materials").length;
    await button(box, "最新の材料で続きを作る").onclick();
    await settle();
    assert.equal(h.reads.filter(([path]) => path === "hc/pharmacy/visit-report-materials").length, readsBefore + 1);
    assert.equal(find(box, node => node.className === "visit-report-results"), null);

    // The patient changes while prepare runs: its answer is not drawn.
    const late = await maker(h);
    const lateForm = reportForm(late);
    find(lateForm, node => node.name === "old_report_seen").checked = true;
    let release;
    h.write = (op, body) => new Promise(resolve => {release = () => resolve(madeAnswer(body));});
    const sent = lateForm.onsubmit({preventDefault() {}});
    run("hc.patient = 4");
    release();
    await sent;
    await settle();
    assert.equal(find(late, node => node.className === "visit-report-results"), null);
    run("hc.patient = 3");
    late.remove();
    box.remove();

    // A clerk sees the key message read-only and sends it empty.
    run("hc.actor = 2");
    const clerk = await maker(h);
    const key = find(clerk, node => node.name === "key_message");
    assert.equal(key.readOnly, true);
    assert.match(content(clerk), /薬剤師が書く欄です。空のままでも下書きは作れます。/);
    assert.match(content(reportChanges(clerk)), /合成の一包化/);
    key.value = "合成の書けない文";
    find(clerk, node => node.name === "old_report_seen").checked = true;
    h.write = (op, body) => madeAnswer(body);
    await reportForm(clerk).onsubmit({preventDefault() {}});
    assert.equal(h.posts.at(-1)[1].key_message, "");
    clerk.remove();
    run("hc.actor = 1");

    // A blocker hides the button: non-admin staff see the missing items to ask an admin about (no settings jump),
    // while an admin gets the jump to the office name field with a safe return route.
    h.materials = reportMaterials({blockers: ["office_profile_missing"], office_missing: ["name", "phone"], recipients: []});
    const priorStaffAdmin = run("hc.staffAdmin");
    run("hc.staffAdmin = false");
    const blockedNonAdmin = await maker(h);
    assert.equal(button(blockedNonAdmin, "下書きを作る"), null);
    assert.equal(button(blockedNonAdmin, "事業所の設定を開く"), null);
    assert.match(content(blockedNonAdmin), /事業所の名前が設定されていないため、作れません。/);
    assert.match(content(blockedNonAdmin), /管理者へ次の不足項目の設定を依頼してください：事業所名（必須）、事業所の電話番号/);
    button(blockedNonAdmin, "患者の関係機関を開く").onclick();
    assert.equal(JSON.stringify(h.screens), JSON.stringify([["patient", 3, "edit", "organizations"]]));
    blockedNonAdmin.remove();

    run("hc.staff[0].admin = true; hc.staffAdmin = true");
    const blocked = await maker(h);
    assert.equal(button(blocked, "下書きを作る"), null);
    button(blocked, "事業所の設定を開く").onclick();
    const jumpCall = h.screens.at(-1);
    assert.equal(jumpCall[0], "screen");
    assert.equal(jumpCall[1], "office");
    assert.equal(jumpCall[2].section, "settings");
    assert.equal(jumpCall[2].focusSetting, "core.office.name");
    assert.equal(typeof jumpCall[2].returnTo?.open, "function");
    assert.equal(jumpCall[2].returnTo.current(), true);
    h.screens.pop();
    sandbox.priorStaffAdmin = priorStaffAdmin;
    run("hc.staff[0].admin = false; hc.staffAdmin = priorStaffAdmin");
    blocked.remove();

    h.materials = reportMaterials({blockers: ["visit_not_done"]});
    const planned = await maker(h);
    assert.equal(button(planned, "下書きを作る"), null);
    const checkVisit = button(planned, "訪問の状態を確認");
    checkVisit.onclick();
    assert.equal(JSON.stringify(h.screens.pop()), JSON.stringify(["screen", "patients",
      {patient: 3, tab: "visits", section: {visit: 40, date: "2026-06-10"}}]));
    const screensBeforeRetained = h.screens.length;
    run("hc.patient = 4");
    checkVisit.onclick();
    assert.equal(h.screens.length, screensBeforeRetained, "a retained blocker must not switch back to the previous patient");
    run("hc.patient = 3");
    planned.remove();

    // Several confirmed records of the patient offer a picker; none at all says how to get one.
    h.records.push({...h.records[0], record_id: 73, visit_id: 43, visit_created_at: 234, visit_date: "2026-06-24", start_time: null});
    h.materials = reportMaterials();
    const picked = await maker(h, null);
    assert.deepEqual(find(picked, node => node.tagName === "select").options.map(option => option.value), ["70", "73"]);
    picked.remove();
    const none = await maker(h, 41);
    assert.match(content(none), /確定した訪問記録がありません。/);
    assert.ok(button(none, "記録の表示を更新する"));
    none.remove();
    const reads = h.reads.length, posts = h.posts.length;
    h.readFails = true;
    const failed = await maker(h);
    assert.match(content(failed), /報告書の材料を読み込めませんでした。/);
    h.readFails = false;
    delete h.materials.prep_changes;
    await button(failed, "もう一度読み込む").onclick();
    assert.equal(h.reads.length, reads + 3);
    assert.equal(h.posts.length, posts);
    assert.match(content(reportChanges(failed)), /変更記録を取得できませんでした/);
    assert.ok(button(failed, "下書きを作る"));
    failed.remove();
  });
}

// A typed key message and a re-read: a recipient whose link changed reads the materials again with the text kept;
// an old-form report found while sending makes nothing and reads again; switching the record asks before dropping
// the typed text, and 「戻る」 keeps the record shown.
async function checkVisitReportMakerRereadsAndAsksBeforeLeaving() {
  await withReportMaker(async h => {
    const materialsReads = () => h.reads.filter(([path]) => path === "hc/pharmacy/visit-report-materials").length;
    const box = await maker(h);
    const sendWith = async write => {
      const form = reportForm(box);
      find(form, node => node.name === "old_report_seen").checked = true;
      find(form, node => node.name === "key_message").value = "合成の残す文";
      h.write = write;
      await form.onsubmit({preventDefault() {}});
      await settle();
    };
    await sendWith(() => {throw Object.assign(new Error("結びつき"), {code: "unlinked_recipient"});});
    assert.match(content(box), /宛先の事業所との関係が変わりました。最新の内容を表示したので、宛先を選び直してください。/);
    assert.equal(find(box, node => node.name === "key_message").value, "合成の残す文");
    assert.equal(materialsReads(), 2);
    await sendWith((op, body) => ({record: {record_id: body.record_id, results: [],
      old_reports: [{report_id: 32, status: "draft"}]}}));
    assert.match(content(box), /旧い様式の報告が新しく見つかったため、作っていません。/);
    assert.equal(find(box, node => node.className === "visit-report-results"), null);
    assert.equal(materialsReads(), 3);
    box.remove();

    h.records.push({...h.records[0], record_id: 73, visit_id: 43, visit_created_at: 234, visit_date: "2026-06-24", start_time: null});
    const picked = await maker(h, null);
    const select = find(picked, node => node.tagName === "select");
    const key = find(picked, node => node.name === "key_message");
    key.value = "合成の書きかけ";
    key.dispatchEvent({type: "input", bubbles: true});
    const before = materialsReads();
    h.review = () => false;
    select.value = "73";
    await select.onchange();
    await settle();
    assert.equal(h.reviews.at(-1).title, "未保存の入力があります");
    assert.equal(select.value, "70", "「戻る」 keeps the record drawn");
    assert.equal(materialsReads(), before);
    assert.equal(find(picked, node => node.name === "key_message").value, "合成の書きかけ");
    h.review = () => true;
    Object.assign(h.materials.visit, {visit_id: 43, visit_date: "2026-06-24", created_at: 234});
    select.value = "73";
    await select.onchange();
    await settle();
    assert.equal(h.reads.at(-1)[1].record_id, 73);
    assert.equal(select.value, "73");
    assert.equal(named(picked, "key_message").value, "", "switching records starts with fresh choices and input");
    picked.remove();
  });
}

// 「載せない処方」 offers the rule's prescriptions of the cited visit record as check boxes; a stored number that is not
// among them stays checked and is named; a box writes the item's text; the editor's redraw (sync) follows the text.
async function checkVisitReportExcludedPrescriptionsAreChosen() {
  await withReportMaker(async h => {
    h.materials = reportMaterials({prescriptions: {state: "since_previous", previous_visit_on: "2026-05-27", items: [
      {prescription_id: 21, issued_on: "2026-06-01", institution: "合成 診療所", department: "内科", prescription_kind: "regular"},
      {prescription_id: 22, issued_on: "2026-06-03", institution: "合成 病院", department: "外科", prescription_kind: "temporary"}]}});
    const make = run('documentKinds["pharmacy.visit_report"].inputs.prescription_excluded');
    const entry = {item: "prescription_excluded", type: "lines", max_length: 20};
    const record = {patient_id: 3, evidence: {visit_date: [["pharmacy.visit_day", 40]], consultation: [["pharmacy.visit_record", 70]]}};
    const part = make(entry, ["21", "１２"], "excluded", record);
    document.body.append(part.node);
    const box = key => find(part.node, node => node.type === "checkbox" && node.value === key);
    assert.deepEqual([box("21").checked, box("１２").checked], [true, true], "stored numbers are drawn at once");
    await settle();
    assert.equal(h.reads.at(-1)[0], "hc/pharmacy/visit-report-materials");
    assert.equal(h.reads.at(-1)[1].record_id, 70);
    const text = content(part.node);
    assert.match(text, /2026-06-01 ・ 合成 診療所 ・ 内科 ・ 定期（処方 21）/);
    assert.match(text, /2026-06-03 ・ 合成 病院 ・ 外科 ・ 臨時（処方 22）/);
    assert.match(text, /処方 １２（この訪問の載る処方の候補にありません。/);
    assert.equal(box("22").checked, false, "a candidate nobody chose starts unchecked");
    box("１２").checked = false;
    box("１２").dispatchEvent({type: "change", bubbles: true});
    box("22").checked = true;
    box("22").dispatchEvent({type: "change", bubbles: true});
    assert.equal(part.input.value, "21\n22");
    part.input.value = "22";
    part.sync();
    assert.deepEqual([box("21").checked, box("22").checked, box("１２").checked], [false, true, false]);
    part.node.remove();

    const unknown = make(entry, [], "excluded-2", {patient_id: 3, evidence: {}});
    assert.match(content(unknown.node), /元の訪問記録が分からないため、載る処方の候補を出せません。/);
  });
}

async function checkVisitReportLinkedContextAndRetarget() {
  await withReportMaker(async h => {
    const [doctor, manager] = h.materials.recipients;
    doctor.old_reports = [];
    Object.assign(manager, {selected: true, former: []});
    manager.document.retarget = true;
    const box = await maker(h);
    assert.match(content(box), /文書 15・第2版/);
    manager.document.version++;
    manager.document.key_message = "合成の変更後の文";
    h.write = () => {throw Object.assign(new Error("合成の競合"), {code: "version_conflict"});};
    await reportForm(box).onsubmit({preventDefault() {}});
    await settle();
    const [, transfer] = h.posts[0][1].recipients;
    assert.deepEqual(transfer.retarget, {document_id: 15, version: 2});
    assert.equal(h.posts[0][1].recipients[0].retarget, undefined);
    assert.deepEqual(boxes(box).map(input => input.checked), [true, false]);
    assert.match(content(box), /選び直してください/);
    assert.match(content(box), /文書 15・第3版/);
    assert.match(content(box), /合成の変更後の文/);
    boxes(box)[1].checked = true;
    h.write = async (_, body) => madeAnswer(body);
    await reportForm(box).onsubmit({preventDefault() {}});
    assert.deepEqual(h.posts[1][1].recipients[1].retarget, {document_id: 15, version: 3});
    box.remove();
  });
  await withReportMaker(async h => {
    const [doctor, manager] = h.materials.recipients;
    doctor.old_reports = [];
    manager.former = [];
    manager.document.remove_references_first = true;
    manager.selected = true; // even a restored selection must not copy quotations to the successor
    const box = await maker(h);
    const [, blocked] = boxes(box);
    assert.ok(blocked.disabled && !blocked.checked);
    assert.match(content(box), /前の担当者宛ての文書 15 に引用があります/);
    assert.doesNotMatch(content(box), /合成の先頭の文|宛先を今の担当者に替えて使います/);
    await button(box, "前の担当者宛ての下書きを開く").onclick();
    assert.deepEqual(h.opened, [15]);
    assert.equal(h.posts.length, 0);
    blocked.checked = true;
    h.write = async (_, body) => madeAnswer(body);
    await reportForm(box).onsubmit({preventDefault() {}});
    assert.deepEqual(h.posts[0][1].recipients.map(row => row.relation), ["physician"]);
    box.remove();
  });
  await withReportMaker(async h => {
    const manager = h.materials.recipients[1];
    manager.former = [];
    manager.document.retarget = true;
    const base = sandbox.api;
    const link = {project_id: 11, kind: "facility_group", residents: 3, since: 1781053200};
    let since = link.since;
    sandbox.api = async (path, params) => {
      if (path === "hc/sheet") return {patient: {patient_id: 3}, mcs: {...link, since: params.part === "details" ? link.since : null}};
      if (path === "hc/sheet-brief") return {patient_id: 3, mcs: {...link, since},
        data: {since, sections: [{key: "changes", body: "合成の変化", items: []}]}};
      return base(path, params);
    };
    const box = await maker(h);
    assert.match(content(box), /前の担当あての下書きの宛先を今の担当者に替えて使います/);
    const context = run("visitReportContext");
    const open = async () => {
      const part = context(3);
      box.append(part);
      part.open = true;
      await part.ontoggle();
      return content(part);
    };
    const shared = await open();
    assert.match(shared, /ほかの入居者についての投稿も含まれます/);
    assert.match(shared, /前回の訪問からの変化[\s\S]*合成の変化/);
    Object.assign(link, {kind: "patient_room", on_hold: true});
    assert.match(await open(), /確認できた部屋の記録だけを表示します/);
    since++;
    assert.doesNotMatch(await open(), /合成の変化/);
    box.remove();
  });
}

async function checkExcludedAfterComparison() {
  await withEditor(async h => {
    const report = synthetic({kind: "pharmacy.visit_report", form: [...FORM,
      {...FORM[4], item: "prescription_excluded", label: "載せない処方"}],
      evidence: {observed: [["pharmacy.visit_record", 70]]}});
    const read = sandbox.api;
    sandbox.api = async (path, params) => path === "hc/pharmacy/visit-report-materials" ?
      {record: {record_id: 70, patient_id: 3}, visit: {visit_id: 40}, prescriptions: {items: [{prescription_id: 21}, {prescription_id: 22}]}} : read(path, params);
    h.answers = [report];
    h.write = async () => {throw Object.assign(new Error("更新済み"), {code: "version_conflict"});};
    const box = await open(h);
    type(box, "observed", "合成の所見を更新");
    await button(box, "変更を保存").onclick();
    h.answers = [{...report, version: 3, values: {...report.values, prescription_excluded: ["21"]}}];
    await button(box, "最新の記録と比べる").onclick();
    const pick = key => find(box, node => node.type === "checkbox" && node.value === key);
    assert.equal(pick("21").checked, true);
    type(box, "observed", report.values.observed);
    assert.equal(run("hasEditors")(box), false, "the other operator's choice is part of the saved baseline");
    pick("22").checked = true;
    pick("22").dispatchEvent({type: "change", bubbles: true});
    assert.equal(named(box, "prescription_excluded").value, "21\n22");
    pick("22").checked = false;
    pick("22").dispatchEvent({type: "change", bubbles: true});
    box.remove();
  });
}

// ---------- The set of one visit's reports ----------
function setRow(overrides) {
  return {visit_id: 40, visit_date: "2026-06-10", patient_id: 3, patient_name: "合成 花子", record_id: 70, report_id: null,
    document_id: 16, recipient_kind: "physician", recipient: "合成 診療所", organization_id: 5, contact_id: overrides?.document_id === 15 ? 9 : 8,
    status: "draft", version: 2, confirmed_version: 0, digest: null, provided_on: null, output_version: null,
    state: "draft", message: "報告書が確定していません", ...overrides};
}
const reportSet = async (changed = () => {}) => {
  const box = run("visitReportSet")({patientId: 3, visitId: 40, visitDate: "2026-06-10", changed});
  document.body.append(box);
  await settle();
  return box;
};

async function checkVisitReportSetWaitsForEditor() {
  await withReportMaker(async h => {
    h.status = [setRow()];
    const box = run("visitReportResults")(3, madeAnswer({record_id: 70}).record.results,
      h.materials.recipients, () => {}, h.materials.visit, () => {}).node;
    document.body.append(box);
    button(box, "書面を開く").onclick();
    await settle();
    const input = named(box, "observed");
    input.value = "合成の書きかけ";
    input.dispatchEvent({type: "input", bubbles: true});
    await button(box, "確定前に確認（1通）").onclick();
    assert.match(content(box), /主治医　合成 診療所の書面に未保存の入力があります/);
    assert.equal(h.reviews.length, 0);
    let finish;
    h.write = () => new Promise(resolve => {finish = resolve;});
    const saving = button(box, "変更を保存").onclick();
    await button(box, "確定前に確認（1通）").onclick();
    assert.deepEqual(h.posts.map(([op]) => op), ["document.save"]);
    assert.equal(h.reviews.length, 0);
    const reads = () => h.reads.filter(([path]) => path === "hc/document").length;
    const before = reads();
    h.drafts[16] = {version: 3};
    h.status = [setRow({version: 3})];
    finish({record: synthetic({...reportSubject(16), version: 3})});
    await saving;
    await settle();
    assert.equal(reads() - before, 1, "the set and the editor share the same revision after a save");
    h.write = (op, body) => {
      assert.equal(op, "document.confirm");
      h.drafts[body.id] = {version: 4, confirmed_version: 1, status: "confirmed"};
      h.status = [setRow(h.drafts[body.id])];
      return {record: {document_id: body.id, status: "confirmed"}};
    };
    await button(box, "確定前に確認（1通）").onclick();
    await settle();
    assert.equal(h.posts.at(-1)[0], "document.confirm");
    const editor = box.querySelector(".document-editor");
    assert.match(content(editor), /確定 第1版/);
    assert.equal(button(editor, "変更を保存"), null, "the open paper no longer offers the old draft");
    box.remove();
  });
}

async function withTwoReportEditors(test) {
  await withReportMaker(async h => {
    run(`Object.assign(hc.meta, {documents: {"pharmacy.visit_report": [1]}, open_documents: ["pharmacy.visit_report"],
      drafters: {"pharmacy.visit_report": "訪問報告書"}})`);
    h.status = [setRow()];
    h.drafts[16] = {kind: "pharmacy.visit_report"};
    h.materials.recipients[0].old_reports = [];
    h.materials.recipients[0].document = {document_id: 16, status: "draft", version: 2, generated: true, problems: []};
    const read = async path => {
      if (path !== "hc/documents") return {};
      if (h.failListRead) throw new Error("合成の一覧取得失敗");
      return {documents: [summary({...reportSubject(16), ...h.drafts[16]})]};
    };
    // Mount the common list editor and the creation result together. The submit and
    // detached-receipt locks must cover both, including the result's own batch controls.
    const part = run("patientDocuments")(3, {read, visitId: 40,
      workspace: {kind: "pharmacy.visit_report", entries: items => items.map(row => row.node)}});
    const outer = part.node;
    document.body.append(outer);
    await part.ready;
    const kept = {...madeAnswer({record_id: 70}).record.results[0], state: "kept"};
    h.write = () => ({record: {record_id: 70, old_reports: [], results: [kept]}});
    try {
      button(rows(outer)[0], "開く").onclick();
      const maker = run("visitReportMaker")({patientId: 3, visitId: 40, onChanged: part.moved,
        done: id => {maker.remove(); part.made(id, "pharmacy.visit_report");}});
      outer.prepend(maker);
      await settle();
      await reportForm(outer.querySelector(".visit-report-maker")).onsubmit({preventDefault() {}});
      await settle();
      const results = outer.querySelector(".visit-report-result-list");
      button(results, "書面を開く").onclick();
      await settle();
      const other = outer.querySelector(".document-detail").querySelector(".document-editor");
      const saved = () => {
        Object.assign(h.drafts[16], {version: 3, status: "confirmed", confirmed_version: 1});
        h.status = [setRow(h.drafts[16])];
        return {record: synthetic({...reportSubject(16), ...h.drafts[16]})};
      };
      await test({h, outer, results, other, saved});
    } finally {outer.remove();}
  });
}

async function checkVisitReportConfirmationChecksBothEditors() {
  for (const name of ["確定する", "確定前に確認（1通）"]) {
    await withTwoReportEditors(async ({h, outer, results, other, saved}) => {
      const confirm = button(results, name);
      type(other, "observed", "合成の入力中");
      await confirm.onclick();
      assert.equal(h.reviews.length, 0);
      assert.deepEqual(h.posts.map(([op]) => op), ["pharmacy/visit-report.prepare"]);
      assert.match(content(results), /未保存/);
      type(other, "observed", synthetic().values.observed);
      h.review = () => {type(other, "observed", "合成の確認中"); return true;};
      await confirm.onclick();
      assert.equal(h.posts.length, 1);
      type(other, "observed", synthetic().values.observed);
      if (name === "確定する") {
        h.review = () => {run("hc.staff[0].qualifications = []"); return true;};
        await confirm.onclick();
        assert.equal(h.posts.length, 1);
        assert.match(content(results), /権限が変わりました/);
        run('hc.staff[0].qualifications = ["pharmacy.pharmacist"]');
      }
      h.review = () => true;
      h.write = saved;
      await confirm.onclick();
      await settle();
      assert.deepEqual(h.posts.map(([op]) => op), ["pharmacy/visit-report.prepare", "document.confirm"]);
      assert.match(content(rows(outer)[0]), /確定 第1版/);
      assert.match(content(other), /確定 第1版/);
      assert.equal(button(other, "変更を保存"), null);
      assert.match(content(results.querySelector(".document-editor")), /確定 第1版/);
      await button(results, "文書一覧で開く").onclick();
      await settle();
      assert.equal(outer.querySelector(".document-editor"), other);
    });
  }
}

async function checkConfirmationRetryUpdatesTheOtherEditor() {
  for (const detached of [true, false]) {
    await withTwoReportEditors(async ({h, outer, results, other, saved}) => {
      let lose;
      h.write = () => new Promise((resolve, reject) => {lose = () => reject({code: "outcome_unknown"});});
      const sending = button(results, "確定する").onclick();
      await settle();
      if (detached) {
        await button(results, "書面を閉じる").onclick();
        await settle();
        h.failListRead = true;
      }
      saved();
      lose();
      await sending;
      await settle();
      if (!detached) {
        h.failDocumentRead = true;
        await button(results, "画面を更新する").onclick();
        await settle();
      }
      assert.ok(button(other, "変更を保存"));
      h.failListRead = h.failDocumentRead = false;
      await button(detached ? outer : results, "もう一度読み込む").onclick();
      await settle();
      assert.match(content(other), /確定 第1版/, detached ? "list retry" : "editor retry");
      assert.equal(button(other, "変更を保存"), null);
      assert.deepEqual(h.posts.map(([op]) => op), ["pharmacy/visit-report.prepare", "document.confirm"]);
    });
  }
}

async function checkVisitReportDetachedConfirmationReadsBack() {
  for (const mode of ["confirmed", "typing", "draft", "batch"]) {
    await withTwoReportEditors(async ({h, outer, results, other, saved}) => {
      let lose;
      h.write = () => new Promise((resolve, reject) => {lose = () => reject({code: "outcome_unknown"});});
      const batch = mode === "batch";
      const sending = button(results, batch ? "確定前に確認（1通）" : "確定する").onclick();
      await settle();
      await button(results, batch ? "文書一覧で開く" : "書面を閉じる").onclick();
      await settle();
      assert.equal(h.reviews.at(-1).accept, "結果を待たずに閉じる");
      if (mode === "typing") type(other, "observed", "合成の追記");
      if (mode !== "draft") saved();
      lose();
      await sending;
      await settle();
      assert.deepEqual(h.posts.map(([op]) => op), ["pharmacy/visit-report.prepare", "document.confirm"]);
      if (mode === "draft") {
        assert.ok(button(other, "変更を保存"));
        assert.doesNotMatch(content(other), /書面は確定済みです/);
        return;
      }
      assert.match(content(rows(outer)[0]), /確定 第1版/, mode);
      if (mode === "typing") {
        assert.equal(named(other, "observed").value, "合成の追記");
        assert.match(content(other), /書面は確定済みです/);
      } else assert.match(content(other), /確定 第1版/);
    });
  }
}

async function checkVisitReportConfirmationIsExclusive() {
  await withReportMaker(async h => {
    for (const first of ["確定前に確認（1通）", "確定する"]) {
      h.status = [setRow()];
      h.drafts = {};
      h.posts.length = 0;
      const results = run("visitReportResults")(3, madeAnswer({record_id: 70}).record.results,
        h.materials.recipients, () => results.remove(), h.materials.visit, () => {}).node;
      document.body.append(results);
      button(results, "書面を開く").onclick();
      const other = await reportSet();
      let finish;
      h.write = () => h.posts.length === 1 ? new Promise((resolve, reject) => {finish = () => reject({code: "version_conflict"});}) :
        {record: synthetic({...reportSubject(16), status: "confirmed", confirmed_version: 1, version: 3})};
      try {
        const sending = button(results, first).onclick();
        await settle();
        const reviews = h.reviews.length;
        await button(results, first === "確定する" ? "確定前に確認（1通）" : "確定する").onclick();
        await button(other, "確定前に確認（1通）").onclick();
        assert.deepEqual(h.posts.map(([, body]) => body.id), [16], first);
        assert.equal(h.reviews.length, reviews);
        assert.match(content(other), /確定.*結果を待/);
        await button(results, "文書一覧で開く").onclick();
        await settle();
        assert.equal(results.isConnected, false);
        const reopened = await list({workspace: {kind: "pharmacy.visit_report", entries: items => items.map(row => row.node)},
          read: async path => path === "hc/documents" ? {documents: [summary(reportSubject(16))]} : {}});
        try {
          button(rows(reopened)[0], "開く").onclick();
          await settle();
          await button(reopened, "確定する").onclick();
          assert.match(content(reopened), /確定.*結果を待/);
        } finally {reopened.remove();}
        await button(other, "確定前に確認（1通）").onclick();
        assert.equal(h.posts.length, 1, "closing the sender does not withdraw a pending request");
        finish();
        await sending;
        await button(other, "確定前に確認（1通）").onclick();
        assert.deepEqual(h.posts.map(([, body]) => body.id), [16, 16], "a refusal releases the document");
      } finally {
        results.remove();
        other.remove();
      }
    }
  });
}

async function checkVisitReportSetGuardsPendingConfirmation() {
  await withReportMaker(async h => {
    h.status = [setRow(), setRow({document_id: 15, recipient_kind: "caremanager", organization_id: 6})];
    const parent = document.createElement("div");
    document.body.append(parent);
    for (const leave of [false, true]) {
      const box = run("visitReportResults")(3, madeAnswer({record_id: 70}).record.results,
        h.materials.recipients, id => {h.opened.push(id); box.remove();}, h.materials.visit, () => {}).node;
      parent.append(box);
      await settle();
      let finish;
      h.posts.length = 0;
      h.review = () => true;
      h.write = async (op, body) => {
        if (body.id === 16) await new Promise(resolve => {finish = resolve;});
        return {record: {document_id: body.id, status: "confirmed"}};
      };
      const saving = button(box, "確定前に確認（2通）").onclick();
      await settle();
      assert.deepEqual(h.posts.map(([, body]) => body.id), [16]);
      h.review = () => false;
      await button(box, "文書一覧で開く").onclick();
      assert.equal(h.reviews.at(-1).title, "保存結果を確認しています");
      assert.match(JSON.stringify(h.reviews.at(-1).fields), /未送信/);
      assert.deepEqual(h.opened, []);
      let decide;
      h.review = () => new Promise(resolve => {decide = resolve;});
      const navigation = run("leaveEditors")(parent, () => {run("hc.patient = 4"); box.remove();});
      assert.equal(h.reviews.at(-1).accept, "結果を待たずに閉じる");
      finish();
      await settle();
      assert.deepEqual(h.posts.map(([, body]) => body.id), [16], "do not send the next report under a pending leave decision");
      decide(leave);
      await navigation;
      assert.equal(box.isConnected, !leave);
      await saving;
      assert.deepEqual(h.posts.map(([, body]) => body.id), leave ? [16] : [16, 15]);
      assert.equal(run("hasEditors")(parent), false);
      box.remove();
    }
    parent.remove();
  });
}

// A scope change can ask about another recipient's unsaved provision while the drafts are still being checked.
async function checkVisitReportSetScopeReview() {
  for (const overlap of [false, true]) await withReportMaker(async h => {
    h.status = [setRow(), setRow({document_id: 15, recipient_kind: "caremanager", organization_id: 6}),
      setRow({document_id: 14, status: "confirmed", version: 3, confirmed_version: 1, digest: "合成1", message: ""})];
    const box = await reportSet(), sheet = box.querySelector(".document-provision-sheet");
    const hc = run("hc"), page = hc.page, select = document.getElementById("hc-scope"), previous = select.value;
    const read = sandbox.api, decisions = [];
    let finish;
    sandbox.api = async (path, params) => {
      if (path === "hc/scope") return {scope: params.scope, patients: [3], projects: []};
      const answer = await read(path, params);
      if (path === "hc/document-review" && params.id === 16 && !finish) await new Promise(resolve => {finish = resolve;});
      return answer;
    };
    h.review = review => review.owner === box ? false : new Promise(resolve => decisions.push(resolve));
    try {
      hc.page = box;
      sheet.open = true;
      await sheet.ontoggle();
      const method = named(sheet, "method");
      method.value = "hand";
      method.dispatchEvent({type: "input", bubbles: true});
      const confirm = button(box, "確定前に確認（2通）"), tools = box.querySelector(".visit-report-set-tools");
      const checking = confirm.onclick();
      await settle();
      assert.ok(finish && tools.inert);
      const earlier = overlap && run('applyScope("home")');
      if (earlier) await settle();
      const switching = run('applyScope("mine")');
      await settle();
      assert.equal(h.reviews.at(-1).title, "未保存の入力があります");
      if (earlier) {
        decisions.shift()(false);
        assert.equal(await earlier, false);
      }
      finish();
      await checking;
      assert.equal(h.reviews.length, overlap ? 2 : 1, "a late batch review must not interrupt a pending scope decision");
      assert.equal(tools.inert, false);
      const note = confirm.nextElementSibling;
      assert.match(content(note), /確定していません。もう一度押してください/);
      assert.equal(note.getAttribute("role"), "status");
      assert.ok(note.id);
      assert.equal(confirm.getAttribute("aria-describedby"), note.id);
      decisions.shift()(false);
      assert.equal(await switching, false);
      assert.equal(document.activeElement, method);
      assert.equal(method.value, "hand");
      assert.ok(run("hasEditors")(box));
      assert.equal(h.posts.length, 0);
      const checks = () => h.reads.filter(([path]) => path === "hc/document-review").map(([, params]) => params.id);
      assert.deepEqual(checks(), [16, 15]);
      h.issues[16] = [{kind: "amount", item: "observed", found: "合成の指摘", against: "合成の記載", start: 0, end: 7}];
      let decide;
      h.review = () => new Promise(resolve => {decide = resolve;});
      h.write = (op, body) => ({record: {document_id: body.id, status: "confirmed"}});
      const retry = confirm.onclick();
      await settle();
      assert.doesNotMatch(content(box), /確定していません。もう一度押してください/);
      assert.equal(confirm.getAttribute("aria-describedby"), null);
      assert.deepEqual(checks(), [16, 15, 16, 15]);
      assert.equal(h.reviews.at(-1).title, "2通をこの内容で確定しますか");
      assert.match(content(h.reviews.at(-1).controls[0]), /合成の指摘/);
      assert.equal(h.posts.length, 0);
      decide(true);
      await retry;
      assert.deepEqual(h.posts.map(([op, body]) => [op, body.id]), [["document.confirm", 16], ["document.confirm", 15]]);
      assert.equal(tools.inert, false);
    } finally {
      hc.page = page;
      select.value = previous;
      box.remove();
    }
  });
}

// Picking the displayed scope again overtakes a lookup. Startup and automatic revalidation are not picks.
async function checkVisitReportSetScopeReselection() {
  await withReportMaker(async h => {
    h.status = [setRow()];
    const box = await reportSet(), field = document.createElement("input");
    const hc = run("hc"), before = {...hc}, select = document.getElementById("hc-scope");
    const {value, onchange, children} = select, {hash} = sandbox.location, read = sandbox.api;
    const {activeElement} = document;
    try {
      hc.page = box;
      hc.enabled = true;
      sandbox.location.hash = "";
      assert.ok(await run("loadScopeBar({items: []})"));
      box.append(field);
      run("trackEditor")(field, true, "提供の記録");
      for (const source of ["initial", "refresh", "picker"]) {
        h.reviews.length = 0;
        let finish, decide;
        sandbox.api = async (path, params) => {
          if (path === "hc/scope") return {scope: params.scope, patients: [3], projects: []};
          if (path === "hc/document-review") await new Promise(resolve => {finish = resolve;});
          return read(path, params);
        };
        h.review = review => review.owner === box ? false : new Promise(resolve => {decide = resolve;});
        const checking = button(box, "確定前に確認（1通）").onclick();
        await settle();
        let switching;
        if (source === "picker") {
          select.value = "home";
          const pending = select.onchange();
          select.value = "all";
          switching = select.onchange();
          await pending;
        } else switching = source === "initial" ? run('applyScope("home", {initial: true})') : run('applyScope("all")');
        await settle();
        assert.equal(h.reviews[0].title, "未保存の入力があります");
        finish();
        await checking;
        decide(false);
        await switching;
        assert.deepEqual(h.reviews.map(review => review.title), source === "picker" ? ["未保存の入力があります"] :
          ["未保存の入力があります", "1通をこの内容で確定しますか"], source);
        assert.equal(document.activeElement, field);
        assert.deepEqual(h.posts, []);
        assert.deepEqual(h.screens, []);
      }
    } finally {
      Object.assign(hc, before);
      sandbox.location.hash = hash;
      document.activeElement = activeElement;
      select.replaceChildren(...children);
      Object.assign(select, {value, onchange});
      box.remove();
    }
  });
}

// A separate, confirmed paper can finish recording a provision on either side of the draft check.
async function checkVisitReportSetScopeHint() {
  for (const mode of ["before", "after", "heading", "operator"]) await withReportMaker(async h => {
    const delivered = setRow({status: "confirmed", version: 3, confirmed_version: 1, digest: "合成1", message: ""});
    h.status = [delivered, setRow({document_id: 15, recipient_kind: "caremanager", organization_id: 6})];
    h.drafts[16] = {...delivered, ...reportSubject(16), header: {recipient: {organization: delivered.recipient}}};
    const read = sandbox.api, hc = run("hc"), {page} = hc, {activeElement} = document;
    const select = document.getElementById("hc-scope"), previous = select.value;
    let redraw, checked, decide;
    sandbox.api = async (path, params) => {
      if (path === "hc/document-version") return {record: synthetic({...h.drafts[params.id], current: true})};
      if (path === "hc/scope") return {scope: params.scope, patients: [3], projects: []};
      const answer = await read(path, params);
      if (path === "hc/document-review" && params.id === 15 && !checked) await new Promise(resolve => {checked = resolve;});
      if (path === "hc/pharmacy/report-status" && delivered.provided_on && mode === "before" && !redraw) {
        await new Promise(resolve => {redraw = resolve;});
      }
      return answer;
    };
    const results = madeAnswer({record_id: 70}).record.results;
    Object.assign(results[0], {state: "kept", status: "confirmed"});
    const box = run("visitReportResults")(3, results, h.materials.recipients, () => {}, h.materials.visit, () => {}).node;
    const set = box.querySelector(".visit-report-set"), tools = set.querySelector(".visit-report-set-tools");
    const confirm = () => button(set, "確定前に確認（1通）");
    const notes = () => [...tools.children].filter(node => node.className === "state-note");
    try {
      hc.page = box;
      document.body.append(box);
      button(box, "書面を開く").onclick();
      await settle();
      const first = confirm(), sheet = box.querySelector(".document-editor").querySelector(".document-provision-sheet");
      let checking;
      if (mode !== "before") checking = first.onclick();
      h.write = (op, body) => {
        delivered.provided_on = body.values.provided_on;
        return {record: {document_id: body.id, confirmed_version: body.confirmed_version}};
      };
      sheet.open = true;
      named(sheet, "method").value = "hand";
      await sheet.querySelector("form").onsubmit({preventDefault() {}});
      if (mode === "before") checking = first.onclick();
      const memo = named(sheet, "note");
      memo.value = "合成の書きかけ";
      memo.dispatchEvent({type: "input", bubbles: true});
      h.review = review => review.owner === set ? false : new Promise(resolve => {decide = resolve;});
      const switching = run('applyScope("mine")');
      await settle();
      assert.equal(h.reviews.at(-1).title, "未保存の入力があります");
      if (mode === "before") {
        redraw();
        await settle();
        assert.notEqual(confirm(), first);
      }
      checked();
      await checking;
      await settle();
      decide(false);
      await switching;
      assert.deepEqual(h.reviews.map(r => r.title), ["提供したことを記録しますか", "未保存の入力があります"]);
      assert.match(content(set), /提供した（/);
      const current = confirm(), hint = current.nextElementSibling;
      assert.notEqual(current, first);
      assert.equal(notes().length, 1, mode);
      assert.ok(notes()[0] === hint, "the hint belongs immediately after the current button");
      assert.equal(hint.textContent, "確定していません。もう一度押してください。");
      assert.equal(hint.getAttribute("role"), "status");
      assert.ok(hint.id && current.getAttribute("aria-describedby") === hint.id);
      assert.equal(first.getAttribute("aria-describedby"), null);
      assert.equal(document.activeElement, memo);
      await set.refresh();
      assert.equal(current.nextElementSibling, hint);
      if (mode === "heading") {
        h.drafts[15] = {digest: "同じ版の別の見出し"};
        await set.refresh();
        assert.equal(confirm(), current);
      } else if (mode === "operator") {
        hc.staff[1].qualifications = ["pharmacy.pharmacist"];
        hc.actor = 2;
        const stale = set.refreshActor();
        hc.actor = 1;
        await set.refreshActor();
        await stale;
      } else {
        const start = h.reads.length;
        await current.onclick();
        assert.deepEqual(h.reads.slice(start).map(([path, params]) => [path, params.id]),
          [["hc/document", 15], ["hc/document-review", 15]]);
        assert.equal(h.reviews.at(-1).title, "1通をこの内容で確定しますか");
      }
      await set.refresh();
      assert.equal(notes().length, 0, mode);
      assert.equal(current.getAttribute("aria-describedby"), null);
      assert.equal(memo.value, "合成の書きかけ");
      assert.ok(run("hasEditors")(sheet));
      assert.deepEqual(h.posts.map(([op, body]) => [op, body.id]), [["document.provided", 16]]);
    } finally {
      hc.page = page;
      select.value = previous;
      document.activeElement = activeElement;
      box.remove();
    }
  });
}

async function checkVisitReportSetReadsBackConfirmation() {
  await withReportMaker(async h => {
    for (const outcome of ["draft", "confirmed", "edited"]) {
      h.drafts = {};
      h.posts.length = 0;
      h.status = [setRow()];
      const box = run("visitReportResults")(3, madeAnswer({record_id: 70}).record.results,
        h.materials.recipients, () => {}, h.materials.visit, () => {}).node;
      document.body.append(box);
      button(box, "書面を開く").onclick();
      await settle();
      const editor = box.querySelector(".document-editor");
      const input = named(editor, "observed");
      h.write = () => {
        if (outcome !== "draft") {
          h.drafts[16] = {version: 3, confirmed_version: 1, status: "confirmed"};
          h.status = [setRow({...h.drafts[16], digest: "合成1", message: ""})];
        }
        throw Object.assign(new Error("合成の応答不明"), {code: "outcome_unknown"});
      };
      await button(box, "確定前に確認（1通）").onclick();
      assert.equal(run("hasEditors")(box), false);
      if (outcome === "edited") {
        input.value = "合成の追記";
        input.dispatchEvent({type: "input", bubbles: true});
      }
      await button(box.querySelector(".visit-report-set"), "画面を更新する").onclick();
      await settle();
      assert.deepEqual(h.posts.map(([op, body]) => [op, body.id]), [["document.confirm", 16]]);
      if (outcome === "draft") {
        assert.equal(named(editor, "observed"), input);
        assert.ok(button(box, "確定前に確認（1通）"));
      } else if (outcome === "edited") {
        assert.match(content(editor), /書面は確定済みです/);
        assert.equal(named(editor, "observed").value, "合成の追記");
        assert.ok(run("hasEditors")(editor));
        await button(editor, "確定内容と照合").onclick();
        await settle();
        assert.match(content(editor), /確定内容との照合[\s\S]*入力を残す[\s\S]*合成の追記/);
        assert.deepEqual(h.posts.map(([op, body]) => [op, body.id]), [["document.confirm", 16]], "the batch comparison writes nothing");
      } else {
        assert.match(content(editor), /確定 第1版/);
        assert.equal(button(editor, "変更を保存"), null);
      }
      box.remove();
    }
  });
}

async function checkVisitReportSetRechecksEachDraft() {
  await withReportMaker(async h => {
    h.status = [setRow(), setRow({document_id: 15, recipient_kind: "caremanager", organization_id: 6})];
    const box = run("visitReportResults")(3, madeAnswer({record_id: 70}).record.results,
      h.materials.recipients, () => {}, h.materials.visit, () => {}).node;
    document.body.append(box);
    const paper = findAll(box, node => node.className === "visit-report-result")[1];
    button(paper, "書面を開く").onclick();
    await settle();
    const input = named(paper, "observed");
    h.write = (op, body) => {
      input.value = "合成の後からの変更";
      input.dispatchEvent({type: "input", bubbles: true});
      return {record: {document_id: body.id, status: "confirmed"}};
    };
    await button(box, "確定前に確認（2通）").onclick();
    assert.deepEqual(h.posts.map(([, body]) => body.id), [16]);
    assert.match(content(box), /未保存の入力があるため、確定していません/);
    assert.equal(named(paper, "observed").value, "合成の後からの変更");
    box.remove();
  });
}

async function checkVisitReportSetLatestHeadingAndNotes() {
  await withReportMaker(async h => {
    h.status = [setRow()];
    const box = await reportSet();
    const confirm = button(box, "確定前に確認（1通）");
    h.drafts[16] = {digest: "合成の変更後の照合値", header: {patient: {name: "合成 変更後"}, recipient: null}};
    await box.refresh();
    assert.equal(button(box, "確定前に確認（1通）"), confirm);
    const base = sandbox.api;
    sandbox.api = async (path, params) => path === "hc/document-review" ?
      {digest: "a".repeat(64), issues: [], notices: ["合成の照合の注意"], unread_dates: 2} : base(path, params);
    h.write = (op, body) => ({record: {document_id: body.id, status: "confirmed"}});
    await confirm.onclick();
    assert.equal(h.posts[0][1].expected_digest, h.drafts[16].digest);
    const [notes, paper] = h.reviews[0].controls;
    assert.match(content(notes), /合成の照合の注意[\s\S]*読み取れなかった日付が2件/);
    assert.match(content(paper), /合成 変更後/);
    box.remove();
  });
}

async function checkVisitReportSetPermissions() {
  await withReportMaker(async h => {
    h.status = [setRow()];
    const box = await reportSet();
    const make = await maker(h);
    const form = reportForm(make);
    assert.ok(box.classList.contains("actor-restricted"));
    assert.ok(button(box, "確定前に確認（1通）"));
    h.review = () => {run('hc.meta.write_level = "clinical_draft"'); return true;};
    await button(box, "確定前に確認（1通）").onclick();
    assert.equal(h.posts.length, 0, "a confirmation cannot outrun a permission change during review");
    assert.match(content(box), /操作を止めました/);
    run('hc.meta.write_level = "clinical_confirm"');
    run("hc.actor = 2");
    await box.refreshActor();
    form.refreshActor();
    assert.equal(named(form, "key_message").readOnly, true);
    assert.equal(button(box, "確定前に確認（1通）"), null);
    assert.match(content(box), /確定は薬剤師/);
    run('hc.actor = 1; hc.meta.write_level = "clinical_draft"');
    await box.refreshActor();
    assert.equal(button(box, "確定前に確認（1通）"), null);
    assert.match(content(box), /この起動方法では確定できません/);
    run('hc.meta.write_level = "nonclinical_write"');
    const limited = await maker(h);
    assert.equal(button(limited, "下書きを作る"), null);
    assert.match(content(limited), /この起動方法では下書きを作れません/);
    limited.remove();
    make.remove();
    box.remove();
  });
}

async function checkVisitReportSetLegacyOnly() {
  await withReportMaker(async h => {
    h.status = [setRow({document_id: null, report_id: 16, organization_id: null, contact_id: null, recipient: ""}),
      setRow({patient_id: 8, report_id: 16})];
    const box = await reportSet();
    const previous = sandbox.openRegisterSearchHit;
    try {
      let target;
      sandbox.openRegisterSearchHit = (item, section) => {target = [item.source, item.patient_id, item.report_id, item.document_id, section];};
      assert.equal(box.hidden, false);
      assert.equal(box.querySelectorAll(".visit-report-set-row").length, 1);
      const [, query] = h.reads.find(([path]) => path === "hc/pharmacy/report-status");
      assert.deepEqual([query.patient_id, query.visit_id], [3, 40]);
      assert.match(content(box), /主治医　宛先の名称未入力　旧い様式 ・ 報告 16/);
      assert.doesNotMatch(content(box), /null/);
      assert.equal(button(box, "報告を開く").getAttribute("aria-label"), "報告 16 を開く");
      await button(box, "報告を開く").onclick();
      assert.deepEqual(target, ["reports", 3, 16, undefined, "reports"]);
      assert.equal(box.querySelector(".visit-report-set-tools").childElementCount, 0);
      assert.deepEqual([h.reviews.length, h.posts.length], [0, 0]);
    } finally {
      sandbox.openRegisterSearchHit = previous;
      box.remove();
    }
  });
}

async function checkVisitReportRecordLink() {
  await withReportMaker(async h => {
    const hc = run("hc"), before = {mode: hc.mode, page: hc.page, patientIdentity: hc.patientIdentity};
    const oldFocus = document.activeElement;
    const data = {...h.records[0], version: 2, visit_kind: "pharmacy_home", visit_status: "done",
      patient_specific: "合成の確認内容", updated_at: 123};
    Object.assign(hc, {mode: "patients", patientIdentity: {patient_id: 3}});
    hc.meta.documents = {"pharmacy.visit_report": [1]};
    const original = {patientDocuments: sandbox.patientDocuments, visitReportSet: sandbox.visitReportSet,
      pharmacyChartCopy: sandbox.pharmacyChartCopy};
    const visits = [];
    sandbox.visitReportSet = ({patientId, visitId}) => {
      visits.push([patientId, visitId]);
      return document.createElement("section");
    };
    sandbox.patientDocuments = () => ({node: document.createElement("section")});
    sandbox.pharmacyChartCopy = () => document.createElement("section");
    try {
      const selection = {patient: 3, visit: 40, created: 125, current: () => true};
      for (const [state, workTarget, found = true] of [
        ["confirmed"], ["draft"], ["confirmed", selection],
        ["confirmed", {...selection, created: 126}, false], ["confirmed", {...selection, visit: 41}, false],
      ]) {
        const entry = run("pharmacyRecordEntry")({...data, status: state, visit_created_at: 125}, {}, () => {});
        const card = run("registerCard")("訪問の記録", [entry], Promise.resolve());
        card.dataset.registerSection = "records";
        hc.page = run("el")("div", null, "hc-register", card);
        document.body.append(hc.page);
        run("openRegisterSearchHit")({source: "records", patient_id: 3, record_id: 70}, "records",
          {caption: "この訪問の記録", workTarget});
        const options = h.screens.at(-1)[2];
        assert.equal(options.section, "records");
        card.querySelector("h3").focus();
        await options.onShown("edit");
        assert.equal(Boolean(entry.open), found);
        assert.match(content(card), found ? /この訪問の記録/ : /現在の一覧で確認できませんでした/);
        await entry.ontoggle();
        assert.deepEqual(visits.splice(0), [], "the record does not open a second report editor");
        const go = button(entry, "報告書を開く");
        if (found && state === "confirmed") {
          go.click();
          const route = h.screens.at(-1)[2];
          assert.deepEqual([route.patient, route.section, route.workTarget.visit, route.workTarget.created],
            [3, "reports", 40, 125]);
        } else assert.equal(go, null);
        hc.page.remove();
      }
      assert.equal(h.posts.length, 0);
    } finally {
      if (hc.page !== before.page) hc.page?.remove();
      Object.assign(sandbox, original);
      Object.assign(hc, before);
      oldFocus?.focus();
    }
  });
}

async function checkReportCopyScopeChange() {
  for (const action of ["read", "write", "retained", "switch"]) {
    await withReportMaker(async h => {
      const header = {patient: {name: "合成 花子"}, recipient: {organization: "合成 診療所"}};
      const state = {patient_id: 3, document_id: 16, version: 2, confirmed_version: 2, digest: "合成の版2",
        actor: 1, recipient: header.recipient, token: "合成の判断", revision: "履歴1", current: null, marks: []};
      const api = sandbox.api, denied = [];
      h.drafts[16] = {...visitFirstPaper(16), status: "confirmed", confirmed_version: 2, header, digest: state.digest};
      let reads = 0;
      sandbox.api = async (route, params) => {
        if (route !== "hc/pharmacy/report-copy") return api(route, params);
        if (!reads++ && action !== "write") {
          if (action === "switch") run("hc.actor = 2");
          else run("++scopeRequest");
          if (action !== "retained") return {record: {...state, version: 3}};
        }
        return {record: state};
      };
      const box = run("documentEditor")(16, {patientId: 3, onDenied: error => denied.push(error.code)});
      document.body.append(box);
      try {
        await settle();
        const panel = box.querySelector(".report-copy");
        const paper = () => box.querySelector(".live-paper-sheet")?.querySelector(".care-paper");
        assert.ok(paper());
        panel.open = true;
        await panel.ontoggle();
        if (action === "write") {
          h.review = () => true;
          h.write = async () => {run("++scopeRequest"); throw {code: "project_not_allowed"};};
          await button(panel, "薬歴へ写したことを記録").onclick();
          assert.deepEqual(denied, ["project_not_allowed"]);
          assert.doesNotMatch(content(box), /合成 診療所|合成の経過/);
        } else if (action === "read") {
          assert.equal(Boolean(paper()), false, "a confirmed revision changed during a cancelled switch");
          assert.match(content(panel), /報告書の版が変わりました/);
        } else if (action === "retained") {
          assert.ok(paper());
          assert.equal(button(panel, "薬歴へ写したことを記録"), null);
          await button(panel, "もう一度読み込む").onclick();
          await settle();
          assert.ok(button(panel, "薬歴へ写したことを記録"));
        } else {
          assert.deepEqual(denied, []);
          assert.doesNotMatch(content(panel), /報告書の版が変わりました/);
        }
        assert.equal(h.posts.length, Number(action === "write"));
      } finally {box.remove(); sandbox.api = api;}
    });
  }
}

async function checkReportCopyHistory() {
  await withReportMaker(async h => {
    const header = {patient: {name: "合成 花子"}, recipient: {organization: "合成 診療所"}};
    h.drafts[16] = {status: "confirmed", confirmed_version: 2, header, digest: "合成の版2"};
    let state = {patient_id: 3, document_id: 16, version: 2, confirmed_version: 2, digest: "合成の版2",
      actor: 1, recipient: header.recipient, token: "新しい判断", revision: "履歴1", current: null,
      marks: [{copy_id: 8, confirmed_version: 1, actor_staff_id: 2, created_at: 123, reverses: null}]};
    let reads = 0;
    const previous = sandbox.api;
    sandbox.api = async (route, params) => {
      if (route !== "hc/pharmacy/report-copy") return previous(route, params);
      reads++;
      assert.equal(params.id, 16);
      return {record: structuredClone(state)};
    };
    const box = run("documentEditor")(16, {patientId: 3});
    document.body.append(box);
    await settle();
    assert.equal(reads, 0);
    const panel = box.querySelector(".report-copy");
    const open = async () => {panel.open = true; await panel.ontoggle(); await settle();};
    const mark = () => button(panel, "薬歴へ写したことを記録");
    try {
      await open();
      assert.match(content(panel), /第2版の転記記録は見つかりません/);
      assert.equal(button(panel, "第1版の記録 8 を打ち消す"), null);
      h.review = () => false;
      await mark().onclick();
      assert.equal(h.posts.length, 0);
      assert.match(JSON.stringify(h.reviews.at(-1).fields), /合成 診療所.*第2版/);
      assert.match(content(h.reviews.at(-1).controls[0]), /文書 16・確定 第2版/);
      h.review = () => true;
      h.write = (op, body) => {
        state = {...state, revision: "履歴2", current: 9, token: null, marks: [
          {copy_id: 9, actor_staff_id: 1, confirmed_version: 2, created_at: 124, reverses: null}, ...state.marks]};
        throw Object.assign(new Error("成否不明"), {code: "outcome_unknown"});
      };
      const save = mark();
      await save.onclick();
      await save.onclick();
      assert.deepEqual(h.posts, [["pharmacy/report-copy.mark", {id: 16, confirmed_version: 2, expected_version: 2,
        expected_digest: "合成の版2", expected_revision: "履歴1", token: "新しい判断"}]]);
      await button(panel, "画面を更新する").onclick();
      await settle();
      assert.equal(mark(), null);
      assert.match(content(panel), /第2版の転記記録があります/);
      const undo = button(panel, "第2版の記録 9 を打ち消す");
      assert.ok(undo);
      h.review = () => {run("hc.actor = 2"); return true;};
      await undo.onclick();
      assert.equal(h.posts.length, 1);
      run("hc.actor = 1");
      panel.open = false;
      panel.ontoggle();
      state = {...state, current: null, token: null, marks: []};
      await open();
      assert.equal(mark(), null);
      assert.match(content(panel), /宛先と元の記録を確認/);
      panel.open = false;
      panel.ontoggle();
      state = {...state, document_id: 15};
      await open();
      assert.match(content(panel), /文書を開き直してください/);
      assert.equal(mark(), null);
    } finally {box.remove();}
  });
}

async function checkVisitReportPeriodReview() {
  await withReportMaker(async h => {
    const notice = {state: "since_previous", previous_done_on: "2026-06-05", previous_visit_on: "2026-05-27",
      visit_on: "2026-06-10", issued_on: {"21": "2026-06-01"}, prescription_ids: [21]};
    h.materials.prescriptions = {...h.materials.prescriptions, ...notice};
    const before = await maker(h);
    assert.match(content(before), /直前の実施日は 2026-06-05.*2026-05-27 の翌日から 2026-06-10/);
    before.remove();
    h.status = [setRow(), setRow({document_id: 15, recipient_kind: "caremanager", recipient: "合成 居宅", organization_id: 6})];
    for (const row of h.status) {
      h.drafts[row.document_id] = {header: {patient: {name: "合成 花子"}, recipient: {organization: row.recipient},
        drafter: {confirmation_notice: notice}}, digest: "合成の照合値" + row.document_id,
      values: {prescription_excluded: row.document_id === 16 ? ["21"] : []}};
    }
    h.write = (op, body) => ({record: {document_id: body.id, status: "confirmed"}});
    h.review = () => false;
    const box = await reportSet();
    await button(box, "確定前に確認（2通）").onclick();
    await settle();
    assert.equal(h.posts.length, 0);
    const checks = h.reviews.at(-1).controls.filter(node => node.className === "document-check");
    assert.equal(checks.length, 2);
    assert.match(content(checks[0]), /合成 診療所.*文書 16[\s\S]*載せない処方　2026-06-01（処方 21）/);
    assert.match(content(checks[1]), /合成 居宅.*文書 15[\s\S]*載せない処方　なし/);
    for (const check of checks) {
      const input = check.querySelector("input");
      assert.equal(input.required, true);
      assert.ok(!input.checked);
    }
    h.review = ({controls}) => {
      for (const node of controls) if (node.className === "document-check") node.querySelector("input").checked = true;
      return true;
    };
    await button(box, "確定前に確認（2通）").onclick();
    await settle();
    assert.deepEqual(h.posts.map(([, body]) => [body.id, body.expected_notice]),
      [[16, "合成の照合値16"], [15, "合成の照合値15"]]);
    box.remove();
  });
}

// Each recipient's stage, version and stop reasons in one row; one review shows both papers and one press confirms
// them in order. A refusal keeps the confirmed one and names its reason; a lost answer stops the rest and asks for a
// re-read; a clerk is told that a pharmacist confirms.
async function checkVisitReportSetConfirmsInOrder() {
  await withReportMaker(async h => {
    h.status = [setRow(), setRow({document_id: 15, recipient_kind: "caremanager", recipient: "合成 居宅", organization_id: 6}),
      setRow({document_id: null, report_id: 31, recipient: "合成 診療所"}), setRow({visit_id: 41, document_id: 99})];
    let changes = 0;
    const box = await reportSet(() => changes++);
    const text = content(box);
    assert.match(text, /主治医　合成 診療所\s+下書き ・ 未確定 ・ 文書 16/);
    assert.match(text, /ケアマネジャー　合成 居宅\s+下書き ・ 未確定 ・ 文書 15/);
    assert.match(text, /主治医　合成 診療所　旧い様式/);
    assert.doesNotMatch(text, /文書 99/, "another visit's report is not listed");
    h.write = (op, body) => {
      if (body.id === 15) throw Object.assign(new Error("競合"), {code: "version_conflict"});
      return {record: {document_id: body.id, status: "confirmed"}};
    };
    // The check of the drafts cannot be read: nothing is asked and nothing is confirmed.
    h.checkFails = true;
    await button(box, "確定前に確認（2通）").onclick();
    await settle();
    assert.deepEqual([h.reviews.length, h.posts.length], [0, 0]);
    assert.match(content(box), /下書きの照合結果を読み込めませんでした。確定していません。/);
    h.checkFails = false;
    h.issues = {16: [{kind: "amount", item: "observed", found: "合成の10mg", against: "合成の5mg", start: 0, end: 7}]};
    await button(box, "確定前に確認（2通）").onclick();
    await settle();
    const {controls, fields} = h.reviews.at(-1);
    assert.ok(h.posts.every(([, body]) => !("expected_notice" in body)));
    assert.equal(controls.length, 3, "both papers are read before the one press, and what the check found");
    assert.match(content(controls[0]), /文書 16：照合の指摘 1件[\s\S]*合成の10mg[\s\S]*合成の5mg/);
    assert.match(JSON.stringify(fields), /文書 16 ・ 照合の指摘 1件/);
    assert.doesNotMatch(JSON.stringify(fields[1]), /照合の指摘/);
    assert.deepEqual(h.posts.map(([op, body]) => [op, body.id, body.expected_version, body.expected_digest]),
      [["document.confirm", 16, 2, "合成の照合値"], ["document.confirm", 15, 2, "合成の照合値"]]);
    assert.match(content(box), /文書 16：確定しました[\s\S]*文書 15：できませんでした（/);
    assert.match(content(box), /2通中1通の確定が完了しました。残り1通の理由を確認してください。/);
    assert.notEqual(box.querySelector(".visit-report-run").dataset.tone, "done");
    assert.equal(changes, 1);

    // A lost answer: the first may or may not be confirmed, the second is not sent.
    h.write = () => {throw Object.assign(new Error("不明"), {code: "outcome_unknown"});};
    await button(box, "確定前に確認（2通）").onclick();
    await settle();
    assert.equal(h.posts.length, 3);
    assert.match(content(box), /文書 16：確定の結果を確認できません[\s\S]*文書 15：確定の操作はまだ行っていません/);
    assert.doesNotMatch(content(box), /確定が完了しました/);
    assert.ok(button(box, "画面を更新する"));
    await button(box, "画面を更新する").onclick();
    h.write = () => {throw Object.assign(new Error("競合"), {code: "version_conflict"});};
    await button(box, "確定前に確認（2通）").onclick();
    await settle();
    assert.match(content(box), /2通の確定ができませんでした。宛先ごとの理由を確認してください。/);
    assert.notEqual(box.querySelector(".visit-report-run").dataset.tone, "done");
    box.remove();

    // A draft with a stop reason is not offered, and a clerk is told who confirms.
    h.drafts = {15: {missing: ["observed"]}};
    const stopped = await reportSet();
    assert.match(content(stopped), /未記入の必須項目が1か所あります。/);
    assert.ok(button(stopped, "確定前に確認（1通）"));
    stopped.remove();
    run("hc.actor = 2");
    const clerk = await reportSet();
    assert.match(content(clerk), /確定は薬剤師が行います。/);
    assert.equal(find(clerk, node => node.tagName === "button" && /確定前に確認/.test(node.textContent)), null);
    clerk.remove();
  });
}

// The stages follow an operation on one document beside the set. The tools are drawn again only when a document moved,
// so the button just pressed keeps the focus, and a provision being typed is not read over.
async function checkVisitReportSetFollowsOneDocument() {
  await withReportMaker(async h => {
    h.status = [setRow()];
    const box = await reportSet();
    const statusReads = () => h.reads.filter(([path]) => path === "hc/pharmacy/report-status").length;
    assert.equal(statusReads(), 1);
    h.status = [setRow({status: "confirmed", version: 3, confirmed_version: 1, digest: "合成1", state: "unrecorded", message: ""})];
    box.follow();
    await settle();
    assert.equal(statusReads(), 2);
    assert.match(content(box), /確定済み ・ 確定 第1版/);
    const print = button(box, "確定した1件をまとめて印刷");
    assert.ok(print);
    h.status = [{...h.status[0], output_version: 1, state: "output"}];
    box.follow();
    await settle();
    assert.match(content(box), /出力した ・ 確定 第1版/);
    assert.equal(button(box, "確定した1件をまとめて印刷"), print, "nothing moved, so the button stays");
    // A refused print turns its button off. Reading again gives it back even when no document moved.
    await print.onclick();
    await settle();
    await button(box, "画面を更新する").onclick();
    await settle();
    const again = button(box, "確定した1件をまとめて印刷");
    assert.ok(again && again !== print);

    const sheet = find(box, node => node.className === "document-provision-sheet");
    sheet.open = true;
    await sheet.ontoggle();
    await settle();
    const date = find(sheet, node => node.name === "provided_on");
    date.value = "2026-06-09";
    date.dispatchEvent({type: "input", bubbles: true});
    assert.ok(run("hasEditors")(box));
    const before = statusReads();
    box.follow();
    await settle();
    assert.equal(statusReads(), before);
    assert.equal(date.value, "2026-06-09");
    box.remove();
  });
}

async function checkVisitReportSetPendingPrint() {
  for (const change of ["provision", "unknown", "edition", "permission"]) await withReportMaker(async h => {
    const confirmed = {status: "confirmed", version: 3, confirmed_version: 1, message: ""};
    h.status = [setRow({...confirmed, digest: "合成1"}), setRow({...confirmed, digest: "合成2", document_id: 15,
      recipient_kind: "caremanager", recipient: "合成 居宅", organization_id: 6})];
    for (const row of h.status) h.drafts[row.document_id] = {...row, ...reportSubject(row.document_id),
      header: {recipient: {organization: row.recipient}}};
    const version = id => confirmedVersion(h.drafts[id]);
    const read = sandbox.api, preview = sandbox.showPrintPreview, sheets = [];
    sandbox.api = async (path, params) => {
      if (path === "hc/document-version") return {record: version(params.id)};
      if (path === "hc/document-review" && params.bundle) return {digests: ["a".repeat(64), "a".repeat(64)]};
      return read(path, params);
    };
    sandbox.showPrintPreview = (title, trigger, ...papers) => {
      const sheet = document.createElement("section");
      sheet.requirePrintCheck = check => {sheet.check = check;};
      sheets.push({sheet, trigger, papers});
      return sheet;
    };
    let release;
    const wait = new Promise(done => {release = done;});
    h.write = async (op, body) => {
      if (op === "document.provided") {
        h.status[0].provided_on = body.values.provided_on;
        return {record: {document_id: body.id, confirmed_version: body.confirmed_version}};
      }
      if (h.posts.length === 1) await wait;
      if (change === "unknown") throw Object.assign(new Error("合成の応答不明"), {code: "outcome_unknown"});
      return {records: body.documents.map(({id}) => ({...version(id), output_id: id}))};
    };
    const results = madeAnswer({record_id: 70}).record.results.map(row => ({...row, state: "kept", status: "confirmed"}));
    const box = run("visitReportResults")(3, results, h.materials.recipients, () => {}, h.materials.visit, () => {}).node;
    document.body.append(box);
    const set = box.querySelector(".visit-report-set"), print = () => button(set, "確定した2件をまとめて印刷");
    try {
      button(box, "書面を開く").onclick();
      await settle();
      const trigger = print(), recording = trigger.onclick();
      await settle();
      assert.deepEqual(h.posts.map(([op]) => op), ["document.output-bundle"]);
      if (change === "provision") {
        const form = box.querySelector(".document-editor").querySelector(".document-provision-form");
        form.closest("details").open = true;
        named(form, "method").value = "hand";
        await form.onsubmit({preventDefault() {}});
        await settle();
        assert.match(content(set), /提供した（/);
        assert.equal(print(), trigger);
        assert.match(content(set), /出力を記録しています/);
        await print().onclick();
      } else if (change === "unknown") {
        // The other report's provision arrives after the output lost its response.
        release();
        await recording;
        const recover = button(set, "画面を更新する");
        assert.ok(recover);
        h.status[0].provided_on = "2026-06-18";
        await set.refresh();
        assert.match(content(set), /提供した（/);
        assert.ok(set.contains(recover));
        await print().onclick();
        assert.equal(h.posts.length, 1);
        await recover.onclick();
        await settle();
        assert.notEqual(print(), trigger);
        assert.ok(!set.contains(recover));
      } else if (change === "edition") {
        Object.assign(h.status[1], {version: 5, confirmed_version: 2, digest: "合成の新版"});
        await set.refresh();
      } else run('hc.meta.write_level = "read_only"');
      release();
      await recording;
      assert.equal(h.posts.filter(([op]) => op === "document.output-bundle").length, 1);
      assert.equal(sheets.length, change === "provision" ? 1 : 0, change);
      if (change === "provision") {
        const [{sheet, trigger: owner, papers}] = sheets;
        assert.equal(owner, trigger);
        assert.equal(papers.length, 2);
        assert.equal(await sheet.check(), true);
        sheet.dispatchEvent({type: "close"});
        await settle();
        assert.notEqual(print(), trigger);
        assert.deepEqual(h.posts.map(([op]) => op), ["document.output-bundle", "document.provided"]);
      }
    } finally {
      release();
      sandbox.showPrintPreview = preview;
      box.remove();
    }
  });
}

async function checkVisitReportSetKeepsEachProvision() {
  await withReportMaker(async h => {
    const confirmed = {status: "confirmed", version: 3, confirmed_version: 1, digest: "合成1", message: ""};
    const doctor = setRow(confirmed);
    const manager = setRow({document_id: 15, recipient_kind: "caremanager", recipient: "合成 居宅", organization_id: 6});
    h.status = [doctor, manager];
    const box = await reportSet();
    const sheet = box.querySelector(".document-provision-sheet");
    sheet.open = true;
    await sheet.ontoggle();
    const field = (name, index) => [...box.querySelectorAll(`[name="${name}"]`)][index];
    const enter = (name, index, value) => {
      const input = field(name, index);
      input.value = value;
      input.dispatchEvent({type: "input", bubbles: true});
    };
    enter("method", 0, "hand");
    enter("provided_on", 0, "2026-06-09");
    h.write = (op, body) => {
      assert.equal(op, "document.confirm");
      Object.assign(manager, confirmed, {digest: "合成2"});
      h.status.reverse();
      return {record: {document_id: body.id, status: "confirmed"}};
    };
    await button(box, "確定前に確認（1通）").onclick();
    assert.equal(field("method", 0).value, "");
    assert.equal(field("method", 1).value, "hand");
    assert.equal(field("provided_on", 1).value, "2026-06-09");
    assert.ok(run("hasEditors")(box));
    enter("method", 0, "fax");
    h.review = () => {run('hc.meta.write_level = "read_only"'); return true;};
    await sheet.querySelector("form").onsubmit({preventDefault() {}});
    assert.deepEqual(h.posts.map(([op]) => op), ["document.confirm"]);
    assert.equal(field("method", 0).value, "fax");
    assert.equal(field("method", 1).value, "hand");
    h.review = () => true;
    run('hc.meta.write_level = "clinical_confirm"');
    h.write = (op, body) => {
      assert.equal(op, "document.provided");
      if (body.id === 16) throw Object.assign(new Error("合成の競合"), {code: "version_conflict"});
      manager.provided_on = body.values.provided_on;
      return {record: {document_id: body.id, confirmed_version: 1}};
    };
    await sheet.querySelector("form").onsubmit({preventDefault() {}});
    assert.equal(field("provide", 0).checked, false);
    assert.equal(field("method", 0).value, "");
    assert.equal(field("method", 1).value, "hand");
    assert.equal(field("provided_on", 1).value, "2026-06-09");
    h.write = () => {throw Object.assign(new Error("合成の日付拒否"), {code: "provision_before_visit",
      fields: ["provided_on"], provisionTargetDate: "2026-06-10"});};
    await sheet.querySelector("form").onsubmit({preventDefault() {}});
    assert.match(content(sheet), /訪問日は6\/10です。提供日を確認してください。/);
    assert.equal(field("provided_on", 1)["aria-invalid"], "true");
    assert.equal(field("method", 1).value, "hand");
    assert.equal(field("provided_on", 1).value, "2026-06-09");
    assert.ok(run("hasEditors")(box));
    doctor.confirmed_version++;
    await box.refresh();
    assert.equal(field("method", 1).value, "", "a new confirmed version never inherits the earlier input");
    assert.equal(run("hasEditors")(box), false);
    box.remove();
  });
}

async function checkVisitReportSetUpdatesOpenHistory() {
  await withReportMaker(async h => {
    const confirmed = {status: "confirmed", version: 3, confirmed_version: 1, digest: "合成1", message: ""};
    const row = setRow(confirmed);
    h.status = [row];
    h.drafts[16] = {...confirmed, header: {recipient: {organization: row.recipient}}};
    const history = [], base = sandbox.api;
    let holdHistory;
    sandbox.api = async (path, params) => {
      if (path === "hc/document-version") return {record: synthetic({...h.drafts[params.id], document_id: params.id, current: true})};
      const data = await base(path, params);
      if (path === "hc/document-provisions") {
        if (holdHistory) await holdHistory;
        data.provisions = structuredClone(history);
      }
      return data;
    };
    const box = run("visitReportResults")(3, madeAnswer({record_id: 70}).record.results,
      h.materials.recipients, () => {}, h.materials.visit, () => {}).node;
    document.body.append(box);
    try {
      button(box, "書面を開く").onclick();
      await settle();
      const editor = box.querySelector(".document-editor");
      assert.match(content(editor), /提供の記録はまだありません/);
      const note = named(editor, "note");
      note.value = "合成の入力中のメモ";
      note.dispatchEvent({type: "input", bubbles: true});
      const sheet = box.querySelector(".visit-report-set").querySelector(".document-provision-sheet");
      sheet.open = true;
      await sheet.ontoggle();
      named(sheet, "method").value = "fax";
      named(sheet, "provided_on").value = "2026-06-09";
      h.write = (op, body) => {
        assert.equal(op, "document.provided");
        const record = {document_id: body.id, confirmed_version: body.confirmed_version, provision_id: 27 + history.length, ...body.values};
        history.push(record);
        Object.assign(row, {provided_on: record.provided_on, state: "provided"});
        if (history.length === 2) throw Object.assign(new Error("合成の応答不明"), {code: "outcome_unknown"});
        return {record};
      };
      await sheet.querySelector("form").onsubmit({preventDefault() {}});
      await settle();
      assert.equal(history.length, 1);
      assert.match(content(box), /提供した（2026-06-09）/);
      assert.ok(editor.querySelector('[data-provision-id="27"]'), "the open paper follows a batch provision");
      assert.doesNotMatch(content(editor), /提供の記録はまだありません/);
      named(sheet, "provide").checked = true;
      named(sheet, "method").value = "hand";
      await sheet.querySelector("form").onsubmit({preventDefault() {}});
      assert.equal(editor.querySelector('[data-provision-id="28"]'), null);
      await button(box.querySelector(".visit-report-set"), "画面を更新する").onclick();
      await settle();
      assert.ok(editor.querySelector('[data-provision-id="28"]'), "read-back also updates the open history");
      assert.equal(h.posts.length, 2);
      assert.equal(named(editor, "note"), note);
      assert.equal(note.value, "合成の入力中のメモ");
      assert.ok(run("hasEditors")(editor));
      assert.equal(h.reads.filter(([path]) => path === "hc/document").length, 1);
      const hc = run("hc"), reader = {actor: hc.actor, scope: hc.scope, view: hc.view, patient: hc.patient};
      history.push({...history[0], provision_id: 29});
      for (const change of [{actor: 2}, {scope: "mine"}, {view: hc.view + 1}, {patient: 4}]) {
        let finish;
        holdHistory = new Promise(done => {finish = done;});
        const pending = editor.querySelector(".document-provisions").refresh();
        Object.assign(hc, change);
        finish();
        try {await pending;} finally {Object.assign(hc, reader);}
        assert.equal(editor.querySelector('[data-provision-id="29"]'), null, "ignore late history for another reader or screen");
      }
    } finally {box.remove();}
  });
}

async function checkVisitReportSetResumesFollow() {
  await withReportMaker(async h => {
    h.status = [setRow({status: "confirmed", version: 3, confirmed_version: 1, digest: "合成1", message: ""})];
    const box = await reportSet();
    const sheet = box.querySelector(".document-provision-sheet");
    sheet.open = true;
    await sheet.ontoggle();
    const input = named(sheet, "method");
    input.value = "fax";
    input.dispatchEvent({type: "change", bubbles: true});
    h.status[0].provided_on = "2026-06-09";
    box.follow();
    box.follow();
    await settle();
    assert.equal(named(sheet, "provide").checked, true);
    input.value = "";
    input.dispatchEvent({type: "change", bubbles: true});
    await settle();
    assert.equal(h.reads.filter(([path]) => path === "hc/pharmacy/report-status").length, 2);
    assert.equal(named(sheet, "provide").checked, false);
    assert.match(content(box), /提供した（2026-06-09）/);
    box.remove();
  });
}

// 応答が届かなかった宛先だけを結果不明とし、その行から提供の記録を読む。送り直しはしない。
async function checkVisitReportSetShowsUnknownRow() {
  await withReportMaker(async h => {
    const confirmed = {status: "confirmed", version: 3, confirmed_version: 1, output_version: 1, message: ""};
    h.status = [setRow({...confirmed, digest: "合成1", provision_events: 2}),
      setRow({...confirmed, document_id: 15, digest: "合成2", recipient_kind: "caremanager", recipient: "合成 居宅", provision_events: 0})];
    const box = await reportSet(), base = sandbox.api;
    const row = id => box.querySelectorAll(".visit-report-set-row").find(node => node.dataset.documentId === String(id));
    assert.match(content(row(16)), /提供の記録は打ち消し済み ・ 確定 第1版/);
    assert.match(content(row(15)), /出力した ・ 確定 第1版/);
    assert.equal(button(box, "提供の記録を確かめる"), null);
    const sheet = box.querySelector(".document-provision-sheet");
    sheet.open = true;
    await sheet.ontoggle();
    for (const method of sheet.querySelectorAll('[name="method"]')) {
      method.value = "hand";
      method.dispatchEvent({type: "change", bubbles: true});
    }
    h.write = (_op, body) => {
      if (body.id === 16) return {record: {document_id: 16, confirmed_version: 1}};
      throw Object.assign(new Error("合成の不明"), {code: "outcome_unknown"});
    };
    await sheet.querySelector("form").onsubmit({preventDefault() {}});
    assert.doesNotMatch(content(row(16)), /結果不明/, "the recipient that answered is not in doubt");
    assert.match(content(row(15)), /提供の記録は結果不明 ・ 確定 第1版/);
    const open = button(row(15), "提供の記録を確かめる"), reads = [];
    assert.ok(open);
    let provisions = [{document_id: 16, provision_id: 1, method: "hand", provided_on: "2026-06-11", confirmed_version: 1}];
    sandbox.api = async (path, params) => {
      if (path !== "hc/document-provisions") return base(path, params);
      reads.push(params.id);
      return {provisions, methods: {hand: "手渡し"}};
    };
    await open.onclick();
    assert.doesNotMatch(content(row(15)), /2026-06-11/, "another document's answer is refused");
    provisions = [{...provisions[0], document_id: 15, reversed: true}, {document_id: 15, provision_id: 2, method: "hand",
      provided_on: "2026-06-12", confirmed_version: 1}];
    await open.onclick();
    assert.match(content(row(15)), /2026-06-11 ・ 手渡し ・ 確定 第1版 ・ 打ち消し済み/);
    assert.match(content(row(15)), /2026-06-12 ・ 手渡し ・ 確定 第1版/);
    assert.ok(document.activeElement === row(15).querySelector(".visit-report-history"));
    assert.equal(document.activeElement.getAttribute("role"), "group");
    assert.deepEqual(reads, [15, 15]);
    assert.equal(h.posts.length, 2, "reading the history sends nothing again");
    assert.equal(box.querySelector(".visit-report-set-tools").hidden, true, "recording stays closed until the set is read again");
    sandbox.api = base;
    Object.assign(h.status[1], {provided_on: "2026-06-12", provision_events: 3});
    await button(box, "画面を更新する").onclick();
    assert.match(content(row(15)), /提供した（2026-06-12）/);
    assert.equal(button(box, "提供の記録を確かめる"), null);
    // 確定の結果は提供の記録では分からない。語だけを変え、既存の更新で確かめてもらう。
    h.status = [setRow()];
    h.write = () => {throw Object.assign(new Error("合成の不明"), {code: "outcome_unknown"});};
    await box.refresh();
    await button(box, "確定前に確認（1通）").onclick();
    assert.match(content(row(16)), /確定は結果不明/);
    assert.equal(button(box, "提供の記録を確かめる"), null);
    box.remove();
  });
}

// サーバーの案内は打ち消しを区別しない。打ち消し済みの行では、提供の文だけを外して出力の不足は残す。
async function checkVisitReportSetReversedNotices() {
  await withReportMaker(async h => {
    const cases = [
      ["output", 2, "提供の記録が見つかりません", []],
      ["previous_output", 1, "訂正後の版の出力の記録と提供の記録が見つかりません", ["訂正後の版の出力の記録が見つかりません"]],
      ["unrecorded", null, "出力の記録と提供の記録が見つかりません", ["出力の記録が見つかりません"]],
    ];
    for (const [state, output_version, message, kept] of cases) for (const provision_events of [2, 0]) {
      h.status = [setRow({status: "confirmed", version: 5, confirmed_version: 2, digest: "合成1", state, message, output_version, provision_events})];
      const box = await reportSet(), row = box.querySelector(".visit-report-set-row");
      assert.equal(/提供の記録は打ち消し済み/.test(content(row)), provision_events > 0);
      assert.deepEqual(row.querySelectorAll(".hc-caution").map(node => node.textContent), provision_events ? kept : [message]);
      box.remove();
    }
  });
}

async function checkVisitReportSetWaitsForReadBack() {
  await withReportMaker(async h => {
    h.status = [setRow(), setRow({document_id: 15, status: "confirmed", version: 3, confirmed_version: 1,
      digest: "合成2", recipient_kind: "caremanager", recipient: "合成 居宅", message: ""})];
    const box = await reportSet();
    const tools = box.querySelector(".visit-report-set-tools");
    const sheet = tools.querySelector(".document-provision-sheet");
    sheet.open = true;
    await sheet.ontoggle();
    const form = sheet.querySelector("form");
    const method = named(sheet, "method");
    method.value = "hand";
    method.dispatchEvent({type: "change", bubbles: true});
    const submit = () => form.onsubmit({preventDefault() {}});
    const confirm = () => button(tools, "確定前に確認（1通）").onclick();
    h.write = () => {throw Object.assign(new Error("合成の不明"), {code: "outcome_unknown"});};
    await submit();
    assert.equal(tools.hidden, true);
    const base = sandbox.api;
    sandbox.api = async (path, params) => path === "hc/pharmacy/report-status" ? null : base(path, params);
    await button(box, "画面を更新する").onclick();
    assert.equal(tools.hidden, true);
    await submit();
    await confirm();
    assert.equal(h.posts.length, 1);
    sandbox.api = base;
    await button(box, "画面を更新する").onclick();
    assert.equal(tools.hidden, false);
    assert.equal(named(sheet, "method").value, "hand");
    await confirm();
    assert.equal(tools.hidden, true);
    await submit();
    await confirm();
    assert.deepEqual(h.posts.map(([op]) => op), ["document.provided", "document.confirm"]);
    h.status[0] = setRow({status: "confirmed", version: 3, confirmed_version: 1, digest: "合成1", message: ""});
    await button(box, "画面を更新する").onclick();
    assert.equal(tools.hidden, false);
    assert.ok(button(tools, "確定した2件をまとめて印刷"));
    assert.equal(button(tools, "確定前に確認（1通）"), null);
    box.remove();
  });
}

// Confirmed reports print together, and their provision is recorded per recipient with its own method and day: no
// value is carried from one to the other, and an unchosen method stops before anything is sent.
async function checkVisitReportSetRecordsEachProvision() {
  await withReportMaker(async h => {
    h.status = [setRow({status: "confirmed", version: 3, confirmed_version: 1, digest: "合成1", output_version: 1, state: "output", message: ""}),
      setRow({document_id: 15, recipient_kind: "caremanager", recipient: "合成 居宅", organization_id: 6, status: "confirmed",
        version: 3, confirmed_version: 1, digest: "合成2", provided_on: "2026-06-11", state: "provided", message: ""})];
    const box = await reportSet();
    assert.match(content(box), /主治医　合成 診療所\s+出力した ・ 確定 第1版/);
    assert.match(content(box), /ケアマネジャー　合成 居宅\s+提供した（2026-06-11） ・ 確定 第1版/);
    assert.ok(button(box, "確定した2件をまとめて印刷"));
    const sheet = find(box, node => node.className === "document-provision-sheet");
    sheet.open = true;
    await sheet.ontoggle();
    await settle();
    const picks = findAll(sheet, node => node.name === "provide");
    assert.deepEqual(picks.map(input => input.checked), [true, false], "an already provided report starts unchosen");
    picks[1].checked = true;
    const [first, second] = findAll(sheet, node => node.name === "method");
    first.value = "hand";
    const form = find(sheet, node => node.tagName === "form");
    let finish;
    h.write = async (op, body) => {
      if (body.id === 16) await new Promise(resolve => {finish = resolve;});
      return {record: {document_id: body.id, confirmed_version: body.confirmed_version}};
    };
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.posts.length, 0, "each chosen recipient needs its own method");
    second.value = "fax";
    findAll(sheet, node => node.name === "provided_on")[1].value = "2026-06-11";
    const saving = form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.reviews.at(-1).fields.length, 2);
    h.review = () => false;
    await run("leaveEditors")(box, () => assert.fail("left during provision"));
    assert.equal(h.reviews.at(-1).title, "保存結果を確認しています");
    assert.match(JSON.stringify(h.reviews.at(-1).fields), /未送信/);
    finish();
    await saving;
    await settle();
    assert.equal(run("hasEditors")(box), false);
    assert.deepEqual(h.posts.map(([op, body]) => [op, body.id, body.confirmed_version, body.expected_version, body.values.method,
      body.values.provided_on === "2026-06-11"]), [["document.provided", 16, 1, 3, "hand", false],
      ["document.provided", 15, 1, 3, "fax", true]]);
    assert.match(content(box), /合成 診療所：記録しました[\s\S]*合成 居宅：記録しました/);
    assert.match(content(box), /2通の提供記録が完了しました。/);
    assert.equal(box.querySelector(".visit-report-run").dataset.tone, "done");
    box.remove();
  });
}

// A failure names its check and the later ones still run: each check here puts back what it replaced.
const each = check => collected(check.name, check);
async function checkDocumentWorklistVersionReview() {
  await withList(async h => {
    const hc = run("hc"), before = {page: hc.page, mode: hc.mode, patientIdentity: hc.patientIdentity,
      actor: hc.actor, readOnly: hc.readOnly};
    const saved = {setScreen: sandbox.setScreen, hcPost: sandbox.hcPost, api: sandbox.api};
    const focus = document.activeElement, posts = [];
    sandbox.hcPost = async (...a) => {posts.push(a); return {record: {}};};
    const kind = "pharmacy.visit_report";
    Object.assign(hc, {mode: "patients", patient: 3, patientIdentity: {patient_id: 3, name: "合成 患者"}});
    Object.assign(hc.meta, {documents: {[kind]: [1]}, drafters: {[kind]: "訪問報告書"}});
    let docRecord = null, provisionsReply = null, denyDoc = false;
    const baseDoc = () => synthetic({
      document_id: 13, patient_id: 3, visit_id: 41, kind, status: "confirmed",
      version: 5, confirmed_version: 3,
      recipient: {organization_id: 5, contact_id: null, relation: "caremanager"},
      header: {patient: {name: "合成 患者"}, recipient: {organization: "合成 居宅", relation: "caremanager"}},
    });
    const baseApi = saved.api;
    sandbox.api = async (path, params) => {
      h.reads.push(path);
      if (path === "hc/document") {
        if (denyDoc) throw Object.assign(new Error("forbidden"), {status: 403, code: "project_not_allowed"});
        return {record: structuredClone(docRecord)};
      }
      if (path === "hc/document-provisions") {
        return {provisions: structuredClone(provisionsReply), methods: {hand: "手渡し", fax: "FAX"}};
      }
      if (path === "hc/document-version") {
        return {record: {...structuredClone(docRecord), current: true, digest: "a".repeat(64)}};
      }
      return baseApi(path, params);
    };
    const openFromWorklist = async (workTarget, listRowOver = {}) => {
      h.reads.length = 0;
      h.rows[1] = {...h.rows[1], kind, visit_id: 41, document_id: 13,
        recipient: {organization_id: 5, contact_id: null, relation: "caremanager"}, ...listRowOver};
      let opened;
      sandbox.setScreen = (_, opts) => {opened = opts;};
      run("openRegisterSearchHit")({source: "reports", patient_id: 3, document_id: 13}, "reports", {
        caption: "訂正後の提供先を再確認", openDocument: true, workTarget,
      });
      const card = showReportsForSearch(hc, opened);
      await card.registerReady;
      await opened.onShown("edit");
      await settle();
      return card;
    };
    try {
      // 1. Same recipient, version/confirmed_version updated (4/2 -> 5/3): shows "一覧の後に更新",
      //    re-reads latest detail and provisions, never reuses prescription expectedVersion wording, 0 posts.
      docRecord = baseDoc();
      provisionsReply = [{provision_id: 1, document_id: 13, confirmed_version: 2, provided_on: "2026-12-01",
        method: "hand", reversed: false, reverses: null, recipient: docRecord.header.recipient}];
      let card = await openFromWorklist({
        patient: 3, visit: 41, documentKind: kind, organization: 5, contact: null, relation: "caremanager",
        documentVersion: 4, confirmedVersion: 2, documentReviewReason: "訂正後の提供先を再確認",
        back: {screen: "today", changeWork: true, focus: "3/document/13/4/2"},
      }, {version: 5, confirmed_version: 3});
      let txt = content(card);
      assert.match(txt, /一覧の後に更新/);
      assert.match(txt, /第4版[\s\S]*第5版/);
      assert.match(txt, /第2版[\s\S]*第3版/);
      assert.doesNotMatch(txt, /選んだ処方の版を確認できません/);
      assert.ok(h.reads.includes("hc/document") && h.reads.includes("hc/document-provisions"));
      assert.equal(posts.length, 0);
      hc.page.remove();

      // 2. Unconfirmed draft (confirmedVersion: null, record confirmed_version: 0): never treated as edition 0.
      docRecord = {...baseDoc(), status: "draft", version: 2, confirmed_version: 0};
      provisionsReply = [];
      card = await openFromWorklist({
        patient: 3, visit: 41, documentKind: kind, organization: 5, contact: null, relation: "caremanager",
        documentVersion: 2, confirmedVersion: null, documentReviewReason: "文書の処方を再確認",
      }, {status: "draft", version: 2, confirmed_version: 0});
      txt = content(card);
      assert.doesNotMatch(txt, /一覧の後に更新/);
      assert.doesNotMatch(txt, /確定.*第0版|確定版0/);
      hc.page.remove();

      // 3. Recipient mismatch only: rejected by matchesWorkTarget without reading hc/document.
      docRecord = baseDoc();
      card = await openFromWorklist({
        patient: 3, visit: 41, documentKind: kind, organization: 99, contact: null, relation: "caremanager",
        documentVersion: 5, confirmedVersion: 3, documentReviewReason: "提供先の再確認",
      });
      assert.equal(h.reads.includes("hc/document"), false);
      assert.match(content(card), /現在の一覧で確認できませんでした/);
      hc.page.remove();

      // 4. Correcting after confirmation (status: "correcting"): shows "一覧の後に更新" + correction reason + provisions.
      docRecord = {...baseDoc(), status: "correcting", version: 5, confirmed_version: 2, correction_reason: "合成の訂正理由"};
      provisionsReply = [{provision_id: 2, document_id: 13, confirmed_version: 2, provided_on: "2026-12-01",
        method: "hand", reversed: false, reverses: null, recipient: docRecord.header.recipient}];
      card = await openFromWorklist({
        patient: 3, visit: 41, documentKind: kind, organization: 5, contact: null, relation: "caremanager",
        documentVersion: 4, confirmedVersion: 2, documentReviewReason: "提供先の再確認",
      }, {status: "correcting", version: 5, confirmed_version: 2});
      txt = content(card);
      assert.match(txt, /一覧の後に更新/);
      assert.match(txt, /確定後に訂正中/);
      assert.match(txt, /合成の訂正理由/);
      assert.ok(h.reads.includes("hc/document-provisions"));
      hc.page.remove();

      // 5. Same documentVersion/confirmedVersion (4/2), but latest provision was reversed: shows "一覧の後に更新".
      docRecord = {...baseDoc(), status: "confirmed", version: 4, confirmed_version: 2};
      provisionsReply = [
        {provision_id: 4, document_id: 13, confirmed_version: 2, provided_on: "2026-12-02",
          method: "hand", reversed: false, reverses: 3, recipient: docRecord.header.recipient},
        {provision_id: 3, document_id: 13, confirmed_version: 2, provided_on: "2026-12-01",
          method: "hand", reversed: true, reverses: null, recipient: docRecord.header.recipient},
      ];
      card = await openFromWorklist({
        patient: 3, visit: 41, documentKind: kind, organization: 5, contact: null, relation: "caremanager",
        documentVersion: 4, confirmedVersion: 2, documentReviewReason: "提供先の再確認", listedProvidedOn: "2026-12-01",
      }, {status: "confirmed", version: 4, confirmed_version: 2});
      txt = content(card);
      assert.match(txt, /一覧の後に更新/);
      assert.match(txt, /打ち消/);
      assert.equal(posts.length, 0);
      hc.page.remove();

      // 6. Permission change (403 project_not_allowed) fails closed without leaving stale document content.
      denyDoc = true;
      card = await openFromWorklist({
        patient: 3, visit: 41, documentKind: kind, organization: 5, contact: null, relation: "caremanager",
        documentVersion: 4, confirmedVersion: 2, documentReviewReason: "提供先の再確認",
      });
      assert.doesNotMatch(content(card), /一覧の後に更新|合成の訂正理由/);
      assert.equal(posts.length, 0);
      denyDoc = false;
      hc.page.remove();
    } finally {
      if (hc.page !== before.page) hc.page?.remove();
      Object.assign(hc, before);
      Object.assign(sandbox, saved);
      document.activeElement = focus;
    }
  });
}

// 一覧の応答の形から実際のクリックで得た行き先を文書画面へ渡し、一覧の後に起きた変化だけを変化と伝える。
async function checkDocumentWorklistReviewClaims() {
  await withList(async h => {
    const hc = run("hc"), before = {...hc}, focus = document.activeElement;
    const saved = {setScreen: sandbox.setScreen, hcPost: sandbox.hcPost, api: sandbox.api,
      openRegisterSearchHit: sandbox.openRegisterSearchHit, AbortController: sandbox.AbortController};
    const openHit = sandbox.openRegisterSearchHit, posts = [], kind = "pharmacy.visit_report", day = "2026-12-23";
    const office = {organization_id: 5, contact_id: null, relation: "caremanager"};
    let record, provisions, listed;
    const paper = over => synthetic({document_id: 13, patient_id: 3, visit_id: 41, kind, status: "confirmed", version: 4,
      confirmed_version: 2, recipient: office,
      header: {patient: {name: "合成 患者"}, recipient: {organization: "合成 居宅", relation: "caremanager"}}, ...over});
    // サーバーは登録した順に返し、打ち消しは元の行を指す別の行で残る。
    const given = (id, edition, on, over = {}) => ({provision_id: id, document_id: 13, confirmed_version: edition,
      provided_on: on, method: "hand", reversed: false, reverses: null, recipient: office, ...over});
    const undone = (id, edition, on) => [given(id, edition, on, {reversed: true}), given(id + 1, edition, on, {reverses: id})];
    const baseApi = saved.api;
    sandbox.hcPost = async (...args) => {posts.push(args); return {record: {}};};
    sandbox.api = async (path, params) => {
      if (path === "hc/pharmacy/change-worklist") return {items: [listed], patients: 1, total: 1, date: day, visits: 1};
      if (path === "hc/pharmacy/hearing-reuse") return {patient_id: 3, visit: {visit_id: 41, version: 1}, items: [listed]};
      if (path === "hc/document") return {record: structuredClone(record)};
      if (path === "hc/document-provisions") return {provisions: structuredClone(provisions), methods: {hand: "手渡し"}};
      if (path === "hc/document-version") return {record: {...structuredClone(record), current: true, digest: "a".repeat(64)}};
      return baseApi(path, params);
    };
    const target = async click => {
      let hit;
      sandbox.openRegisterSearchHit = (...args) => {hit = args;};
      try {await click();} finally {sandbox.openRegisterSearchHit = openHit;}
      assert.ok(hit, "一覧から文書を開く");
      return hit;
    };
    const sources = {
      today: row => target(async () => {
        listed = {patient_id: 3, patient: "合成 患者", kind: "document", id: 13, visit_id: 41, document_kind: kind,
          organization: 5, contact: null, relation: "caremanager", recipient: "合成 居宅", staff_id: null, staff: "", due: "", time: "", ...row};
        const host = sandbox.el("main"), stop = new AbortController(), kept = {...hc};
        sandbox.AbortController = AbortController;
        Object.assign(hc, {page: host, mode: "today", patient: null, todayPlaces: new Map(), readOnly: false, enabled: true, resident: true,
          staff: [{staff_id: 1, active: true, name: "合成 甲", qualifications: ["pharmacy.pharmacist"]}],
          meta: {...hc.meta, write_level: "clinical_confirm", modules: [{name: "pharmacy"}]}});
        document.body.append(host);
        try {
          const panel = sandbox.todayChangeWork(stop.signal, null, null, sandbox.todayBoardPlace);
          host.append(panel.box);
          await panel.load(day);
          button(host, "文書を開く").onclick();
        } finally {
          stop.abort();
          host.remove();
          Object.assign(hc, kept);
          sandbox.AbortController = saved.AbortController;
        }
      }),
      hearing: row => target(async () => {
        listed = {patient_id: 3, automatic: true, target_id: 13, document_id: 13, purpose: "care_manager", recipient: "合成 居宅",
          recipient_organization_id: 5, recipient_contact_id: null, recipient_relation: "caremanager", label: "相談の事項",
          sources: [{source_kind: "record", source_id: 7, source_version: 2, fact_id: 3, fact_version: 1, visit_id: 41,
            visit_date: "2026-12-01", start: 4, end: 10, restricted: true}],
          reasons: ["この宛先への共有許可を確認できません。"], premises: [], prescriptions: [], ...row};
        const view = sandbox.hearingImpacts(3, {visit: 41, version: 1}, () => true);
        document.body.append(view);
        try {
          view.open = true;
          await view.ontoggle();
          button(view, row.confirmed_version ? "報告書の版と訂正履歴を確認" : "下書きを確認").onclick();
        } finally {view.remove();}
      }),
      outputs: row => target(async () => sandbox.reportDocumentLink({patient_id: 3, visit_id: 41, document_id: 13, organization_id: 5,
        contact_id: null, recipient_kind: "caremanager", ...row}).onclick()),
    };
    const banner = async (source, row, over, rows) => {
      record = paper(over);
      provisions = rows;
      const hit = await sources[source](row);
      h.rows[1] = {...h.rows[1], kind, visit_id: 41, document_id: 13, recipient: office, status: record.status,
        version: record.version, confirmed_version: record.confirmed_version};
      let opened;
      sandbox.setScreen = (_, options) => {opened = options;};
      openHit(...hit);
      const card = showReportsForSearch(hc, opened);
      await card.registerReady;
      await opened.onShown("edit");
      await settle();
      const editor = card.querySelector(".document-editor");
      assert.ok(editor, "対象の文書が開く");
      if (["confirmed", "correcting"].includes(record.status)) assert.match(content(editor), /提供の記録/);
      const text = content(editor.querySelector(".document-worklist-updated") || sandbox.el("div"));
      hc.page.remove();
      return text;
    };
    const draft = {status: "correcting", version: 5, confirmed_version: 2, correction_reason: "合成の訂正理由"};
    // [名前, 一覧, 一覧の行, 現在の文書, 現在の提供の記録]。どれも一覧の後に何も起きていない。
    const unchanged = [
      ["A 提供済みの文書", "today", {version: 4, edition: 2, label: "提供先の再確認"}, {}, [given(1, 2, "2026-12-01")]],
      ["B 訂正中の文書", "today", {version: 5, edition: null, label: "文書の処方を再確認"}, draft, [given(1, 2, "2026-12-01")]],
      ["C 影響一覧の旧版", "hearing", {version: 4, confirmed_version: 1, latest: 2, provided_on: "2026-12-01"}, {},
        [given(1, 1, "2026-12-01"), given(2, 2, "2026-12-10")]],
      ["C 影響一覧の訂正中の下書き", "hearing", {version: 5, confirmed_version: null, latest: 2, provided_on: null}, draft,
        [given(1, 2, "2026-12-10")]],
      ["D 一覧の前の打ち消し", "today", {version: 4, edition: 2, label: "訂正後の提供先を再確認"}, {},
        [given(1, 1, "2026-12-01"), ...undone(2, 2, "2026-12-02")]],
      ["D 月次の一覧の前の打ち消し", "outputs", {status: "confirmed", version: 4, confirmed_version: 2, provided_on: null,
        message: "提供の記録が見つかりません"}, {}, undone(1, 2, "2026-12-02")],
      ["E 後から古い日付を登録", "outputs", {status: "confirmed", version: 4, confirmed_version: 2, provided_on: "2026-12-03",
        message: ""}, {}, [given(1, 2, "2026-12-05"), given(2, 2, "2026-12-03")]],
      ["E 影響一覧の現在の版", "hearing", {version: 4, confirmed_version: 2, latest: 2, provided_on: "2026-12-03"}, {},
        [given(1, 2, "2026-12-05"), given(2, 2, "2026-12-03")]],
      ["未確定の下書き", "outputs", {status: "draft", version: 2, confirmed_version: 0, provided_on: null,
        message: "報告書が確定していません"}, {status: "draft", version: 2, confirmed_version: 0}, []],
      ["月次の訂正中", "outputs", {status: "correcting", version: 5, confirmed_version: 2, provided_on: "2026-12-01", message: "訂正中です"},
        draft, [given(1, 2, "2026-12-01")]],
      ["知らない確認理由", "today", {version: 4, edition: 2, label: "別の理由"}, {}, [given(1, 2, "2026-12-01")]],
      ["旧版の提供だけを訂正", "today", {version: 4, edition: 2, label: "提供先の再確認", provided_on: "2026-12-01", provision_events: 1},
        {}, [...undone(1, 1, "2026-11-30"), given(3, 2, "2026-12-01")]],
      ["打ち消しと再提供は一覧にも反映済み", "outputs", {version: 4, confirmed_version: 2, status: "confirmed",
        provided_on: "2026-12-01", provision_events: 3}, {}, [...undone(1, 2, "2026-12-01"), given(3, 2, "2026-12-01")]],
    ];
    // 一覧の後に実際に起きた変化。変化の文と現在の事実を分け、どちらも書込みはしない。
    const changed = [
      ["文書版と確定版", "today", {version: 4, edition: 2, label: "訂正後の提供先を再確認"}, {version: 6, confirmed_version: 3},
        [given(1, 1, "2026-12-01")], [/第4版から第6版/, /確定版が第2版から第3版/, /確定 第3版の提供の記録はまだありません/],
        /提供の記録が|打ち消され/],
      ["確定から訂正中", "today", {version: 4, edition: 2, label: "提供先の再確認"}, draft, [given(1, 2, "2026-12-01")],
        [/第4版から第5版/, /前の確定 第2版/, /合成の訂正理由/, /現在の提供の記録: 確定 第2版（2026-12-01）/], /確定版が|打ち消され/],
      ["提供済みの版から次の版", "outputs", {status: "confirmed", version: 4, confirmed_version: 2, provided_on: "2026-12-01", message: ""},
        {version: 6, confirmed_version: 3}, [given(1, 2, "2026-12-01")], [/確定版が第2版から第3版/,
          /旧版（確定 第2版・2026-12-01）のみ/], /打ち消|追加/],
      ["次の版の確定と提供", "today", {version: 4, edition: 2, label: "訂正後の提供先を再確認"}, {version: 6, confirmed_version: 3},
        [given(1, 1, "2026-12-01"), given(2, 3, "2026-12-20")], [/確定版が第2版から第3版/,
          /現在の提供の記録: 確定 第3版（2026-12-20）/], /への提供が記録|打ち消/],
      ["一覧の時点の状態が分からない訂正中", "today", {version: 5, edition: null, label: "文書の処方を再確認"}, {...draft, version: 6},
        [given(1, 2, "2026-12-01")], [/第5版から第6版/, /現在の状態: 確定後に訂正中/], /未確定でした|確定版が|への提供が記録/],
      ["下書きから確定", "outputs", {status: "draft", version: 2, confirmed_version: 0, provided_on: null, message: "報告書が確定していません"},
        {version: 3, confirmed_version: 1}, [], [/未確定でしたが、現在は確定 第1版/], /打ち消|への提供が記録/],
      ["提供の追加", "today", {version: 4, edition: 2, label: "訂正後の提供先を再確認"}, {},
        [given(1, 1, "2026-12-01"), given(2, 2, "2026-12-10")], [/確定 第2版への提供が記録されています（2026-12-10）/], /第4版から|打ち消/],
      ["日付の確認が必要な提供は有効な提供に数えない", "today", {version: 4, edition: 2, label: "訂正後の提供先を再確認"},
        {version: 5, confirmed_version: 2}, [given(1, 2, "2026-12-01", {provided_date_state: "before_visit"})],
        [/第4版から第5版/, /確定 第2版の提供の記録はまだありません/, /日付の確認が必要な提供の記録があります（2026-12-01）/],
        /への提供が記録されています/],
      ["月次の提供の追加", "outputs", {status: "confirmed", version: 4, confirmed_version: 2, provided_on: null,
        message: "出力の記録が見つかりません"}, {}, [given(1, 2, "2026-12-10")], [/確定 第2版への提供が記録されています（2026-12-10）/], /打ち消/],
      ["日付の分からない提供の打ち消し", "today", {version: 4, edition: 2, label: "提供先の再確認"}, {}, undone(1, 2, "2026-12-01"),
        [/一覧の時点の提供の記録が打ち消されています/, /確定 第2版の提供の記録はまだありません/], /への提供が記録/],
      ["今日から提供日の変更", "today", {version: 4, edition: 2, label: "提供先の再確認", provided_on: "2026-12-01", provision_events: 1}, {},
        [...undone(1, 2, "2026-12-01"), given(3, 2, "2026-12-03")], [/2026-12-01 の提供の記録が打ち消されています/,
          /現在の提供の記録: 確定 第2版（2026-12-03）/], /提供履歴が更新/],
      ...["today", "outputs", "hearing"].map(source => ["同日で提供方法を訂正 " + source, source,
        {version: 4, edition: 2, confirmed_version: 2, latest: 2, label: "提供先の再確認", status: "confirmed",
          provided_on: "2026-12-01", provision_events: 1}, {},
        [...undone(1, 2, "2026-12-01"), {...given(3, 2, "2026-12-01"), method: "mail"}],
        [/確定 第2版の提供履歴が更新/, /現在の提供の記録: 確定 第2版（2026-12-01）/], /打ち消され|追加され/]),
      ["提供の打ち消し", "hearing", {version: 4, confirmed_version: 2, latest: 2, provided_on: "2026-12-01"}, {}, undone(1, 2, "2026-12-01"),
        [/一覧の時点の提供の記録が打ち消されています/], /への提供が記録|から .* に/],
      ["打ち消して別の日付", "outputs", {status: "confirmed", version: 4, confirmed_version: 2, provided_on: "2026-12-01", message: ""}, {},
        [...undone(1, 2, "2026-12-01"), given(3, 2, "2026-12-03")], [/2026-12-01 の提供の記録が打ち消されています/,
          /現在の提供の記録: 確定 第2版（2026-12-03）/], /から 2026/],
      ["より古い日付の追加", "outputs", {status: "confirmed", version: 4, confirmed_version: 2, provided_on: "2026-12-05", message: ""}, {},
        [given(1, 2, "2026-12-05"), given(2, 2, "2026-12-03")], [/2026-12-03 の提供の記録が追加されています/,
          /現在の提供の記録: 確定 第2版（2026-12-03、2026-12-05）/], /打ち消|差し替/],
      ["影響一覧の旧版から開き、最新も進んだ", "hearing", {version: 4, confirmed_version: 1, latest: 2, provided_on: "2026-12-01"},
        {version: 6, confirmed_version: 3}, [given(1, 1, "2026-12-01"), given(2, 2, "2026-12-10")],
        [/確定版が第2版から第3版/, /確定 第1版（旧版）/, /旧版（確定 第2版・2026-12-10）のみ/], /第1版から|打ち消|2026-12-01 の提供/],
    ];
    const wrong = [];
    try {
      Object.assign(hc, {mode: "patients", patient: 3, patientIdentity: {patient_id: 3, name: "合成 患者"}});
      Object.assign(hc.meta, {documents: {[kind]: [1]}, drafters: {[kind]: "訪問報告書"}});
      for (const [name, ...parts] of unchanged) {
        const text = await banner(...parts);
        if (text) wrong.push(`${name}: 変化がないのに「${text}」`);
      }
      for (const [name, source, row, over, rows, expected, never] of changed) {
        const text = await banner(source, row, over, rows);
        if (!text.includes("一覧の後に更新")) wrong.push(`${name}: 変化を伝えない`);
        for (const pattern of expected) if (!pattern.test(text)) wrong.push(`${name}: ${pattern} がない「${text}」`);
        if (never.test(text)) wrong.push(`${name}: ${never} がある「${text}」`);
      }
      assert.equal(wrong.join("\n"), "");
      assert.equal(posts.length, 0, "開くだけでは書込みをしない");
    } finally {
      if (hc.page !== before.page) hc.page?.remove();
      Object.assign(hc, before);
      Object.assign(sandbox, saved);
      document.activeElement = focus;
    }
  });
}

async function checkVisitReportOfficeTransferReturn() {
  await withReportMaker(async h => {
    const hc = run("hc"), {resident} = hc;
    try {
      hc.resident = false;
      hc.staff[0].admin = true;
      const manager = h.materials.recipients[1];
      Object.assign(manager, {selected: true, former: []});
      manager.document.retarget = true;
      h.materials = reportMaterials({recipients: [manager], blockers: ["office_profile_missing"], office_missing: ["name"]});
      const start = await maker(h);
      button(start, "事業所の設定を開く").onclick();
      const [, , settings] = h.screens.pop();
      start.remove();
      settings.returnTo.open();
      const [, , {workTarget}] = h.screens.pop();
      h.materials = reportMaterials({recipients: [manager]});
      for (const [id, version] of [[15, 2], [17, 2], [15, 3]]) {
        Object.assign(manager.document, {document_id: id, version});
        const box = run("visitReportMaker")({patientId: 3, target: {...workTarget}, done() {}});
        document.body.append(box);
        await settle();
        const [pick] = boxes(box);
        assert.equal(run("hasEditors")(box), false);
        if (id === 15 && version === 2) assert.ok(pick.checked);
        else {
          assert.match(content(box), /引き継ぐ下書きが変わりました。.*選び直してください/);
          assert.equal(pick.checked, false);
          await reportForm(box).onsubmit({preventDefault() {}});
          assert.equal(h.posts.length, 0, "同じ宛先でも引き継ぐ文書か版が変わったら選び直す");
          if (version === 3) {
            pick.checked = true;
            h.write = (_, body) => ({record: {record_id: body.record_id, old_reports: [], results: []}});
            await reportForm(box).onsubmit({preventDefault() {}});
            assert.deepEqual(h.posts.map(([, body]) => body.recipients[0].retarget), [{document_id: 15, version: 3}]);
          }
        }
        box.remove();
      }
    } finally {hc.resident = resident;}
  });
}

async function checkVisitReportOfficeSettingsReturn() {
  await withReportMaker(async h => {
    const savedResident = run("({resident: hc.resident, staffAdmin: hc.staffAdmin})");
    const savedSettingsApi = sandbox.api;
    try {
      // 1) 事務（非管理者・非薬剤師）でも不足項目を案内し、設定変更リンクや自動書込を出さない
      run("hc.resident = false; hc.actor = 2; hc.staff[0].admin = true; hc.staff[1].admin = false");
      h.materials = reportMaterials({blockers: ["office_profile_missing"], office_missing: ["name", "address", "fax"]});
      const clerkBox = await maker(h);
      assert.equal(button(clerkBox, "事業所の設定を開く"), null);
      assert.match(content(clerkBox), /管理者へ次の不足項目の設定を依頼してください：事業所名（必須）、事業所の住所、事業所のFAX番号/);
      assert.equal(h.posts.length, 0);
      clerkBox.remove();

      // 2) 管理者薬剤師：書類 → 設定内の core.office.name へ既存移動で着地 → 復帰時に最新のみ再取得
      run("hc.actor = 1");
      const adminBox = await maker(h);
      type(adminBox, "key_message", "設定へ移る時に破棄した合成文");
      boxes(adminBox)[0].checked = false;
      boxes(adminBox)[1].checked = true;
      const openBtn = button(adminBox, "事業所の設定を開く");
      assert.ok(openBtn);
      openBtn.onclick();
      const [, , settingsOpts] = h.screens.pop();
      assert.equal(settingsOpts.section, "settings");
      assert.equal(settingsOpts.focusSetting, "core.office.name");
      adminBox.remove();

      const readsBeforeSettings = h.reads.length;
      sandbox.api = async (route, params) => {
        if (route === "hc/settings") {
          return {visit_default: 30, settings: {
            "core.office.open_hour": {module: "core", topic: "営業時間", label: "開始時刻", type: "int", value: 9, default: 9, version: 1},
            "core.office.name": {module: "core", topic: "事業所情報", label: "事業所名", type: "str", value: "", default: "", version: 1},
          }};
        }
        if (route === "hc/settings-history") return {items: [], more: false};
        if (route === "hc/inference-purposes") return {purposes: []};
        if (route === "hc/office-calendar") return {items: [], weekdays: [], holidays: []};
        if (route === "hc/tags") return {tags: []};
        return savedSettingsApi(route, params);
      };
      await run("showOfficeSettings")(settingsOpts);
      assert.equal(document.activeElement?.name, "core.office.name", "既存の設定内移動で事業所名欄に直接着地");
      assert.equal(h.reads.length, readsBeforeSettings, "設定画面では報告書APIを先読みしない");
      const backBtn = button(run("hc.page"), "元の報告書作成に戻る");
      assert.ok(backBtn);

      // 権限/操作者が変わったときは復帰を拒否して安全に中止
      run("hc.actor = 2");
      backBtn.onclick();
      assert.equal(backBtn.disabled, true);
      assert.equal(h.screens.length, 0);
      run("hc.actor = 1");

      // 正常復帰：workTarget.reportReturn を受け取り、戻った時だけ最新材料を再取得（自動下書き作成0件）
      await run("showOfficeSettings")(settingsOpts);
      button(run("hc.page"), "元の報告書作成に戻る").onclick();
      const [, retScreen, retOpts] = h.screens.pop();
      assert.equal(retScreen, "patients");
      assert.equal(retOpts.patient, 3);
      assert.equal(retOpts.section, "reports");
      assert.equal(retOpts.workTarget.reportReturn.recordId, 70);
      assert.equal(retOpts.workTarget.reportReturn.recordVersion, 3);
      assert.equal(Object.hasOwn(retOpts.workTarget.reportReturn, "kept"), false, "移動のために破棄した入力を復帰情報に含めない");
      const original = {...retOpts.workTarget};
      run("hc.actor = 2");
      assert.equal(original.current(), false, "職員交代後に前の復帰先を使わない");
      run("hc.actor = 1");

      sandbox.api = savedSettingsApi;
      // 2a) 事業所名が設定されて復帰 → blocker解消・下書きボタン表示・自動作成0件
      h.materials = reportMaterials({blockers: [], office_missing: []});
      const returnedOk = run("visitReportMaker")({patientId: 3, target: retOpts.workTarget, done: id => h.opened.push(id)});
      assert.equal(retOpts.workTarget.reportReturn, null, "作成欄を開き直しても設定からの復帰を繰り返さない");
      document.body.append(returnedOk);
      await settle();
      assert.ok(button(returnedOk, "下書きを作る"));
      assert.equal(named(returnedOk, "key_message").value, "");
      assert.deepEqual(boxes(returnedOk).map(box => box.checked), [true, false], "戻った時点の宛先を表示する");
      assert.equal(run("hasEditors")(returnedOk), false);
      assert.equal(h.posts.length, 0, "復帰しても下書きを自動作成しない");
      returnedOk.remove();

      // 2b) 戻った間に訪問記録の版が変更 → 再選択を強制
      h.records[0] = {...h.records[0], version: 4};
      const returnedVersionDrift = run("visitReportMaker")({patientId: 3, target: {...original}, done: id => h.opened.push(id)});
      document.body.append(returnedVersionDrift);
      await settle();
      assert.equal(find(returnedVersionDrift, n => n.tagName === "select")?.value, "");
      assert.match(content(returnedVersionDrift), /事業所の設定から戻った間に、訪問または訪問記録が変わりました。.*選び直してください/);
      returnedVersionDrift.remove();
      h.records[0] = {...h.records[0], version: 3};

      // 2c) 戻った間に宛先が変更 → 宛先チェックをすべて外して再選択を強制・偽の未保存扱いなし
      h.materials = reportMaterials({
        blockers: [],
        office_missing: [],
        recipients: [{
          relation: "physician", organization_id: 5, organization: "合成クリニック",
          contact_id: 99, contact: "合成 新担当医師", selected: true, document: null, former: [], old_reports: [], preview: null,
        }],
      });
      const returnedRecipientDrift = run("visitReportMaker")({patientId: 3, target: {...original}, done: id => h.opened.push(id)});
      document.body.append(returnedRecipientDrift);
      await settle();
      const recBoxes = boxes(returnedRecipientDrift);
      assert.equal(recBoxes.length, 1);
      assert.equal(recBoxes[0].checked, false, "宛先変更時はチェックを外して再選択を強制");
      assert.match(content(returnedRecipientDrift), /事業所の設定から戻った間に宛先が変わりました。.*選び直してください/);
      assert.equal(run("hasEditors")(returnedRecipientDrift), false, "未入力のまま偽の未保存扱いにならない");
      returnedRecipientDrift.remove();

      // A new source and recipient require two choices, even when the material read is delayed.
      h.records[0].version = h.materials.record.version = 4;
      const both = run("visitReportMaker")({patientId: 3, target: {...original}, done: id => h.opened.push(id)});
      document.body.append(both);
      await settle();
      const select = named(both, "record_id");
      assert.equal(select.value, "");
      let release;
      h.pending = new Promise(done => {release = done;});
      select.value = "70";
      await select.onchange();
      await settle();
      assert.equal(reportForm(both), null);
      release();
      await settle();
      h.pending = null;
      await reportForm(both).onsubmit({preventDefault() {}});
      assert.equal(h.posts.length, 0, "訪問を選び直しただけでは新しい担当医へ下書きを作らない");
      assert.deepEqual(boxes(both).map(box => box.checked), [false]);
      assert.match(content(both), /宛先が変わりました/);
      boxes(both)[0].checked = true;
      h.write = (op, body) => ({record: {record_id: body.record_id, old_reports: [], results: []}});
      await reportForm(both).onsubmit({preventDefault() {}});
      assert.deepEqual(h.posts.map(([, body]) => [body.expected_record_version, body.recipients[0].contact_id]), [[4, 99]]);
      both.remove();
    } finally {
      sandbox.api = savedSettingsApi;
      sandbox.savedResident = savedResident;
      run("hc.resident = savedResident.resident; hc.staffAdmin = savedResident.staffAdmin");
    }
  });
}

module.exports = [
  whenPharmacy(each(checkVisitReportOfficeSettingsReturn)),
  whenPharmacy(each(checkVisitReportOfficeTransferReturn)),
  each(checkDocumentPaper),
  each(checkDocumentPaperLeadAndOperationItems),
  each(checkDocumentPaperHeading),
  whenPharmacy(each(checkVisitReportPaperHeading)),
  whenPharmacy(each(checkPharmacyPaperUnchanged)),
  each(checkPrintSheetLifetime),
  each(checkEditorDrawsTheForm),
  whenPharmacy(each(checkVisitReportRejectsChangedContact)),
  each(checkDocumentSwitchUsesOneLeaveReview),
  whenPharmacy(each(checkReportOutputReturnScopeAndPage)),
  whenPharmacy(each(checkReportDestinationRejectsAnotherVisit)),
  each(checkDocumentTargetsBeforeEditing),
  each(checkDocumentSaveDoesNotReviveEditor),
  each(checkDocumentBatchStopsAtScopeChange),
  each(checkDocumentEvidenceChangesBeforeConfirm),
  each(checkDocumentFieldOrigins),
  each(checkEditorShowsTheWaysOfWriting),
  whenPharmacy(each(checkReportSuggestion)),
  whenPharmacy(each(checkReportSuggestionRetryAndBatch)),
  whenPharmacy(each(checkReportSuggestionNonBlockingCancelAndStates)),
  whenPharmacy(each(checkReportSuggestionVisibility)),
  each(checkHeldCandidateIsAdoptedOrPassed),
  each(checkCandidateIsCopiedIntoItsInput),
  each(checkHeldSourceAndReviewExpire),
  each(checkCandidatesOfAnOlderVersionAreDropped),
  each(checkComparisonDropsTheCandidates),
  each(checkCandidateKeyboard),
  each(checkEditorKeepsQualifiedItemsToQualifiedStaff),
  each(checkEditorSavesOnlyChanges),
  each(checkEditorKeepsInputOnConflict),
  each(checkEditorRechecksRecipientOnConflict),
  each(checkEditorRefusesAnotherTargetAfterLostSave),
  each(checkEditorDropsLateAnswers),
  each(checkEditorConfirms),
  each(checkEditorProtectsInputBeforeReadBack),
  each(checkEditorCorrectsAndWithdraws),
  each(checkEditorFollowsTheStateTable),
  each(checkDocumentLaunchLevels),
  whenPharmacy(each(checkReportConfirmationNeedsPharmacist)),
  whenPharmacy(each(checkCarePlanReferencesAndPreview)),
  each(checkEditorAsksWhenBothChangedAnItem),
  each(checkEditorComparesConfirmedInput),
  each(checkConfirmedComparisonByRecipient),
  each(checkComparedCorrectionLocksChoices),
  each(checkComparedCorrectionProtectsProvision),
  each(checkComparedCorrectionAfterCancelledScope),
  each(checkConfirmedComparisonSuperseded),
  each(checkEditorComparesConfirmedRecorrection),
  each(checkEditorConfirmedComparisonGuards),
  each(checkEditorConfirmedComparisonDoesNotCarryQuoteRemoval),
  each(checkEditorRedrawsAfterALostSave),
  each(checkEditorHoldsInputDuringOperations),
  each(checkEditorMarksRuleItemsAndIgnoresLook),
  each(checkEditorOpensTheCitedRecord),
  whenPharmacy(each(checkReportMissingFinding)),
  each(checkDocumentListOpensTheEditor),
  each(checkDocumentListKeepsReturnFocus),
  whenPharmacy(each(checkReportSearchDestination)),
  each(checkDocumentListLeavesCoveredPrinting),
  each(checkDocumentListDropsLateAnswers),
  each(checkDocumentMakersFollowTheOpener),
  each(checkPeriodDocumentsStartFromTheirPeriod),
  each(checkPeriodStartLeavesNothingBehind),
  each(checkPatientSheetPeriodDocumentLaunch),
  each(checkDocumentsWithoutAVisitUseTheSharedEditorAndPaper),
  each(checkDocumentListFollowsTheEditor),
  each(checkDocumentListGuardsPendingConfirmation),
  each(checkDocumentListIgnoresDetachedAnswerOutsideScope),
  whenPharmacy(each(checkReportPaperAfterConflict)),
  whenPharmacy(each(checkReportPaperAfterSave)),
  whenPharmacy(each(checkReportPaperBeforeGeneration)),
  whenPharmacy(each(checkReportPaperAccessLoss)),
  whenPharmacy(each(checkReportPaperDelayedReview)),
  whenPharmacy(each(checkReportPaperDelayedDenial)),
  whenPharmacy(each(checkReportPaperDelayedConfirmation)),
  whenPharmacy(each(checkReportPaperDelayedBundle)),
  whenPharmacy(each(checkReportPaperScope)),
  whenPharmacy(each(checkUnifiedReportEntry)),
  whenPharmacy(each(checkVisitReportPrepChanges)),
  whenPharmacy(each(checkVisitReportMakerDrawsAndSends)),
  whenPharmacy(each(checkVisitReportLivePaper)),
  whenPharmacy(each(checkVisitReportSourceChanges)),
  whenPharmacy(each(checkVisitReportCorrectedSourcePreservesInput)),
  whenPharmacy(each(checkVisitReportFirstActorAndCancelledScope)),
  whenPharmacy(each(checkVisitReportPendingSelection)),
  whenPharmacy(each(checkVisitReportRevokedAccess)),
  whenPharmacy(each(checkVisitReportPreparedSelection)),
  whenPharmacy(each(checkVisitReportMixedHistory)),
  whenPharmacy(each(checkVisitReportMakerScopeAndPending)),
  whenPharmacy(each(checkVisitReportMakerKeepsRecipientChoices)),
  whenPharmacy(each(checkVisitReportMakerEdges)),
  whenPharmacy(each(checkReportHistoryAccessLoss)),
  whenPharmacy(each(checkReportHistoryVisitIdentity)),
  whenPharmacy(each(checkReportHistoryProvisionRetry)),
  whenPharmacy(each(checkReportHistoryActorRetry)),
  whenPharmacy(each(checkVisitReportMakerRereadsAndAsksBeforeLeaving)),
  whenPharmacy(each(checkVisitReportExcludedPrescriptionsAreChosen)),
  whenPharmacy(each(checkExcludedPrescriptionDenial)),
  whenPharmacy(each(checkVisitReportLinkedContextAndRetarget)),
  whenPharmacy(each(checkVisitReportSetWaitsForEditor)),
  whenPharmacy(each(checkVisitReportConfirmationChecksBothEditors)),
  whenPharmacy(each(checkVisitReportDetachedConfirmationReadsBack)),
  whenPharmacy(each(checkConfirmationRetryUpdatesTheOtherEditor)),
  whenPharmacy(each(checkVisitReportConfirmationIsExclusive)),
  whenPharmacy(each(checkVisitReportSetGuardsPendingConfirmation)),
  whenPharmacy(each(checkVisitReportSetScopeReview)),
  whenPharmacy(each(checkVisitReportSetScopeReselection)),
  whenPharmacy(each(checkVisitReportSetScopeHint)),
  whenPharmacy(each(checkVisitReportSetReadsBackConfirmation)),
  whenPharmacy(each(checkVisitReportSetRechecksEachDraft)),
  whenPharmacy(each(checkVisitReportSetLatestHeadingAndNotes)),
  whenPharmacy(each(checkVisitReportSetPermissions)),
  whenPharmacy(each(checkVisitReportSetLegacyOnly)),
  whenPharmacy(each(checkVisitReportRecordLink)),
  whenPharmacy(each(checkExcludedAfterComparison)),
  whenPharmacy(each(checkVisitReportPeriodReview)),
  whenPharmacy(each(checkReportCopyScopeChange)),
  whenPharmacy(each(checkReportCopyHistory)),
  whenPharmacy(each(checkVisitReportSetConfirmsInOrder)),
  whenPharmacy(each(checkVisitReportSetFollowsOneDocument)),
  whenPharmacy(each(checkVisitReportSetPendingPrint)),
  whenPharmacy(each(checkVisitReportSetKeepsEachProvision)),
  whenPharmacy(each(checkVisitReportSetUpdatesOpenHistory)),
  whenPharmacy(each(checkVisitReportSetResumesFollow)),
  whenPharmacy(each(checkVisitReportSetWaitsForReadBack)),
  whenPharmacy(each(checkVisitReportSetShowsUnknownRow)),
  whenPharmacy(each(checkVisitReportSetReversedNotices)),
  whenPharmacy(each(checkVisitReportSetRecordsEachProvision)),
  whenPharmacy(each(checkVisitReportOpensTheCitedRow)),
  each(checkDocumentPrintRecordsThenOpens),
  whenPharmacy(each(checkLegacyReportPrint)),
  whenPharmacy(each(checkWithdrawnReport)),
  each(checkDocumentBundlePrint),
  each(checkDocumentPrintChoice),
  each(checkDocumentProvisions),
  each(checkReadOnlyDocumentDelivery),
  each(checkDeliveryRefusesStaleAccess),
  each(checkEditorKeepsProvisionInputAcrossReads),
  each(checkProvisionFollowsConfirmation),
  each(checkPendingProvisionRefreshesNewList),
  each(checkCorrectionSurvivesPrintReadBack),
  each(checkEditorStopsWritesForAnotherPatient),
  each(checkEarlierVersionsAreReadOnly),
  whenPharmacy(each(checkDocumentWorklistVersionReview)),
  whenPharmacy(each(checkDocumentWorklistReviewClaims)),
];
