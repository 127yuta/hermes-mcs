"use strict";
const assert = require("node:assert/strict");
const {document, Element, StubEvent, content, button, settle, listeners} = require("../runtime");
const {rxWorkspaceHarness, rxPreviousRecord, rxChecked} = require("../rx_support");
const {collected, whenPharmacy} = require("../registry");

const route = "hc/pharmacy/residuals";
function evidence(rx) {
  const {patient_id, prescription_id, version} = rx;
  const lines = rx.lines.map((l, i) => ({...l, ordinal: i + 1, position: i + 4, line_key: "rx:7:pos:" + (i + 4), unit: l.dosage.unit}));
  const identity = {patient_id, prescription_id};
  const basis = {...identity, original_prescription: {prescription_id, version, voided: false, lines},
    effective_after_inquiry: {lines: lines.map(l => ({...l, conflict: false}))},
    dispensing_plan: lines.map(l => ({...l, recheck_required: false})), explicit_deliveries: [], dispensing_records: []};
  const use = {line_key: lines[0].line_key, line_no: 1, prescription_id, current_version: version,
    drug_system: lines[0].code_system, drug_key: lines[0].drug_code, use_id: 31, state: "active", cancelled_at: null,
    item_key: "synthetic", current_item_version: 2, used_quantity: 7, unit: "錠"};
  const item = {item_key: use.item_key, version: 2, candidate_lines: [1], unit: "錠", drug_code: use.drug_key,
    code_system: use.drug_system, remaining: 0, reasons: ["in_use"], visit_date: "2026-11-20", storage: "合成保管場所"};
  return {...identity, version, counts: [item], reconciliation: {basis, uses: [use],
    lines: lines.map((l, i) => ({line_key: l.line_key, position: l.position, use_id: i ? null : 31,
      effective_days: l.days, double_reduction_guard: !i, reasons: []}))}};
}
async function checkDeliveryReview(flags, expected, absent, inspect, prepare) {
  const h = rxWorkspaceHarness({pharmacist: true}), prior = document.activeElement;
  try {
    const rx = rxPreviousRecord();
    rx.lines[0].days = 14;
    const data = h.answers[route] = evidence(rx);
    data.counts = [];
    data.reconciliation.uses = [];
    Object.assign(data.reconciliation.lines[0], {use_id: null, double_reduction_guard: false, route: "review", ...flags});
    prepare?.(data.reconciliation.basis, data.reconciliation.uses);
    const form = h.run("rxForm")(1, rx, () => {});
    document.body.append(form);
    await settle();
    button(form, "処方内容").click();
    const [row] = form.grid.rows();
    row.openMore();
    await button(row.moreBox, "残薬調整を確認").onclick();
    const text = content(row.moreBox);
    assert.match(text, expected);
    assert.doesNotMatch(text, absent);
    if (inspect) await inspect(h, row.moreBox, rx);
    assert.equal(h.reads.filter(([r]) => r === route).length, 1);
    assert.equal(h.posts.length, 0);
    assert.equal(form.grid.rpOf(row).inputs.days.value, "14");
  } finally {
    document.activeElement = prior;
    h.restore();
  }
}
async function checkReflectedStock() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const rx = rxPreviousRecord(), data = evidence(rx), rec = data.reconciliation;
    const source = rec.basis.original_prescription.lines[0];
    const use = Object.assign(rec.uses[0], {version: 2, prescription_id: 19, prescription_version: 4,
      current_version: 4, line_no: 3, inquiry_id: 9});
    rec.basis.inquiries = {items: [{inquiry_id: 9, status: "partial", prescription_id: data.prescription_id,
      sent_prescription_version: data.version, reflected_prescription_id: 19, reflected_version: 4}]};
    data.counts[0].uses = [{...use}];
    const read = () => h.run("residualCorrectionFacts")(data, source, null, {fromOrder: true});
    const facts = read();
    assert.match(facts.items.map(content).join(" "), /使用先.*処方19・第4版 3行目.*使用記録31/s);
    assert.ok(!facts.canEstimate && !facts.change);
    data.counts[0].uses[0].cancelled_at = 123;
    assert.throws(read);
    data.counts[0].uses[0].cancelled_at = null;
    rec.basis.inquiries.items[0].reflected_prescription_id++;
    assert.throws(read);
  } finally {h.restore();}
}
async function checkResidualReferences() {
  const route = "hc/pharmacy/inquiries.of-prescription";
  const open = async (area, label) => {
    const details = area.querySelectorAll("details").find(d => label.test(content(d.querySelector("summary"))));
    assert.ok(details, String(label));
    details.open = true;
    await details.ontoggle?.();
    await settle();
    return details;
  };
  const inquiry = {kind: "inquiry", category: "residual", inquiry_id: 9, patient_id: 1, prescription_id: 7, version: 3,
    content: "合成の照会本文", target_drug: "合成薬A", status: "sent", answer: "合成の回答", answered_at: "2026-12-10T09:00"};
  await checkDeliveryReview({delivery_conflict: true, reasons: ["delivery_conflict"], delivery_reasons: ["zero_and_delivery"]},
    /交付と非交付の記録が一致しません.*調剤資料2・第3版.*手帳に明細なし.*調剤資料4・第1版.*合成錠.*未確認（用法・用量区分・その他の項目）/s,
    /調剤資料5|別の薬|usage|amount_basis|unrecognized/, async (h, area) => {
      const count = h.reads.length;
      const record = await open(area, /調剤資料4/);
      assert.match(content(record), /合成錠 .*未確認（用法・用量区分・その他の項目）/);
      assert.equal(h.reads.length, count, "the evidence already contains the dispensing line");
    }, basis => {
      const {position, line_key} = basis.original_prescription.lines[0];
      basis.dispensing_records = [
        {position, line_key, read_source_id: 2, version: 3, not_dispensed: true, unmatched_reason: "missing"},
        {position, line_key, read_source_id: 4, version: 1, source_position: 1,
          source: {drug_name: "合成錠", unknown_reasons: ["usage", "amount_basis", "unrecognized"]}},
        {position: 2, line_key, read_source_id: 5, version: 1, source: {drug_name: "別の薬"}},
      ];
    });
  await checkDeliveryReview({route: "prior_inquiry", reasons: ["zero_delivery"], prior_inquiry_id: 9},
    /交付ゼロの可能性/, /見つかりません/, async (h, area) => {
      const label = /照会9の内容/;
      assert.ok(!h.reads.some(([p]) => p === route));
      h.answers[route] = {items: [inquiry]};
      const detail = await open(area, label);
      assert.deepEqual(h.reads.filter(([p]) => p === route), [[route, {patient: 1, prescription: 7, id: 9}]]);
      assert.match(content(detail), /合成の回答/);
      assert.equal(detail.querySelectorAll("button").length, 0);
      for (const change of [{version: 4}, {patient_id: 2}, {prescription_id: 8}, {inquiry_id: 10}, {kind: "proposal"}]) {
        h.answers[route] = {items: [{...inquiry, ...change}]};
        await open(area, label);
        assert.doesNotMatch(content(detail), /合成の回答/);
      }
    }, basis => {
      basis.inquiries = {items: [{inquiry_id: 9, version: 3}]};
      basis.effective_after_inquiry.lines[0].applied_inquiry_id = 9;
    });
  await checkDeliveryReview({route: "prior_inquiry"}, /照会状況を確認/, /見つかりません/, async (h, area) => {
    assert.ok(!h.reads.some(([path]) => path === route));
    h.answers[route] = {items: [inquiry], more: false};
    const shown = await open(area, /この処方の提案・照会/);
    assert.deepEqual(h.reads.filter(([path]) => path === route), [[route, {patient: 1, prescription: 7, offset: 0}]]);
    assert.match(content(shown), /合成の照会本文/);
    assert.doesNotMatch(content(shown), /下書きを作る|回答を記録|日数を入力/);
  });
  const record = {visit_id: 22, record_id: 11, version: 3, fields: ["guidance", "points"],
    provisions: [{report_id: 7, report_version: 5, provided_on: "2026-12-22"}]};
  const follow_up = {records: [record], explanation_records: [11], next_visit_prompt_records: [11],
    notebook_used: true, notebook_sources: [], provision_recorded: true, deadline_rule: "next_business_day", due_on: null};
  const day = "2026-12-22";
  const provisions = ["合成宛先A", "合成宛先B"].map((recipient, i) => ({
    report_id: 7 + i, report_version: 5, provided_on: day, provision_target_date: day, provision_id: 10 + i, recipient,
  }));
  await checkDeliveryReview({route: "review", provision_changes: ["use_cancelled"],
    prior_reports: [{...record, provisions: [provisions[0]]}]},
    /残薬の使用取消.*提供した報告と現在の内訳.*報告7・第5版.*合成宛先A/s, /説明済み|提供済み|合成宛先B|使用記録あり/);
  await checkDeliveryReview({route: "review", reasons: ["regimen_unconfirmed"],
    follow_up: {...follow_up, records: [{...record, provisions}]}}, /合成宛先A.*合成宛先B/s, /説明済み/, async (h, area) => {
    h.answers["hc/pharmacy/report-document"] = ({id}) => {
      if (id === 8) throw Object.assign(new Error(), {status: 403});
      return {document: {patient_id: 1, record_id: 11, report_id: 7, version: 5, status: "confirmed", source_version: 1,
        visit: {visit_id: 22, version: 1, created_at: 1, visit_date: day, status: "done"},
        provided_date_state: "valid", provision_target_date: day, title: "合成報告本文A", fields: [["宛先", "合成宛先A"]]}};
    };
    await open(area, /合成宛先A/);
    assert.match(content(area), /合成報告本文A/);
    await open(area, /合成宛先B/);
    assert.doesNotMatch(content(area), /合成報告本文A|合成宛先[AB]|訪問記録11|提供記録10/);
    assert.match(content(area), /権限/);
  });
  await checkDeliveryReview({route: "review", reasons: ["regimen_unconfirmed"], follow_up},
    /用法.*未確認/, /説明済み|依頼済み|提供済み|期限.*2026|見つかりません/, async (h, area) => {
      const path = "hc/pharmacy/visit-records";
      assert.ok(!h.reads.some(([p]) => p === path));
      assert.match(content(area), /手帳/);
      assert.match(content(area), /報告7.*2026-12-22/);
      assert.match(content(area), /訂正元の処方7.*確定版を照合できません/s);
      const data = h.answers["hc/pharmacy/residuals"];
      const facts = h.run("residualCorrectionFacts")(data, data.reconciliation.basis.original_prescription.lines[0],
        null, {current: () => true, fromOrder: true});
      assert.match(content(facts.items[0]), /^指図の処方7/);
      h.answers[path] = {records: [{...record, patient_id: 1, status: "confirmed", guidance: "合成の指導", points: "合成の留意点"}]};
      const detail = await open(area, /訪問記録11/);
      assert.deepEqual(h.reads.filter(([p]) => p === path), [[path, {patient_id: 1, record_id: 11}]]);
      assert.match(content(detail), /合成の指導/);
      assert.match(content(detail), /合成の留意点/);
      detail.open = false;
      await detail.ontoggle();
      h.answers[path].records[0].version++;
      await open(area, /訪問記録11/);
      assert.doesNotMatch(content(detail), /合成の指導/);
    });
}
async function checkEvidence() {
  const h = rxWorkspaceHarness({pharmacist: true}), prior = document.activeElement;
  try {
    const rx = rxPreviousRecord();
    rx.lines[1].drug_name = rx.lines[0].drug_name;
    const form = h.run("rxForm")(1, rx, () => {});
    document.body.append(form);
    await settle();
    button(form, "処方内容").click();
    const [first, second] = form.grid.rows();
    const area = first.moreBox, before = form.grid.collect().lines;
    first.openMore();
    const load = button(area, "残薬調整を確認");
    assert.ok(load && !load.closest(".actor-restricted").hidden);
    assert.equal(h.reads.filter(([r]) => r === route).length, 0);
    const data = h.answers[route] = evidence(rx), rec = data.reconciliation;
    load.focus();
    await load.onclick();
    assert.deepEqual(h.reads.filter(([r]) => r === route), [[route, {patient: 1, prescription: 7, part: "evidence"}]]);
    assert.equal(load.scrollOptions?.block, "nearest", "keep the focused button, not the whole long breakdown, visible");
    assert.equal(load.closest(".actor-restricted").scrollOptions, undefined);
    rec.lines[0].delivery_conflict = true;
    rec.lines[0].delivery_reasons = ["zero_and_delivery"];
    await load.onclick();
    const warning = () => [...area.querySelectorAll(".hc-caution")].find(p => content(p).includes("交付と非交付"));
    assert.equal(warning().scrollOptions?.block, "nearest");
    assert.equal(document.activeElement, load);
    const port = form.grid.table.parentElement;
    for (const leave of [() => port.scrollTop++, () => {
      for (const handler of [...listeners.wheel]) handler({type: "wheel", target: port});
    }, () => first.inputs.drug_name.focus()]) {
      let respond;
      load.focus();
      load.scrollOptions = null;
      h.answers[route] = () => new Promise(resolve => {respond = resolve;});
      const waiting = load.onclick();
      leave();
      respond(data);
      await waiting;
      assert.equal(load.scrollOptions, null, "a late reload cannot take the reader back");
      assert.equal(warning().scrollOptions, undefined);
    }
    delete rec.lines[0].delivery_conflict;
    h.answers[route] = data;
    await load.onclick();
    assert.match(content(area), /処方　28日分.*交付案　28日分.*手持ち（使用後）　0錠.*使用記録あり　7錠/s);
    assert.doesNotMatch(content(area), /交付実績|7日分/);
    const byName = () => {
      const d = evidence(rx), match = d.reconciliation;
      Object.assign(d.counts[0], {drug_name: rx.lines[0].drug_name, drug_code: "", code_system: "", reasons: ["name_only", "in_use"]});
      Object.assign(match.uses[0], {state: "recheck", reasons: ["name_only"], suggested_days: 7});
      Object.assign(match.lines[0], {use_id: null, active_days: null, reasons: ["name_only"]});
      return d;
    };
    h.answers[route] = byName();
    await load.onclick();
    assert.match(content(area), /規格を確認.*使用量　7錠/s);
    assert.doesNotMatch(content(area), /手持ち（使用後）|使用記録あり|7日分|交付日数を試算/);
    for (const alter of [d => d.reconciliation.uses[0].cancelled_at = 123,
      d => d.reconciliation.uses[0].line_no++, d => d.reconciliation.uses[0].current_version++,
      d => d.reconciliation.uses[0].line_key = null, d => d.reconciliation.uses[0].drug_key = "690000099",
      d => d.counts[0].version++, d => d.counts[0].drug_name += "別", d => d.counts[0].drug_code = "690000099",
      d => d.reconciliation.uses.push({...d.reconciliation.uses[0], use_id: 32})]) {
      const data = h.answers[route] = byName();
      alter(data);
      await load.onclick();
      assert.doesNotMatch(content(area), /7錠|7日分|手持ち（使用後）/);
    }
    // Competing 28→21 and 28→14 day answers leave the original 28 days in force.
    const conflict = h.answers[route] = evidence(rx);
    const {basis, lines} = conflict.reconciliation;
    conflict.counts = [];
    conflict.reconciliation.uses = [];
    Object.assign(lines[0], {use_id: null, double_reduction_guard: false, prior_inquiry_id: null});
    Object.assign(basis.effective_after_inquiry.lines[0], {conflict: true, conflicting_inquiry_ids: [11, 12]});
    Object.assign(basis.dispensing_plan[0], {days: null, recheck_required: true});
    await load.onclick();
    assert.match(content(area), /1行目.*要確認.*照会の回答.*処方　28日分/s);
    assert.doesNotMatch(content(area), /見つかりません|交付案|照会後の処方|根拠|使用記録あり/);
    second.openMore();
    await button(second.moreBox, "残薬調整を確認").onclick();
    assert.match(content(second.moreBox), /見つかりません/);
    assert.doesNotMatch(content(second.moreBox), /要確認|手持ち|使用記録あり/);
    h.answers[route] = data;
    rec.lines[0].reasons = ["residual_item_unconfirmed"];
    data.counts[0].remaining = null;
    rec.basis.dispensing_plan[0].days = null;
    await load.onclick();
    assert.match(content(area), /要確認.*照会の回答/s);
    assert.doesNotMatch(content(area), /0錠|交付案　\d|交付実績/);
    rec.lines[0].reasons = [];
    rec.lines[0].prior_inquiry_id = 11;
    rec.lines[0].effective_days = rec.basis.dispensing_plan[0].days = 7;
    Object.assign(rec.basis.effective_after_inquiry.lines[0], {applied_inquiry_id: 11, days: 7, reason: "合成の反映理由"});
    rec.uses[0].used_quantity = 21;
    data.counts[0].remaining = 0;
    await load.onclick();
    assert.match(content(area), /処方　28日分.*照会後の処方　7日分.*交付案　7日分.*手持ち（使用後）　0錠.*使用記録あり　21錠/s);
    assert.doesNotMatch(content(area), /交付実績|要確認/);
    rec.lines[0].effective_days = rec.basis.dispensing_plan[0].days = 21;
    rec.basis.effective_after_inquiry.lines[0].days = 21;
    rec.uses[0].used_quantity = 7;
    rec.basis.explicit_deliveries.push({line_key: "rx:7:pos:4", position: 4, days: 20});
    await load.onclick();
    assert.match(content(area), /照会後の処方　21日分.*合成の反映理由.*交付案　21日分.*交付実績　20日分/s);
    for (const change of [d => d.patient_id++, d => d.prescription_id++, d => d.version++,
      d => d.reconciliation.basis.original_prescription.voided = true,
      d => d.reconciliation.basis.original_prescription.lines[0].drug_code = rx.lines[1].drug_code,
      d => d.reconciliation.lines.push(d.reconciliation.lines[0]), d => d.reconciliation.lines[0].position++,
      d => d.reconciliation.uses[0].line_no++, d => d.reconciliation = {unavailable: true}]) {
      const mismatch = h.answers[route] = evidence(rx);
      change(mismatch);
      await load.onclick();
      assert.match(content(area), /照合できません/);
      assert.doesNotMatch(content(area), /使用記録あり|交付実績/);
    }
    let finish;
    h.answers[route] = () => new Promise(resolve => {finish = resolve;});
    const old = load.onclick();
    const cancelled = h.answers[route] = evidence(rx);
    cancelled.reconciliation.uses[0].state = "cancelled";
    Object.assign(cancelled.reconciliation.lines[0], {use_id: null, double_reduction_guard: false});
    await load.onclick();
    finish(data);
    await old;
    assert.match(content(area), /見つかりません/);
    assert.doesNotMatch(content(area), /使用記録あり|交付実績/);
    for (const [object, key, value] of [[h.model, "patient", 2], [h.model, "actor", 2], [rx, "version", 4],
      [first.inputs.drug_code, "value", rx.lines[1].drug_code], [second, "loadedPosition", 1]]) {
      const original = object[key];
      h.answers[route] = () => new Promise(resolve => {finish = resolve;});
      const pending = load.onclick();
      object[key] = value;
      finish(data);
      await pending;
      assert.doesNotMatch(content(area), /使用記録あり|交付実績|確認しています/);
      object[key] = original;
      load.closest(".actor-restricted").refreshActor();
    }
    h.answers[route] = data;
    const closing = load.onclick();
    first.parts.detail.click();
    await closing;
    assert.doesNotMatch(content(area), /使用記録あり|交付実績|確認しています/);
    first.openMore();
    h.model.staff[0].qualifications = [];
    load.closest(".actor-restricted").refreshActor();
    assert.ok(load.closest(".actor-restricted").hidden);
    const priorReads = h.reads.length;
    await load.onclick();
    assert.equal(h.reads.length, priorReads);
    h.model.staff[0].qualifications = ["pharmacy.pharmacist"];
    const copy = h.run("rxForm")(1, rx, () => {}, {copiedFrom: {id: 7, version: 3, issued_on: rx.issued_on}});
    copy.grid.rows()[0].openMore();
    assert.doesNotMatch(content(copy), /残薬調整を確認/);
    assert.deepEqual(form.grid.collect().lines, before);
    assert.equal(h.posts.length, 0);
    form.remove();

    // An older line has neither a dose nor a stored Rp number. Only the server's
    // explicit mapping identifies its Rp, and the stock unit says nothing about dosage.
    const legacy = rxPreviousRecord({rp_numbers: [1], mixes: [], prep_groups: []});
    legacy.lines = [{drug_name: "合成薬A", dosage: null, direction: null, days: null, timings: [], rp_no: null,
      drug_code: null, code_system: null, quantity_unit: "", total_unit: ""}];
    const inspectLegacy = async (units, unit) => {
      const stockUnit = unit || "日分";
      const oldRecord = {...legacy, lines: [{...legacy.lines[0], ...units}]};
      const older = h.run("rxForm")(1, oldRecord, () => assert.fail("read only"));
      document.body.append(older);
      await settle();
      button(older, "処方内容").click();
      const [line] = older.grid.rows();
      line.openMore();
      const read = button(line.moreBox, "残薬調整を確認");
      assert.ok(read && !read.parentNode.hidden, "legacy " + stockUnit);
      const legacyData = h.answers[route] = evidence({...oldRecord, lines: [{...oldRecord.lines[0], rp_no: 1,
        drug_code: "", code_system: "", dosage: {unit}}]});
      const reasons = unit ? ["name_only"] : ["name_only", "check_unit"];
      Object.assign(legacyData.counts[0], {drug_name: "合成薬A", unit: stockUnit, reasons});
      Object.assign(legacyData.reconciliation.uses[0], {state: "recheck", unit: stockUnit, drug_key: "合成薬A", reasons});
      Object.assign(legacyData.reconciliation.lines[0], {use_id: null, double_reduction_guard: false, reasons});
      await read.onclick();
      assert.ok(content(line.moreBox).includes("使用量　7" + stockUnit + "・服用日数未確認"));
      assert.doesNotMatch(content(line.moreBox), /手持ち（使用後）|使用記録あり|交付日数を試算|剤を分ける/);
      return {older, read, line, legacyData, reasons};
    };
    for (const [units, unit] of [
      [{daily_quantity: 1, quantity_unit: "錠"}, "錠"],
      [{total_quantity: 14, total_unit: "g"}, "g"],
      [{daily_quantity: 1, quantity_unit: "錠", total_quantity: 14, total_unit: "g"}, "錠"],
    ]) {
      const {older, read, line, legacyData} = await inspectLegacy(units, unit);
      const original = legacyData.reconciliation.basis.original_prescription.lines[0];
      original.unit = "包";
      await read.onclick();
      assert.doesNotMatch(content(line.moreBox), /使用量/);
      original.unit = unit;
      line.inputs.unit.value = unit;
      await read.onclick();
      assert.doesNotMatch(content(line.moreBox), /使用量/);
      older.remove();
    }
    const {older, read, line, legacyData, reasons} = await inspectLegacy({}, null);
    assert.match(content(line.moreBox), /規格と処方の単位.*使用量　7日分.*服用日数未確認/s);
    assert.doesNotMatch(content(line.moreBox), /手持ち（使用後）|使用記録あり|交付日数を試算/);
    const recCheck = legacyData.reconciliation;
    const afterInquiry = recCheck.basis.effective_after_inquiry.lines[0];
    for (const [conflict, missing] of [[true, false], [false, true], [true, true]]) {
      afterInquiry.conflict = conflict;
      recCheck.lines[0].reasons = missing ? [...reasons, "residual_item_unconfirmed"] : reasons;
      await read.onclick();
      const facts = content(line.moreBox);
      assert.match(facts, /薬剤名のみ一致　規格と処方の単位を確認/);
      assert.equal(facts.match(/要確認　照会の回答と反映先/g)?.length, 1);
      assert.equal(facts.includes("回答が競合"), conflict);
      assert.equal(facts.includes("減数に使った残薬が不明"), missing);
      assert.match(facts, /使用量　7日分.*服用日数未確認/s);
      assert.doesNotMatch(facts, /手持ち（使用後）|使用記録あり|交付日数を試算/);
    }
    afterInquiry.conflict = false;
    recCheck.lines[0].reasons = reasons;
    const target = legacyData.reconciliation.basis.original_prescription.lines[0];
    for (const field of [{unit: "錠"}, {rp_no: 2}, {line_key: "rx:7:pos:5"}]) {
      const saved = {...target};
      Object.assign(target, field);
      await read.onclick();
      assert.doesNotMatch(content(line.moreBox), /7日分/);
      Object.assign(target, saved);
    }
    assert.equal(h.posts.length, 0);
    older.remove();

    // The saved prescription was edited while the inquiry was still pending.
    const edited = rxPreviousRecord();
    Object.assign(edited.lines[0], {days: 7, ended_on: "2026-11-26"});
    const pendingForm = h.run("rxForm")(1, edited, () => {});
    document.body.append(pendingForm);
    await settle();
    button(pendingForm, "処方内容").click();
    const [row] = pendingForm.grid.rows();
    row.openMore();
    const pending = h.answers[route] = evidence(edited);
    pending.reconciliation.uses[0].used_quantity = 21;
    pending.reconciliation.basis.effective_after_inquiry.applied_inquiry_ids = [];
    Object.assign(pending.reconciliation.lines[0], {prior_inquiry_id: null, reasons: ["residual_item_unconfirmed"]});
    await button(row.moreBox, "残薬調整を確認").onclick();
    assert.match(content(row.moreBox), /要確認.*照会の回答.*処方　7日分.*交付案　7日分.*使用記録あり　21錠/s);
    assert.doesNotMatch(content(row.moreBox), /照会後の処方|根拠|交付実績|交付案　0日分/);
    assert.equal(h.posts.length, 0);
    pendingForm.remove();
  } finally {
    document.activeElement = prior;
    h.restore();
  }
}
function splitResponse(rx, position = 1) {
  const lines = rx.lines.map((line, i) => ({...line, rp_no: i < 2 ? i + 1 : 3, ...(i + 1 === position && {days: 21, ended_on: null})}));
  return {ok: true, data: {rp_split: {plan: {lines, prep_groups: rx.prep_groups, mixes: [{...rx.mixes[0], rp_no: 3}],
    review: [`lines.${position}.period`], review_instructions: [], trace: lines.map((line, i) => ({old_line: i + 1, old_rp: rx.lines[i].rp_no,
      original_line: i + 1, original_rp: rx.lines[i].rp_no, rp_no: line.rp_no, line_no: i + 1}))}, error: null}}};
}
const inquiry = {patient_id: 1, prescription_id: 7, inquiry_id: 14, version: 5, sent_prescription_version: 3,
  kind: "inquiry", status: "sent", sent_at: "2026-11-19T09:10", answered_at: "2026-11-19T11:20",
  content: "見本錠Aの日数を短縮しますか", answer: "見本錠Aだけ21日分に変更", answer_source: "合成の回答記録"};

