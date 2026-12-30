"use strict";
const assert = require("node:assert/strict");
const {StubEvent, button, content, document, sandbox, settle} = require("../runtime");
const {rxElectronicLine, rxPreviousRecord, rxWorkspaceHarness} = require("../rx_support");
const {collected, whenPharmacy} = require("../registry");

const inject = (name, rp_no = 1, route = "intravenous") => rxElectronicLine(name, {
  form: "5", rp_no, amount: "2", unit: "本", route, drug_code: String(610000000 + rp_no),
  entry: {name: "合成注射用法", code: "3071000000000011", per_day: 1},
});
const quantity = (amount, meaning = "preparation", unit = "mL", basis = "product") => ({amount, meaning, unit, basis});
const instruction = (kind, value, numbers = [1], scope = "line") => ({
  kind, status: "confirmed", origin: {kind: "manual"}, targets: numbers.map(number => ({scope, number})), value,
});
const record = (lines, instructions) => rxPreviousRecord({lines, instructions, rp_numbers: lines.map(r => r.rp_no),
  mixes: [], prep_groups: [], period_confirmed_at: null, period_confirmed_by: null});
const tablet = rp_no => rxElectronicLine("合成内服Z", {rp_no, single: "1", timings: ["morning"]});
const supply = () => ({count: 2, unit: "本", per_unit: quantity("3", "container"), total_quantity: quantity("6", "total")});
const pen = () => instruction("injection", {route: "subcutaneous", technique: "self_injection",
  device: "pen", administrator: "patient", dispensed_units: supply()});
const active = () => ({role: "active", line_no: 1, strength: "20mg／2mL", dispensed_units_used: 1,
  ingredient_amount: quantity("20", "preparation", "mg", "ingredient"), withdraw_volume: quantity("2")});
const dilution = () => instruction("injection_mix", {prep_mode: "dilute_add", container: "bag", bags: 2,
  components: [active()], diluent: {name: "合成液甲", line_no: 2, mode: "added", volume: quantity("100")},
  total_volume: quantity("102")}, [1, 2]);
const modes = {admixture: "混注", reconstitute_partial: "溶解後一部使用", dilute_add: "希釈液追加",
  dilute_to_volume: "指定の全量に希釈", single_fill: "単独充填", at_use: "用時調製"};
const checkedPca = () => instruction("narcotic_pca", {route: "continuous_sc", narcotic_status: "narcotic", pca_status: "disabled",
  device_kind: "合成ポンプ", applied_at: "2026-11-19T10:00", basal_rate: {amount: "0.5", numerator_unit: "mL", time_unit: "hour"},
  concentration: {numerator_amount: "1", numerator_unit: "mg", denominator_amount: "2", denominator_unit: "mL"},
  delivery_form: {container: "bag", recipient: "pharmacy_to_nurse", prescriber_order_confirmed: true},
  confirmation: {status: "confirmed", confirmed_by: 1, evidence_version: "合成版", evidence_date: "2026-11-19"}});
const text = node => content(node).replace(/\s+/g, " ").trim();
function draw(h, rx, jump) {
  const body = document.createElement("div"), before = structuredClone(rx);
  h.run("rxDrawDoseView")(body, rx, "dose", jump);
  assert.deepEqual(rx, before);
  return body;
}
function openDose(panel) {
  panel.open = true;
  panel.ontoggle();
  return panel.querySelector(".rx-injections");
}

function checkInjectionDelivery() {
  const h = rxWorkspaceHarness();
  try {
    // K01. A partial receipt is a line comment. Two pens supply no date or dose.
    const line = {...inject("合成ペンA 300単位／3mL", 1, "subcutaneous"), per_day: null, comment: "一部受領、手持ちは別に確認"};
    const ix = pen(), rx = record([line, tablet(2)], [ix]);
    const show = () => draw(h, rx).querySelector(".rx-injections");
    const start = show();
    assert.match(text(start), /受領数.*使用済み・未開封.*手持ち.*合成ペンA.*一部受領.*交付2本.*1本あたり 製剤量 3mL.*交付総量 製剤量 6mL/);
    assert.match(text(start), /投与量の記載なし.*経路 皮下.*手技 自己注射.*器具 ペン.*投与者 本人/);
    assert.doesNotMatch(text(start), /1回|日分|2026|内服Z|残り|600単位/);
    assert.equal(start.querySelector("details"), null);
    assert.match(text(draw(h, rx).querySelector(".rx-dose-grid")), /合成内服Z.*1錠/);
    Object.assign(ix, {starts_on: "2026-12-01", ends_on: "2026-12-08", timings: ["evening"]});
    Object.assign(ix.value, {site: "合成部位", dose: quantity("10", "single", "単位", "potency"),
      interval: {pattern: "every_n_days", every: 7}, concentration: {amount: "100", unit: "単位/mL"}});
    assert.match(text(show()), /夕.*適用開始 2026-12-01.*適用終了 2026-12-08.*投与量 力価 1回10単位.*注射部位 合成部位.*濃度 100単位\/mL.*間隔 7日ごと/);
    ix.value.dose = quantity("0.1", "day");
    ix.value.dispensed_units.per_unit = quantity("300", "total", "単位", "potency");
    assert.match(text(show()), /要確認（内容量欄の全量） 力価 300単位.*投与量 製剤量 1日0.1mL/);
    assert.doesNotMatch(text(show()), /1本あたり|600単位/);
    ix.value.dispensed_units = {...supply(), total_quantity: quantity("7", "total")};
    assert.match(text(show()), /交付総量が合いません/);
    ix.value.dispensed_units = supply();
    for (const [status, label] of [["unknown", "不明（要確認）"], ["conflict", "矛盾あり（要確認）"], ["omitted", "記載なし"]]) {
      ix.status = status;
      assert.ok(text(show()).includes(label));
      assert.doesNotMatch(text(show()), /0\.1mL|7日ごと|交付2本/);
    }
    const legacy = {...line, direction: null, dosage: null, dose: "旧記載2本"};
    const old = record([legacy], undefined);
    assert.match(text(draw(h, old)), /旧記載2本.*追加指示を確認できません/);
    assert.doesNotMatch(text(draw(h, old)), /記載なし|1回2本|投与日/);
    assert.match(text(draw(h, {...old, instruction_state: "cleared"})), /追加指示を解除済み/);
    assert.match(text(draw(h, {...old, instructions: []})), /注射の追加指示に投与量の記載なし/);
    assert.match(text(draw(h, {...rx, unreadable_targets: ["instructions"]})), /対象の薬を特定できません.*追加指示を確認できません/);
    const whole = {kind: "injection", status: "unknown", targets: [{scope: "prescription"}]};
    const mixed = draw(h, {...rx, instructions: [whole]});
    assert.match(text(mixed.querySelector(".rx-view-rule")), /処方全体.*注射.*不明（要確認）/);
    assert.doesNotMatch(text(mixed.querySelector(".rx-injections")), /内服Z|記載なし/);
    assert.deepEqual([h.reads.length, h.posts.length], [0, 0]);
  } finally {h.restore();}
}

