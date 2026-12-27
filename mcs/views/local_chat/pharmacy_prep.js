"use strict";

// Keep the editing controls outside the legend: recalculating a period redraws the legend.
function rxPrepEditor(grid, unmark) {
  const panel = el("fieldset", null, "rx-prep-editor");
  grid.prepPanel = panel;
  const groups = "prep_groups", mixes = "mixes";
  const named = () => grid.rows().filter(row => row.inputs.drug_name.value.trim());
  grid.doseTable = rxDoseTable(() => {
    const draft = grid.collect(), rows = named();
    draft.lines.forEach((line, index) => {
      const row = rows[index];
      line.direction_master = grid.rpOf(row).directions.selected();
      if (!line.direction.code && row.line.unreadable_direction) line.unreadable_direction = true;
    });
    return draft;
  });
  const hasPack = rp => rp.directions.supplements.fields.some(field => field.kind.value === "2");
  const conflict = "用法の補足に「一包化」があります。同じ剤に一包化する薬を残すか、補足を確認してください。";
  const action = (text, onclick, cls = "text-button") => el("button", text, cls, {type: "button", onclick});
  const targets = new Map();
  grid.prepTarget = (kind, number) => targets.get(kind + "." + number);
  grid.prepPositions = () => new Map([...targets].map(([key, button]) => [button.prepItem, key]));
  grid.clearPrepEditor = () => {
    if (grid.prepInput) unmark?.(grid.prepInput);
    panel.replaceChildren();
    panel.hidden = true;
    grid.prepInput = null;
    grid.cancelPrep = null;
  };
  grid.clearPrepEditor();
  grid.prepProblems = (issue, serverFields) => {
    if (grid.prepInput) issue(grid.prepInput, "調剤の入力を「入力に反映」するか、「やめる」を選んでください。");
    for (const rp of grid.rps()) {
      const rows = grid.rowsOf(rp).filter(row => row.inputs.drug_name.value.trim());
      if (rows.length && rows.every(row => row.line.pack_exclusion) && hasPack(rp)) issue(rows[0].op, conflict, rows[0].drugLabel + "　");
    }
    for (const field of serverFields) {
      const [name, index, part] = field.split(".");
      if (name === groups || name === mixes) {
        const label = name === groups ? "調剤グループ" : "混合";
        const hint = {label: "名前は20字以内です。", note: "指示は100字以内です。", ratio_text: "比率は40字以内です。",
          positions: "対象の薬を選んでください。", timings: "服用時点を確認してください。", rp_no: "同じ剤の薬を選んでください。"};
        const target = grid.prepTarget(name, index || 1);
        issue(target || (!index && grid.rows()[0]?.op),
          hint[part] || (index ? "対象の薬と指示を確認してください。" : "20件まで入力できます。"), label + (index || "") + "　",
          target && (() => target.openProblem(part)));
      }
    }
  };
  grid.drawPrepLegend = changes => {
    for (const target of targets.values()) unmark?.(target);
    targets.clear();
    const buttons = [], rows = named();
    function entry(key, title, type, row, item) {
      const button = action(title, () => open(type, row, item), "chip rx-prep-edit");
      button.prepItem = item;
      button.openProblem = part => open(type, row, item, part, button);
      if (key) targets.set(key, button);
      buttons.push(button);
    }
    let number = 0;
    for (const group of grid.prep.groups) {
      const row = rows.find(item => group.keys.includes(item.dataset.key));
      if (!row) continue;
      const when = (group.timings || []).map(key => RX_TIMINGS[key]).join("・");
      number++;
      entry(groups + "." + number, [RX_PREP_KINDS[group.kind] + number, group.label, when, group.note].filter(Boolean).join("　"),
        "group", row, group);
    }
    number = 0;
    for (const mix of grid.prep.mixes) {
      const changed = changes.has(mix.mix_no);
      const row = rows.find(item => item.line.mix_no === mix.mix_no);
      entry(changed ? null : mixes + "." + ++number,
        ["混合" + mix.mix_no, changed ? "解除の確認が必要です" : mix.ratio_text, mix.note].filter(Boolean).join("　"), "mix", row, mix);
    }
    for (const row of rows) if (row.line.pack_exclusion) {
      entry(null, [row.drugLabel, "包外", RX_PACK_EXCLUSIONS[row.line.pack_exclusion], row.line.pack_exclusion_note].filter(Boolean).join("　"),
        "exclude", row, row.line);
    }
    grid.legend.replaceChildren(...(buttons.length ? [el("span", "調剤の指示", "rx-legend-title"), ...buttons] : []));
    grid.legend.hidden = !buttons.length;
  };

  function open(type, row, item, part, source) {
    if (grid.prepInput) {grid.prepInput.focus(); return;}
    const group = type === "group", mix = type === "mix";
    const title = group ? "調剤をまとめる" : mix ? "混合にする" : "一包化から外す";
    const error = el("p", "", "hc-caution", {role: "alert"});
    const warn = (text, input) => {error.textContent = text; input?.focus();};
    const controls = el("div", null, "rx-prep-fields");
    const text = (label, name, maxLength, value) => {
      const input = el("input", null, "", {name, maxLength, value: value || ""});
      controls.append(rxLabeled(label, input));
      return input;
    };
    const identity = () => JSON.stringify(named().map(drug => [grid.mixMember(drug), grid.rpOf(drug).number]));
    const original = identity();
    const members = [], timings = [];
    panel.append(el("legend", title));
    let kind, reason, label, ratio;
    if (group) {
      kind = rxSelect("prep_kind", RX_PREP_KINDS, item?.kind || "one_pack");
      panel.append(rxLabeled("種類", kind));
    }
    if (group || mix) {
      const drugs = el("fieldset", null, "rx-prep-members", el("legend", mix ? "同じ剤の薬を2つ以上、表の順に混合" : "対象の薬"));
      for (const drug of named()) {
        const checked = item ? (group ? item.keys.includes(drug.dataset.key) : drug.line.mix_no === item.mix_no) :
          drug === row || drug.dataset.selected === "1";
        const input = el("input", null, "", {type: "checkbox", name: "prep_member", checked});
        drugs.append(el("label", null, "", input, el("span", drug.drugLabel + "　" + drug.inputs.drug_name.value)));
        members.push({drug, input});
      }
      panel.append(drugs);
      if (group) {
        const times = el("fieldset", null, "rx-prep-fields", el("legend", "服用時点"));
        for (const [key, name] of Object.entries(RX_TIMINGS)) {
          const input = el("input", null, "", {type: "checkbox", name: "prep_timing", value: key, checked: !!item?.timings?.includes(key)});
          times.append(el("label", null, "", input, el("span", name)));
          timings.push(input);
        }
        panel.append(times);
        label = text("名前（20字まで）", "prep_label", 20, item?.label);
      } else {
        const change = item && grid.mixPlan().changes.get(item.mix_no);
        if (change) panel.append(el("p", change.reason + "元の比率を確認し、必要なら入れ直してください。", "hc-caution"));
        ratio = text("比率（表の順、40字まで）", "prep_ratio", 40, item?.ratio_text);
      }
    } else {
      reason = rxSelect("prep_reason", {"": "理由を選ぶ", ...RX_PACK_EXCLUSIONS}, row.line.pack_exclusion);
      panel.append(el("p", row.drugLabel + "　" + row.inputs.drug_name.value + "をすべての一包化グループから外します。"),
        rxLabeled("包外の理由", reason));
    }
    const note = text(reason ? "理由の補足（その他は必須、100字まで）" : "指示（100字まで）", "prep_note", 100,
      reason ? row.line.pack_exclusion_note : item?.note);
    const stale = () => {
      if (identity() === original) return false;
      warn("薬剤や並びが変わりました。「やめる」を選び、もう一度開いてください。");
      return true;
    };
    const finish = plan => {
      grid.clearPrepEditor();
      if (plan) rxApplyPrep(grid, plan);
      else grid.changed();
      (grid.rows().includes(row) ? row : grid.rows()[0])?.inputs.drug_name.focus();
    };
    const apply = () => {
      if (stale()) return;
      const rows = members.filter(member => member.input.checked).map(member => member.drug);
      const memo = note.value.trim();
      if (reason) {
        if (!reason.value) return warn("包外の理由を選んでください。", reason);
        if (reason.value === "other" && !memo) return warn("その他の理由を補足に入力してください。", note);
        const rp = grid.rpOf(row);
        if (hasPack(rp) && !named().some(drug => grid.rpOf(drug) === rp && drug !== row && !drug.line.pack_exclusion)) {
          return warn(conflict, reason);
        }
        finish({type, row, reason: reason.value, note: memo});
        return;
      }
      if (!item && (group ? grid.collect().prep_groups : grid.prep.mixes).length >= 20) {
        return warn((group ? "調剤グループ" : "混合") + "は20件までです。");
      }
      if (group) {
        if (!rows.length) return warn("対象の薬を選んでください。");
        if (kind.value === "one_pack" && rows.some(drug => drug.line.pack_exclusion)) {
          return warn("包外の薬は一包化できません。対象から外すか、先に包外を解除してください。");
        }
        finish({type, item, rows, values: {kind: kind.value, label: label.value.trim(), note: memo,
          timings: timings.filter(input => input.checked).map(input => input.value).sort()}});
      } else {
        if (rows.length < 2 || rows.some(drug => grid.rpOf(drug) !== grid.rpOf(rows[0]))) return warn("同じ剤から薬を2つ以上選んでください。");
        if (rows.some(drug => drug.line.mix_no && drug.line.mix_no !== item?.mix_no)) return warn("別の混合に入っている薬があります。先に解除してください。");
        finish({type, item, rows, values: {ratio_text: ratio.value.trim(), note: memo}});
      }
    };
    if (!grid.undoBar.hidden) panel.append(el("p", "調剤を変更すると、外した薬を元に戻せなくなります。", "hc-caution"));
    panel.append(controls, error, el("div", null, "rx-prep-fields",
      action("入力に反映", apply, "button"), action("やめる", () => finish()),
      item && action(group ? "まとめを外す" : mix ? "混合を解除" : "包外を解除", () => {if (!stale()) finish({type, item, row, remove: true});})));
    panel.hidden = false;
    grid.cancelPrep = () => finish();
    const member = members.find(entry => entry.input.checked)?.input;
    const fields = {ratio_text: ratio, label, note, positions: member, rp_no: member,
      timings: timings[0], pack_exclusion: reason, pack_exclusion_note: note};
    const target = Object.hasOwn(fields, part) && fields[part];
    grid.prepInput = target || kind || reason || members[0]?.input || ratio;
    const description = source?.getAttribute("aria-describedby");
    if (description) grid.prepInput.setAttribute("aria-describedby", description);
    if (part) member?.scrollIntoView?.({block: "center", inline: "nearest", container: "nearest"});
    grid.prepStarted();
    grid.prepInput.focus();
  }
  grid.openPrep = open;
}