const recheck = "pharmacy/prescription.recheck";
const revision = "c".repeat(64), handle = "Z".repeat(32);
function recheckResult(status, target = 4) {
  const comparable = status !== "uncomparable";
  const axes = Object.fromEntries(["packaging", "dates", "current_quantity", "old_packet_impact"].map(key =>
    [key, {status, reasons: status === "changed" ? ["inquiry_changed"] : [], propagated_from: []}]));
  return {ok: true, data: {status, comparable, revision_changed: comparable ? status === "changed" : null,
    targets: comparable ? {[target]: {target_id: target, status, axes}} : {}, groups: {}, shared_rps: {}}};
}
function splitEvidence(h, rx, target = 4) {
  const reads = [];
  h.answers["hc/pharmacy/prescriptions"] = {items: [rx], previous: []};
  h.writes[recheck] = body => {
    reads.push(body);
    if (body.action === "prepare") return {ok: true, data: {status: "prepared", revision, positions: rx.lines.map((_, i) => i + 4)}};
    if (body.action === "capture") return {ok: true, data: {status: "captured", recheck_id: handle}};
    if (body.action === "compare") return recheckResult("unchanged", target);
    return {ok: true, data: {status: "discarded"}};
  };
  return reads;
}

async function checkEstimateWithInstruction() {
  const estimate = /残薬から依頼日数を試算/;
  const instruction = (status, flags = {}) => basis => {
    basis.original_instructions = {status};
    Object.assign(basis.effective_after_inquiry.lines[0], {regimen_changed: false, regimen_unconfirmed: false, ...flags});
  };
  const inquiry = {route: "prior_inquiry"};
  const inform = {route: "review", reasons: ["medication_history_unconfirmed", "residual_condition_unconfirmed",
    "storage_unconfirmed", "appearance_unconfirmed", "regimen_unconfirmed"]};
  await checkDeliveryReview(inquiry, /この薬の照会状況を確認.*残薬から依頼日数を試算/s,
    /調整の記録は見つかりません/, null, instruction("inquiry"));
  await checkDeliveryReview(inform, /用法・用量の変更は未確認.*薬歴・残薬の状態・保管方法・外観が未確認です。.*残薬から依頼日数を試算/s,
    /調整の記録は見つかりません|残薬の記録と処方を照合/, null, instruction("reduce_inform"));
  await checkDeliveryReview({reasons: ["appearance_unconfirmed", "appearance_unconfirmed", "unknown"]},
    /外観が未確認です。.*残薬の記録と処方を照合/s,
    /薬歴・|残薬の状態・|保管方法・|外観.*外観|unknown|残薬から依頼日数を試算/s, null, instruction("reduce_inform"));
  for (const flags of [{zero_delivery_check: true}, {delivery_conflict: true}, {double_reduction_guard: true},
    {reasons: ["regimen_changed"]}, {reasons: ["residual_item_unconfirmed"]}, {reasons: ["unknown"]}]) {
    await checkDeliveryReview({...inquiry, ...flags}, /確認/, estimate, null, instruction("inquiry"));
  }
  for (const flags of [{conflict: true}, {regimen_changed: true}, {regimen_unconfirmed: true}]) {
    await checkDeliveryReview(inform, /確認/, estimate, null, instruction("reduce_inform", flags));
  }
  await checkDeliveryReview({...inform, reasons: [...inform.reasons, "name_only"]}, /確認/, estimate, null, instruction("reduce_inform"));
}

async function checkUnassignedUse() {
  const warning = /要確認　残薬の記録と処方を照合/;
  const prepare = flags => (basis, uses) => {
    const line = basis.original_prescription.lines[0];
    uses.push({line_key: null, line_no: 2, state: "recheck", cancelled_at: null, reasons: ["target_changed"],
      prescription_id: basis.prescription_id, current_version: basis.original_prescription.version,
      drug_system: line.code_system, drug_key: line.drug_code, ...flags(line)});
  };
  const guarded = {double_reduction_guard: true, reasons: []};
  for (const use of [() => ({}), line => ({drug_system: "", drug_key: line.drug_name})]) {
    await checkDeliveryReview(guarded, warning, /残薬から依頼日数を試算|減数に使った残薬が不明|使用記録あり/, null, prepare(use));
  }
  await checkDeliveryReview(guarded, /現在の交付案/, /残薬の記録と処方を照合|残薬から依頼日数を試算/, null,
    prepare(line => ({resolved_line_key: line.line_key})));
  for (const other of [() => ({drug_key: "690000002"}), () => ({cancelled_at: 12})])
    await checkDeliveryReview({route: "normal"}, /調整の記録は見つかりません/, warning, null, prepare(other));
}