function checkInjectionScope() {
  const h = rxWorkspaceHarness();
  try {
    const a = pen(), b = pen();
    a.value.dose = quantity("3", "single", "単位", "potency");
    Object.assign(b.value, {route: "intravenous", technique: "single", dose: quantity("1", "single")});
    const rx = record([inject("合成同名A 10mg", 1, ""), inject("合成同名A 20mg", 1, ""), tablet(2)], [a, b]);
    const orders = () => draw(h, rx).querySelectorAll(".rx-injection-order");
    let [first, second] = orders();
    assert.match(text(first), /1回3単位.*経路 皮下.*投与経路または手技が異なります/);
    assert.match(text(second), /1回1mL.*経路 静脈.*投与経路または手技が異なります/);
    assert.doesNotMatch(text(second), /3単位/);
    a.timings = ["morning"]; b.timings = ["evening"];
    assert.doesNotMatch(text(orders()[0]), /異なります/);
    b.timings = ["morning"]; a.ends_on = "2026-12-02"; b.starts_on = "2026-12-03";
    assert.doesNotMatch(text(orders()[1]), /異なります/);
    rx.lines[0].route = "subcutaneous";
    assert.match(text(orders()[1]), /処方行と追加指示の投与経路が異なります/);
    rx.lines[0].route = "";
    const code = rx.lines[0].direction.code;
    rx.direction_masters = {[code]: {code, name: rx.lines[0].usage, routes: ["subcutaneous"]}};
    assert.match(text(orders()[1]), /用法と追加指示の投与経路が異なります/);
    rx.direction_masters[code].name = "別版の用法";
    assert.doesNotMatch(text(orders()[1]), /異なります/);
    const c = dilution(), d = dilution();
    d.value.components[0].line_no = 2;
    d.value.diluent.line_no = 1;
    d.value.diluent.name = "合成液乙";
    d.value.components[0].strength = "10mg／2mL";
    rx.instructions = [c, d];
    const jumps = [], panel = draw(h, rx, ref => jumps.push(ref));
    const details = panel.querySelectorAll(".rx-injection-parts");
    assert.equal(details.length, 2);
    assert.match(text(details[0]), /1行目 合成同名A 10mg.*主薬.*2行目 合成同名A 20mg.*希釈液/);
    assert.match(text(details[1]), /2行目 合成同名A 20mg.*主薬.*1行目 合成同名A 10mg.*希釈液/);
    details[1].querySelector(".rx-view-drug").click();
    assert.equal(jumps[0].row.position, 2);
    rx.version++;
    details[0].querySelector(".rx-view-drug").click();
    assert.equal(jumps.length, 1, "a stale edition cannot navigate by a reused row number");
    c.value.diluent.line_no = 3;
    d.targets.push({scope: "line", number: 3});
    const stale = draw(h, rx);
    assert.equal(stale.querySelector(".rx-injection-parts"), null);
    assert.equal(stale.querySelectorAll(".rx-view-rule").length, 2);
    assert.match(text(stale), /対象の薬を再確認/);
    assert.doesNotMatch(text(stale), /合成液甲|合成液乙/);
    assert.match(text(stale.querySelector(".rx-dose-grid")), /内服Z.*1錠/);
  } finally {h.restore();}
}

function checkInjectionPreparation() {
  const h = rxWorkspaceHarness();
  try {
    const ix = dilution(), v = ix.value;
    const rx = record([inject("合成主薬"), inject("合成溶液"), inject("合成添加剤")], [ix]);
    const show = () => draw(h, rx).querySelector(".rx-injection-order");
    const collapsed = () => {
      const order = show(), details = order.querySelector("details");
      if (details) {assert.ok(!details.open); details.remove();}
      return text(order);
    };
    assert.match(collapsed(), /希釈液追加.*調製数 2バッグ.*仕上がり 1調製 製剤量 102mL.*合成液甲.*指定量を加える 1調製 製剤量 100mL/);
    assert.match(collapsed(), /希釈液 合成液甲 （2行目 合成溶液）/);
    assert.doesNotMatch(collapsed(), /204mL|202mL|要確認|採取量/);
    assert.match(text(show().querySelector("details")), /主薬.*規格・濃度 20mg／2mL.*採取量 1調製 製剤量 2mL.*成分量 1調製 原薬量 20mg.*使用本数 1本/);
    v.diluent.line_no = 1;
    assert.match(collapsed(), /要確認.*重複/);
    assert.doesNotMatch(collapsed(), /超えています|合いません/);
    assert.match(text(show().querySelector("details")), /主薬.*希釈液の指定行/);
    v.diluent.line_no = 2;
    v.prep_mode = "dilute_to_volume";
    assert.match(collapsed(), /要確認.*加え方/);
    v.diluent.mode = "q_s_to_total";
    assert.match(collapsed(), /指定の全量と仕上がり液量が合いません/);
    v.total_volume = quantity("100");
    assert.match(collapsed(), /指定の全量に希釈.*指定の全量にする 1調製 製剤量 100mL/);
    assert.doesNotMatch(collapsed(), /要確認|102mL|200mL/);
    delete v.total_volume;
    v.components[0].withdraw_volume = quantity("101");
    assert.match(collapsed(), /仕上がり液量の記載なし.*要確認.*超えています/);
    delete v.diluent;
    v.prep_mode = "dilute_add";
    v.total_volume = quantity("102");
    v.components = [active(), {line_no: 2, role: "diluent", withdraw_volume: quantity("100")}];
    assert.doesNotMatch(collapsed(), /要確認/);
    assert.match(text(show()), /合成溶液.*希釈液 採取量 1調製 製剤量 100mL/);
    v.total_volume = quantity("103");
    assert.match(collapsed(), /要確認.*合いません/);
    delete v.components[0].withdraw_volume;
    assert.match(collapsed(), /要確認.*採取量に未記載/);
    assert.doesNotMatch(collapsed(), /合いません| 0mL/);
    v.total_volume = quantity("99");
    assert.match(collapsed(), /要確認.*超えています/);
    v.total_volume = quantity("100");
    assert.match(collapsed(), /採取量に未記載/);
    v.prep_mode = "admixture";
    v.components[1].role = "base_solution";
    v.components.push({line_no: 3, role: "additive", withdraw_volume: quantity("1/3")});
    ix.targets.push({scope: "line", number: 3});
    v.components[0].withdraw_volume = quantity("2/3");
    v.total_volume = quantity("101", "container");
    assert.match(text(show()), /仕上がり 1容器 製剤量 101mL.*主薬.*2\/3mL.*基本液.*添加剤.*1\/3mL/);
    assert.doesNotMatch(collapsed(), /要確認/);
    v.components[2].withdraw_volume.unit = "mg";
    assert.match(collapsed(), /数値・単位・基準/);
    v.components = [active()];
    v.total_volume = quantity("2");
    ix.targets = [{scope: "rp", number: 1}];
    for (const [mode, label] of Object.entries(modes)) {
      v.prep_mode = mode;
      assert.ok(h.run("rxInstructionSummary")(ix).startsWith(label + "　"), label);
      assert.equal(h.run("rxMethodLabel")(ix), label, "RP heading and instruction must agree");
      assert.ok(collapsed().includes(label), label);
    }
    v.prep_mode = "unknown";
    assert.equal(h.run("rxMethodLabel")(ix), "調製方法を要確認");
    v.prep_mode = "reconstitute_partial";
    v.note = "合成記載　溶解前20mg、溶解後10mLから一部採取";
    assert.match(collapsed(), /溶解前の規格と溶解後の全量.*溶解前20mg、溶解後10mL/);
    assert.match(text(draw(h, rx)), /合成溶液.*構成薬・希釈液の指定なし/);
    rx.mixes = [{mix_no: 1, rp_no: 1}];
    rx.lines[0].mix_no = rx.lines[1].mix_no = 1;
    ix.targets = [{scope: "mix", number: 1}];
    assert.match(collapsed(), /混合1.*構成薬の数と役割/);
    v.diluent = {name: "合成液", line_no: 2, mode: "added", volume: quantity("1")};
    v.total_volume = quantity("3");
    assert.doesNotMatch(collapsed(), /構成薬の数と役割|合いません/);
  } finally {h.restore();}
}

