"use strict";
const assert = require("node:assert/strict");
const {content, settle} = require("../runtime");
const {rxWorkspaceHarness, rxPreviousRecord, rxElectronicLine, RX_TEST_AM} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

async function checkDoseTable() {
  const h = rxWorkspaceHarness();
  try {
    const show = node => {
      const panel = node.querySelector(".rx-dose-table");
      panel.open = true;
      panel.ontoggle();
      return panel;
    };
    const master = {...RX_TEST_AM, timings: ["morning"]};
    const record = rxPreviousRecord({rp_numbers: [1, 2, 3, 3], direction_masters: {[master.code]: master}});
    record.lines[0].timings = [];
    record.lines[1].timings = ["waking"];
    record.prep_groups.push({...record.prep_groups[0], group_no: 2, label: "合成包乙", positions: [1]});
    const form = h.run("rxForm")(1, record, () => {});
    await settle();
    const before = JSON.stringify(form.grid.collect());
    for (const view of [h.run("rxReadView")(record), form]) {
      const panel = show(view);
      assert.match(content(panel), /起床時/);
      assert.match(content(panel), /用法コードの時点/);
      assert.match(content(panel), /包A.*合成包乙/s);
      assert.match(content(panel), /1錠/);
      assert.match(content(panel), /時点の表に入らない薬.*外用/s);
    }
    assert.equal(JSON.stringify(form.grid.collect()), before);
    assert.equal(record.lines[0].timings.length, 0);
    const lines = [rxElectronicLine("合成不均等", {timings: ["morning", "noon"], portions: ["1", "2"], per_day: 2}),
      rxElectronicLine("合成包外", {timings: ["morning"], pack_exclusion: "light"}),
      rxElectronicLine("合成隔日", {interval_days: 2}), rxElectronicLine("合成頓服", {form: "2"}),
      rxElectronicLine("合成不明", {unreadable_direction: true, direction: null}),
      rxElectronicLine("合成旧式", {direction: null, usage_read: "rule", timings: ["noon"]}),
      rxElectronicLine("合成回数不一致", {per_day: 2})];
    const panel = h.run("rxDoseTable")(() => ({lines, direction_masters: record.direction_masters}));
    panel.open = true; panel.ontoggle();
    assert.match(content(panel), /不均等 1錠・2錠/);
    assert.match(content(panel), /包外（遮光）/);
    assert.match(content(panel), /隔日・間隔指定.*頓服.*用法を読み取れません.*合成旧式.*時点の記録なし.*合成回数不一致.*時点の記録なし/s);
    assert.doesNotMatch(content(panel), /用法コードの時点|起床時/);
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {h.restore();}
}
module.exports = [whenPharmacy(collected("1426 checkDoseTable", checkDoseTable))];