async function checkCourseAfterSave() {
  const course = {started_on: "2026-11-13", ended_on: "2026-12-03", days: 21};
  const supply = {started_on: "2026-11-20", ended_on: "2026-12-03", days: 14};
  const choice = {status: "selected", action: "residual_first", inquiry_id: 14, inquiry_version: 5, course, supply};
  const read = (decision, answer, expected, absent, use) => checkDeliveryReview(
    {course_decision: decision, planned_days: course.days, started_on: course.started_on, ended_on: course.ended_on,
      ...(answer.status === "sent" ? {double_reduction_guard: true, reasons: ["residual_item_unconfirmed"]} : {})},
    expected, absent, null, (basis, uses) => {
      const line = basis.original_prescription.lines[0];
      Object.assign(line, supply);
      if (use) uses.push({line_key: null, state: "recheck", cancelled_at: null, prescription_id: basis.prescription_id,
        current_version: basis.original_prescription.version, drug_system: line.code_system, drug_key: line.drug_code, ...use(line)});
      basis.inquiries = {items: [{inquiry_id: 14, ...answer}]};
    });
  const pending = {status: "sent", version: 5};
  await read(choice, pending, /訂正時の選択.*残薬を先に使う.*服用全体.*2026-11-13.*今回分.*2026-11-20.*照会の反映は未記録/s,
    /残薬から依頼日数を試算|反映の記録あり|減数に使った残薬が不明/);
  // Correcting a different line can detach an earlier use. It still guards the product, not its old ordinal.
  for (const use of [() => ({line_no: 2}), line => ({drug_system: "", drug_key: line.drug_name})]) {
    await read(choice, pending, /減数に使った残薬が不明.*訂正時の選択.*照会の反映は未記録/s,
      /残薬から依頼日数を試算|反映の記録あり/, use);
  }
  for (const use of [() => ({drug_key: "690000002"}), () => ({cancelled_at: 12}), () => ({line_key: "rx:7:pos:5"})]) {
    await read(choice, pending, /訂正時の選択.*照会の反映は未記録/s, /減数に使った残薬が不明/, use);
  }
  await read(choice, {status: "partial", version: 6}, /一部反映の記録あり/, /照会の反映は未記録/);
  await read(choice, {...pending, version: 7}, /減数に使った残薬が不明.*服用期間は要確認/s, /訂正時の選択/);
  await read({...choice, supply: {...supply, ended_on: "2026-12-01"}}, pending, /服用期間は要確認/, /訂正時の選択/);
  await read({status: "review", reason: "course_unselected"}, pending, /服用期間が未選択/, /訂正時の選択/);
  await read({status: "review", reason: "answer_changed"}, {status: "withdrawn", version: 6},
    /照会の回答か反映先を確認/, /訂正時の選択|照会の回答が変わっています/);
}

const careRoute = "hc/pharmacy/discharge";
const continuationChecks = area => area.querySelectorAll("details").filter(node =>
  /^この薬の継続を確認/.test(node.querySelector("summary")?.textContent));
const continuationReply = (rx, through = null) => ({patient_id: 1, prescription_id: 7, version: 3,
  position: 4, drug_name: rx.lines[0].drug_name, through, revision: "care", items: [
    {scope: "linked", positions: [4], timing: "morning", starts_on: "2026-11-21", ends_on: "2026-11-22",
      reasons: ["overnight"], hold: true, destination: "discharge", reference: {absence_id: 8, version: 2}}]});

async function checkCorrectionContinuation() {
  const h = rxWorkspaceHarness({pharmacist: true}), prior = document.activeElement;
  try {
    const rx = rxPreviousRecord(), form = h.run("rxForm")(1, rx, () => assert.fail("read only"));
    document.body.append(form);
    await settle();
    button(form, "処方内容").click();
    const [first] = form.grid.rows(), area = first.moreBox, before = form.grid.collect().lines;
    first.openMore();
    const load = button(area, "残薬調整を確認");
    assert.equal(continuationChecks(area).length, 0);
    const bad = h.answers[route] = evidence(rx);
    bad.reconciliation.basis.original_prescription.lines[1].position = 4;
    await load.onclick();
    assert.equal(continuationChecks(area).length, 0);
    h.answers[route] = evidence(rx);
    await load.onclick();
    assert.equal(continuationChecks(area).length, 1);
    assert.ok(!h.reads.some(([path]) => path === careRoute));
    const [check] = continuationChecks(area), start = h.reads.length;
    h.answers[careRoute] = continuationReply(rx);
    check.open = true;
    await check.ontoggle();
    assert.deepEqual(h.reads.slice(start), [[careRoute, {patient: 1, part: "care-transitions", prescription: 7, version: 3, position: 4}]]);
    assert.match(content(check), /対象薬.*見本錠A 5mg（4行目）.*外泊/s);
    assert.doesNotMatch(content(check), /見本錠B/);
    for (const [owner, key, replacement] of [[rx, "version", 4], [h.model, "patient", 2],
      [h.model.staff[0], "qualifications", []], [first.inputs.drug_code, "value", rx.lines[1].drug_code]]) {
      const value = owner[key];
      let finish;
      h.answers[careRoute] = () => new Promise(resolve => {finish = resolve;});
      const pending = check.ontoggle();
      owner[key] = replacement;
      finish(continuationReply(rx));
      await pending;
      assert.doesNotMatch(content(check), /外泊|対象薬|照合しています/);
      owner[key] = value;
    }
    assert.deepEqual(form.grid.collect().lines, before);
    assert.deepEqual(h.posts, []);
  } finally {document.activeElement = prior; h.restore();}
}

async function checkResidualCourse() {
  const h = rxWorkspaceHarness({pharmacist: true}), prior = document.activeElement;
  const rx = rxPreviousRecord();
  const [a, b] = rx.lines;
  const span = (started_on, ended_on, days) => ({started_on, ended_on, days});
  const course = span(a.started_on, a.ended_on, 28), supply = span("2026-11-27", a.ended_on, 21);
  const short = span(a.started_on, "2026-12-10", 21);
  const offer = {patient_id: 1, prescription_id: 7, version: 3, position: 1, drug_name: a.drug_name,
    status: "proposed", reason: null, item_key: 8, item_version: 2, recorded_at: 1796000000, visit_date: "2026-11-19",
    unit: "錠", remaining_quantity: 7.5, daily_quantity: 1, on_hand_days: 7, remainder_quantity: 0.5,
    original_days: 28, requested_days: 21, revision, inquiry_id: null, inquiry_version: null, days: null,
    periods: {residual_first: {course, supply}, shorten: {course: short, supply: short}}};
  const reply = options => ({ok: true, data: {residual_course: {...offer, ...options}}});
  const preview = "pharmacy/prescription.preview";
  const form = h.run("rxForm")(1, rx, () => {}), grid = form.grid;
  try {
    splitEvidence(h, rx);
    h.answers["hc/pharmacy/inquiries.of-prescription"] = {items: [{...inquiry, category: "residual"}]};
    document.body.append(form);
    await settle();
    button(form, "処方内容").click();
    const first = grid.rows()[0], before = grid.collect(), area = first.moreBox;
    first.openMore();
    const data = h.answers[route] = evidence(rx);
    data.reconciliation.uses = [];
    Object.assign(data.reconciliation.lines[0], {use_id: null, double_reduction_guard: false});
    await button(area, "残薬調整を確認").onclick();
    const estimate = button(area, "残薬から依頼日数を試算");
    assert.ok(estimate);
    h.writes[preview] = () => reply({patient_id: 2});
    await estimate.onclick();
    assert.doesNotMatch(content(area), /7.5錠/);
    h.writes[preview] = () => reply();
    await estimate.onclick();
    assert.deepEqual(h.posts.at(-1)[1], {actor: 1, id: 7, expected_version: 3, residual_course_preview: {position: 1}});
    assert.match(content(area), /7.5錠.*7日分.*余り0.5錠.*依頼.*21日/s);
    assert.deepEqual(grid.collect(), before);
    await button(area, "照会の回答から処方日数を訂正").onclick();
    button(area, "疑義照会14で日数を入力").click();
    const input = document.activeElement, check = button(area, "手持ちと期間を確認");
    assert.equal(input.value, "");
    h.type(form, "21", input);
    let finish;
    h.writes[preview] = () => new Promise(resolve => {finish = resolve;});
    const answer = {inquiry_id: 14, inquiry_version: 5, days: 21};
    const pending = check.onclick();
    await settle();
    h.type(form, "22", input);
    finish(reply(answer));
    await pending;
    const options = () => [...area.querySelectorAll("input")].filter(field => field.type === "radio");
    assert.equal(options().length, 0);
    h.type(form, "21", input);
    h.writes[preview] = () => reply({...answer, inquiry_version: 4});
    await check.onclick();
    assert.equal(options().length, 0);
    h.writes[preview] = () => reply(answer);
    await check.onclick();
    assert.deepEqual(h.posts.at(-1)[1].residual_course_preview, {position: 1, inquiry_id: 14, expected_version: 5, days: 21});
    assert.match(content(area), /残薬を先に使う.*服用全体.*2026-11-20.*今回分.*2026-11-27.*服用期間を短縮.*2026-12-10/s);
    assert.equal(options().length, 2);
    assert.ok(options().every(option => !option.checked));
    const choose = n => {
      options().forEach((o, i) => {o.checked = n === i;});
      options()[n].dispatchEvent(new StubEvent("change"));
    };
    const periodChecks = () => continuationChecks(check.parentNode);
    assert.equal(periodChecks().length, 0);
    choose(1);
    assert.ok(!h.reads.some(([path]) => path === careRoute));
    const [checkPeriod] = periodChecks(), writes = h.posts.length;
    h.answers[careRoute] = continuationReply(rx, short.ended_on);
    checkPeriod.open = true;
    await checkPeriod.ontoggle();
    assert.deepEqual(h.reads.filter(([path]) => path === careRoute), [[careRoute,
      {patient: 1, part: "care-transitions", prescription: 7, version: 3, position: 4, through: short.ended_on}]]);
    assert.match(content(checkPeriod), /見本錠A 5mg（4行目）.*外泊/s);
    assert.equal(h.posts.length, writes);
    choose(0);
    assert.ok(!area.contains(checkPeriod));
    assert.doesNotMatch(content(area), /外泊/);
    const split = splitResponse(rx), next = split.data.rp_split.plan.lines[0];
    h.writes[preview] = () => split;
    const compare = button(area, "変更前後を比較");
    await compare.onclick();
    const action = "変更した薬を別の剤に分ける";
    assert.ok(!button(area, action), "古い開始日・終了日なしの案は採用不可");
    Object.assign(next, supply);
    await compare.onclick();
    assert.deepEqual(h.posts.at(-1)[1].rp_split_preview.days_by_line,
      [{position: 1, days: 21, course_action: "residual_first", course_revision: revision}]);
    assert.ok(button(area, action));
    choose(1);
    assert.ok(!button(area, action));
    assert.deepEqual(grid.collect(), before);
    choose(0);
    await compare.onclick();
    const oldApply = button(area, action), other = grid.rows()[1];
    other.openMore();
    const comment = other.more.comment, original = comment.value;
    h.type(form, "合成の変更", comment);
    assert.ok(!grid.canSplit());
    options()[1].focus();
    choose(1);
    assert.equal(options().length, 0);
    assert.equal(document.activeElement, check);
    assert.match(content(area), /服用期間を選択できません/);
    assert.ok(!button(area, action));
    h.type(form, original, comment);
    assert.ok(grid.canSplit());
    await oldApply.onclick();
    assert.ok(!grid.rpSplit);
    await compare.onclick();
    assert.deepEqual(h.posts.at(-1)[1].rp_split_preview.days_by_line, [{position: 1, days: 21}]);
    assert.ok(!button(area, action));

    // Even when shortening is available, the record list can still reject the offered prescription.
    for (const editing of [false, true]) {
      let rejectCounts;
      h.answers[route] = () => new Promise((_, reject) => {rejectCounts = reject;});
      h.writes[preview] = () => reply({...answer, status: "review", reason: "multiple_items",
        item_key: null, item_version: null, requested_days: null, periods: {shorten: offer.periods.shorten}});
      const waiting = check.onclick();
      await settle();
      assert.match(content(area), /手持ちと処方を照合しています/);
      assert.equal(options().length, 0);
      // An ordinary split without a period can still be compared while the lookup is pending.
      h.writes[preview] = () => splitResponse(rx);
      await compare.onclick();
      assert.deepEqual(h.posts.at(-1)[1].rp_split_preview.days_by_line, [{position: 1, days: 21}]);
      const pendingApply = button(area, action);
      assert.ok(pendingApply);
      if (editing) {
        h.type(form, "合成の変更中", comment);
        assert.ok(!grid.canSplit());
      }
      rejectCounts(new Error("offline"));
      await waiting;
      if (editing) h.type(form, original, comment);
      assert.ok(grid.canSplit());
      assert.match(content(area), /処方・残薬・回答を照合できません/);
      assert.equal(options().length, 0);
      assert.ok(!button(area, action));
      await pendingApply.onclick();
      assert.ok(!grid.rpSplit);
      assert.equal(input.value, "21");
      assert.deepEqual(grid.collect(), before);
    }

    h.answers[route] = data;
    h.writes[preview] = () => reply(answer);
    await check.onclick();
    assert.ok(options().every(option => !option.checked));
    choose(0);
    h.writes[preview] = () => split;
    await compare.onclick();
    await button(area, action).onclick();
    assert.equal(grid.rpSplit.days_by_line[0].course_action, "residual_first");
    const review = grid.splitEvidence.review();
    assert.equal(review.length, 1);
    assert.equal(review[0][0], "訂正元の1行目 " + a.drug_name);
    assert.match(review[0][1], /残薬を先に使う.*服用全体.*2026-11-20.*今回分.*2026-11-27/);
    const [one, two] = grid.collect().lines;
    assert.equal(one.started_on, supply.started_on);
    assert.equal(one.ended_on, supply.ended_on);
    assert.equal(two.started_on, b.started_on);
    assert.equal(two.days, b.days);
    button(form, "剤の分離を戻す").click();
    assert.equal(grid.splitEvidence.review().length, 0);
    assert.deepEqual(grid.collect(), before);
    assert.equal(grid.rpSplit, undefined);
  } finally {
    form.remove();
    document.activeElement = prior;
    h.restore();
  }
}