async function checkIngredientUnitHistory() {
  const h = rxWorkspaceHarness();
  const part = active(), mix = instruction("injection_mix", {prep_mode: "single_fill", bags: 1, container: "bag",
    components: [part], total_volume: quantity("2")});
  part.ingredient_amount.unit = "IU";
  const rx = record([inject("合成主薬")], [mix]), before = structuredClone(rx);
  h.answers["hc/settings"] = {settings: {}};
  h.answers["hc/pharmacy/prescriptions"] = {items: [rx], more: false, previous: []};
  const history = h.run("rxHistory")(1, () => true);
  document.body.append(history);
  try {
    await history.registerReady;
    const entry = history.querySelector(".rx-record");
    entry.open = true;
    entry.ontoggle();
    await settle();
    const order = openDose(entry.querySelector(".rx-dose-table")).querySelector(".rx-injection-order");
    const details = order.querySelector(".rx-injection-parts");
    assert.ok(!details.open);
    assert.match(text(details), /採取量 1調製 製剤量 2mL.*成分量 1調製 原薬量 20IU/);
    details.remove();
    assert.match(text(order), /仕上がり 1調製 製剤量 2mL.*要確認.*1行目.*成分量.*20IU.*単位/);
    assert.deepEqual(rx, before);
    assert.equal(h.posts.length, 0);
    for (const unit of ["mg", "μg", "g", "単位", "mEq"]) {
      part.ingredient_amount.unit = unit;
      assert.doesNotMatch(text(draw(h, rx).querySelector(".rx-injection-order")), /要確認/);
    }
  } finally {history.remove(); h.restore();}
}

async function checkDiluentRelink() {
  const h = rxWorkspaceHarness({pharmacist: true}), mix = dilution();
  const draft = record([inject("合成主薬"), inject("合成液甲"), inject("合成液乙"), tablet(2)], [mix]);
  delete draft.prescription_id;
  delete draft.version;
  const form = h.run("rxForm")(1, draft, () => {});
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
    grid.instructionTarget(1).click();
    const field = key => editor.querySelector('[name="ix_' + key + '"]');
    const [, oldRow, newRow] = editor.querySelectorAll('[name="ix_target"]');
    const pick = (row, checked) => {
      row.checked = checked;
      row.dispatchEvent(new StubEvent("change", {bubbles: true}));
    };
    const line = field("extra_line_no"), name = field("extra_name"), amount = field("extra_volume_amount");
    const apply = () => button(editor, "指示を反映").click();
    const submit = async () => {await form.onsubmit({preventDefault() {}}); await settle();};
    h.review(() => true);
    h.type(form, "1.5", field("line_1_withdraw_volume_amount"));
    pick(oldRow, false);
    pick(newRow, true);
    assert.match(text(editor), /希釈液に指定した2行目が対象外/);
    line.value = "3";
    line.onchange();
    apply();
    await submit();
    assert.deepEqual(h.created().map(([, body]) => body.values.instructions[0].value.diluent), []);
    assert.ok(!editor.hidden);
    assert.deepEqual([line.value, name.value, amount.value, field("extra_volume_meaning").value], ["3", "", "", ""]);
    assert.match(text(document.getElementById(line.getAttribute("aria-describedby"))), /合成液乙.*希釈液名.*量.*確認/);
    assert.equal(field("line_1_withdraw_volume_amount").value, "1.5");
    assert.deepEqual(JSON.parse(JSON.stringify(grid.collectInstructions()[0].value)), mix.value);
    h.type(form, "合成液乙", name);
    apply();
    assert.ok(!editor.hidden);
    assert.equal(document.activeElement, amount);
    h.type(form, "50", amount);
    field("extra_volume_meaning").value = "preparation";
    h.type(form, "51.5", field("imix_total_volume_amount"));
    apply();
    assert.ok(editor.hidden, text(editor).slice(-160));
    await submit();
    assert.equal(h.created().length, 1);
    const saved = h.created()[0][1].values;
    assert.deepEqual(saved.instructions[0].targets, [{scope: "line", number: 1}, {scope: "line", number: 3}]);
    assert.deepEqual(saved.instructions[0].value, {...mix.value, total_volume: quantity("51.5"),
      components: [{...active(), withdraw_volume: quantity("1.5")}],
      diluent: {line_no: 3, name: "合成液乙", volume: quantity("50"), mode: "added"}});
    assert.equal(saved.lines[3].drug_name, "合成内服Z");
  } finally {form.remove(); h.restore();}
}

