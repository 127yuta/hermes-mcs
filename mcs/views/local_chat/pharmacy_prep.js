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
    grid.drawInstructions?.();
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
  (() => {
    const RX_IX_KINDS = {
      schedule: "服用スケジュール",
      packing: "一包化・別包・包外（詳細）",
      processing: "加工（粉砕・半割・脱カプセル・簡易懸濁）",
      mixing: "混合（詳細）",
      topical_mix: "外用混合（軟膏・基剤・部位）",
      powder_liquid_mix: "散剤・液剤混合（賦形剤・分包）",
      injection: "注射（経路・手技・濃度・間隔）",
      injection_mix: "混注（調製・希釈液・総液量）",
      continuous_infusion: "持続注射（流量・濃度・適用日時）",
      narcotic_pca: "麻薬PCA（基礎流量・ボーラス・交付形態）",
    };
    const RX_IX_STATES = {
      confirmed: "確定指示",
      unknown: "不明（要確認）",
      not_applicable: "該当なし",
      omitted: "記載なし",
      none: "指示なし",
      conflict: "矛盾あり（要確認）",
    };
    const RX_IX_CONFIRM_STATES = {
      unconfirmed: "未確認",
      confirmed: "薬剤師確認済み",
      contraindicated: "不可（実施不可）",
      unknown: "不明",
    };
    const RX_IX_SCHED_PATTERNS = {
      daily: "毎日", every_other_day: "隔日", weekdays: "曜日指定", specific_dates: "指定日",
      cycle: "服用・休薬周期", alternating: "交互投与", titration: "漸増・漸減", prn_conditional: "条件付き頓用",
    };
    const RX_IX_WEEKDAYS = {mon: "月", tue: "火", wed: "水", thu: "木", fri: "金", sat: "土", sun: "日"};
    const RX_IX_PROC_METHODS = {crush: "粉砕", divide: "半割", decapsulate: "脱カプセル", suspend: "簡易懸濁"};
    const RX_IX_PROC_ROUTES = {oral: "経口", enteral_tube: "経管（胃ろう・経鼻）", other: "その他"};
    const RX_IX_CONT_ROUTES = {
      continuous_sc: "持続皮下", continuous_iv: "持続静注", central_venous: "中心静脈",
      epidural: "硬膜外", peripheral_iv_drip: "末梢点滴", other: "その他",
    };
    const RX_IX_TIME_UNITS = {hour: "時間", day: "日", minute: "分"};
    const rateLabel = rate => `${rate.amount}${rate.numerator_unit}${rate.per_kg ? "/kg" : ""}/${RX_IX_TIME_UNITS[rate.time_unit] || rate.time_unit}`;
    const ixChip = (text, tone = "muted") => el("span", text, `chip chip-${tone}`);
    const actorInfo = () => grid.actorInfo?.() || {actor: null, isPharmacist: false};
    const rxIsPharmacist = () => Boolean(actorInfo().isPharmacist);
    const rxIxNeedsConfirm = item => {
      if (!item) return false;
      if (item._needsReconfirm) return true;
      if (item.status !== "confirmed") return ["unknown", "conflict"].includes(item.status);
      if (item.kind === "processing" || item.kind === "narcotic_pca") {
        return item.value?.confirmation?.status !== "confirmed";
      }
      return false;
    };
    const rxIxSummaryText = item => {
      const kind = RX_IX_KINDS[item.kind] || item.kind;
      const parts = [kind];
      if (item.status !== "confirmed") {
        parts.push(RX_IX_STATES[item.status] || item.status);
        if (item._needsReconfirm) parts.push("前回Do再確認要");
        return parts.join("　");
      }
      const v = item.value || {};
      if (item.kind === "schedule") {
        parts.push(RX_IX_SCHED_PATTERNS[v.pattern] || v.pattern);
        if (v.weekdays?.length) parts.push(v.weekdays.map(d => RX_IX_WEEKDAYS[d] || d).join("・"));
        if (v.on_days && v.off_days) parts.push(`${v.on_days}日服用/${v.off_days}日休薬`);
        if (v.condition) parts.push(v.condition);
        if (v.dates?.length) parts.push(v.dates.length < 4 ? v.dates.join("・") : v.dates.length + "日指定");
        if (v.steps?.length) parts.push(`${v.steps.length}段階`);
      } else if (item.kind === "packing") {
        parts.push(({one_pack: "一包化", separate: "別包", excluded: "包外"})[v.method] || v.method);
        if (v.group_label) parts.push(v.group_label);
      } else if (item.kind === "processing") {
        parts.push(RX_IX_PROC_METHODS[v.method] || v.method);
        if (v.route) parts.push(RX_IX_PROC_ROUTES[v.route] || v.route);
        parts.push(RX_IX_CONFIRM_STATES[v.confirmation?.status || "unconfirmed"]);
      } else if (item.kind === "continuous_infusion") {
        if (v.route) parts.push(RX_IX_CONT_ROUTES[v.route] || v.route);
        if (v.rate?.amount) parts.push(rateLabel(v.rate));
        if (v.applied_at) parts.push(v.applied_at.replace("T", " "));
      } else if (item.kind === "narcotic_pca") {
        if (v.route) parts.push(RX_IX_CONT_ROUTES[v.route] || v.route);
        if (v.basal_rate?.amount) parts.push("基礎 " + rateLabel(v.basal_rate));
        if (v.pca_status === "enabled" && v.bolus?.amount) parts.push(`PCA ${v.bolus.amount}${v.bolus.unit}（${v.lockout_minutes || "?"}分）`);
        parts.push(RX_IX_CONFIRM_STATES[v.confirmation?.status || "unconfirmed"]);
      } else if (item.kind === "injection") {
        if (v.route) parts.push(RX_ROUTES[v.route] || v.route);
        if (v.technique) parts.push(({single: "単回", intermittent: "間欠", drip: "点滴", continuous: "持続", self_injection: "自己注射"})[v.technique]);
        if (v.dispensed_units) parts.push(`交付${v.dispensed_units.count}${v.dispensed_units.unit}`);
        if (v.dose) parts.push(`${v.dose.meaning === "day" ? "1日" : "1回"}${v.dose.amount}${v.dose.unit}`);
      } else if (item.kind === "injection_mix") {
        if (v.prep_mode) parts.push(({admixture: "混注", reconstitute_partial: "溶解後一部使用", dilute_add: "希釈液追加",
          dilute_to_volume: "指定の全量に希釈", single_fill: "単独充填", at_use: "用時調製"})[v.prep_mode]);
        if (v.bags) parts.push(`調製${v.bags}個`);
        if (v.total_volume?.amount) parts.push(`総量${v.total_volume.amount}${v.total_volume.unit}`);
      } else if (item.kind === "topical_mix") {
        if (v.base?.name) parts.push(`基剤 ${v.base.name}`);
        if (v.site?.location) parts.push(`部位 ${v.site.location}`);
      } else if (item.kind === "powder_liquid_mix") {
        if (v.dosage_form) parts.push(({powder: "散剤", granule: "顆粒", dry_syrup: "ドライシロップ", liquid: "液剤"})[v.dosage_form]);
        if (v.packets?.count) parts.push(`${v.packets.count}包`);
      } else if (item.kind === "mixing") {
        if (v.ratio_text) parts.push(v.ratio_text);
      }
      if (item.timings?.length) parts.push(item.timings.map(t => RX_TIMINGS[t] || t).join("・"));
      if (item._needsReconfirm) parts.push("前回Do再確認要");
      return parts.filter(Boolean).join("　");
    };

    const box = el("section", null, "rx-instructions-box", {"aria-label": "複雑な調製・投与指示"});
  const bar = el("div", null, "rx-instructions-bar");
  const list = el("div", null, "rx-instructions-list", {"aria-live": "polite"});
  const triggerHint = el("p", "", "rx-instructions-hint hc-quiet");
  const editor = el("fieldset", null, "rx-instruction-editor");
  editor.dataset.noDraft = "true";
  editor.hidden = true;
  const comparisonBox = el("div", null, "rx-instruction-comparison", {"aria-live": "polite"});
  comparisonBox.hidden = true;

  const addButton = el("button", "＋ 複雑な調製・投与指示を追加", "text-button rx-ix-add", {type: "button", "aria-expanded": "false"});
  bar.append(addButton, triggerHint);
  box.append(bar, list, editor);

  grid.instructions = [];
  grid.instructionPanel = box;
  grid.instructionComparisonBox = comparisonBox;
  grid.instructionInput = null;
  grid.cancelInstruction = null;
  let hadSavedInstructions = false;
  const itemButtons = new Map();

  const namedRows = named;

  const requiredSections = () => {
    const needed = new Set();
    for (const item of grid.instructions) needed.add(item.kind);
    for (const rp of grid.rps()) {
      const v = rp.values();
      if (v.line_kind === "injection" || Object.hasOwn(RX_ROUTES, v.route)) needed.add("injection");
      if (v.route === "continuous_sc" || v.route === "continuous_iv") needed.add("continuous_infusion");
      if ((v.interval_days && v.interval_days > 1) || v.direction?.supplements?.some(s => s.kind === "1" || s.kind === "3")) {
        needed.add("schedule");
      }
    }
    return [...needed];
  };

  const resolveTargets = item => {
    const rows = namedRows();
    const rps = grid.rps().filter(rp => grid.rowsOf(rp).some(r => r.inputs.drug_name.value.trim()));
    if (item._scope === "prescription") return [{scope: "prescription"}];
    if (item._scope === "line") {
      const nums = (item._keys || []).map(k => rows.findIndex(r => r.dataset.key === k) + 1).filter(n => n > 0);
      return nums.map(number => ({scope: "line", number}));
    }
    if (item._scope === "rp") {
      const nums = (item._rps || []).map(rp => rps.indexOf(rp) + 1).filter(n => n > 0);
      return nums.map(number => ({scope: "rp", number}));
    }
    if (item._scope === "group" || item._scope === "mix") {
      // grid.collect omits empty groups and invalid mixtures and closes the gaps.
      const numbers = item._scope === "mix" ? grid.mixPlan().numbers : new Map(grid.prep.groups
        .filter(g => rows.some(r => g.keys.includes(r.dataset.key))).map((g, i) => [g.group_no, i + 1]));
      return item._numbers.filter(n => numbers.has(n)).map(n => ({scope: item._scope, number: numbers.get(n)}));
    }
    return item.targets || [{scope: "prescription"}];
  };

  // Wire positions count named rows. Keep each quantity on the same product
  // through reorder, and refuse a disappearing or substituted target.
  const targetRows = (item, rows) => rows.filter(row => {
    const key = row.dataset.key;
    if (item._scope === "line") return item._keys.includes(key);
    if (item._scope === "rp") return item._rps.includes(grid.rpOf(row));
    if (item._scope === "mix") return item._numbers.includes(row.line.mix_no);
    if (item._scope === "group") return grid.prep.groups.some(g => item._numbers.includes(g.group_no) && g.keys.includes(key));
    return item._scope === "prescription";
  });
  const identity = row => {
    const {drug_name, drug_code, code_system, dosage} = rxDrugValues(row);
    const {route, line_kind, administration} = grid.rpOf(row).values();
    return {key: row.dataset.key, drug_name, drug_code, code_system, dosage, route, line_kind, administration};
  };
  const binding = (item, rows) => targetRows(item, rows).map(identity).sort((a,b) => a.key.localeCompare(b.key));
  const remember = (item, rows) => {
    item._binding = binding(item, rows);
    item._order = rows.map(r => r.dataset.key);
  };
  const changedTarget = (item, rows) => !item._binding?.length || !rxEqual(item._binding, binding(item, rows)) ||
    item._missingTarget || (item._scope === "mix" || item._scope === "group") && resolveTargets(item).length !== item._numbers.length;
  const currentValue = (item, rows) => {
    if (!item.value) return;
    const out = JSON.parse(JSON.stringify(item.value));
    const move = c => {
      if (c && Object.hasOwn(c, "line_no")) c.line_no = rows.findIndex(r => r.dataset.key === item._order[c.line_no - 1]) + 1;
    };
    if (Array.isArray(out.components)) out.components.forEach(move);
    move(out.diluent);
    return out;
  };
  const rowLabel = row => {
    const {drug_name, amount, unit} = row.inputs;
    return `${row.drugLabel}　${drug_name.value}　処方行の分量 ${amount.value || "未入力"}${unit.value || "（単位未入力）"}`;
  };

  const itemMatchesRp = (item, rp) => {
    const rows = grid.rowsOf(rp);
    if (item._scope === "prescription") return true;
    if (item._scope === "rp") return (item._rps || []).includes(rp);
    if (item._scope === "line") return rows.some(r => (item._keys || []).includes(r.dataset.key));
    if (item._scope === "mix" || item._scope === "group") return targetRows(item, rows).length > 0;
    return false;
  };

  grid.instructionSummaryForRp = rp => {
    const out = [];
    for (const item of grid.instructions) {
      if (!itemMatchesRp(item, rp)) continue;
      out.push((RX_IX_KINDS[item.kind] || item.kind).split("（")[0] + (rxIxNeedsConfirm(item) ? "要確認" : ""));
    }
    return out;
  };
  grid.instructionUnconfirmedForRp = rp => grid.instructions.filter(item => itemMatchesRp(item, rp) && rxIxNeedsConfirm(item)).length;

  grid.clearInstructionEditor = () => {
    if (grid.instructionInput) unmark?.(grid.instructionInput);
    editor.replaceChildren();
    editor.hidden = true;
    addButton.setAttribute("aria-expanded", "false");
    grid.instructionInput = null;
    grid.cancelInstruction = null;
  };

  grid.loadInstructions = (items, {mode = "create", source = null} = {}) => {
    grid.clearInstructionEditor();
    const listItems = Array.isArray(items) ? items : [];
    hadSavedInstructions = mode === "edit" && listItems.length > 0;
    const rows = namedRows();
    const rps = grid.rps().filter(rp => grid.rowsOf(rp).some(r => r.inputs.drug_name.value.trim()));
    grid.instructions = listItems.map(raw => {
      const cloned = JSON.parse(JSON.stringify(raw));
      const scope = cloned.targets?.[0]?.scope;
      const entry = {
        ...cloned,
        _scope: scope,
        _keys: scope === "line" ? cloned.targets.map(t => rows[t.number - 1]?.dataset.key).filter(Boolean) : [],
        _rps: scope === "rp" ? cloned.targets.map(t => rps[t.number - 1]).filter(Boolean) : [],
        _numbers: scope === "group" || scope === "mix" ? cloned.targets.map(t => t.number) : [],
        _needsReconfirm: false,
      };
      remember(entry, rows);
      entry._missingTarget = !cloned.targets?.length || resolveTargets(entry).length !== cloned.targets.length ||
        cloned.targets.some(t => t.scope !== scope) || !["line", "rp", "prescription", "mix", "group"].includes(scope);
      if (mode === "copy") {
        if (entry.status === "confirmed") entry._needsReconfirm = true;
        if (source?.id && source?.version) entry.origin = {kind: "prescription", id: source.id, version: source.version};
        else entry.origin = {kind: "manual"};
        if (entry.kind === "processing" || entry.kind === "narcotic_pca") {
          entry._needsReconfirm = true;
          if (entry.value?.confirmation) entry.value.confirmation = {status: "unconfirmed"};
        }
        if (entry.kind === "continuous_infusion" || entry.kind === "narcotic_pca") {
          entry._needsReconfirm = true;
          if (entry.value) {
            delete entry.value.applied_at;
            if (entry.value.delivery_form) {
              const {recipient, container} = entry.value.delivery_form;
              entry.value.delivery_form = {recipient, container};
            }
          }
        }
      }
      return entry;
    });
    grid.drawInstructions();
  };

  grid.collectInstructions = () => {
    const collected = [], rows = namedRows();
    for (const item of grid.instructions) {
      const targets = resolveTargets(item);
      if (!targets.length) continue;
      const out = {
        kind: item.kind,
        status: item.status,
        origin: item.origin || {kind: "manual"},
        targets,
      };
      if (item.starts_on) out.starts_on = item.starts_on;
      if (item.ends_on) out.ends_on = item.ends_on;
      if (item.timings?.length) out.timings = [...item.timings];
      if (item.status === "confirmed" && item.value) out.value = currentValue(item, rows);
      collected.push(out);
    }
    return collected;
  };
  grid.hasSavedInstructions = () => hadSavedInstructions;

  grid.drawInstructions = () => {
    for (const btn of itemButtons.values()) unmark?.(btn);
    itemButtons.clear();
    const sections = requiredSections();
    const openNeeded = grid.instructions.length > 0 || sections.length > 0 || !editor.hidden;
    box.dataset.complexOpen = openNeeded ? "true" : "false";
    const hints = sections.filter(k => !grid.instructions.some(i => i.kind === k)).map(k => (RX_IX_KINDS[k] || k).split("（")[0]);
    triggerHint.textContent = hints.length ? `確認候補: ${hints.join("・")}` : "";
    triggerHint.hidden = !hints.length;
    const nodes = [];
    grid.instructions.forEach((item, index) => {
      const needs = rxIxNeedsConfirm(item);
      const btn = el("button", rxIxSummaryText(item) + "　" + targetRows(item, namedRows()).length + "薬", "chip rx-ix-chip" + (needs ? " chip-warn" : " chip-info"), {
        type: "button",
        onclick: () => open(item.kind, null, item),
      });
      itemButtons.set(index + 1, btn);
      nodes.push(btn);
    });
    list.replaceChildren(...nodes);
    list.hidden = !nodes.length;
  };

  grid.instructionReviewFields = () => {
    const rows = namedRows();
    const dose = q => [
      ({single: "1回", day: "1日", total: "全量", preparation: "1調製", container: "1容器"})[q.meaning],
      ({product: "製剤量", ingredient: "原薬量", potency: "力価"})[q.basis], q.amount + q.unit,
    ].filter(Boolean).join(" ");
    return grid.instructions.map((item, i) => {
      const summary = [rxIxSummaryText(item)];
      const v = currentValue(item, rows);
      if (v?.quantity) summary.push(dose(v.quantity));
      for (const [index, step] of (v?.steps || []).entries()) {
        if (step.quantity) summary.push(`第${index + 1}段階 ${dose(step.quantity)}`);
      }
      for (const row of targetRows(item, rows)) {
        const c = v?.components?.find(part => part.line_no === rows.indexOf(row) + 1);
        const details = [row.inputs.drug_name.value];
        if (c) {
          for (const q of [c.withdraw_volume, c.ingredient_amount, c.quantity, c.product_quantity, c.ingredient_quantity]) {
            if (q) details.push(dose(q));
          }
          if (c.ratio) details.push("比率 " + c.ratio);
        }
        summary.push(details.join(" "));
      }
      return [`追加指示${i + 1}`, summary.join("　")];
    });
  };

  grid.instructionProblems = (issue, serverFields = []) => {
    if (grid.instructionInput) {
      issue(grid.instructionInput, "複雑な調製・投与指示を「指示を反映」するか、「やめる」を選んでください。");
    }
    grid.instructions.forEach((item, index) => {
      if (changedTarget(item, namedRows()) || !Object.hasOwn(RX_IX_KINDS, item.kind) || !Object.hasOwn(RX_IX_STATES, item.status)) {
        issue(itemButtons.get(index + 1) || addButton, "対象の薬や分量が変わったか、この指示を読み取れません。原本に戻すか、指示を外して入力し直してください。",
          `追加指示${index + 1}　`, () => open(item.kind, null, item));
      } else if (item._needsReconfirm) {
        const target = itemButtons.get(index + 1) || addButton;
        issue(target, "前回Doから引き継いだ指示です。開いて今回の内容を確認し、「指示を反映」してください。",
          `追加指示${index + 1}　`, () => open(item.kind, null, item));
      }
    });
    for (const field of serverFields) {
      const [top, index, part] = field.split(".");
      if (top !== "instructions") continue;
      const num = Number(index);
      const item = num >= 1 ? grid.instructions[num - 1] : null;
      const target = itemButtons.get(num) || addButton;
      const hints = {
        rate: "流量の数値・単位と総量・時間の整合を確認してください。",
        concentration: "濃度と総薬量・総液量の整合を確認してください。",
        confirmed_by: "薬剤師の確認と根拠情報（版・確認日）を入力してください。",
        delivery_form: "麻薬PCAの交付形態と安全確認チェックを確認してください。",
        targets: "対象の薬品・剤を確認してください。",
        components: "各薬の配合量・単位・役割を原本と照合してください。",
        total_volume: "採取量・希釈液量と仕上がり液量を確認してください。",
        finish_quantity: "各薬の量と仕上がり量を確認してください。",
        containers: "仕上がり量と容器数・1容器分の量を確認してください。",
        packets: "調製後の量と分包数・1包の量を確認してください。",
        steps: "各段階の量と適用期間を確認してください。",
        dates: "指定日と適用期間・実服用日数を確認してください。",
      };
      issue(target, hints[part] || "追加指示の内容を確認してください。",
        `追加指示${num || ""}　`, item ? () => open(item.kind, null, item, part) : null);
    }
  };

  grid.renderInstructionComparison = comparison => {
    if (!comparison || !Array.isArray(comparison.items) || !comparison.items.length) {
      comparisonBox.hidden = true;
      comparisonBox.replaceChildren();
      return null;
    }
    const statusLabel = {same: "変更なし", different: "変更あり", uncomparable: "照合不能・要確認"};
    const rows = comparison.items.map(entry => {
      const kind = (RX_IX_KINDS[entry.kind] || entry.kind).split("（")[0];
      const st = statusLabel[entry.status] || entry.status;
      const axes = entry.changed_axes?.length ? `（${entry.changed_axes.join("・")}）` : "";
      const tone = entry.status === "same" ? "muted" : "warn";
      return el("li", null, "rx-ix-diff-item", ixChip(st, tone), el("span", `${kind}${axes}`));
    });
    comparisonBox.replaceChildren(
      el("h3", "追加指示の比較"),
      el("ul", null, "rx-ix-diff-list", ...rows),
    );
    comparisonBox.hidden = false;
    return comparisonBox;
  };

  function open(initialKind = "schedule", row = null, existing = null, part = null) {
    if (grid.instructionInput) {grid.instructionInput.focus(); return;}
    const rows = namedRows();
    const rps = grid.rps().filter(rp => grid.rowsOf(rp).some(r => r.inputs.drug_name.value.trim()));
    const error = el("p", "", "hc-caution", {role: "alert"});
    const warn = (text, focusEl) => {error.textContent = text; focusEl?.focus();};
    const kindSelect = rxSelect("ix_kind", RX_IX_KINDS, existing?.kind || initialKind);
    const statusSelect = rxSelect("ix_status", {"": "状態を選択", ...RX_IX_STATES}, existing?._needsReconfirm ? "" : existing?.status);
    const openingRows = rows.map(identity);
    const blocked = existing && (changedTarget(existing, rows) || !Object.hasOwn(RX_IX_KINDS, existing.kind) ||
      !Object.hasOwn(RX_IX_STATES, existing.status));
    const targetWarning = "対象の薬か分量が変わったか、未対応の指示です。原本に戻すか、指示を外して入力し直してください。";
    const scopeSelect = rxSelect("ix_scope", {
      prescription: "処方全体", rp: "剤を指定", line: "薬品行を一括指定",
      ...(grid.prep.groups.length ? {group: "調剤グループ"} : {}),
      ...(grid.prep.mixes.length ? {mix: "混合"} : {}),
    }, existing?._scope || "line");

    const targetBox = el("fieldset", null, "rx-prep-members");
    let targetChecks = [], fields = null;
    const selectedTargets = () => {
      const chosen = targetChecks.filter(c => c.input.checked);
      if (existing?._scope === scopeSelect.value) {
        const order = c => {
          const i = c.key ? existing._keys.indexOf(c.key) : c.rp ? existing._rps.indexOf(c.rp) : existing._numbers.indexOf(c.number);
          return i < 0 ? Infinity : i;
        };
        chosen.sort((a, b) => order(a) - order(b));
      }
      return {_scope: scopeSelect.value, _keys: chosen.map(c => c.key).filter(Boolean), _rps: chosen.map(c => c.rp).filter(Boolean),
        _numbers: chosen.map(c => c.number).filter(Boolean)};
    };
    const selected = mode => {
      const included = mode === "all" ? rows : targetRows(selectedTargets(), rows);
      return included.map(r => ({label: rowLabel(r), number: rows.indexOf(r) + 1, rp: grid.rpOf(r)}));
    };
    const drawTargets = () => {
      targetChecks = [];
      const scope = scopeSelect.value;
      targetBox.replaceChildren();
      if (scope === "prescription") {targetBox.hidden = true; return;}
      targetBox.hidden = false;
      const toggleAll = el("button", "すべて選択", "text-button", {type: "button", onclick: () => {
        const allChecked = targetChecks.every(c => c.input.checked);
        for (const c of targetChecks) c.input.checked = !allChecked;
        fields?.update();
      }});
      targetBox.append(el("legend", scope === "rp" ? "対象の剤" : scope === "line" ? "対象の薬（複数選択可）" : "対象番号"), toggleAll);
      if (scope === "line") {
        for (const drug of rows) {
          const checked = existing ? existing._keys?.includes(drug.dataset.key) :
            row ? drug === row : drug.dataset.selected === "1" || rows.length === 1;
          const input = el("input", null, "", {type: "checkbox", name: "ix_target", checked});
          targetBox.append(el("label", null, "", input, el("span", rowLabel(drug))));
          targetChecks.push({input, key: drug.dataset.key});
        }
      } else if (scope === "rp") {
        for (const rp of rps) {
          const checked = existing ? existing._rps?.includes(rp) : row ? grid.rpOf(row) === rp : rps.length === 1;
          const input = el("input", null, "", {type: "checkbox", name: "ix_target", checked});
          targetBox.append(el("label", null, "", input, el("span", `剤${rp.number}（${grid.rowsOf(rp).length}薬）`)));
          targetChecks.push({input, rp});
        }
      } else {
        const pool = scope === "group" ? grid.prep.groups.map(g => g.group_no) : grid.prep.mixes.map(m => m.mix_no);
        for (const num of pool) {
          const checked = existing ? existing._numbers?.includes(num) : pool.length === 1;
          const input = el("input", null, "", {type: "checkbox", name: "ix_target", checked});
          targetBox.append(el("label", null, "", input, el("span", `${scope === "group" ? "グループ" : "混合"}${num}`)));
          targetChecks.push({input, number: num});
        }
      }
    };
    scopeSelect.onchange = () => {drawTargets(); fields?.update();};
    targetBox.addEventListener("change", () => fields?.update());

    const startsOn = el("input", null, "", {type: "date", name: "ix_starts_on", value: existing?.starts_on || ""});
    const endsOn = el("input", null, "", {type: "date", name: "ix_ends_on", value: existing?.ends_on || ""});
    const detailArea = el("div", null, "rx-ix-detail-fields");
    const timingBox = el("fieldset", null, "rx-prep-members", el("legend", "服用時点（指定がある場合）"));
    const timings = Object.entries(RX_TIMINGS).map(([key, label]) => {
      const input = el("input", null, "", {type: "checkbox", name: "ix_timing_" + key, checked: Boolean(existing?.timings?.includes(key))});
      timingBox.append(el("label", null, "", input, el("span", label)));
      return {key, input};
    });
    let collectValue = () => null;

    const txt = (label, name, value = "", attrs = {}) => {
      const input = el("input", null, "", {type: "text", name, value: value == null ? "" : String(value), autocomplete: "off", ...attrs});
      return {node: rxLabeled(label, input), input};
    };

    const buildConfirmBlock = (initial, checking) => {
      const c = initial || {};
      const previous = c.status === "confirmed" || c.status === "contraindicated";
      const st = rxSelect("ix_confirm_status", previous ?
        {"": "前回 " + RX_IX_CONFIRM_STATES[c.status] + "（変更時は再選択）", ...RX_IX_CONFIRM_STATES} :
        RX_IX_CONFIRM_STATES, previous ? "" : c.status || "unconfirmed");
      const src = txt("根拠資料（任意）", "ix_evidence_source", c.evidence_source || "", {maxLength: 100});
      const ver = txt("根拠の版（確認時は必須）", "ix_evidence_version", c.evidence_version || "", {maxLength: 60});
      const dt = el("input", null, "", {type: "date", name: "ix_evidence_date", value: c.evidence_date || ""});
      const note = txt("確認メモ（任意）", "ix_confirm_note", c.note || "", {maxLength: 200});
      const pharmacistOnly = el("p", rxIsPharmacist() ? "薬剤師確認：確定時は現在の操作者IDを記録します。" :
        "薬剤師の資格を持つ操作者だけが「薬剤師確認済み」にできます。", "hc-quiet");
      const block = el("fieldset", null, "rx-prep-fields rx-ix-confirm", el("legend", "薬剤師確認"),
        rxLabeled("確認状態", st), src.node, ver.node, rxLabeled("確認日（確認時は必須）", dt), note.node, pharmacistOnly);
      return {
        block,
        read() {
          const status = st.value || c.status;
          const out = {status};
          if (src.input.value.trim()) out.evidence_source = src.input.value.trim();
          if (ver.input.value.trim()) out.evidence_version = ver.input.value.trim();
          if (dt.value) out.evidence_date = dt.value;
          if (note.input.value.trim()) out.note = note.input.value.trim();
          if (status === "confirmed" || status === "contraindicated") {
            if (checking() || !st.value) return {...out, confirmed_by: c.confirmed_by};
            if (!rxIsPharmacist()) {warn("薬剤師の確認は薬剤師アカウントで行ってください。", st); return null;}
            if (!out.evidence_version) {warn("確認時は根拠の版を入力してください。", ver.input); return null;}
            if (!out.evidence_date) {warn("確認時は確認日を入力してください。", dt); return null;}
            out.confirmed_by = actorInfo().actor;
          }
          return out;
        },
      };
    };

    const details = new Map();
    const drawFields = () => {
      error.textContent = "";
      fields = null;
      collectValue = () => null;
      detailArea.replaceChildren();
      if (blocked) {warn(targetWarning); return;}
      const kind = kindSelect.value;
      if (statusSelect.value !== "confirmed") {
        if (!statusSelect.value) detailArea.append(el("p", "原本の指示を確認して状態を選んでください。確定指示を選ぶと詳細を入力できます。", "hc-quiet"));
        return;
      }
      if (!details.has(kind)) {
        const area = el("div", null, "rx-ix-confirm");
        const value = existing?.kind === kind && existing.value ? currentValue(existing, rows) : {};
        const source = existing?.origin;
        area.append(el("p", source?.kind === "prescription" || source?.kind === "dispensing" ?
          `根拠　${source.kind === "prescription" ? "前の処方" : "調剤記録"}（第${source.version}版）。今回の原本と照合してください。` :
          "原本に記載された量・単位だけを入力してください。処方行の分量からは換算しません。", "hc-quiet"));
        const controls = rxPreparationFields({area, kind, value, scope: scopeSelect, selected, startsOn, endsOn, warn,
          patterns: RX_IX_SCHED_PATTERNS, weekdays: RX_IX_WEEKDAYS, confirm: buildConfirmBlock});
        details.set(kind, {area, ...controls});
      }
      fields = details.get(kind);
      detailArea.append(fields.area);
      fields.update();
      collectValue = fields.read;
    };

    kindSelect.onchange = () => {
      const original = kindSelect.value === existing?.kind;
      statusSelect.value = "";
      startsOn.value = original ? existing.starts_on || "" : "";
      endsOn.value = original ? existing.ends_on || "" : "";
      for (const {input, key} of timings) input.checked = original && Boolean(existing.timings?.includes(key));
      drawFields();
    };
    statusSelect.onchange = drawFields;
    drawTargets();
    drawFields();

    const finish = () => {
      grid.clearInstructionEditor();
      grid.drawInstructions();
      grid.changed();
      (row?.inputs.drug_name || addButton).focus();
    };
    const apply = () => {
      error.textContent = "";
      if (blocked || !rxEqual(openingRows, namedRows().map(identity))) return warn(targetWarning, scopeSelect);
      if (existing && details.get(existing.kind)?.supported === false) return warn("元の指示をすべて表示できません。「やめる」で戻り、原本を確認してください。");
      if (!statusSelect.value) return warn("原本を確認して指示の状態を選んでください。", statusSelect);
      const next = selectedTargets();
      if (["group", "mix"].includes(next._scope) && resolveTargets(next).length !== next._numbers.length) {
        return warn("対象のグループか混合を先に確認してください。", scopeSelect);
      }
      if (!targetRows(next, rows).length) {
        return warn("対象を1つ以上選んでください。", targetChecks[0]?.input || scopeSelect);
      }
      if (startsOn.value && endsOn.value && startsOn.value > endsOn.value) {
        return warn("終了日には開始日以降の日付を入力してください。", endsOn);
      }
      const value = statusSelect.value === "confirmed" ? collectValue() : null;
      if (statusSelect.value === "confirmed" && !value) return;
      const nextTimings = timings.filter(t => t.input.checked).map(t => t.key).sort();
      if (value?.product_digest && !rxEqual(binding(next, rows), existing?._binding)) {
        return warn("製品の確認情報があるため、対象を変える場合は元の指示を外して新しく入力してください。", scopeSelect);
      }
      const unchanged = existing && existing.kind === kindSelect.value && existing.status === statusSelect.value &&
        (existing.starts_on || "") === startsOn.value && (existing.ends_on || "") === endsOn.value &&
        rxEqual(existing.timings || [], nextTimings) && rxEqual(currentValue(existing, rows) || null, value) &&
        rxEqual(resolveTargets(existing), resolveTargets(selectedTargets()));
      const confirmation = detailArea.querySelector('[name="ix_confirm_status"]');
      if (!unchanged && confirmation && !confirmation.value) return warn("指示を変更したため、薬剤師の確認状態を選び直してください。", confirmation);
      const entry = existing || {};
      if (nextTimings.length) entry.timings = nextTimings; else delete entry.timings;
      entry.kind = kindSelect.value;
      entry.status = statusSelect.value;
      entry.origin = !unchanged && (existing?.origin?.kind === "prescription" || existing?.origin?.kind === "dispensing")
        ? {kind: "corrected"} : (existing?.origin || {kind: "manual"});
      Object.assign(entry, next);
      entry._needsReconfirm = false;
      if (startsOn.value) entry.starts_on = startsOn.value; else delete entry.starts_on;
      if (endsOn.value) entry.ends_on = endsOn.value; else delete entry.ends_on;
      if (value) entry.value = value; else delete entry.value;
      remember(entry, rows);
      if (!existing) grid.instructions.push(entry);
      grid.clearInstructionEditor();
      grid.drawInstructions();
      grid.prepEdited();
      (row?.inputs.drug_name || addButton).focus();
    };
    const remove = () => {
      if (existing) {
        const idx = grid.instructions.indexOf(existing);
        if (idx >= 0) grid.instructions.splice(idx, 1);
      }
      grid.clearInstructionEditor();
      grid.drawInstructions();
      grid.prepEdited();
      addButton.focus();
    };

    editor.replaceChildren(
      el("legend", existing ? "追加指示を編集" : "追加指示を追加"),
      el("div", null, "rx-prep-fields", rxLabeled("種類", kindSelect), rxLabeled("状態", statusSelect), rxLabeled("対象範囲", scopeSelect)),
      targetBox,
      el("div", null, "rx-prep-fields", rxLabeled("適用開始日（任意）", startsOn), rxLabeled("適用終了日（任意）", endsOn)),
      timingBox, detailArea,
      error,
      el("div", null, "rx-prep-fields",
        el("button", "指示を反映", "button button-primary", {type: "button", onclick: apply}),
        el("button", "やめる", "text-button", {type: "button", onclick: finish}),
        existing && el("button", "この指示を外す", "text-button", {type: "button", onclick: remove})),
    );
    editor.hidden = false;
    addButton.setAttribute("aria-expanded", "true");
    grid.cancelInstruction = finish;
    grid.instructionInput = (part === "rate" && editor.querySelector('[name="ix_rate_amount"], [name="ix_basal_amount"]')) || kindSelect;
    grid.prepStarted();
    grid.instructionInput.focus();
  }

  addButton.onclick = () => open("schedule", null, null);
  grid.openInstruction = open;
  grid.drawInstructions();
  })();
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
rxRowAction({label: "追加指示（複雑処方）", hint: "I", keys: ["i", "I"],
  disabled: (row, grid) => !row.inputs.drug_name.value.trim() || !!grid.prepInput || !!grid.instructionInput,
  run: (row, grid) => grid.openInstruction?.("schedule", row, null)});