async function checkProposalCourse() {
  const h = rxWorkspaceHarness({pharmacist: true}), prior = document.activeElement;
  const rx = rxPreviousRecord(), drug = rx.lines[1], form = h.run("rxForm")(1, rx, () => {}), grid = form.grid;
  const path = "hc/pharmacy/inquiries.of-prescription", preview = "pharmacy/prescription.preview";
  const proposal = {...inquiry, kind: "proposal", category: "residual", target_drug: drug.drug_name,
    content: "見本錠Bの処方日数を確認", answer: "見本錠Bのみ21日分に短縮"};
  const short = {started_on: drug.started_on, ended_on: "2026-12-10", days: 21};
  const stock = {candidate_lines: [2], drug_name: drug.drug_name, drug_code: drug.drug_code, code_system: drug.code_system,
    unit: "錠", version: 2, reuse: true, visit_date: "2026-11-19", recorded_at: 1796000000, reasons: []};
  const counts = [{...stock, item_key: 8, remaining: 3}, {...stock, item_key: 9, remaining: 7}];
  const request = {position: 2, inquiry_id: 14, expected_version: 5, days: 21};
  const selected = {position: 2, days: 21, course_action: "shorten", course_revision: "d".repeat(64), item_key: 9};
  const split = {inquiry_id: 14, expected_version: 5, days_by_line: [selected]};
  const plan = splitResponse(rx, 2);
  Object.assign(plan.data.rp_split.plan.lines[1], short);
  plan.data.rp_split.plan.review = [];
  const offer = {patient_id: 1, prescription_id: 7, version: 3, position: 2, drug_name: drug.drug_name, original_days: 28,
    inquiry_id: 14, inquiry_version: 5, days: 21, unit: "錠", daily_quantity: 1, periods: {shorten: {course: short, supply: short}}};
  const multiple = {...offer, status: "review", reason: "multiple_items", item_key: null, item_version: null,
    requested_days: null, revision};
  const chosen = {...offer, status: "proposed", reason: null, item_key: 9, item_version: 2, visit_date: stock.visit_date,
    recorded_at: stock.recorded_at, remaining_quantity: 7, on_hand_days: 7, remainder_quantity: 0, requested_days: 21,
    revision: selected.course_revision, periods: {...offer.periods, residual_first: {
      course: {started_on: drug.started_on, ended_on: drug.ended_on, days: 28},
      supply: {started_on: "2026-11-27", ended_on: drug.ended_on, days: 21}}}};
  try {
    const checks = splitEvidence(h, rx, 5);
    h.answers[path] = {items: [proposal]};
    const stockEvidence = source => {
      const data = evidence(source);
      data.counts = counts;
      data.reconciliation.uses = [];
      Object.assign(data.reconciliation.lines[0], {use_id: null, double_reduction_guard: false});
      return data;
    };
    h.answers[route] = stockEvidence(rx);
    h.writes[preview] = body => body.rp_split_preview ? plan : body.residual_course_preview ?
      {ok: true, data: {residual_course: body.residual_course_preview.item_key ? chosen : multiple}} : rxChecked(body);
    document.body.append(form);
    await settle();
    button(form, "処方内容").click();
    const row = grid.rows()[1], area = row.moreBox, before = grid.collect();
    row.openMore();
    const load = button(area, "照会の回答から処方日数を訂正"), action = "変更した薬を別の剤に分ける";
    const compare = async () => {
      await load.onclick();
      button(area, "処方提案14で日数を入力").click();
      const fields = area.querySelectorAll("input").filter(i => i.inputMode === "numeric" && i.autocomplete === "off");
      assert.equal(fields.length, 2);
      h.type(form, "21", fields[1]);
      assert.match(form.leaveReview().summary, /照会後の日数案1項目/);
      assert.equal(form.leaveReview().activate(), true);
      assert.equal(document.activeElement === fields[1], true);
      await area.querySelectorAll("button").filter(b => b.textContent === "手持ちと期間を確認")[1].onclick();
      assert.deepEqual(h.posts.at(-1)[1].residual_course_preview, request);
      const options = area.querySelectorAll("button").filter(b => /錠で試算$/.test(b.textContent));
      assert.equal(options.length, 2);
      await options.find(b => /7錠で試算$/.test(b.textContent)).onclick();
      assert.deepEqual(h.posts.at(-1)[1].residual_course_preview, {...request, item_key: 9});
      const radio = area.querySelectorAll("input").find(i => i.type === "radio" && i.value === "shorten");
      assert.equal(radio.checked, false);
      radio.checked = true;
      radio.dispatchEvent(new StubEvent("change"));
      await button(area, "変更前後を比較").onclick();
      assert.deepEqual(h.posts.at(-1)[1].rp_split_preview, split);
      assert.match(content(area), /変更前 → 変更後.*期間変更なし.*服用期間を短縮.*今回分.*2026-12-10/s);
      assert.deepEqual(grid.collect(), before);
      return {input: fields[1], apply: button(area, action)};
    };
    const paused = await compare();
    form.entryVisibility(true);
    await form.entryVisibility(false);
    assert.ok(area.contains(paused.input));
    assert.equal(form.leaveReview().activate(), true);
    assert.equal(document.activeElement === paused.input, true);
    assert.equal(paused.input.value, "21");
    assert.match(content(area), /入力した日数は未反映/);
    assert.doesNotMatch(content(area), /見本錠Bのみ21日分に短縮|手持ち7錠|服用期間を短縮|変更前 → 変更後/);
    assert.ok(!button(area, action) && !area.querySelectorAll("input").some(i => i.type === "radio"));
    await paused.apply.onclick();
    assert.deepEqual(checks.map(c => c.action), ["prepare"]);
    const first = await compare();
    await first.apply.onclick();
    assert.deepEqual(checks.at(-1).targets, [{position: 5, sources: ["inquiries"]}]);
    button(form, "剤の分離を戻す").click();
    assert.equal(checks.at(-1).action, "discard");
    assert.deepEqual(grid.collect(), before);
    assert.ok(!grid.rpSplit);
    chosen.revision = selected.course_revision = "e".repeat(64);
    const again = await compare();
    await again.apply.onclick();
    assert.deepEqual(checks.slice(-2).map(c => c.action), ["prepare", "capture"]);
    delete h.writes[preview];
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.updated().length, 1);
    const saved = h.updated()[0][1];
    assert.deepEqual(h.posts.find(([, body]) => body.values && body.rp_split)?.[1].rp_split, split);
    assert.deepEqual(saved.rp_split, split);
    assert.deepEqual(checks.slice(-2).map(c => c.action), ["compare", "discard"]);
    assert.deepEqual(saved.values.lines[0], structuredClone(before.lines[0]));
    assert.deepEqual(saved.values.lines[1], {...structuredClone(before.lines[1]), ...short, rp_no: 2});
    assert.ok(!h.posts.some(([p]) => /residual|inquiry/.test(p)));
    const source = grid.viewSource(), posts = h.posts.length;
    assert.equal(source.version, 4);
    const latest = h.answers[route] = stockEvidence(source);
    Object.assign(latest.reconciliation.lines[1], {planned_days: 21, started_on: short.started_on, ended_on: short.ended_on,
      double_reduction_guard: true, reasons: ["residual_item_unconfirmed"], course_decision: {status: "selected",
        action: "shorten", inquiry_id: 14, inquiry_version: 5, course: short, supply: short, item_key: 9, item_version: 2}});
    latest.reconciliation.basis.inquiries = {items: [{inquiry_id: 14, version: 5, status: "sent"}]};
    button(form, "処方内容").click();
    const current = grid.rows()[1];
    current.openMore();
    await button(current.moreBox, "残薬調整を確認").onclick();
    assert.match(content(current.moreBox), /訂正時の選択.*服用期間を短縮.*服用全体.*2026-12-10.*今回分.*2026-12-10.*現在の交付案.*21日分/s);
    assert.doesNotMatch(content(current.moreBox), /残薬から依頼日数を試算|交付案.*14日分|使用記録あり/);
    const detail = current.moreBox.querySelectorAll("details").find(d => /照会14の内容/.test(content(d.querySelector("summary"))));
    detail.open = true;
    const answer = {...proposal, target_current_version: 4};
    h.answers[path] = {items: [answer]};
    await detail.ontoggle();
    assert.deepEqual(h.reads.at(-1), [path, {patient: 1, prescription: 7, id: 14}]);
    assert.match(content(detail), /処方提案.*見本錠Bのみ21日分に短縮/s);
    assert.equal(detail.querySelectorAll("button").length, 0);
    for (const change of [{version: 6}, {target_current_version: 3}, {category: "other"}, {patient_id: 2}]) {
      h.answers[path] = {items: [{...answer, ...change}]};
      await detail.ontoggle();
      assert.doesNotMatch(content(detail), /見本錠Bのみ21日分に短縮/);
    }
    assert.equal(h.posts.length, posts);
  } finally {
    form.remove();
    document.activeElement = prior;
    h.restore();
  }
}

async function checkSplit() {
  const h = rxWorkspaceHarness({pharmacist: true}), prior = document.activeElement;
  const rx = rxPreviousRecord(), form = h.run("rxForm")(1, rx, () => {}), grid = form.grid;
  try {
    const checks = splitEvidence(h, rx);
    document.body.append(form);
    await settle();
    button(form, "処方内容").click();
    const rows = grid.rows(), first = rows[0], area = first.moreBox, before = grid.collect();
    first.openMore();
    const load = button(area, "照会の回答から処方日数を訂正");
    const route = "hc/pharmacy/inquiries.of-prescription", preview = "pharmacy/prescription.preview";
    h.answers[route] = {items: [inquiry, {...inquiry, inquiry_id: 15, sent_prescription_version: 2},
      {...inquiry, inquiry_id: 16, answered_at: null}, {...inquiry, inquiry_id: 17, status: "withdrawn"}]};
    const start = async () => {
      await load.onclick();
      assert.match(content(area), /見本錠Aだけ21日分/);
      assert.doesNotMatch(content(area), /照会1[567]/);
      button(area, "疑義照会14で日数を入力").click();
      const input = document.activeElement;
      const compare = button(area, "変更前後を比較");
      assert.equal(input.value, "");
      await compare.onclick();
      assert.match(content(area), /同じ剤で/);
      assert.ok(input.maxLength == null || input.maxLength === -1);
      h.type(form, " 210", input);
      const calls = h.posts.length;
      compare.focus();
      await compare.onclick();
      assert.match(content(area), /1〜27の整数/);
      assert.equal(document.activeElement, input);
      assert.ok(!compare.nextElementSibling.firstElementChild.scrollOptions);
      assert.equal(h.posts.length, calls);
      h.type(form, "21", input);
      return {input, compare};
    };
    const {input, compare} = await start();
    const blocked = error => ({ok: true, data: {rp_split: {plan: null, error}}});
    const message = () => compare.nextElementSibling.firstElementChild;
    form.listeners.compositionstart({target: input});
    h.press(form, "Enter");
    assert.equal(document.activeElement, input);
    form.listeners.compositionend({target: input});
    h.press(form, "Enter");
    assert.equal(document.activeElement, compare);
    h.writes[preview] = () => blocked("rp_split.instructions");
    await compare.onclick();
    assert.match(content(message()), /日数.*追加指示.*補足・備考.*照合できず.*通常の訂正/);
    assert.doesNotMatch(content(message()), /見本錠|調剤グループ/);
    assert.equal(message().scrollOptions?.block, "nearest");
    assert.equal(document.activeElement, compare);
    assert.equal(input.value, "21");
    assert.ok(!button(area, "変更した薬を別の剤に分ける"));
    assert.deepEqual(grid.collect(), before);

    // A late result remains available but must not pull the reader back.
    const port = grid.table.parentElement, wheelCount = () => listeners.wheel?.length || 0;
    const wheel = () => {
      for (const handler of [...listeners.wheel]) handler({type: "wheel", target: port});
    };
    for (const leave of [() => input.focus(), () => port.scrollTop++, wheel, () => form.listeners.compositionstart({target: input})]) {
      let finish;
      h.writes[preview] = () => new Promise(resolve => {finish = resolve;});
      compare.focus();
      const initial = wheelCount();
      const pending = compare.onclick();
      leave();
      const active = document.activeElement;
      finish(blocked("rp_split.instructions"));
      await pending;
      assert.match(content(message()), form.rxComposing ? /訂正元と入力が異なります/ : /通常の訂正/);
      assert.ok(!message().scrollOptions);
      assert.equal(document.activeElement, active);
      assert.equal(wheelCount(), initial);
      if (form.rxComposing) form.listeners.compositionend({target: input});
    }
    h.writes[preview] = () => {throw new Error("offline");};
    await compare.onclick();
    assert.match(content(message()), /回答を再読み込み/);
    assert.equal(message().scrollOptions?.block, "nearest");
    h.writes[preview] = () => blocked("rp_split.lines");
    await compare.onclick();
    assert.match(content(message()), /調剤グループ/);
    h.writes[preview] = () => blocked("mixes.1.rp_no");
    await compare.onclick();
    assert.match(content(area), /混合1の薬が別の剤/);
    assert.equal(message().scrollOptions?.block, "nearest");
    assert.ok(button(area, "混合の組成を確認"));
    assert.deepEqual(grid.collect(), before);
    h.writes[preview] = () => blocked("version_conflict");
    await compare.onclick();
    assert.match(content(area), /版が変わりました/);
    h.writes[preview] = () => splitResponse(rx);
    await compare.onclick();
    const action = "変更した薬を別の剤に分ける";
    assert.ok(button(area, action), content(area));
    assert.equal(message().scrollOptions?.block, "nearest");
    assert.doesNotMatch(content(area), /原本の剤/);
    assert.match(content(area), /剤1・2行目 → 剤2・2行目/);
    const request = {inquiry_id: 14, expected_version: 5, days_by_line: [{position: 1, days: 21}]};
    assert.deepEqual(h.posts.at(-1)[1].rp_split_preview, request);
    assert.deepEqual(grid.collect(), before);
    h.type(form, "20", input);
    assert.ok(!button(area, action));
    h.type(form, "21", input);
    await compare.onclick();
    const normal = h.writes[recheck];
    h.writes[recheck] = () => ({ok: true, data: {status: "uncomparable"}});
    button(area, action).focus();
    await button(area, action).onclick();
    assert.match(content(message()), /回答と訂正元を照合できません/);
    assert.equal(message().scrollOptions?.block, "nearest");
    assert.equal(input.value, "21");
    assert.deepEqual(grid.collect(), before);
    h.writes[recheck] = normal;
    compare.focus();
    await compare.onclick();
    await button(area, action).onclick();
    const result = grid.collect();
    assert.deepEqual([...result.lines.map(l => [l.rp_no, l.days].join("/"))], ["1/21", "2/28", "3/", "3/"]);
    assert.equal(result.lines[0].ended_on, null);
    assert.equal(result.mixes[0].rp_no, 3);
    assert.deepEqual(result.prep_groups, before.prep_groups);
    assert.ok(grid.rows().every((row, i) => row === rows[i]));
    const note = form.querySelector('[name="note"]');
    h.type(form, "後の編集", note);
    button(form, "剤の分離を戻す").click();
    assert.deepEqual(grid.collect(), before);
    assert.equal(note.value, "後の編集");
    assert.equal(document.activeElement, load);
    assert.ok(!grid.rpSplit);
    assert.equal(checks.at(-1).action, "discard");
    h.type(form, rx.note, note);
    const next = await start();
    await next.compare.onclick();
    await button(area, action).onclick();
    delete h.writes[preview];
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.deepEqual(h.posts.find(([, body]) => body.values && body.rp_split)?.[1].rp_split, request);
    assert.deepEqual(h.updated()[0]?.[1].rp_split, request);
    assert.ok(!grid.rpSplit);
    assert.deepEqual(checks.slice(-2).map(c => c.action), ["compare", "discard"]);
    assert.ok(!grid.splitEvidence && !form.querySelector(".rx-evidence-status"), "a saved edition must release its old comparison");
    assert.ok(!h.posts.some(([path]) => /residual|inquiry/.test(path)));
  } finally {
    form.remove();
    document.activeElement = prior;
    h.restore();
  }
}

async function checkSplitPartialDate() {
  const h = rxWorkspaceHarness({pharmacist: true}), prior = document.activeElement;
  const rx = rxPreviousRecord();
  for (const line of rx.lines.slice(0, 2)) Object.assign(line, {started_on: null, ended_on: null});
  const form = h.run("rxForm")(1, rx, () => {}), grid = form.grid;
  try {
    splitEvidence(h, rx);
    document.body.append(form);
    await settle();
    button(form, "処方内容").click();
    const row = grid.rows()[0], area = row.moreBox, original = grid.rpOf(row);
    row.openMore();
    h.answers["hc/pharmacy/inquiries.of-prescription"] = {items: [inquiry]};
    await button(area, "照会の回答から処方日数を訂正").onclick();
    button(area, "疑義照会14で日数を入力").click();
    h.type(form, "21", document.activeElement);
    const compare = button(area, "変更前後を比較"), action = "変更した薬を別の剤に分ける";
    const date = original.inputs.ended_on;
    assert.equal(date.value, "");
    // A year alone leaves the serialized date empty, even without an input event.
    date.validity = {badInput: true};
    const count = h.posts.length;
    await compare.onclick();
    assert.equal(h.posts.length, count);
    assert.match(content(area), /訂正元と入力が異なります/);
    date.validity = {badInput: false};
    h.writes["pharmacy/prescription.preview"] = () => splitResponse(rx);
    const pending = compare.onclick();
    assert.equal(h.posts.length, count + 1);
    date.validity = {badInput: true};
    await pending;
    assert.ok(!button(area, action));
    assert.match(content(area), /訂正元と入力が異なります/);
    date.validity = {badInput: false};
    await compare.onclick();
    date.validity = {badInput: true};
    await button(area, action).onclick();
    assert.ok(!grid.rpSplit && date.isConnected && grid.rpOf(row) === original);
    assert.match(content(area), /訂正元と入力が異なります/);
    date.validity = {badInput: false};
    await compare.onclick();
    await button(area, action).onclick();
    const child = grid.rpOf(row);
    assert.ok(grid.rpSplit && child !== original);
    child.inputs.started_on.validity = {badInput: true};
    button(form, "剤の分離を戻す").click();
    assert.ok(grid.rpSplit && grid.rpOf(row) === child && child.inputs.started_on.isConnected);
    assert.match(content(grid.history.bar), /入力を残しています/);
  } finally {
    form.remove();
    document.activeElement = prior;
    h.restore();
  }
}