async function checkCopiedMixHeadings() {
  const h = rxWorkspaceHarness(), rx = record([inject("合成主薬"), inject("合成液甲")], []);
  const form = h.run("rxForm")(1, rx, () => {});
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, rp = grid.rps()[0];
    for (const [mode, label] of Object.entries(modes)) {
      const mix = dilution(), v = mix.value;
      v.prep_mode = mode;
      if (mode === "dilute_to_volume") Object.assign(v.diluent, {mode: "q_s_to_total", volume: quantity("102")});
      if (!mode.startsWith("dilute")) {
        delete v.diluent;
        if (mode === "admixture") v.components.push({role: "base_solution", line_no: 2, withdraw_volume: quantity("100")});
        else {mix.targets.pop(); v.total_volume = quantity("2");}
      }
      grid.loadInstructions([mix], {mode: "copy"});
      assert.ok(text(grid.instructionTarget(1)).includes(label));
      assert.ok(text(rp.head).includes(label + "を再確認"), text(rp.head));
      assert.equal(grid.instructionUnconfirmedForRp(rp), 1);
    }
    const limited = instruction("injection_mix", {prep_mode: "single_fill", components: [active()], bags: 1});
    grid.loadInstructions([{...limited, ends_on: "2026-12-01"}], {mode: "copy", previous: []});
    assert.doesNotMatch(text(rp.head), /単独充填/);
    assert.match(text(rp.head), /混注を再確認/);
    grid.loadInstructions([{...limited, value: {...limited.value, prep_mode: "unknown"}}], {mode: "copy"});
    assert.match(text(rp.head), /混注を再確認/);
    grid.loadInstructions([limited], {mode: "copy"});
    h.type(form, "別の合成主薬", grid.rows()[0].inputs.drug_name);
    grid.drawInstructions();
    assert.match(text(rp.head), /混注・対象を再確認/);
    assert.doesNotMatch(text(rp.head), /単独充填/);
  } finally {form.remove(); h.restore();}
}

function previousForm(h, rx, fromHistory = false) {
  if (fromHistory) {
    const copiedFrom = {id: rx.prescription_id, version: rx.version, issued_on: rx.issued_on, patient: h.patient};
    return h.run("rxForm")(1, {...rx, prescription_id: null, issued_on: ""}, () => {}, {copiedFrom});
  }
  const source = {patient_id: 1, prescription_id: rx.prescription_id, version: rx.version, issued_on: rx.issued_on,
    institution: rx.institution, department: rx.department, effective_source_id: 91};
  h.answers["hc/pharmacy/prescriptions"] = {items: [rx], previous: [source], more: false};
  return h.run("rxForm")(1, null, () => {}, {doFrom: source});
}

async function checkCopiedDiluent() {
  const h = rxWorkspaceHarness({pharmacist: true}), mix = dilution();
  const rx = record([inject("合成主薬"), inject("合成液甲"), inject("合成液乙"), tablet(2)], [mix]);
  const form = previousForm(h, rx);
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
    const field = key => editor.querySelector('[name="ix_' + key + '"]');
    const status = value => {field("status").value = value; field("status").onchange();};
    const apply = () => button(editor, "指示を反映").click();
    grid.instructionTarget(1).click();
    assert.equal(field("status").value, "");
    assert.equal(field("extra_line_no"), null);
    for (const target of editor.querySelectorAll('[name="ix_target"]').slice(1, 3)) {
      target.checked = !target.checked;
      target.dispatchEvent(new StubEvent("change", {bubbles: true}));
    }
    status("confirmed");
    assert.doesNotMatch(text(editor), /元の指示をすべて表示できません/);
    assert.match(text(editor), /希釈液に指定した2行目が対象外/);
    apply();
    assert.equal(document.activeElement, field("extra_line_no"));
    assert.equal(grid.instructions[0]._needsReconfirm, true);
    field("extra_line_no").value = "3";
    field("extra_line_no").onchange();
    assert.deepEqual(["extra_name", "extra_volume_amount", "extra_volume_meaning"].map(k => field(k).value), ["", "", ""]);
    h.type(form, "合成液乙", field("extra_name"));
    h.type(form, "50", field("extra_volume_amount"));
    field("extra_volume_meaning").value = "preparation";
    h.type(form, "52", field("imix_total_volume_amount"));
    status("unknown");
    status("confirmed");
    apply();
    assert.ok(editor.hidden, text(editor).slice(-160));
    assert.equal(grid.instructions[0]._needsReconfirm, false);
    h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
    await form.onsubmit({preventDefault() {}});
    await settle();
    const saved = h.created()[0][1].values.instructions[0];
    assert.deepEqual(saved, {...instruction("injection_mix", {...mix.value, total_volume: quantity("52"),
      diluent: {line_no: 3, name: "合成液乙", volume: quantity("50"), mode: "added"}}, [1, 3]), origin: {kind: "corrected"}});
    // Unsupported stored fields must still block a change of status, even before showing the details.
    mix.value.diluent.unreadable = "合成";
    grid.loadInstructions([mix], {mode: "copy"});
    grid.instructionTarget(1).click();
    status("unknown");
    apply();
    assert.match(text(editor), /元の指示をすべて表示できません/);
    assert.equal(grid.instructions[0].value.diluent.unreadable, "合成");
  } finally {form.remove(); h.restore();}
}