function rxApplyPrep(grid, plan) {
  const {type, item, rows, values, row, remove} = plan;
  let {groups, mixes} = grid.prep;
  const packed = drug => grid.prep.groups.some(group => group.kind === "one_pack" && group.keys.includes(drug.dataset.key));
  const drugs = grid.rows();
  const before = drugs.filter(packed);
  if (type === "defaults") {
    groups = plan.groups;
    for (const [target, mark] of plan.marks) Object.assign(target.line, mark);
  } else if (type === "exclude") {
    row.line.pack_exclusion = plan.reason || "";
    row.line.pack_exclusion_note = plan.note || "";
    if (!remove) {
      row.line.one_pack = null;
      for (const group of groups) if (group.kind === "one_pack") group.keys = group.keys.filter(key => key !== row.dataset.key);
    }
  } else if (type === "group") {
    if (remove) groups.splice(groups.indexOf(item), 1);
    else {
      const group = item || {};
      Object.assign(group, values, {keys: rows.map(drug => drug.dataset.key)});
      if (!item) groups.push(group);
    }
  } else if (type === "mix") {
    const mix = item || {mix_no: mixes.length + 1};
    if (item) for (const drug of drugs) if (drug.line.mix_no === item.mix_no) {
      drug.line.mix_no = null;
      drug.line.mixing = null;
    }
    if (remove) mixes.splice(mixes.indexOf(item), 1);
    else {
      Object.assign(mix, values, {members: rows.map(grid.mixMember)});
      if (!item) mixes.push(mix);
      for (const drug of rows) {drug.line.mix_no = mix.mix_no; drug.line.mixing = true;}
    }
    const numbers = new Map(mixes.map((entry, index) => [entry.mix_no, index + 1]));
    for (const drug of drugs) drug.line.mix_no = numbers.get(drug.line.mix_no) ?? null;
    mixes.forEach((entry, index) => {entry.mix_no = index + 1;});
  }
  const keys = new Set(drugs.map(drug => drug.dataset.key));
  grid.prep.groups = groups.filter(group => group.keys.some(key => keys.has(key)));
  grid.prep.groups.forEach((group, index) => {group.group_no = index + 1;});
  for (const drug of drugs) {
    if (packed(drug)) drug.line.one_pack = true;
    else if (type !== "defaults" && before.includes(drug)) drug.line.one_pack = null;
  }
  grid.prepEdited();
}

rxPrepHooks({init: rxPrepEditor, legend: (node, grid, changes) => grid.drawPrepLegend(changes)});
for (const [type, label, key] of [["group", "調剤をまとめる", "G"], ["exclude", "一包化から外す", "X"], ["mix", "混合にする", "C"]]) {
  rxRowAction({label, hint: key, keys: [key.toLowerCase(), key],
    disabled: (row, grid) => !row.inputs.drug_name.value.trim() || !!grid.prepInput,
    run: (row, grid) => grid.openPrep(type, row, type === "exclude" && row.line.pack_exclusion ? row.line : null)});
}