async function checkSplitOrder() {
  const h = rxWorkspaceHarness({pharmacist: true}), prior = document.activeElement;
  const rx = rxPreviousRecord(), order = [1, 3, 4, 2];
  rx.lines = ["A", "B", "C", "D"].map((name, i) => ({...rx.lines[0], drug_name: "合成錠" + name,
    drug_code: "69000000" + (i + 1), ...(i >= 2 && {mix_no: 1, mixing: true})}));
  rx.rp_numbers = [1, 1, 1, 1];
  rx.mixes[0].rp_no = 1;
  rx.medication_changes = [{position: 4, role: "temporary", relation: "replace", previous: {position: 3},
    timings: ["morning"], starts_on: "2026-11-20", ends_on: "2026-11-22", evidence: "prescription", confirmation: "confirmed"},
    {relation: "care_transfer", position: 2, starts_on: "2026-12-01", timings: [], confirmation: "confirmed", evidence: "pharmacist"}];
  const form = h.run("rxForm")(1, rx, () => {}), grid = form.grid;
  try {
    splitEvidence(h, rx);
    document.body.append(form);
    await settle();
    button(form, "処方内容").click();
    const rows = grid.rows(), before = grid.collect(), area = rows[1].moreBox;
    rows[1].openMore();
    h.answers["hc/pharmacy/inquiries.of-prescription"] = {items: [{...inquiry, kind: "proposal", answer: "合成錠Bを21日分に変更"}]};
    await button(area, "照会の回答から処方日数を訂正").onclick();
    button(area, "処方提案14で日数を入力").click();
    const inputs = [...area.querySelectorAll("input")].filter(input => input.inputMode === "numeric" && input.autocomplete === "off");
    h.type(form, "21", inputs[1]);
    const plan = {lines: order.map(n => ({...rx.lines[n - 1], ...(n === 2 && {days: 21, rp_no: 2, ended_on: null})})),
      prep_groups: [{...rx.prep_groups[0], positions: [1, 4]}], mixes: rx.mixes, review_instructions: [], review: ["lines.4.period"],
      trace: order.map((n, i) => ({original_rp: 1, original_line: n, old_rp: 1, old_line: n, rp_no: n === 2 ? 2 : 1, line_no: i + 1}))};
    const compare = button(area, "変更前後を比較"), action = "変更した薬を別の剤に分ける";
    const preview = "pharmacy/prescription.preview";
    let finish;
    h.writes[preview] = () => new Promise(resolve => {finish = resolve;});
    const pending = compare.onclick();
    h.type(form, "20", inputs[1]);
    finish({ok: true, data: {rp_split: {plan, error: null}}});
    await pending;
    assert.ok(!button(area, action));
    h.type(form, "21", inputs[1]);
    h.writes[preview] = () => ({ok: true, data: {rp_split: {plan, error: null}}});
    await compare.onclick();
    assert.ok(button(area, action), content(area));
    await button(area, action).onclick();
    assert.ok(grid.rows().every((row, i) => row === rows[order[i] - 1]));
    assert.deepEqual([...grid.collect().prep_groups[0].positions], [1, 4]);
    assert.deepEqual(grid.collect().mixes, before.mixes);
    const [change, transfer] = grid.medication.collect().medication_changes;
    assert.equal(change.position, 3);
    assert.equal(change.previous.position, 2);
    assert.deepEqual(structuredClone(transfer), {...rx.medication_changes[1], position: 4});
    assert.equal(grid.collect().lines[3].days, 21);
    assert.ok(!h.run("rxProblems")(form).some(issue => issue.text.includes("薬・用量・用法か対象行")));
    button(form, "剤の分離を戻す").click();
    assert.deepEqual(grid.collect(), before);
    assert.deepEqual(structuredClone(grid.medication.collect().medication_changes), rx.medication_changes);
    assert.ok(grid.rows().every((row, i) => row === rows[i]));
  } finally {
    form.remove();
    document.activeElement = prior;
    h.restore();
  }
}

async function checkResumeEvidence() {
  const h = rxWorkspaceHarness({pharmacist: true}), prior = document.activeElement;
  const rx = rxPreviousRecord(), form = h.run("rxForm")(1, rx, () => {}), grid = form.grid;
  try {
    const calls = splitEvidence(h, rx), normal = h.writes[recheck];
    document.body.append(form);
    await settle();
    button(form, "処方内容").click();
    const [a, b] = grid.rows(), area = a.moreBox;
    a.openMore();
    h.answers["hc/pharmacy/inquiries.of-prescription"] = {items: [inquiry]};
    const load = button(area, "照会の回答から処方日数を訂正");
    const resume = () => {form.entryVisibility(true); return form.entryVisibility(false);};
    const action = "変更した薬を別の剤に分ける";
    const propose = async () => {
      await load.onclick();
      button(area, "疑義照会14で日数を入力").click();
      const input = h.type(form, "21");
      h.writes["pharmacy/prescription.preview"] = () => splitResponse(rx);
      await button(area, "変更前後を比較").onclick();
      delete h.writes["pharmacy/prescription.preview"];
      return input;
    };
    const notice = () => form.querySelector(".rx-evidence-status");
    // Only a genuine saved location may be used, never its ordinal.
    h.writes[recheck] = () => ({ok: true, data: {status: "prepared", revision, positions: [4, 4, 6, 7]}});
    await load.onclick();
    assert.match(content(area), /訂正元を確認できません/);
    assert.equal(h.reads.filter(([p]) => p.includes("inquiries")).length, 0);
    h.writes[recheck] = normal;
    const editing = await propose(), previous = button(area, action);
    await resume();
    assert.equal(editing.value, "21");
    assert.doesNotMatch(content(area), /見本錠Aだけ21日分に変更/);
    await previous.onclick();
    assert.ok(!grid.rpSplit && notice().hidden);
    assert.deepEqual(calls.map(c => c.action), ["prepare"]);
    await propose();
    h.writes[recheck] = () => recheckResult("uncomparable");
    await button(area, action).onclick();
    assert.ok(!grid.rpSplit);
    assert.match(content(area), /回答と訂正元を照合できません/);
    h.writes[recheck] = normal;
    await propose();
    await button(area, action).onclick();
    const subject = {patient_id: 1, id: 7, expected_version: 3, actor: h.model.actor};
    assert.deepEqual(calls.at(-2), {...subject, action: "prepare"});
    assert.deepEqual(calls.at(-1), {...subject, action: "capture", targets: [{position: 4, sources: ["inquiries"]}], expected_revision: revision});
    assert.equal(grid.rpOf(a).inputs.days.value, "21");
    b.inputs.amount.focus();
    form.listeners.compositionstart({target: b.inputs.amount});
    const first = resume();
    form.entryVisibility(false);
    await first;
    assert.deepEqual(calls.at(-1), {...subject, action: "compare", recheck_id: handle});
    assert.equal(calls.filter(c => c.action === "compare").length, 1);
    assert.ok(notice().hidden && form.rxComposing && document.activeElement === b.inputs.amount);
    form.listeners.compositionend({target: b.inputs.amount});
    let finish;
    h.writes[recheck] = () => new Promise(resolve => {finish = resolve;});
    const old = resume();
    await settle();
    assert.equal(typeof finish, "function");
    h.writes[recheck] = () => recheckResult("changed");
    await resume();
    finish(recheckResult("unchanged"));
    await old;
    await settle();
    assert.match(content(notice()), /中断後の照合.*回答・反映先に変更.*疑義照会14.*見本錠A.*分離時 28日 → 21日/s);
    assert.ok(document.activeElement === b.inputs.amount);
    const jump = notice().querySelector("button");
    assert.match(content(jump), /見本錠A/);
    jump.click();
    assert.ok(document.activeElement === grid.rpOf(a).inputs.days);
    button(form, "照合結果に戻る").click();
    assert.ok(document.activeElement === jump);
    h.writes[recheck] = () => {throw new Error("offline");};
    await resume();
    assert.match(content(notice()), /比較できません/);
    assert.ok(!notice().querySelector("button"));
    h.writes[recheck] = normal;
    await resume();
    assert.ok(notice().hidden);
    h.writes[recheck] = () => recheckResult("changed");
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.reviews.length, 1);
    assert.match(content(notice()), /保存前の照合/);
    assert.equal(h.updated().length + h.created().length, 0);
    assert.equal(grid.rpOf(a).inputs.days.value, "21");
    // The final review may remain open through a return. A changed answer
    // invalidates even an acceptance delivered later by the same dialog.
    h.writes[recheck] = normal;
    let accept;
    h.review(options => new Promise(resolve => {accept = () => resolve(options.collect());}));
    const saving = form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(typeof accept, "function");
    h.writes[recheck] = () => recheckResult("changed");
    await resume();
    accept();
    await saving;
    assert.equal(h.updated().length, 0);
    assert.match(content(notice()), /中断後の照合/);
    h.writes[recheck] = () => ({ok: true, data: {status: "unchanged", comparable: true,
      revision_changed: false, targets: {4: {target_id: 4, status: "unchanged"}}}});
    await resume();
    assert.match(content(notice()), /比較できません/);
    h.writes[recheck] = () => new Promise(resolve => {finish = resolve;});
    const previousActor = resume();
    await settle();
    h.model.actor = 2;
    form.refreshActorRead();
    finish(recheckResult("changed"));
    await previousActor;
    await settle();
    assert.ok(notice().hidden && !content(notice()));
    assert.equal(h.updated().length + h.created().length, 0);
  } finally {
    form.remove();
    document.activeElement = prior;
    h.restore();
  }
}

function pendingCrush(form, row) {
  const grid = form.grid;
  grid.openInstruction("processing", row);
  const panel = grid.instructionPanel, status = panel.querySelector('[name="ix_status"]');
  status.value = "confirmed";
  status.onchange();
  const method = panel.querySelector('[name="ix_proc_method"]');
  method.value = "crush";
  method.onchange?.();
  const pending = grid.instructionInput;
  pending.focus();
  form.listeners.compositionstart({target: pending});
  return {pending, method};
}

function trialPreview(body, reject = false) {
  const reply = rxChecked(body);
  const change = body.schedule_preview?.changes.find(item => item.use_id);
  if (change) {
    const preview = reply.data.schedule_preview;
    preview.validation.unverified_supply_positions = reject ? [1] : [];
    preview.lines[change.position - 1].input.after.days_inputs = change;
  }
  return reply;
}

function trial(row) {
  return row.moreBox.querySelectorAll("label").find(l => content(l).includes("交付日数"))?.querySelector("input");
}