async function checkRpDiluent({switchScope = false, copy = true} = {}) {
  const h = rxWorkspaceHarness({pharmacist: true}), mix = dilution();
  const targets = [{scope: "rp", number: 1}];
  if (!switchScope) mix.targets = targets;
  const rx = record([inject("合成主薬"), inject("合成液甲"), inject("合成液乙"), inject("合成別剤", 2)], [mix]);
  const form = copy ? previousForm(h, rx) : h.run("rxForm")(1, rx, () => {});
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
    const field = key => editor.querySelector('[name="ix_' + key + '"]');
    const set = (key, value) => {const input = field(key); input.value = value; input.onchange?.();};
    const apply = () => button(editor, "指示を反映").click();
    const include = (index, checked) => {
      const target = editor.querySelectorAll('[name="ix_target"]')[index];
      target.checked = checked;
      target.dispatchEvent(new StubEvent("change", {bubbles: true}));
    };
    grid.instructionTarget(1).click();
    if (switchScope) {
      assert.equal(field("scope").value, "line");
      set("scope", "rp");
      assert.equal(field("target").checked, false);
      include(0, true);
    }
    assert.equal(field("scope").value, "rp");
    assert.equal(field("status").value, copy ? "" : "confirmed");
    if (copy) set("status", "confirmed");
    set("extra_line_no", "3");
    assert.deepEqual(["extra_name", "extra_volume_amount", "extra_volume_meaning"].map(k => field(k).value), ["", "", ""]);
    set("extra_name", "合成液乙");
    set("extra_volume_amount", "50");
    set("extra_volume_meaning", "preparation");
    set("imix_total_volume_amount", "52");
    include(1, true);
    apply();
    assert.equal(document.activeElement, field("line_4_role"));
    assert.equal(grid.instructions[0]._needsReconfirm, copy);
    assert.equal(grid.collectInstructions()[0].value.diluent.line_no, 2);
    include(1, false);
    apply();
    assert.ok(editor.hidden, text(editor).slice(-160));
    assert.equal(grid.instructions[0]._needsReconfirm, false);
    if (copy) h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
    await form.onsubmit({preventDefault() {}});
    await settle();
    const writes = copy ? h.created() : h.updated();
    assert.equal(writes.length, 1);
    assert.deepEqual(writes[0][1].values.instructions, [{...mix, targets, origin: {kind: copy ? "corrected" : "manual"},
      value: {...mix.value, total_volume: quantity("52"),
        diluent: {line_no: 3, name: "合成液乙", volume: quantity("50"), mode: "added"}}}]);
  } finally {form.remove(); h.restore();}
}

async function checkInjectionReviewState(mode = "edit") {
  const h = rxWorkspaceHarness({pharmacist: true}), copy = mode !== "edit";
  h.review(() => null);
  try {
    for (const [state, expected] of [["empty", /投与量の記載なし/], ["cleared", copy ? /投与量の記載なし/ : /解除済み/],
      ["unavailable", /追加指示を確認できません/], ["present", /解除済み/]]) {
      const remove = state === "present";
      const rx = {...record([inject("合成ペン", 1, "subcutaneous")], remove ? [pen()] : undefined), instruction_state: state};
      const form = copy ? previousForm(h, rx, mode === "history") : h.run("rxForm")(1, rx, () => {});
      document.body.append(form);
      try {
        await settle();
        if (copy) h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
        if (remove) {
          form.grid.instructionTarget(1).click();
          button(form.grid.instructionPanel, "この指示を外す").click();
        }
        form.querySelector('[data-rx-view="dose"]').click();
        const editing = text(form.querySelector(".rx-injections"));
        assert.match(editing, expected);
        if (copy && state === "cleared") assert.doesNotMatch(editing, /解除済み/);
        if (remove) assert.doesNotMatch(editing, /追加指示を確認できません|投与量の記載なし/);
        const count = h.reviews.length;
        await form.onsubmit({preventDefault() {}});
        await settle();
        assert.equal(h.reviews.length, count + 1);
        const table = h.reviews.at(-1).controls.find(node => node.className.includes("rx-dose-table"));
        assert.equal(text(openDose(table)), editing, state);
        const [path, {values}] = h.posts.at(-1);
        assert.equal(path, "api/hc/pharmacy/prescription.preview");
        assert.ok(!Object.hasOwn(values, "instruction_state"));
        assert.equal(Object.hasOwn(values, "instructions"), remove);
        if (remove) assert.deepEqual(values.instructions, []);
      } finally {form.remove();}
    }
    assert.equal(h.updated().length, 0);
    assert.equal(h.created().length, 0);
  } finally {h.restore();}
}

async function checkInactiveInfusionNotice() {
  const h = rxWorkspaceHarness({pharmacist: true});
  h.review(() => null);
  try {
    const lines = [inject("合成主薬", 1, "continuous_sc"), inject("合成液甲", 1, "continuous_sc")];
    for (const [status, label] of [["none", "指示なし"], ["unknown", "不明（要確認）"]]) {
      const item = {kind: "continuous_infusion", status, targets: [{scope: "line", number: 2}], origin: {kind: "manual"}};
      const rx = record(lines, [dilution(), item]);
      const check = (view, number) => {
        assert.ok(text(view).includes(`追加指示${number}（持続注射） ${label}`));
        assert.doesNotMatch(text(view), /で投与方法を確認/);
      };
      check(draw(h, rx).querySelector(".rx-injections"), 2);
      const form = h.run("rxForm")(1, rx, () => {});
      document.body.append(form);
      try {
        await settle();
        form.grid.instructionTarget(1).click();
        button(form.grid.instructionPanel, "この指示を外す").click();
        form.querySelector('[data-rx-view="dose"]').click();
        check(form.querySelector(".rx-injections"), 1);
        const count = h.reviews.length;
        await form.onsubmit({preventDefault() {}});
        await settle();
        assert.equal(h.reviews.length, count + 1);
        check(openDose(h.reviews.at(-1).controls.find(node => node.className.includes("rx-dose-table"))), 1);
        assert.deepEqual(h.posts.at(-1)[1].values.instructions, [item]);
      } finally {form.remove();}
    }
    const flow = instruction("continuous_infusion", {route: "continuous_sc", rate: checkedPca().value.basal_rate}, [2]);
    const pending = draw(h, record(lines, [{...flow, _needsReconfirm: true}])).querySelector(".rx-injections");
    assert.match(text(pending), /合成液甲.*追加指示1（持続注射）.*原本で再確認/);
    assert.doesNotMatch(text(pending), /で投与方法を確認/);
    assert.equal(h.updated().length, 0);
  } finally {h.restore();}
}