async function checkTrialBatchEdits() {
  const h = rxWorkspaceHarness({pharmacist: true}), prior = document.activeElement;
  const {showModal, close} = Element.prototype;
  const rx = rxPreviousRecord(), form = h.run("rxForm")(1, rx, () => assert.fail("trials do not save"));
  let dialog;
  try {
    Element.prototype.showModal = function() {dialog = this; this.open = true;};
    Element.prototype.close = function() {this.open = false; this.onclose?.();};
    document.body.append(form);
    await settle();
    button(form, "処方内容").click();
    const grid = form.grid, [a, , c] = grid.rows(), days = grid.rpOf(a).inputs.days;
    h.answers["hc/pharmacy/prescriptions"] = {items: [rx]};
    const current = h.answers[route] = evidence(rx);
    current.reconciliation.lines[0].active_days = 7;
    Object.assign(current.counts[0], {remaining: 7, quantity: 14});
    h.writes["pharmacy/prescription.preview"] = body => trialPreview(body);
    a.openMore();
    const load = button(a.moreBox, "残薬調整を確認");
    await load.onclick();
    h.flush(); await settle();
    const input = trial(a);
    input.value = "21";
    input.dispatchEvent(new StubEvent("input", {bubbles: true}));
    h.flush(); await settle();
    form.entryVisibility(true);
    current.counts[0].remaining = 4;
    current.counts[0].version = current.reconciliation.uses[0].current_item_version = 3;
    await form.entryVisibility(false);
    await settle();
    const result = load.parentNode.children.find(node => node.getAttribute("role") === "status");
    const caption = result.children[0];
    assert.match(content(result), /処方28日分.*21日分.*7錠 → 4錠/s);
    c.openMore();
    const field = c.more.comment;
    field.focus();
    field.dispatchEvent(new StubEvent("compositionstart", {bubbles: true}));
    field.value = "合成変更";
    field.dispatchEvent({type: "input", bubbles: true, isComposing: true});
    assert.ok(form.rxComposing && document.activeElement === field);
    field.dispatchEvent(new StubEvent("compositionend", {bubbles: true}));
    assert.ok(!form.rxComposing && document.activeElement === field);
    assert.ok(result.firstChild === caption);
    assert.match(content(result), /使用記録あり/);
    const held = () => {
      assert.ok(trial(a) === input);
      assert.equal(input.value, "21");
      assert.match(content(result), /手入力.*未確認/);
      assert.doesNotMatch(content(result), /処方28日分|使用記録あり|7錠|4錠/);
    };
    form.querySelector(".rx-page-find").click();
    button(dialog, "該当する剤の日数を変更").click();
    h.type(form, "14", grid.bulkDays);
    await h.applyBatch(button(form, "日数を反映"));
    assert.equal(days.value, "14");
    held();
    button(form, "日数を戻す").click();
    assert.equal(days.value, "28");
    held();
    await load.onclick();
    assert.match(content(result), /使用記録あり/);
    a.inputs.drug_name.focus();
    h.press(form, "Enter", {altKey: true});
    h.press(form, "O", {shiftKey: true});
    const first = grid.rows()[0];
    assert.ok(first !== a);
    h.type(form, "合成挿入錠", first.inputs.drug_name);
    held();
    assert.equal(h.reads.filter(([r]) => r === route).length, 3);
    form.entryVisibility(true);
    await form.entryVisibility(false);
    await settle();
    held();
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {
    if (dialog?.open) dialog.close();
    if (showModal) Element.prototype.showModal = showModal; else delete Element.prototype.showModal;
    if (close) Element.prototype.close = close; else delete Element.prototype.close;
    form.remove();
    document.activeElement = prior;
    h.restore();
  }
}

async function checkOpenedStockOnResume() {
  const h = rxWorkspaceHarness({pharmacist: true}), prior = document.activeElement;
  const rx = rxPreviousRecord(), form = h.run("rxForm")(1, rx, () => assert.fail("read only"));
  try {
    document.body.append(form);
    await settle();
    button(form, "処方内容").click();
    const [a, b] = form.grid.rows(), data = h.answers[route] = evidence(rx);
    const rec = data.reconciliation, line = rec.lines[0], count = data.counts[0];
    h.answers["hc/pharmacy/prescriptions"] = {items: [rx]};
    rec.uses = [];
    Object.assign(line, {use_id: null, double_reduction_guard: false});
    Object.assign(count, {quantity: 15, remaining: 15, used_quantity: 0, reasons: []});
    for (const row of [a, b]) {
      row.openMore();
      await button(row.moreBox, "残薬調整を確認").onclick();
    }
    const before = JSON.stringify(form.grid.collect());
    const resume = async (expected, absent) => {
      const reads = () => h.reads.filter(([path]) => path === route).length;
      const n = reads();
      form.entryVisibility(true);
      await form.entryVisibility(false);
      await settle();
      assert.equal(reads(), n + 1);
      assert.match(content(a.moreBox), expected);
      assert.doesNotMatch(content(a.moreBox), absent);
      assert.doesNotMatch(content(b.moreBox), /中断中に変更|14錠|手帳に明細なし/);
      assert.equal(JSON.stringify(form.grid.collect()), before);
      assert.ok(!h.posts.some(([, body]) => body.schedule_preview));
    };
    count.other_plans = {reserved_elsewhere: 14, used_quantity: 0, available_quantity: 1};
    await resume(/中断中に変更.*使用予定.*実測15錠.*ほかの処方で14錠を予定・今回使えるのは1錠/s, /活用済み/);
    count.used_quantity = 14;
    count.other_plans = {reserved_elsewhere: 0, used_quantity: 14, available_quantity: 1};
    await resume(/中断中に変更.*使用記録.*活用済み14錠・残り1錠/s, /ほかの処方で/);
    count.used_quantity = 0;
    delete count.other_plans;
    await resume(/中断中に変更.*使用記録/s, /活用済み/);
    count.quantity = 12;
    await resume(/中断中に変更.*実測/s, /活用済み/);
    rec.basis.dispensing_records.push({line_key: line.line_key, position: line.position,
      read_source_id: 44, version: 1, unmatched_reason: "missing"});
    line.delivery_reasons = ["delivery_missing"];
    await resume(/中断中に変更.*交付資料.*手帳に明細なし/s, /非交付の記録/);
    await resume(/手帳に明細なし/, /中断中に変更/);
  } finally {
    form.remove();
    document.activeElement = prior;
    h.restore();
  }
}

async function checkManualStockOnResume() {
  const h = rxWorkspaceHarness({pharmacist: true}), prior = document.activeElement;
  const rx = rxPreviousRecord(), form = h.run("rxForm")(1, rx, () => assert.fail("trials do not save"));
  try {
    document.body.append(form);
    await settle();
    button(form, "処方内容").click();
    const grid = form.grid, [a, b] = grid.rows();
    const history = "hc/pharmacy/prescriptions";
    h.answers[history] = {items: [rx]};
    let rejectSupply = false;
    h.writes["pharmacy/prescription.preview"] = body => trialPreview(body, rejectSupply);
    const stock = (remaining = 4, version = 3) => {
      const data = evidence(rx), rec = data.reconciliation;
      Object.assign(data.counts[0], {remaining, quantity: 14, version});
      rec.uses[0].current_item_version = version;
      rec.lines[0].active_days = 7;
      const place = {current: true, place: "合成居間", observed_at: "2026-11-20T10:30",
        targets: [{item_key: "synthetic", item_version: version}], source: "self"};
      data.places = [place, {...place, place: "古い場所", stale: true}, {...place, place: "別の薬", targets: []}];
      return data;
    };
    const reads = () => h.reads.filter(([r]) => r === route);
    const previews = () => h.posts.flatMap(([, body]) => body.schedule_preview?.changes || []);
    const flush = async () => {h.flush(); await settle();};
    const resume = async () => {
      form.entryVisibility(true);
      const check = form.entryVisibility(false);
      form.entryVisibility(false);
      await check;
      await settle();
    };
    const type = async (field, value) => {
      field.value = value;
      field.dispatchEvent({type: "input", bubbles: true});
      await flush();
    };
    a.openMore();
    const load = button(a.moreBox, "残薬調整を確認");
    const open = async () => {
      await load.onclick();
      await flush();
      const input = trial(a);
      assert.ok(input && !input.closest("label").hidden);
      await type(input, "21");
      return input;
    };
    h.answers[route] = stock(7, 2);
    const input = await open();
    assert.match(content(a.moreBox), /手持ち7日分・交付案21日分で試算/);
    const {pending, method} = pendingCrush(form, b);
    const before = JSON.stringify(grid.collect());
    const sent = previews().length;
    let finish;
    h.answers[route] = () => new Promise(resolve => {finish = resolve;});
    await resume();
    assert.equal(reads().length, 2);
    assert.doesNotMatch(content(a.moreBox), /7錠|使用記録あり|服用予定は同じ/);
    assert.match(content(a.moreBox), /手入力.*未確認/);
    h.answers[route] = stock();
    await resume();
    finish(stock(6, 3));
    await flush();
    assert.deepEqual(reads(), Array(3).fill([route, {patient: 1, prescription: 7, part: "evidence"}]));
    assert.equal(previews().length, sent);
    assert.equal(trial(a), input);
    assert.equal(input.value, "21");
    assert.match(content(a.moreBox), /処方28日分.*手入力の交付試算 21日分/);
    assert.match(content(a.moreBox), /7錠 → 4錠.*7日分.*合成居間.*確認 2026-11-20 10:30/s);
    assert.doesNotMatch(content(a.moreBox), /6錠|14錠|24日分|古い場所|別の薬|服用予定は同じ/);
    assert.ok(form.rxComposing && document.activeElement === pending && pending === grid.instructionInput);
    assert.equal(method.value, "crush");
    assert.equal(grid.instructions.length, 0);
    assert.equal(JSON.stringify(grid.collect()), before);
    form.listeners.compositionend({target: pending});
    input.focus();
    await type(input, "0");
    assert.doesNotMatch(content(a.moreBox), /手入力の交付試算 21日分/);
    assert.deepEqual(previews().at(-1), {position: 1, on_hand_days: 7, use_id: 31, current_item_version: 3, dispensing_plan_days: 0});
    await resume();
    assert.equal(document.activeElement, input);
    assert.equal(input.value, "0");
    assert.match(content(a.moreBox), /手入力の交付試算 0日分/);
    assert.match(content(a.moreBox), /4錠（変更なし）/);
    await type(input, "21");
    // Another stage hides the table, not the owner of the trial.
    const priorReads = reads().length, priorPreviews = previews().length;
    button(form, "差分・確認").click();
    await resume();
    assert.equal(form.dataset.stage, "review");
    button(form, "処方内容").click();
    assert.equal(trial(a), input);
    assert.equal(input.value, "21");
    assert.match(content(a.moreBox), /4錠（変更なし）/);
    h.answers[route] = () => new Promise(resolve => {finish = resolve;});
    await resume();
    button(form, "受付・処方元").click();
    finish(stock(3, 4));
    await settle();
    assert.equal(form.dataset.stage, "reception");
    button(form, "処方内容").click();
    assert.equal(trial(a), input);
    assert.equal(input.value, "21");
    assert.match(content(a.moreBox), /4錠 → 3錠/);
    assert.equal(reads().length, priorReads + 2);
    assert.equal(previews().length, priorPreviews);

    // Re-reading a saved use cannot approve a changed prescription line.
    const held = () => {
      assert.equal(trial(a), input);
      assert.equal(input.value, "21");
      assert.match(content(a.moreBox), /手入力.*未確認/);
      assert.doesNotMatch(content(a.moreBox), /処方28日分|3錠|4錠|7錠|合成居間|使用記録あり|服用予定は同じ/);
    };
    h.answers[route] = stock(3, 4);
    const rp = grid.rpOf(a), morning = rp.querySelector('[name="timing-morning"]');
    for (const [field, key, value] of [[rp.inputs.days, "value", "14"], [a.inputs.amount, "value", "2"], [a.more.single, "value", "2"],
      [morning, "checked", false], [a.more.comment, "value", "合成変更"]]) {
      const old = field[key], count = reads().length;
      const edit = next => {
        field.focus();
        field[key] = next;
        field.dispatchEvent(new StubEvent("input", {bubbles: true}));
        field.dispatchEvent(new StubEvent("change", {bubbles: true}));
      };
      edit(value);
      held();
      assert.ok(document.activeElement === field);
      b.inputs.amount.focus();
      await flush();
      held();
      assert.ok(document.activeElement === b.inputs.amount);
      assert.equal(reads().length, count);
      await resume();
      held();
      await load.onclick();
      held();
      edit(old);
      await load.onclick();
      assert.match(content(a.moreBox), /使用記録あり/);
    }
    assert.equal(previews().length, priorPreviews);
    rejectSupply = true;
    await type(input, "21");
    held();
    await resume();
    held();
    assert.equal(previews().length, priorPreviews + 1);
    await load.onclick();
    await flush();
    held();
    rejectSupply = false;
    h.answers[route] = stock(4, 5);
    await load.onclick();
    await flush();
    assert.match(content(a.moreBox), /3錠 → 4錠/);
    for (const change of [
      rec => {rec.uses[0].state = "cancelled"; rec.lines[0].use_id = null;},
      rec => {rec.lines[0].use_id = rec.uses[0].use_id = 32;},
      rec => {rec.lines[0].active_days = 4;},
      rec => {rec.lines.push(rec.lines[0]);},
      rec => {rec.uses[0].item_key = "replacement";},
      null,
    ]) {
      const latest = stock(4, 5);
      change?.(latest.reconciliation);
      h.answers[route] = change ? latest : () => {throw new Error("offline");};
      await resume();
      assert.equal(trial(a), input);
      assert.equal(input.value, "21");
      assert.match(content(a.moreBox), /手入力.*未確認/);
      assert.doesNotMatch(content(a.moreBox), /4錠|7錠|合成居間|使用記録あり|服用予定は同じ/);
    }
    h.answers[route] = stock(4, 5);
    await load.onclick();
    assert.equal(trial(a), input);
    assert.equal(input.value, "21");
    assert.match(content(a.moreBox), /4錠（変更なし）/);
    // Two open trials share one read but retain different fields and uses.
    const both = h.answers[route] = stock(4, 5), rec = both.reconciliation;
    const second = rec.lines[1], drug = rx.lines[1].drug_code;
    Object.assign(second, {use_id: 32, active_days: 5});
    rec.uses.push({...rec.uses[0], line_key: second.line_key, line_no: 2, item_key: "b", use_id: 32, drug_key: drug, used_quantity: 5});
    both.counts.push({...both.counts[0], item_key: "b", candidate_lines: [2], drug_code: drug, quantity: 8, remaining: 3});
    b.openMore();
    await button(b.moreBox, "残薬調整を確認").onclick();
    await flush();
    const other = trial(b);
    await type(other, "23");
    const opened = reads().length;
    await resume();
    assert.equal(reads().length, opened + 1);
    assert.equal(trial(b).value, "23");
    assert.match(content(b.moreBox), /3錠（変更なし）.*使用記録32/s);
    assert.doesNotMatch(content(b.moreBox), /合成居間|使用記録31/);
    assert.equal(trial(a).value, "21");
    // Retiring the active preview for another drug must not imply verification.
    const preview = "pharmacy/prescription.preview", respond = h.writes[preview];
    // A new proposal on B supersedes even the first recheck on a previously
    // verified A. The old use must disappear before A's late response.
    let finishFirst;
    h.writes[preview] = body => body.schedule_preview
      ? new Promise(resolve => {finishFirst = () => resolve(trialPreview(body, true));}) : respond(body);
    await type(input, "22");
    assert.equal(typeof finishFirst, "function");
    h.writes[preview] = respond;
    other.focus();
    await type(other, "26");
    const checkFirst = () => {
      assert.equal(document.activeElement, other);
      assert.equal(trial(a).value, "22");
      assert.doesNotMatch(content(a.moreBox), /使用記録31|使用記録あり|使用後|服用予定は同じ/);
      assert.match(content(a.moreBox), /手入力の試算は未確認/);
      assert.match(content(b.moreBox), /交付案26日分で試算/);
    };
    checkFirst();
    finishFirst(); await flush();
    checkFirst();
    await load.onclick(); await flush();
    assert.match(content(a.moreBox), /使用記録31.*交付案22日分で試算/s);
    rejectSupply = true;
    await type(input, "22");
    assert.match(content(a.moreBox), /手入力の試算は未確認/);
    rejectSupply = false;
    let release;
    h.writes[preview] = body => body.schedule_preview
      ? new Promise(resolve => {release = () => resolve(respond(body));}) : respond(body);
    await load.onclick();
    await flush();
    assert.equal(typeof release, "function");
    h.writes[preview] = respond;
    await type(other, "25");
    release(); await flush();
    assert.match(content(b.moreBox), /交付案25日分で試算/);
    assert.equal(trial(a).value, "22");
    assert.match(content(a.moreBox), /手入力の試算は未確認/);
    assert.doesNotMatch(content(a.moreBox), /使用記録31|使用記録あり|使用後|服用予定は同じ/);
    await load.onclick();
    await flush();
    assert.match(content(a.moreBox), /使用記録31.*交付案22日分で試算/s);
    assert.doesNotMatch(content(a.moreBox), /手入力の試算は未確認/);
    await type(input, "0");
    assert.match(content(a.moreBox), /交付案0日分で試算/);
    await type(other, "");
    await type(input, "");
    const count = reads().length;
    await resume();
    assert.equal(reads().length, count);
    assert.equal(trial(a), undefined);
    for (const [object, key, value] of [[h.model, "actor", 2], [h.model, "patient", 2],
      [h.model.staff[0], "qualifications", []], [h.model.meta, "write_level", "read_only"]]) {
      const field = await open(), original = object[key];
      form.entryVisibility(true);
      object[key] = value;
      if (key === "qualifications") load.closest(".actor-restricted").refreshStaff();
      else load.closest(".actor-restricted").refreshActorRead();
      assert.equal(field.value, "");
      object[key] = original;
      load.closest(".actor-restricted").refreshActor();
      await form.entryVisibility(false);
      assert.equal(trial(a), undefined);
      assert.equal(field.value, "");
    }
    // The form can still show the old rights while the server already denies access.
    const previewRoute = "pharmacy/prescription.preview", success = h.writes[previewRoute];
    for (const [status, error] of [[403], [400, "pharmacist_required"], [409, "version_conflict"],
      [400, "prescription_voided"], [404, "not_found"]]) {
      const first = await open();
      await button(b.moreBox, "残薬調整を確認").onclick(); await flush();
      const secondField = trial(b);
      await type(secondField, "23");
      h.writes[previewRoute] = body => body.schedule_preview ? {ok: false, status, data: {error}} : success(body);
      first.focus();
      await type(first, "22");
      h.writes[previewRoute] = success;
      assert.equal(first.value, "", error ?? "403");
      assert.equal(secondField.value, "");
      assert.ok(!trial(a) && !trial(b));
      assert.equal(document.activeElement, load);
      assert.doesNotMatch(content(a.moreBox) + content(b.moreBox), /使用記録あり|交付案2[23]日分|使用後|手入力の試算は未確認/);
      assert.match(content(a.moreBox), /権限|処方の版/);
    }
    // The evidence read still belongs to this edition if the proposed days change.
    for (const [status, error] of [[403, "pharmacist_required"], [409, "version_conflict"]]) {
      const edited = await open();
      await button(b.moreBox, "残薬調整を確認").onclick(); await flush();
      const sibling = trial(b);
      await type(sibling, "24");
      rejectSupply = true;
      await type(edited, "22");
      rejectSupply = false;
      let refuse;
      h.writes[previewRoute] = body => body.schedule_preview
        ? new Promise(resolve => {refuse = () => resolve({ok: false, status, data: {error}});}) : success(body);
      await load.onclick();
      await flush();
      assert.equal(typeof refuse, "function");
      edited.focus();
      await type(edited, "23");
      assert.match(content(a.moreBox), /手入力の試算は未確認/);
      h.writes[previewRoute] = success;
      refuse(); await flush();
      assert.equal(edited.value, "", "a prescription denial outlives the proposed days");
      assert.equal(sibling.value, "");
      assert.equal(document.activeElement, load);
      assert.match(content(a.moreBox), /処方の版と権限/);
    }
    // Hiding this row cannot leave a failed trial busy. Editing the row can retire
    // the calculation, but cannot turn an edition-wide denial into a local error.
    for (const [status, field] of [[403, a.inputs.amount], [409, a.more.comment], [503, null]]) {
      const first = await open();
      await button(b.moreBox, "残薬調整を確認").onclick(); await flush();
      const sibling = trial(b);
      await type(sibling, "25");
      let finish;
      h.writes[previewRoute] = body => body.schedule_preview
        ? new Promise(resolve => {finish = () => resolve({ok: false, status,
          data: status === 409 ? {error: "version_conflict"} : {}});}) : success(body);
      await type(first, "22");
      assert.equal(typeof finish, "function");
      const original = field?.value;
      if (field) await type(field, status === 403 ? "2" : "合成変更");
      else button(form, "受付・処方元").click();
      h.writes[previewRoute] = success;
      finish(); await flush();
      if (field) {
        assert.equal(first.value, "");
        assert.equal(sibling.value, "");
        assert.match(content(a.moreBox), /処方の版と権限/);
        await type(field, original);
      } else {
        button(form, "処方内容").click(); await flush();
        assert.equal(first.value, "22");
        assert.equal(sibling.value, "25");
        assert.match(content(a.moreBox), /手入力の試算は未確認/);
        assert.doesNotMatch(content(a.moreBox), /計算しています|使用記録31/);
        await type(first, "");
        await type(sibling, "");
        await resume();
        assert.ok(!trial(a) && !trial(b));
      }
    }
    // Removing a row alone does not supersede a denial for the current edition.
    const loadB = button(b.moreBox, "残薬調整を確認");
    const active = await open();
    await loadB.onclick(); await flush();
    let denyRemoved;
    h.writes[previewRoute] = body => body.schedule_preview
      ? new Promise(resolve => {denyRemoved = () => resolve({ok: false, status: 403, data: {}});}) : success(body);
    await type(trial(b), "22");
    grid.removeRow(b);
    h.writes[previewRoute] = success;
    assert.equal(active.value, "21");
    denyRemoved(); await flush();
    assert.equal(active.value, "");
    assert.ok(!trial(a));
    assert.match(content(a.moreBox), /処方の版と権限を確かめ、処方を開き直してください/);
    grid.undo();
    await flush();
    // Both records alone and unverified manual values can return only in the same edition.
    const recordOnly = structuredClone(both);
    recordOnly.reconciliation.basis.dispensing_plan.find(p => p.line_key === second.line_key).recheck_required = true;
    for (const data of [both, recordOnly]) for (const discard of [false, true]) {
      h.answers[route] = data;
      const remaining = await open();
      await loadB.onclick(); await flush();
      const unverified = trial(b);
      if (data === recordOnly) {
        assert.ok(!unverified);
        assert.match(content(b.moreBox), /使用記録32/);
      } else {
        h.writes[previewRoute] = body => body.schedule_preview
          ? {ok: false, status: 503, data: {}} : success(body);
        await type(unverified, "22");
        assert.match(content(b.moreBox), /手入力の試算は未確認/);
      }
      grid.removeRow(b);
      if (discard) {
        h.writes[previewRoute] = body => body.schedule_preview
          ? {ok: false, status: 403, data: {}} : success(body);
        await type(remaining, "24");
        assert.ok(!trial(a));
      }
      h.writes[previewRoute] = success;
      grid.undo(); await flush();
      if (discard) {
        if (unverified) assert.equal(unverified.value, "");
        assert.ok(!trial(b));
        assert.doesNotMatch(content(b.moreBox), /使用記録あり|手入力の試算は未確認|使用記録32|訂正元の処方/);
      } else if (data === recordOnly) {
        assert.match(content(b.moreBox), /使用記録32/);
      } else {
        assert.equal(trial(b).value, "22");
        assert.match(content(b.moreBox), /手入力の試算は未確認/);
        await type(unverified, "");
      }
    }
    // Resuming shares a prescription read. Closing its last visible line retires
    // the field, but a voided or superseded prescription still invalidates undo.
    for (const reason of ["current", "version", "voided"]) {
      h.answers[route] = recordOnly;
      await open();
      await loadB.onclick(); await flush();
      assert.match(content(b.moreBox), /使用記録32/);
      grid.removeRow(b);
      let answer;
      h.answers[route] = () => new Promise(resolve => {answer = resolve;});
      await resume();
      assert.equal(typeof answer, "function");
      a.querySelector(".rx-amount-detail").click();
      assert.ok(a.amountRow.hidden);
      const response = structuredClone(recordOnly);
      if (reason === "version") response.version++;
      if (reason === "voided") response.reconciliation.basis.original_prescription.voided = true;
      answer(response); await flush();
      grid.undo(); await flush();
      assert.equal(content(b.moreBox).includes("使用記録32"), reason === "current", reason);
      a.openMore();
      assert.ok(!trial(a));
    }
    h.answers[route] = both;
    // An edition-wide discard ends *all* of its outstanding denial handlers.
    for (const remove of [false, true]) {
      await open();
      await loadB.onclick(); await flush();
      const [pending, remaining, reload] = remove ? [b, a, load] : [a, b, loadB];
      let refuse;
      h.writes[previewRoute] = body => !body.schedule_preview ? success(body) :
        body.schedule_preview.changes[0].position === pending.loadedPosition
          ? new Promise(resolve => {refuse = () => resolve({ok: false, status: 403, data: {}});})
          : {ok: false, status: 403, data: {}};
      await type(trial(pending), "22");
      assert.equal(typeof refuse, "function");
      // Keep the first row at its saved position so its use can be verified again.
      if (remove) grid.removeRow(pending);
      await type(trial(remaining), "23");
      assert.ok(!trial(a) && !trial(b));
      h.writes[previewRoute] = success;
      await reload.onclick(); await flush();
      const reopened = trial(remaining);
      reopened.focus();
      await type(reopened, "25");
      refuse(); await flush();
      assert.equal(reopened.value, "25");
      assert.equal(trial(remaining), reopened);
      assert.equal(document.activeElement, reopened);
      assert.match(content(remaining.moreBox), /交付案25日分で試算/);
      await type(reopened, "");
      if (remove) grid.undo();
      await resume();
    }
    // A new evidence read supersedes a refusal to a previous read.
    const refreshed = await open();
    let lateDenial;
    h.writes[previewRoute] = body => body.schedule_preview
      ? new Promise(resolve => {lateDenial = () => resolve({ok: false, status: 403, data: {}});}) : success(body);
    await type(refreshed, "25");
    assert.equal(typeof lateDenial, "function");
    h.writes[previewRoute] = success;
    await load.onclick(); await flush();
    lateDenial(); await flush();
    assert.equal(trial(a), refreshed);
    assert.equal(refreshed.value, "25");
    assert.match(content(a.moreBox), /使用記録31/);
    assert.doesNotMatch(content(a.moreBox), /処方の版と権限/);
    // Repeated input events (including the same text) replace this pending calculation.
    for (const digits of ["2", "2", "24", "245"]) {
      refreshed.value = digits;
      refreshed.dispatchEvent({type: "input", bubbles: true});
    }
    await flush();
    assert.match(content(a.moreBox), /交付案245日分で試算/);
    assert.doesNotMatch(content(a.moreBox), /手入力の試算は未確認/);
    await type(refreshed, "");
    // A stage change hides the table while the first read for A can still reject the whole edition.
    for (const [stage, fail] of [["差分・確認", true], ["受付・処方元", false]]) {
      await button(b.moreBox, "残薬調整を確認").onclick(); await flush();
      const kept = trial(b);
      await type(kept, "25");
      let release;
      h.answers[route] = () => new Promise((resolve, reject) => {
        release = () => fail ? reject(Object.assign(new Error(), {status: 403})) : resolve({...both, version: rx.version + 1});
      });
      const pendingRead = load.onclick();
      await flush();
      assert.equal(typeof release, "function");
      button(form, stage).click();
      assert.equal(kept.value, "25");
      release(); await pendingRead; await flush();
      h.answers[route] = both;
      assert.notEqual(form.dataset.stage, "lines");
      button(form, "処方内容").click(); await flush();
      assert.equal(kept.value, "", stage + " cannot suppress an edition-wide denial");
      assert.ok(!trial(a) && !trial(b));
      assert.doesNotMatch(content(b.moreBox), /使用記録32|交付案25日分/);
      assert.match(content(a.moreBox), /処方の版と権限/);
    }
    const local = await open();
    h.writes[previewRoute] = body => body.schedule_preview ? {ok: false, status: 503, data: {}} : success(body);
    await type(local, "0");
    h.writes[previewRoute] = success;
    assert.ok(trial(a) === local && local.value === "0");
    assert.match(content(a.moreBox), /手入力の試算は未確認/);
    h.answers[route] = () => {throw Object.assign(new Error(), {code: "pharmacist_required"});};
    await load.onclick();
    assert.equal(local.value, "");
    assert.ok(!trial(a));
    h.answers[route] = both;
    await open();
    const last = reads().length;
    h.answers[history] = {items: [{...rx, version: rx.version + 1}]};
    await resume();
    assert.equal(trial(a), undefined);
    assert.equal(reads().length, last);
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {
    form.remove();
    document.activeElement = prior;
    h.restore();
  }
}

async function checkPassiveStockOnResume() {
  const h = rxWorkspaceHarness({pharmacist: true}), prior = document.activeElement;
  const rx = rxPreviousRecord(), form = h.run("rxForm")(1, rx, () => assert.fail("a return must not save"));
  try {
    document.body.append(form);
    await settle();
    const grid = form.grid, [a, b] = grid.rows();
    h.answers["hc/pharmacy/prescriptions"] = {items: [rx]};
    a.openMore();
    const load = button(a.moreBox, "残薬調整を確認");
    const old = h.answers[route] = evidence(rx);
    old.counts[0].remaining = 7;
    old.reconciliation.basis.dispensing_plan[0].days = 21;
    await load.onclick();
    assert.match(content(a.moreBox), /処方　28日分.*交付案　21日分.*7錠/s);
    let finish;
    h.answers[route] = () => new Promise(resolve => {finish = resolve;});
    const earlier = load.onclick();
    const {pending, method} = pendingCrush(form, b);
    const state = JSON.stringify(grid.collect());
    form.entryVisibility(true);
    await form.entryVisibility(false);
    assert.equal(h.reads.filter(([path]) => path === route).length, 2);
    finish(old);
    await earlier;
    assert.doesNotMatch(content(a.moreBox), /交付案|7錠/);
    assert.ok(form.rxComposing && document.activeElement === pending && pending === grid.instructionInput);
    assert.equal(method.value, "crush");
    form.listeners.compositionend({target: pending});
    const latest = h.answers[route] = evidence(rx);
    latest.counts[0].remaining = 4;
    latest.reconciliation.basis.dispensing_plan[0].days = 21;
    await load.onclick();
    assert.match(content(a.moreBox), /交付案　21日分.*4錠/s);
    assert.doesNotMatch(content(a.moreBox), /24日分/);
    assert.equal(JSON.stringify(grid.collect()), state);
    assert.equal(grid.instructions.length, 0);
    assert.ok(!h.posts.some(([p]) => p.endsWith(recheck)));
  } finally {
    form.remove();
    document.activeElement = prior;
    h.restore();
  }
}

async function checkEvidenceAfterCorrection() {
  const h = rxWorkspaceHarness({pharmacist: true}), prior = document.activeElement;
  const rx = rxPreviousRecord(), form = h.run("rxForm")(1, rx, () => {});
  try {
    document.body.append(form);
    await settle();
    const grid = form.grid, compare = () => button(grid.rows()[0].moreBox, "保存版を比較");
    const key = "hc/pharmacy/prescriptions";
    h.answers[key] = query => {
      if (query.part !== "source-comparison") return {items: [], previous: []};
      const {patient_id, prescription_id, version, lines} = grid.viewSource();
      const positions = lines.map((_, i) => i + 4);
      return {patient_id, prescription_id, version, positions, revision: "version-" + version, disabled: false,
        row_count: lines.length, unlisted_status: "unfetched", rows: lines.map((line, i) => ({
          line_no: positions[i], drug_name: line.drug_name, summary: "日数 原指示35日分→保存版28日分（実績記録なし）",
          summary_status: "changed", input_path: "sources", evidence: [], not_compared: [],
          return_ref: {prescription_id, version, old_line: positions[i]}}))};
    };
    const [first] = grid.rows();
    first.openMore();
    await settle();
    const old = compare(), load = button(first.moreBox, "残薬調整を確認"), split = button(first.moreBox, "照会の回答から処方日数を訂正");
    await old.onclick();
    const oldBack = button(form, "残薬調整へ");
    assert.ok(oldBack && load && split);
    oldBack.click();
    h.type(form, "合成の訂正", first.more.comment);
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.updated().length, 1);
    assert.equal(grid.viewSource().version, 4);
    button(form, "処方内容").click();
    const [current] = grid.rows();
    current.openMore();
    await settle();
    compare().focus();
    await compare().onclick();
    const target = button(current.moreBox, "残薬調整を確認"), back = button(form, "残薬調整へ");
    assert.ok(back && target && !target.parentNode.hidden);
    assert.equal(button(current.moreBox, "照会の回答から処方日数を訂正"), null);
    assert.equal(h.reads.filter(([, q]) => q.part === "source-comparison").at(-1)[1].version, 4);
    const count = h.reads.length;
    for (const stale of [oldBack, old, load, split]) await stale.onclick();
    assert.equal(h.reads.length, count);
    assert.equal(button(form, "残薬調整へ"), back);
    assert.equal(document.activeElement, button(form, "薬に戻る"));
    back.click();
    assert.equal(document.activeElement, target);
    h.answers[route] = evidence(rx);
    await target.onclick();
    assert.match(content(current.moreBox), /残薬調整を照合できません/);
    assert.doesNotMatch(content(current.moreBox), /使用記録あり/);
    h.answers[route] = evidence(grid.viewSource());
    await target.onclick();
    assert.match(content(current.moreBox), /使用記録あり　7錠/);
    assert.equal(current.more.comment.value, "合成の訂正");
    assert.equal(h.updated().length, 1);
    assert.equal(h.reviews.length, 1);
  } finally {
    form.remove();
    document.activeElement = prior;
    h.restore();
  }
}

async function checkEvidenceAfterPeriod() {
  for (const mode of ["open", "closed", "pending"]) {
    const h = rxWorkspaceHarness({pharmacist: true}), prior = document.activeElement;
    const rx = rxPreviousRecord({period_confirmed_at: null, period_confirmed_by: null});
    const confirmed = {...rx, version: 4, period_confirmed_at: 1797000000, period_confirmed_by: 1};
    const form = h.run("rxForm")(1, rx, () => {});
    try {
      document.body.append(form);
      await settle();
      const [row] = form.grid.rows(), key = "hc/pharmacy/prescriptions";
      const versions = () => h.reads.filter(([, q]) => q.part === "source-comparison").map(([, q]) => q.version);
      const compare = () => button(row.moreBox, "保存版を比較");
      const answer = ({version}) => ({patient_id: 1, prescription_id: 7, version, positions: [4, 5, 6, 7],
        disabled: false, row_count: 4, revision: "period-" + version, unlisted_status: "unfetched",
        rows: rx.lines.map((line, i) => ({line_no: i + 4, drug_name: line.drug_name, evidence: [], not_compared: [],
          summary: version === 3 ? "確定前の比較" : "確定後の比較", return_ref: {prescription_id: 7, version, old_line: i + 4}}))});
      h.answers[key] = query => query.part === "source-comparison" ? answer(query) : {items: [confirmed]};
      h.writes["pharmacy/prescription.confirm-periods"] = () => ({ok: true, data: {record: confirmed}});
      row.openMore();
      await settle();
      const old = compare(), load = button(row.moreBox, "残薬調整を確認");
      await old.onclick();
      button(form, "薬に戻る").click();
      assert.match(content(row.moreBox), /確定前の比較/);
      let finish;
      if (mode === "pending") {
        let releaseRead, releaseLoad;
        h.answers[key] = query => query.version === 3 ? new Promise(resolve => {releaseRead = resolve;}) : answer(query);
        h.answers[route] = () => new Promise(resolve => {releaseLoad = resolve;});
        const pending = [old.onclick(), load.onclick()];
        finish = async () => {
          releaseRead(answer(rx));
          releaseLoad(evidence(rx));
          await Promise.all(pending);
        };
      }
      if (mode === "closed") row.parts.detail.click();
      await button(form, "服用期間を確定する（薬剤師）").onclick();
      await settle();
      await finish?.();
      assert.equal(form.grid.rows()[0], row);
      assert.equal(form.grid.viewSource().version, 4);
      assert.equal(versions().filter(version => version === 4).length, mode === "closed" ? 0 : 1);
      assert.doesNotMatch(content(row.moreBox), /確定前の比較|使用記録あり|照合中|照会の回答から処方日数を訂正/);
      assert.equal(form.querySelector(".rx-evidence"), null);
      if (mode !== "closed") {
        assert.match(content(row.moreBox), /確定後の比較/);
        row.parts.detail.click();
      }
      row.openMore();
      await settle();
      assert.equal(row.moreBox.querySelectorAll(".rx-evidence-host").length, 1);
      assert.equal(row.moreBox.querySelector(".rx-evidence-host").hidden, false);
      assert.notEqual(compare(), old);
      await compare().onclick();
      const count = h.reads.length;
      await old.onclick();
      await load.onclick();
      assert.equal(h.reads.length, count);
      assert.equal(versions().at(-1), 4);
      button(form, "残薬調整へ").click();
      const fresh = button(row.moreBox, "残薬調整を確認");
      assert.equal(document.activeElement, fresh);
      assert.notEqual(fresh, load);
      h.answers[route] = evidence(confirmed);
      await fresh.onclick();
      assert.match(content(row.moreBox), /訂正元の処方7・第4版.*使用記録あり　7錠/s);
      assert.equal(h.reviews.length, 1);
      assert.equal(h.updated().length, 0);
    } finally {
      form.remove();
      document.activeElement = prior;
      h.restore();
    }
  }
}

async function checkScheduleEvidence() {
  const h = rxWorkspaceHarness({pharmacist: true}), prior = document.activeElement;
  const rx = rxPreviousRecord();
  for (const line of rx.lines.slice(0, 2)) {
    Object.assign(line, {timings: ["morning", "evening"], per_day: 2, usage: "１日２回朝夕食後　服用"});
    line.daily_quantity = 2;
    line.dosage.amount = "2";
    line.direction.code = "1012040400000000";
  }
  const form = h.run("rxForm")(1, rx, () => {});
  document.body.append(form);
  try {
    await settle();
    button(form, "処方内容").click();
    const row = form.grid.rows()[0], source = form.grid.collect().lines;
    row.openMore();
    const load = button(row.moreBox, "残薬調整を確認");
    const data = h.answers[route] = evidence(rx), rec = data.reconciliation;
    rec.uses[0].used_quantity = 14;
    rec.lines[0].active_days = 7;
    const plan = rec.basis.dispensing_plan[0];
    const period = (date, count) => ({status: "resolved", starts_on: "2026-11-20", ends_on: date,
      first_dose: {date: "2026-11-20", timing: "morning"}, last_dose: {date, timing: "evening"}, planned_doses: count});
    const before = period("2026-12-17", 56), after = period("2026-12-10", 42);
    const removed = Array.from({length: 14}, (_, i) => ({date: "2026-12-" + (11 + Math.floor(i / 2)), timing: i % 2 ? "evening" : "morning"}));
    let confirmed = true, unverified = [], activeUse = {use_id: 31, current_item_version: 2};
    h.writes["pharmacy/prescription.preview"] = body => {
      if (!body.schedule_preview) return rxChecked(body);
      const {operation, changes} = body.schedule_preview;
      const shorter = operation.days_input === "effective_days";
      const mismatch = !shorter && Object.keys(activeUse).some(key => changes[0][key] !== activeUse[key]);
      const lines = body.values.lines.map((_, i) => i ? {position: i + 1, decision: "outside_scope"} : {
        position: 1, before, after: shorter ? after : before, reasons: ["shared_rp", "history_unchecked"], decision: "hold",
        input: {after: {days_inputs: {...changes[0], effective_days_confirmed: shorter && confirmed}}},
        diff: {comparison_status: shorter ? "changed" : "same", removed_doses: shorter ? removed : [], added_doses: [], previous_end_diff_days: null},
      });
      return rxChecked(body, {schedule_preview: {operation, lines, revision: "a".repeat(64),
        validation: {applicable: false, unverified_supply_positions: mismatch ? [1] : unverified, partial_allowed: false, stale: false}}});
    };
    const inspect = async (field, value, planDays) => {
      if (planDays === undefined) await load.onclick();
      else {
        trial().value = planDays;
        trial().dispatchEvent({type: "input", bubbles: true});
      }
      h.flush(); await settle();
      const query = h.posts.filter(([, body]) => body.schedule_preview).at(-1)?.[1];
      assert.deepEqual(query.schedule_preview.operation, {kind: "line", days_input: field, targets: {positions: [1]}});
      assert.deepEqual(query.schedule_preview.changes, [{position: 1, [field]: value,
        ...(field === "on_hand_days" && {use_id: rec.lines[0].use_id, current_item_version: data.counts[0].version}),
        ...(planDays !== undefined && planDays !== "" && {dispensing_plan_days: Number(planDays)})}]);
      assert.equal(query.values.lines[0].days, 28);
      assert.deepEqual(form.grid.collect().lines, source);
      return content(row.moreBox);
    };
    const trial = () => row.moreBox.querySelectorAll("label").find(label => content(label).includes("交付日数"))?.querySelector("input");
    for (const [field, invalid] of [["use_id", 0], ["current_item_version", "2"]]) {
      const broken = h.answers[route] = evidence(rx), entry = broken.reconciliation;
      entry.lines[0].active_days = 7;
      entry.uses[0][field] = invalid;
      if (field === "use_id") entry.lines[0].use_id = invalid;
      else broken.counts[0].version = invalid;
      await load.onclick(); h.flush(); await settle();
      assert.match(content(row.moreBox), /照合できません/);
      assert.doesNotMatch(content(row.moreBox), /使用記録あり/);
      assert.equal(trial(), undefined);
      assert.ok(!h.posts.some(([, body]) => body.schedule_preview));
    }
    h.answers[route] = data;
    assert.match(await inspect("on_hand_days", 7), /交付案　28日分.*使用記録あり.*14錠.*7日分.*手持ちの使用記録で試算.*服用予定は同じ.*56回/s);
    assert.match(content(row.moreBox), /この薬だけの試算.*同じ剤のほかの薬も確認/s);
    assert.match(content(row.moreBox), /履歴を照合できません。処方履歴を確認/);
    assert.doesNotMatch(content(row.moreBox), /すべて選んで|服用期間と用法を確認/);
    assert.equal(trial().value, "");
    assert.match(await inspect("on_hand_days", 7, "21"), /手持ち7日分・交付案21日分で試算.*服用予定は同じ.*56回/s);
    assert.equal(plan.days, 28);
    assert.match(await inspect("on_hand_days", 7, "0"), /交付案0日分で試算.*56回/s);
    const count = () => h.posts.filter(([, body]) => body.schedule_preview).length, sent = count();
    for (const invalid of ["-1", "1.5", "1000"]) {
      trial().value = invalid;
      trial().dispatchEvent({type: "input", bubbles: true});
      h.flush(); await settle();
      assert.equal(count(), sent);
      assert.match(content(row.moreBox), /0〜999の整数/);
      assert.doesNotMatch(content(row.moreBox), /服用予定は同じ/);
    }
    assert.match(await inspect("on_hand_days", 7, ""), /手持ちの使用記録で試算.*56回/s);
    // The same 7 days on another use are not the evidence shown in this panel.
    activeUse = {use_id: 32, current_item_version: 4};
    trial().focus();
    assert.match(await inspect("on_hand_days", 7, "21"), /使用記録を確認できません/);
    const held = trial();
    assert.ok(held);
    assert.equal(held, document.activeElement);
    assert.equal(held.value, "21");
    const note = row.moreBox.querySelectorAll("p").find(p => content(p).includes("「内訳」を閉じると"));
    assert.equal(note.hidden, false);
    assert.ok(held.getAttribute("aria-describedby").split(" ").includes(note.id));
    assert.match(content(row.moreBox), /手入力の試算は未確認/);
    assert.doesNotMatch(content(row.moreBox), /使用記録31|第2版|使用後|服用予定は同じ/);
    Object.assign(rec.uses[0], activeUse);
    rec.lines[0].use_id = 32;
    data.counts[0].version = 4;
    const rejected = count();
    await load.onclick();
    h.flush(); await settle();
    assert.equal(count(), rejected);
    assert.equal(trial(), held);
    assert.equal(held.value, "21");
    assert.match(content(row.moreBox), /同じ使用記録を確認できません。交付日数を消して再読み込み/);
    assert.doesNotMatch(content(row.moreBox), /使用記録32|使用記録あり|使用後|服用予定は同じ/);
    const clearTrial = async () => {
      const field = trial();
      field.value = "";
      field.dispatchEvent({type: "input", bubbles: true});
      h.flush(); await settle();
      assert.equal(note.hidden, true);
      assert.ok(!field.getAttribute("aria-describedby").split(" ").includes(note.id));
    };
    await clearTrial();
    assert.doesNotMatch(content(row.moreBox), /手入力の試算は未確認|交付日数を消して|入力を消して/);
    assert.match(content(row.moreBox), /今の使用記録を再読み込み/);
    held.value = "0";
    held.dispatchEvent({type: "input", bubbles: true});
    h.flush(); await settle();
    assert.match(content(row.moreBox), /手入力の試算は未確認/);
    assert.equal(held.value, "0");
    await clearTrial();
    assert.equal(count(), rejected);
    assert.match(await inspect("on_hand_days", 7), /使用記録32.*第4版.*服用予定は同じ/s);
    // A cancellation between the first read and the trial retires both the
    // old comparison and the assertion that this medicine was used.
    unverified = [1];
    assert.match(await inspect("on_hand_days", 7, "21"), /使用記録を確認できません/);
    assert.equal(trial().value, "21");
    assert.match(content(row.moreBox), /手入力の試算は未確認/);
    assert.doesNotMatch(content(row.moreBox), /使用記録あり|使用後|服用予定は同じ/);
    unverified = [];
    const beforeReload = count();
    await load.onclick();
    h.flush(); await settle();
    assert.equal(count(), beforeReload + 1);
    assert.equal(trial().value, "21");
    assert.match(content(row.moreBox), /使用記録32.*手持ち7日分・交付案21日分で試算/s);
    assert.match(content(row.moreBox), /「内訳」を閉じると/);
    unverified = [1];
    trial().focus();
    assert.match(await inspect("on_hand_days", 7, ""), /使用記録を確認できません/);
    assert.equal(document.activeElement, load);
    assert.equal(trial(), undefined);
    assert.doesNotMatch(content(row.moreBox), /使用記録あり|使用後|服用予定は同じ|「内訳」を閉じると/);
    unverified = undefined;
    assert.match(await inspect("on_hand_days", 7), /使用記録を確認できません/);
    assert.equal(trial(), undefined);
    assert.doesNotMatch(content(row.moreBox), /使用記録あり|使用後|服用予定は同じ/);
    unverified = [];
    data.counts = rec.uses = [];
    Object.assign(rec.lines[0], {prior_inquiry_id: 11, effective_days: 21, active_days: null, use_id: null});
    plan.days = 21;
    Object.assign(rec.basis.effective_after_inquiry.lines[0], {applied_inquiry_id: 11, days: 21});
    assert.match(await inspect("effective_days", 21), /照会後の処方日数で試算.*減る 14回.*56回.*42回/s);
    assert.equal(trial(), undefined);
    assert.doesNotMatch(content(row.moreBox), /すべて選んで/);
    confirmed = false;
    assert.match(await inspect("effective_days", 21), /照合できません/);
    assert.doesNotMatch(content(row.moreBox), /服用予定は同じ|減る 14回/);
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {
    form.remove();
    document.activeElement = prior;
    h.restore();
  }
}

module.exports = [whenPharmacy(collected("1783 残薬の使用・交付案と照会後の日数の試算を区別", checkScheduleEvidence)),
  whenPharmacy(collected("N02 訂正元の保存行を確認後に継続を照合し、権限・患者・版・薬の変更で破棄", checkCorrectionContinuation)),
  whenPharmacy(collected("1819 照会の反映先での使用は元の処方版と使用を突合して一度だけ表示", checkReflectedStock)),
  whenPharmacy(collected("残薬の照会と訪問記録を必要なときだけ版を照合して読む", checkResidualReferences)),
  whenPharmacy(collected("残薬の非交付と未知の理由をそれぞれ残す", () =>
    checkDeliveryReview({route: "prior_inquiry", reasons: ["zero_delivery", "new_reason"], not_dispensed: true,
      non_delivery_records: [{adjustment_id: 12, version: 1, source_prescription_id: 4, source_prescription_version: 2, source_position: 3}]},
      /非交付の記録.*残薬の記録と処方を照合.*非交付の調整12・第1版.*元の処方4・第2版 3行目/s, /見つかりません|new_reason|交付ゼロの可能性/))),
  whenPharmacy(collected("2035 互換フラグと欠落だけで非交付や中止を断定しない", () =>
    checkDeliveryReview({not_dispensed: true}, /手帳に明細なし/, /非交付の記録|中止|日数を試算/, null, basis => {
      const {position, line_key} = basis.original_prescription.lines[0];
      basis.dispensing_records = [{position, line_key, read_source_id: 2, version: 1, not_dispensed: true, unmatched_reason: "missing"}];
    }))),
  whenPharmacy(collected("残薬の交付ゼロの疑いから照会を確認し、非交付と断定しない", () =>
    checkDeliveryReview({route: "prior_inquiry", reasons: ["zero_delivery"], zero_delivery_check: true, double_reduction_guard: true},
      /交付ゼロの可能性.*照会/s, /非交付の記録|見つかりません|日数を試算/))),
  whenPharmacy(collected("交付案が変わらなくても交付・非交付の競合を区別する", () =>
    checkDeliveryReview({reasons: ["delivery_conflict"], delivery_conflict: true, delivery_reasons: ["zero_and_delivery"], double_reduction_guard: true},
      /交付と非交付の記録が一致しません/, /交付ゼロの可能性|見つかりません|日数を試算/))),
  whenPharmacy(collected("2029・2035 交付数量の過不足や資料の不備を非交付の矛盾と区別する", async () => {
    for (const [reason, expected, conflict] of [
      ["delivery_shortage", /必要量を下回ります/, true], ["delivery_excess", /必要量を上回ります/, true],
      ["delivery_inconsistent", /数量または日数が記録によって異なります/, true],
      ["full_stock_and_delivery", /全量を残薬でまかなう記録/, true],
      ["delivery_incomplete", /全量を確認できません/, false], ["delivery_incomparable", /交付量を比較できません/, false],
      ["delivery_unit_mismatch", /単位が処方と異なります/, false], ["delivery_stale", /最新の処方と照合/, false],
      ["delivery_missing", /この薬の記載が見つかりません/, false], ["unknown", /交付実績と調剤資料を確認/, true],
    ]) await checkDeliveryReview({delivery_conflict: conflict, reasons: [reason], delivery_reasons: [reason]},
      expected, /交付と非交付|交付ゼロの可能性|日数を試算|delivery_|unknown/);
    await checkDeliveryReview({delivery_conflict: true, delivery_reasons: ["zero_and_delivery", "delivery_stale"]},
      /交付と非交付.*最新の処方と照合/s, /必要量を下回ります|日数を試算/);
  })),
  whenPharmacy(collected("1880 服用期間の確定で内訳を新版に結び直し、確定前の遅延応答を破棄", checkEvidenceAfterPeriod)),
  whenPharmacy(collected("1880 訂正保存後は新版の残薬を照合し、旧版の操作と剤分離を使わない", checkEvidenceAfterCorrection)),
  whenPharmacy(collected("採用した回答だけを復帰時と保存直前に照合し、古い応答を使わない", checkResumeEvidence)),
  whenPharmacy(collected("1790 開いた内訳は復帰時に一括照合し、予定・活用・取消・実測・手帳の変化を該当薬だけに示す", checkOpenedStockOnResume)),
  whenPharmacy(collected("1790 中断時に手入力の交付試算だけを残し、復帰ごとに同じ残薬を一度照合", checkManualStockOnResume)),
  whenPharmacy(collected("1790 一括変更や行の挿入で該当する試算だけを未確認にする", checkTrialBatchEdits)),
  whenPharmacy(collected("表示しただけの残薬は再採用せず、別の薬の未反映の粉砕と文字変換を残す", checkPassiveStockOnResume)),
  whenPharmacy(collected("剤を分けるとき、混合と薬の変更の両端を元の行に結び付ける", checkSplitOrder)),
  whenPharmacy(collected("剤の比較・分離・取消で入力途中の日付を残す", checkSplitPartialDate)),
  whenPharmacy(collected("1865 処方提案で下段の残薬を選び、中断と取消を経て短縮した期間と根拠を再表示", checkProposalCourse)),
  whenPharmacy(collected("残薬の日数案は未採用で開き、回答と期間が合う薬だけに反映して取り消せる", checkResidualCourse)),
  whenPharmacy(collected("処方せんの指示による確認を残し、照会前の残薬の試算と再減算の防止を分ける", checkEstimateWithInstruction)),
  whenPharmacy(collected("別の薬を訂正して旧版の残薬使用を照合できないとき、対象の薬だけに照合を促す", checkUnassignedUse)),
  whenPharmacy(collected("訂正後も同じ薬の期間と照会の版を照合し、未選択や不一致は要確認にする", checkCourseAfterSave)),
  whenPharmacy(collected("回答と薬別の日数を比較した後だけ剤を分け、取消と訂正で版を保持", checkSplit)),
  whenPharmacy(collected("訂正元の薬だけに残薬調整と根拠を表示し、取消・別版・遅延で旧値を残さない", checkEvidence))];