async function checkInfusionNotices() {
  const h = rxWorkspaceHarness({pharmacist: true});
  h.review(() => null);
  try {
    const line = inject("合成主薬", 1, "continuous_sc");
    const injection = instruction("injection", {route: "continuous_sc", technique: "continuous", dose: quantity("1", "single")});
    const fill = instruction("injection_mix", {prep_mode: "single_fill", container: "syringe", bags: 1,
      components: [active()], total_volume: quantity("2")});
    const flow = instruction("continuous_infusion", {route: "continuous_sc", rate: checkedPca().value.basal_rate});
    const checkBoth = async (items, check) => {
      const rx = record([line], items);
      const form = h.run("rxForm")(1, rx, () => {});
      document.body.append(form);
      try {
        await settle();
        form.querySelector('[data-rx-view="dose"]').click();
        check(form.querySelector(".rx-injections"), form.querySelector(".rx-view-rule"));
        const count = h.reviews.length;
        await form.onsubmit({preventDefault() {}});
        await settle();
        assert.equal(h.reviews.length, count + 1);
        const table = h.reviews.at(-1).controls.find(node => node.className.includes("rx-dose-table"));
        check(openDose(table), table.querySelector(".rx-view-rule"));
        assert.deepEqual(h.posts.at(-1)[1].values.instructions, rx.instructions);
      } finally {form.remove();}
    };
    const blocked = "不可（実施不可）";
    for (const [state, expected, ...others] of [
      ["contraindicated", blocked], ["legacy", "調剤には薬剤師の再確認が必要"],
      ["unconfirmed", "薬剤師未確認（要確認）"], ["unknown", "薬剤師の確認状態不明"], ["confirmed", ""],
      ["contraindicated", blocked, injection], ["contraindicated", blocked, injection, flow],
      ["contraindicated", blocked, fill], ["contraindicated", blocked, fill, flow],
    ]) {
      const item = checkedPca();
      if (state === "legacy") delete item.value.delivery_form.prescriber_order_confirmed;
      else if (state === "contraindicated" && others.length) item.value.confirmation.status = state;
      else if (state !== "confirmed") item.value.confirmation = {status: state};
      await checkBoth([item, ...others], (view, rule) => {
        if (!expected) return assert.match(text(view), /追加指示1で投与方法を確認/);
        assert.ok(text(rule).includes(expected));
        const row = view.querySelector(".rx-pack-member");
        assert.ok(text(row).includes(`追加指示1（麻薬PCA） ${expected}`), text(row));
        if (others.length) assert.match(text(row.querySelector(".rx-injection-order")), /追加指示2/);
        if (others.includes(flow)) {
          assert.deepEqual(text(row).match(/追加指示\d+で投与方法を確認/g), ["追加指示3で投与方法を確認"]);
        } else assert.doesNotMatch(text(view), /で投与方法を確認/);
      });
    }
    const rate = {...flow.value.rate, numerator_unit: "mg", per_kg: true};
    const missing = instruction(flow.kind, {...flow.value, rate});
    const known = instruction(flow.kind, {...flow.value, rate: {...rate, weight_kg: "50"}});
    for (const others of [[], [injection], [fill]]) {
      await checkBoth([missing, ...others], (view, rule) => {
        assert.match(text(rule), /体重の記載がないため、流量を比較できません/);
        const row = view.querySelector(".rx-pack-member");
        assert.doesNotMatch(text(view), /で投与方法を確認/);
        assert.match(text(row.querySelector(".hc-caution")), /追加指示1（持続注射） 体重未記載・流量比較不可/);
      });
      await checkBoth([known, ...others], (view, rule) => {
        assert.match(text(rule), /体重 50kg/);
        assert.match(text(view), /追加指示1で投与方法を確認/);
        assert.doesNotMatch(text(view), /体重未記載|比較不可/);
      });
    }
    const pump = checkedPca();
    pump.value.basal_rate = rate;
    await checkBoth([pump, fill, flow], view => {
      const row = text(view.querySelector(".rx-pack-member"));
      assert.match(row, /追加指示1（麻薬PCA） 調剤には薬剤師の再確認が必要 体重未記載・流量比較不可/);
      assert.deepEqual(row.match(/追加指示\d+で投与方法を確認/g), ["追加指示3で投与方法を確認"]);
    });
    assert.equal(h.updated().length, 0);
  } finally {h.restore();}
}

async function checkStaleInjectionNotice() {
  const h = rxWorkspaceHarness({pharmacist: true}), pca = checkedPca();
  Object.assign(pca.value, {pca_status: "enabled", bolus: {amount: "0.2", unit: "mL", basis: "product"}, lockout_minutes: 15});
  const rx = record([inject("合成主薬", 1, "continuous_sc"), inject("合成液甲", 1, "continuous_sc")], [dilution(), pca]);
  const infusion = instruction("continuous_infusion", {route: "continuous_iv",
    rate: {amount: "1", numerator_unit: "mL", time_unit: "hour"}}, [2], "rp");
  const separate = record([...rx.lines, inject("合成持続薬", 2, "continuous_iv")], [...rx.instructions, infusion]);
  const form = h.run("rxForm")(1, separate, () => {});
  document.body.append(form);
  try {
    await settle();
    const {grid} = form;
    assert.equal(grid.collectInstructions()[1].value.confirmation.status, "confirmed");
    grid.instructionTarget(1).click();
    button(grid.instructionPanel, "この指示を外す").click();
    form.querySelector('[data-rx-view="dose"]').click();
    const panel = form.querySelector(".rx-view-body");
    assert.match(text(panel.querySelector(".rx-view-rule")), /麻薬PCA.*関連する注射指示を再確認/);
    assert.match(text(panel.querySelector(".rx-injections")), /合成主薬.*追加指示を確認できません/);
    assert.doesNotMatch(text(panel), /投与量の記載なし|0\.2mL|薬剤師確認済み/);
    const other = panel.querySelector(".rx-injections").querySelectorAll(".rx-pack-member")[2];
    assert.match(text(other), /合成持続薬.*追加指示2で投与方法を確認/);
    assert.doesNotMatch(text(other), /確認できません/);
    assert.match(text(panel.querySelectorAll(".rx-view-rule")[1]), /追加指示2.*合成持続薬.*流量 1mL\/時間/);
    // Keep the saved dose as a reference, but never submit it after its mix changes.
    assert.equal(grid.instructions[0].value.bolus.amount, "0.2");
    const [pending] = grid.collectInstructions();
    assert.deepEqual(Object.keys(pending.value), ["confirmation"]);
    assert.equal(pending.value.confirmation.status, "unconfirmed");
    assert.ok(h.run("rxProblems")(form).some(p => p.text.includes("PCA")));
    const flow = instruction("continuous_infusion", {route: "continuous_sc", rate: pca.value.basal_rate});
    const view = draw(h, {...rx, instructions: [{...flow, stale: "course"}]});
    assert.match(text(view), /追加指示を確認できません.*持続注射.*用法・期間を再確認/);
    assert.doesNotMatch(text(view), /投与量の記載なし/);
    const mixed = draw(h, {...rx, instructions: [dilution(), {...flow, stale: "course"},
      {...flow, _needsReconfirm: true}, {...flow, status: "unknown", value: null}]});
    assert.match(text(mixed.querySelector(".rx-injection-source")), /追加指示2.*持続注射.*再確認/);
    assert.doesNotMatch(text(mixed.querySelector(".rx-injections")), /で投与方法を確認/);
    const unrelated = draw(h, {...separate, instructions: [{...flow, stale: "course"}]});
    assert.match(text(unrelated.querySelector(".rx-injections").querySelectorAll(".rx-pack-member")[2]), /投与量の記載なし/);
  } finally {form.remove(); h.restore();}
}

async function checkConcurrentInfusion(keepInjection = false) {
  const h = rxWorkspaceHarness({pharmacist: true}), pca = checkedPca();
  const flow = (number, route) => instruction("continuous_infusion", {route, rate: pca.value.basal_rate}, [number], "rp");
  const rx = record([inject("合成主薬", 1, "continuous_sc"), inject("合成液甲", 1, "continuous_sc"),
    inject("合成持続薬", 2, "continuous_iv"), {...tablet(3), started_on: "2026-12-20"}],
    [dilution(), pca, flow(1, "continuous_sc"), flow(2, "continuous_iv")]);
  if (keepInjection) rx.instructions.push(instruction("injection", {route: "continuous_sc", technique: "continuous",
    dose: quantity("1", "single")}));
  const form = h.run("rxForm")(1, rx, () => {});
  document.body.append(form);
  try {
    await settle();
    const {grid} = form;
    grid.instructionTarget(1).click();
    button(grid.instructionPanel, "この指示を外す").click();
    form.querySelector('[data-rx-view="dose"]').click();
    const panel = form.querySelector(".rx-view-body");
    const [main, liquid, other] = panel.querySelector(".rx-injections").querySelectorAll(".rx-pack-member");
    for (const row of [main, liquid]) {
      assert.equal(text(row).match(/追加指示2で投与方法を確認/g)?.length, 1);
      assert.doesNotMatch(text(row), /追加指示3で投与方法を確認/);
      assert.match(text(row.querySelector(".hc-caution")), /追加指示1.*麻薬PCA.*原本.*再確認/);
    }
    if (keepInjection) assert.match(text(main.querySelector(".rx-injection-order")), /追加指示4.*1回1mL/);
    assert.match(text(other), /合成持続薬.*追加指示3で投与方法を確認/);
    assert.doesNotMatch(text(other), /再確認|確認できません|麻薬PCA/);
    assert.doesNotMatch(text(panel), /投与量の記載なし|薬剤師確認済み/);
    assert.equal(grid.collect().lines[3].started_on, "2026-12-20");
    assert.equal(grid.collectInstructions()[0].value.confirmation.status, "unconfirmed");
    assert.ok(h.run("rxProblems")(form).some(p => p.text.includes("PCA")));
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.reviews.length, 0);
    assert.equal(h.updated().length, 0);
  } finally {form.remove(); h.restore();}
}

async function checkDiluentCorrection() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const mix = dilution();
  mix.timings = ["evening"];
  const pca = checkedPca();
  const flow = instruction("continuous_infusion", {route: "continuous_sc", rate: pca.value.basal_rate});
  const rx = record([inject("合成主薬", 1, "continuous_sc"), inject("合成希釈液", 1, "continuous_sc"), tablet(2)], [mix, pca, flow]);
  const form = h.run("rxForm")(1, rx, () => {});
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, [main, liquid] = grid.rows(), panel = form.querySelector(".rx-view-body");
    assert.match(text(grid.rps()[0].querySelector(".rx-rp-head")), /希釈液追加/);
    const dose = () => form.querySelector('[data-rx-view="dose"]').click();
    const snapshot = () => JSON.stringify([grid.collect(), grid.collectInstructions(), form.dataset.unsaved, h.posts.length]);
    const before = snapshot();
    dose();
    const drugs = () => panel.querySelector(".rx-injection-parts").querySelectorAll(".rx-view-drug");
    drugs()[1].click();
    assert.equal(document.activeElement, liquid.inputs.drug_name);
    assert.equal(snapshot(), before);
    // K02. Changing only the linked diluent invalidates the check of the related PCA.
    dose();
    button(panel, "追加指示1").click();
    const editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
    const field = name => editor.querySelector('[name="ix_' + name + '"]');
    assert.equal(editor.hidden, false);
    assert.deepEqual(field("extra_line_no").options.map(o => o.value), ["", "1", "2"]);
    field("extra_line_no").value = "1";
    field("extra_line_no").onchange();
    button(editor, "指示を反映").click();
    assert.match(text(editor), /希釈液の処方行は成分と重複/);
    assert.equal(document.activeElement, field("extra_line_no"));
    field("extra_line_no").value = "2";
    field("extra_line_no").onchange();
    h.type(form, "合成液乙", field("extra_name"));
    button(editor, "指示を反映").click();
    assert.ok(editor.hidden, text(editor).slice(-160));
    const [corrected, linked] = JSON.parse(JSON.stringify(grid.collectInstructions()));
    assert.deepEqual(corrected.value, {...mix.value, diluent: {...mix.value.diluent, name: "合成液乙"}});
    assert.deepEqual(corrected.timings, ["evening"]);
    assert.equal(linked.value.confirmation.status, "unconfirmed");
    assert.equal(grid.collect().lines[2].drug_name, "合成内服Z");
    main.before(liquid);
    dose();
    assert.match(text(panel), /関連する注射指示を再確認/);
    const [liquidSource, mainSource] = panel.querySelectorAll(".rx-injection-source");
    assert.match(text(liquidSource), /合成希釈液.*追加指示2.*麻薬PCA.*再確認/);
    assert.doesNotMatch(text(liquidSource), /追加指示3/);
    assert.match(text(mainSource), /合成主薬.*追加指示2.*麻薬PCA.*再確認/);
    assert.match(text(mainSource), /追加指示3で投与方法を確認/);
    assert.match(text(panel.querySelectorAll(".rx-view-rule")[1]), /追加指示3.*持続注射/);
    assert.ok(h.run("rxProblems")(form).some(p => p.text.includes("PCA")));
    assert.match(text(panel.querySelector(".rx-injection-order")), /夕.*合成液乙.*1行目.*2行目 合成主薬.*主薬.*1行目 合成希釈液/s);
    assert.equal(drugs()[0].rxSource, main);
    assert.equal(drugs()[1].rxSource, liquid);
    const stale = drugs()[0];
    h.model.patient = 2;
    stale.click();
    assert.equal(panel.hidden, false, "another patient cannot receive a jump from this form");
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {form.remove(); h.restore();}
}

async function checkInjectionWorkflow() {
  const h = rxWorkspaceHarness({pharmacist: true}), shell = h.run("shell"), heading = shell.heading, main = sandbox.hcMain;
  const page = document.createElement("div");
  document.body.append(page);
  try {
    const mix = dilution(), self = pen();
    self.targets[0].number = 3;
    const draft = record([inject("合成主薬"), inject("合成希釈液"), inject("合成ペン", 2, "subcutaneous"), tablet(3)], [mix, self]);
    delete draft.prescription_id;
    delete draft.version;
    const form = h.run("rxForm")(1, draft, () => {});
    page.append(form);
    await settle();
    form.querySelector('[data-rx-view="dose"]').click();
    const check = (section, editable) => {
      assert.match(text(section), /合成主薬.*希釈液追加.*102mL.*合成液甲.*合成ペン.*交付2本.*投与量の記載なし/);
      assert.equal(Boolean(section.querySelector("button")), editable);
      assert.doesNotMatch(text(section), /内服Z/);
    };
    check(form.querySelector(".rx-injections"), true);
    h.review(() => true);
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.created().length, 1, text(form.querySelector(".form-problems")).slice(-200));
    const submitted = h.created()[0][1].values;
    assert.deepEqual(submitted.instructions.map(i => i.value), [mix.value, self.value]);
    const preview = h.reviews.at(-1).controls.find(node => node.className.includes("rx-dose-table"));
    check(openDose(preview), true);
    const saved = {...draft, ...submitted, prescription_id: 50, version: 1};
    h.answers["hc/settings"] = {settings: {}};
    h.answers["hc/pharmacy/prescriptions"] = {items: [saved], more: false, previous: []};
    const history = h.run("rxHistory")(1, () => true);
    page.replaceChildren(history);
    await history.registerReady;
    const entry = history.querySelector(".rx-record");
    entry.open = true;
    entry.ontoggle();
    await settle();
    check(openDose(entry.querySelector(".rx-dose-table")), false);

    const order = {order_id: 8, prescription_id: 50, patient_id: 1, patient_name: h.patient.name, issued_on: saved.issued_on,
      kind: "regular", current_digest: "synthetic", current_version: 1, priority: "normal", status: "open", step: "input",
      version: 1, started: false, events: [], workers: []};
    shell.heading = () => {};
    sandbox.hcMain = node => page.replaceChildren(node);
    h.answers["hc/pharmacy/dispensing.board"] = {items: [order]};
    h.answers["hc/pharmacy/dispensing.order"] = {record: order, prescription: saved, allow_exception: false};
    h.answers["hc/pharmacy/episodes"] = {items: []};
    h.run("showDispensingBoard")();
    await settle();
    await page.querySelector(".dispensing-entry").onclick();
    await settle();
    check(openDose(page.querySelector(".dispensing-detail").querySelector(".rx-dose-table")), false);
    h.answers["hc/pharmacy/dispensing.board"] = {items: [], focus_order_id: null};
    h.run("showDispensingBoard")({patient: 1, prescription: 50});
    await settle();
    const creation = page.querySelector(".dispensing-detail");
    assert.ok(button(creation, "指図を作成"), text(creation).slice(-160));
    check(openDose(creation.querySelector(".rx-dose-table")), false);
    assert.equal(h.created().length + h.updated().length, 1);
  } finally {
    for (const editor of sandbox.editingControls(page)) sandbox.trackEditor(editor, false);
    page.remove();
    shell.heading = heading;
    sandbox.hcMain = main;
    h.restore();
  }
}

module.exports = [
  whenPharmacy(collected("K01 注射の交付・投与・一部受領と旧形式", checkInjectionDelivery)),
  whenPharmacy(collected("注射の経路・時点・行参照と別調製", checkInjectionScope)),
  whenPharmacy(collected("調製6種と1調製の液量・希釈液の区別", checkInjectionPreparation)),
  whenPharmacy(collected("旧記録の成分量の単位を内訳の外で確認", checkIngredientUnitHistory)),
  whenPharmacy(collected("K02 希釈液の指定行を替えても前の名前と量を送らない", checkDiluentRelink)),
  whenPharmacy(collected("前回Doで再確認する調製6種と期間指定の剤見出し", checkCopiedMixHeadings)),
  whenPharmacy(collected("前回Doで対象を替えてから希釈液を訂正し、読めない元指示は残す", checkCopiedDiluent)),
  whenPharmacy(collected("前回Doの剤内で希釈液を替え、追加した剤の成分入力は省かない", checkRpDiluent)),
  whenPharmacy(collected("行指定から剤指定に切り替えて希釈液を訂正", () => checkRpDiluent({switchScope: true, copy: false}))),
  whenPharmacy(collected("前回Doで確定前に行指定から剤指定に切り替えて希釈液を訂正", () => checkRpDiluent({switchScope: true}))),
  whenPharmacy(collected("注射指示の取得状態と最後の指示の解除を登録確認まで保つ", checkInjectionReviewState)),
  whenPharmacy(collected("前回Doで今回外した指示と元の版で解除済みの指示を区別", () => checkInjectionReviewState("do"))),
  whenPharmacy(collected("履歴からの下書きにも元の版の解除を引き継がない", () => checkInjectionReviewState("history"))),
  whenPharmacy(collected("混注を外した後の麻薬PCAと失効した持続注射の投与量を断定しない", checkStaleInjectionNotice)),
  whenPharmacy(collected("麻薬PCAの実施不可・再確認・未確認と体重未記載を編集と登録前の薬品行に表示", checkInfusionNotices)),
  whenPharmacy(collected("混注の解除前後で指示なし・不明・再確認待ちを投与方法の確認先にしない", checkInactiveInfusionNotice)),
  whenPharmacy(collected("同じ剤の持続注射の番号と麻薬PCAの再確認を併記", () => checkConcurrentInfusion())),
  whenPharmacy(collected("混注を外して注射指示を残しても持続注射の番号と麻薬PCAの再確認を併記", () => checkConcurrentInfusion(true))),
  whenPharmacy(collected("K02 希釈液だけの訂正・関連確認と行移動", checkDiluentCorrection)),
  whenPharmacy(collected("注射を登録前の確認・処方履歴・調剤指図で照合", checkInjectionWorkflow)),
];
