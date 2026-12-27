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
    const RX_IX_INJ_ROUTE_LABELS = {
      sc: "皮下", im: "筋肉", iv: "静脈", continuous_sc: "持続皮下", continuous_iv: "持続静注",
      central_venous: "中心静脈", epidural: "硬膜外", peripheral_iv_drip: "末梢点滴", other: "その他",
    };
    const RX_IX_CONT_ROUTES = {
      continuous_sc: "持続皮下", continuous_iv: "持続静注", central_venous: "中心静脈",
      epidural: "硬膜外", peripheral_iv_drip: "末梢点滴", other: "その他",
    };
    const RX_IX_RATE_UNITS = {mL: "mL", mg: "mg", "μg": "μg", g: "g", "単位": "単位"};
    const RX_IX_TIME_UNITS = {hour: "時間", day: "日", minute: "分"};
    const RX_IX_PCA_CONTAINERS = {
      tamper_evident_pump: "改ざん防止ポンプ", prefilled_syringe: "プレフィルドシリンジ",
      ampoule: "アンプル", vial: "バイアル", bag: "バッグ", other: "その他",
    };
    const RX_IX_PCA_RECIPIENTS = {
      patient_or_family: "患者・家族へ交付", nurse_proxy: "看護師代理受領",
      pharmacy_to_nurse: "薬局から看護師へ直接引渡し", unknown: "不明",
    };
    const RX_IX_INJ_ROUTES = new Set(["continuous_sc", "continuous_iv", "central_venous", "epidural", "peripheral_iv_drip", "sc", "im", "iv"]);
    const RX_IX_DECIMAL_RE = /^(?:0\.\d+|[1-9]\d*(?:\.\d+)?)$/;

    const ixChip = (text, tone = "muted") => el("span", text, `chip chip-${tone}`);
    const actorInfo = () => grid.actorInfo?.() || {actor: null, isPharmacist: false};
    const rxIsPharmacist = () => Boolean(actorInfo().isPharmacist);
    const rxExactDecimal = raw => {
      const text = String(raw ?? "").trim();
      return RX_IX_DECIMAL_RE.test(text) ? text : "";
    };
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
        return parts.join("　");
      }
      const v = item.value || {};
      if (item.kind === "schedule") {
        parts.push(RX_IX_SCHED_PATTERNS[v.pattern] || v.pattern);
        if (v.weekdays?.length) parts.push(v.weekdays.map(d => RX_IX_WEEKDAYS[d] || d).join("・"));
        if (v.on_days && v.off_days) parts.push(`${v.on_days}日服用/${v.off_days}日休薬`);
        if (v.condition) parts.push(v.condition);
      } else if (item.kind === "packing") {
        parts.push(({one_pack: "一包化", separate: "別包", excluded: "包外"})[v.method] || v.method);
        if (v.group_label) parts.push(v.group_label);
      } else if (item.kind === "processing") {
        parts.push(RX_IX_PROC_METHODS[v.method] || v.method);
        if (v.route) parts.push(RX_IX_PROC_ROUTES[v.route] || v.route);
        parts.push(RX_IX_CONFIRM_STATES[v.confirmation?.status || "unconfirmed"]);
      } else if (item.kind === "continuous_infusion") {
        if (v.route) parts.push(RX_IX_CONT_ROUTES[v.route] || v.route);
        if (v.rate?.amount) parts.push(`${v.rate.amount}${v.rate.numerator_unit}/${RX_IX_TIME_UNITS[v.rate.time_unit] || v.rate.time_unit}`);
        if (v.applied_at) parts.push(v.applied_at.replace("T", " "));
      } else if (item.kind === "narcotic_pca") {
        if (v.route) parts.push(RX_IX_CONT_ROUTES[v.route] || v.route);
        if (v.basal_rate?.amount) parts.push(`基礎 ${v.basal_rate.amount}${v.basal_rate.numerator_unit}/${RX_IX_TIME_UNITS[v.basal_rate.time_unit] || v.basal_rate.time_unit}`);
        if (v.pca_status === "enabled" && v.bolus?.amount) parts.push(`PCA ${v.bolus.amount}${v.bolus.unit}（${v.lockout_minutes || "?"}分）`);
        parts.push(RX_IX_CONFIRM_STATES[v.confirmation?.status || "unconfirmed"]);
      } else if (item.kind === "injection") {
        if (v.route) parts.push(RX_IX_INJ_ROUTE_LABELS[v.route] || v.route);
        if (v.technique) parts.push(v.technique);
      } else if (item.kind === "injection_mix") {
        if (v.prep_mode) parts.push(v.prep_mode);
        if (v.bags) parts.push(`${v.bags}バッグ`);
        if (v.total_volume?.amount) parts.push(`総量${v.total_volume.amount}${v.total_volume.unit}`);
      } else if (item.kind === "topical_mix") {
        if (v.base?.name) parts.push(`基剤 ${v.base.name}`);
        if (v.site?.location) parts.push(`部位 ${v.site.location}`);
      } else if (item.kind === "powder_liquid_mix") {
        if (v.dosage_form) parts.push(v.dosage_form);
        if (v.packets?.count) parts.push(`${v.packets.count}包`);
      } else if (item.kind === "mixing") {
        if (v.ratio_text) parts.push(v.ratio_text);
      }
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

  const namedRows = () => grid.rows().filter(row => row.inputs.drug_name.value.trim());

  const requiredSections = () => {
    const needed = new Set();
    for (const item of grid.instructions) needed.add(item.kind);
    for (const rp of grid.rps()) {
      const v = rp.values();
      if (v.line_kind === "injection" || RX_IX_INJ_ROUTES.has(v.route)) needed.add("injection");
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
      return (item._numbers || []).map(number => ({scope: item._scope, number}));
    }
    return item.targets || [{scope: "prescription"}];
  };

  const itemMatchesRp = (item, rp) => {
    const rows = grid.rowsOf(rp);
    if (item._scope === "prescription") return true;
    if (item._scope === "rp") return (item._rps || []).includes(rp);
    if (item._scope === "line") return rows.some(r => (item._keys || []).includes(r.dataset.key));
    if (item._scope === "mix") return rows.some(r => (item._numbers || []).includes(r.line.mix_no));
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
      const scope = cloned.targets?.[0]?.scope || "prescription";
      const entry = {
        ...cloned,
        _scope: scope,
        _keys: scope === "line" ? cloned.targets.map(t => rows[t.number - 1]?.dataset.key).filter(Boolean) : [],
        _rps: scope === "rp" ? cloned.targets.map(t => rps[t.number - 1]).filter(Boolean) : [],
        _numbers: scope === "group" || scope === "mix" ? cloned.targets.map(t => t.number) : [],
        _needsReconfirm: false,
      };
      if (mode === "copy") {
        if (source?.id && source?.version) entry.origin = {kind: "prescription", id: source.id, version: source.version};
        else entry.origin = {kind: "manual"};
        if (entry.kind === "processing" || entry.kind === "narcotic_pca") {
          entry._needsReconfirm = true;
          if (entry.value?.confirmation) entry.value.confirmation = {status: "unconfirmed"};
        }
        if (entry.kind === "continuous_infusion" || entry.kind === "narcotic_pca") {
          entry._needsReconfirm = true;
          if (entry.value) delete entry.value.applied_at;
        }
      }
      return entry;
    });
    grid.drawInstructions();
  };

  grid.collectInstructions = () => {
    const collected = [];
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
      if (item.status === "confirmed" && item.value) out.value = JSON.parse(JSON.stringify(item.value));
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
      const btn = el("button", rxIxSummaryText(item), "chip rx-ix-chip" + (needs ? " chip-warn" : " chip-info"), {
        type: "button",
        onclick: () => open(item.kind, null, item),
      });
      itemButtons.set(index + 1, btn);
      nodes.push(btn);
    });
    list.replaceChildren(...nodes);
    list.hidden = !nodes.length;
  };

  grid.instructionReviewFields = () => grid.instructions.map((item, i) => [
    `追加指示${i + 1}`,
    rxIxSummaryText(item),
  ]);

  grid.instructionProblems = (issue, serverFields = []) => {
    if (grid.instructionInput) {
      issue(grid.instructionInput, "複雑な調製・投与指示を「指示を反映」するか、「やめる」を選んでください。");
    }
    grid.instructions.forEach((item, index) => {
      if (item._needsReconfirm) {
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
    const statusSelect = rxSelect("ix_status", RX_IX_STATES, existing?.status || "confirmed");
    const scopeSelect = rxSelect("ix_scope", {
      prescription: "処方全体", rp: "剤を指定", line: "薬品行を一括指定",
      ...(grid.prep.groups.length ? {group: "調剤グループ"} : {}),
      ...(grid.prep.mixes.length ? {mix: "混合"} : {}),
    }, existing?._scope || (row ? "line" : "line"));

    const targetBox = el("fieldset", null, "rx-prep-members");
    let targetChecks = [];
    const drawTargets = () => {
      targetChecks = [];
      const scope = scopeSelect.value;
      targetBox.replaceChildren();
      if (scope === "prescription") {targetBox.hidden = true; return;}
      targetBox.hidden = false;
      const toggleAll = el("button", "すべて選択", "text-button", {type: "button", onclick: () => {
        const allChecked = targetChecks.every(c => c.input.checked);
        for (const c of targetChecks) c.input.checked = !allChecked;
      }});
      targetBox.append(el("legend", scope === "rp" ? "対象の剤" : scope === "line" ? "対象の薬（複数選択可）" : "対象番号"), toggleAll);
      if (scope === "line") {
        for (const drug of rows) {
          const checked = existing ? existing._keys?.includes(drug.dataset.key) :
            row ? drug === row : drug.dataset.selected === "1" || rows.length === 1;
          const input = el("input", null, "", {type: "checkbox", name: "ix_target", checked});
          targetBox.append(el("label", null, "", input, el("span", `${drug.drugLabel}　${drug.inputs.drug_name.value}`)));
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
    scopeSelect.onchange = drawTargets;

    const startsOn = el("input", null, "", {type: "date", name: "ix_starts_on", value: existing?.starts_on || ""});
    const endsOn = el("input", null, "", {type: "date", name: "ix_ends_on", value: existing?.ends_on || ""});
    const detailArea = el("div", null, "rx-ix-detail-fields");
    let collectValue = () => ({});

    const txt = (label, name, value = "", attrs = {}) => {
      const input = el("input", null, "", {type: "text", name, value: value == null ? "" : String(value), autocomplete: "off", ...attrs});
      return {node: rxLabeled(label, input), input};
    };

    const buildConfirmBlock = initial => {
      const c = initial || {};
      const st = rxSelect("ix_confirm_status", RX_IX_CONFIRM_STATES, c.status || "unconfirmed");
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
          const status = st.value;
          const out = {status};
          if (src.input.value.trim()) out.evidence_source = src.input.value.trim();
          if (ver.input.value.trim()) out.evidence_version = ver.input.value.trim();
          if (dt.value) out.evidence_date = dt.value;
          if (note.input.value.trim()) out.note = note.input.value.trim();
          if (status === "confirmed" || status === "contraindicated") {
            if (!rxIsPharmacist()) {warn("薬剤師の確認は薬剤師アカウントで行ってください。", st); return null;}
            if (!out.evidence_version) {warn("確認時は根拠の版を入力してください。", ver.input); return null;}
            if (!out.evidence_date) {warn("確認時は確認日を入力してください。", dt); return null;}
            out.confirmed_by = actorInfo().actor;
          }
          return out;
        },
      };
    };

    const drawFields = () => {
      detailArea.replaceChildren();
      if (statusSelect.value !== "confirmed") {
        collectValue = () => null;
        return;
      }
      const kind = kindSelect.value;
      const v = existing?.kind === kind && existing?.value ? existing.value : {};
      if (kind === "schedule") {
        const pattern = rxSelect("ix_pattern", RX_IX_SCHED_PATTERNS, v.pattern || "every_other_day");
        const calDays = txt("暦日数（任意）", "ix_cal_days", v.calendar_days ?? "", {inputMode: "numeric"});
        const doseDays = txt("実服用日数（任意）", "ix_dose_days", v.dose_days ?? "", {inputMode: "numeric"});
        const wdBoxes = Object.entries(RX_IX_WEEKDAYS).map(([k, lbl]) => {
          const cb = el("input", null, "", {type: "checkbox", name: "ix_wd_" + k, checked: Boolean(v.weekdays?.includes(k))});
          return {k, cb, node: el("label", null, "", cb, el("span", lbl))};
        });
        const onDays = txt("服用日数（周期）", "ix_on_days", v.on_days ?? "", {inputMode: "numeric"});
        const offDays = txt("休薬日数（周期）", "ix_off_days", v.off_days ?? "", {inputMode: "numeric"});
        const cond = txt("頓用条件（条件付き頓用）", "ix_condition", v.condition || "", {maxLength: 120});
        const maxTimes = txt("投与可能回数（任意）", "ix_max_times", v.max_times ?? "", {inputMode: "numeric"});
        const minInt = txt("最短間隔（時間・任意）", "ix_min_interval", v.min_interval_hours ?? "", {inputMode: "numeric"});
        const wdGroup = el("div", null, "rx-prep-fields", ...wdBoxes.map(w => w.node));
        const sync = () => {
          wdGroup.hidden = pattern.value !== "weekdays";
          onDays.node.hidden = offDays.node.hidden = pattern.value !== "cycle";
          cond.node.hidden = maxTimes.node.hidden = minInt.node.hidden = pattern.value !== "prn_conditional";
        };
        pattern.onchange = sync;
        sync();
        detailArea.append(rxLabeled("パターン", pattern), calDays.node, doseDays.node, wdGroup,
          onDays.node, offDays.node, cond.node, maxTimes.node, minInt.node);
        collectValue = () => {
          const out = {pattern: pattern.value};
          if (calDays.input.value.trim()) out.calendar_days = Number(calDays.input.value);
          if (doseDays.input.value.trim()) out.dose_days = Number(doseDays.input.value);
          if (pattern.value === "weekdays") {
            const days = wdBoxes.filter(w => w.cb.checked).map(w => w.k);
            if (!days.length) {warn("曜日を1つ以上選んでください。", wdBoxes[0].cb); return null;}
            out.weekdays = days;
          } else if (pattern.value === "cycle") {
            const on = Number(onDays.input.value), off = Number(offDays.input.value);
            if (!Number.isInteger(on) || on < 1 || !Number.isInteger(off) || off < 1) {
              warn("服用日数と休薬日数を1以上の整数で入力してください。", onDays.input); return null;
            }
            out.on_days = on; out.off_days = off;
          } else if (pattern.value === "prn_conditional") {
            if (!cond.input.value.trim()) {warn("頓用条件を入力してください。", cond.input); return null;}
            out.condition = cond.input.value.trim();
            if (maxTimes.input.value.trim()) out.max_times = Number(maxTimes.input.value);
            if (minInt.input.value.trim()) out.min_interval_hours = Number(minInt.input.value);
          }
          return out;
        };
      } else if (kind === "packing") {
        const method = rxSelect("ix_pack_method", {one_pack: "一包化", separate: "別包", excluded: "包外"}, v.method || "separate");
        const label = txt("グループ名（任意・40字まで）", "ix_group_label", v.group_label || "", {maxLength: 40});
        const note = txt("理由・補足（任意・100字まで）", "ix_pack_note", v.note || v.exclusion_note || "", {maxLength: 100});
        detailArea.append(rxLabeled("区分", method), label.node, note.node);
        collectValue = () => {
          const out = {method: method.value};
          if (label.input.value.trim() && method.value !== "excluded") out.group_label = label.input.value.trim();
          if (note.input.value.trim()) {
            if (method.value === "excluded") {out.exclusion_reason = "other"; out.exclusion_note = note.input.value.trim();}
            else if (method.value === "separate") {out.reason = "other"; out.note = note.input.value.trim();}
          }
          return out;
        };
      } else if (kind === "processing") {
        const method = rxSelect("ix_proc_method", RX_IX_PROC_METHODS, v.method || "crush");
        const route = rxSelect("ix_proc_route", {"": "未指定", ...RX_IX_PROC_ROUTES}, v.route || "");
        const note = txt("加工メモ（任意・100字まで）", "ix_proc_note", v.note || "", {maxLength: 100});
        const confirm = buildConfirmBlock(v.confirmation);
        detailArea.append(rxLabeled("加工方法", method), rxLabeled("投与経路", route), note.node, confirm.block);
        collectValue = () => {
          const confirmation = confirm.read();
          if (!confirmation) return null;
          const out = {method: method.value, confirmation};
          if (route.value) out.route = route.value;
          if (note.input.value.trim()) out.note = note.input.value.trim();
          return out;
        };
      } else if (kind === "continuous_infusion") {
        const route = rxSelect("ix_cont_route", RX_IX_CONT_ROUTES, v.route || "continuous_sc");
        const mode = rxSelect("ix_cont_mode", {continuous: "持続", intermittent: "間欠"}, v.mode || "continuous");
        const changeKind = rxSelect("ix_change_kind", {
          initial: "新規開始", rate_change: "流量変更", concentration_change: "濃度変更",
          pump_change: "機器変更", resume: "再開", hold: "一時中止",
        }, v.change_kind || "initial");
        const applied = el("input", null, "", {type: "datetime-local", name: "ix_applied_at", value: v.applied_at || ""});
        // X11: Keep leading zero exact string (e.g. "0.5", "0.05") using text input, never float coercion.
        const rateAmt = txt("流量（先頭0保持・例: 0.5）", "ix_rate_amount", v.rate?.amount || "", {inputMode: "decimal"});
        const rateUnit = rxSelect("ix_rate_unit", RX_IX_RATE_UNITS, v.rate?.numerator_unit || "mL");
        const timeUnit = rxSelect("ix_time_unit", RX_IX_TIME_UNITS, v.rate?.time_unit || "hour");
        const totalVol = txt("総液量 mL（任意）", "ix_total_vol", v.total_volume?.amount || "", {inputMode: "decimal"});
        const durAmt = txt("予定時間（任意）", "ix_dur_amount", v.duration?.amount || "", {inputMode: "decimal"});
        const note = txt("補足（任意・200字まで）", "ix_cont_note", v.note || "", {maxLength: 200});
        detailArea.append(rxLabeled("投与経路", route), rxLabeled("モード", mode), rxLabeled("変更区分", changeKind),
          rxLabeled("適用日時（任意）", applied), rateAmt.node, rxLabeled("流量単位", rateUnit),
          rxLabeled("時間基準", timeUnit), totalVol.node, durAmt.node, note.node);
        collectValue = () => {
          const amount = rxExactDecimal(rateAmt.input.value);
          if (!amount) {warn("流量は先頭の0を省略せず正の数値で入力してください（例: 0.5）。", rateAmt.input); return null;}
          const out = {
            route: route.value,
            mode: mode.value,
            change_kind: changeKind.value,
            rate: {amount, numerator_unit: rateUnit.value, time_unit: timeUnit.value},
          };
          if (applied.value) out.applied_at = applied.value;
          if (totalVol.input.value.trim()) {
            const tv = rxExactDecimal(totalVol.input.value);
            if (!tv) {warn("総液量は正の数値で入力してください。", totalVol.input); return null;}
            out.total_volume = {amount: tv, unit: "mL", basis: "product", meaning: "total"};
          }
          if (durAmt.input.value.trim()) {
            const da = rxExactDecimal(durAmt.input.value);
            if (!da) {warn("予定時間は正の数値で入力してください。", durAmt.input); return null;}
            out.duration = {amount: da, unit: timeUnit.value};
          }
          if (note.input.value.trim()) out.note = note.input.value.trim();
          return out;
        };
      } else if (kind === "narcotic_pca") {
        const narcStatus = rxSelect("ix_narc_status", {narcotic: "麻薬", unknown: "不明"}, v.narcotic_status || "narcotic");
        const route = rxSelect("ix_pca_route", {
          continuous_sc: "持続皮下", continuous_iv: "持続静注", central_venous: "中心静脈", epidural: "硬膜外", other: "その他",
        }, v.route || "continuous_sc");
        const pcaStatus = rxSelect("ix_pca_status", {enabled: "PCAあり", disabled: "PCAなし", unknown: "不明"}, v.pca_status || "enabled");
        const basalAmt = txt("基礎流量（先頭0保持・例: 0.5）", "ix_basal_amount", v.basal_rate?.amount || "", {inputMode: "decimal"});
        const basalUnit = rxSelect("ix_basal_unit", RX_IX_RATE_UNITS, v.basal_rate?.numerator_unit || "mL");
        const basalTime = rxSelect("ix_basal_time", RX_IX_TIME_UNITS, v.basal_rate?.time_unit || "hour");
        const bolusAmt = txt("ボーラス量（例: 0.5）", "ix_bolus_amount", v.bolus?.amount || "", {inputMode: "decimal"});
        const bolusUnit = rxSelect("ix_bolus_unit", {mL: "mL", mg: "mg", "μg": "μg", "単位": "単位"}, v.bolus?.unit || "mL");
        const lockout = txt("ロックアウト（分）", "ix_lockout", v.lockout_minutes ?? "", {inputMode: "numeric"});
        const container = rxSelect("ix_pca_container", RX_IX_PCA_CONTAINERS, v.delivery_form?.container || "tamper_evident_pump");
        const recipient = rxSelect("ix_pca_recipient", RX_IX_PCA_RECIPIENTS, v.delivery_form?.recipient || "patient_or_family");
        const chk = (name, lbl, val) => {
          const input = el("input", null, "", {type: "checkbox", name, checked: Boolean(val)});
          return {input, node: el("label", null, "", input, el("span", lbl))};
        };
        const tamper = chk("ix_tamper", "改ざん防止確認済み", v.delivery_form?.tamper_evident_checked);
        const lock = chk("ix_flow_lock", "流量ロック確認済み", v.delivery_form?.flow_lock_checked);
        const req = chk("ix_patient_req", "本人・家族の依頼を確認済み", v.delivery_form?.patient_request_confirmed);
        const order = chk("ix_order_conf", "医師の指示を確認済み", v.delivery_form?.prescriber_order_confirmed);
        const confirm = buildConfirmBlock(v.confirmation);
        const syncPca = () => {
          const on = pcaStatus.value === "enabled";
          bolusAmt.node.hidden = bolusUnit.parentNode ? false : !on;
          bolusAmt.node.hidden = lockout.node.hidden = !on;
        };
        pcaStatus.onchange = syncPca;
        detailArea.append(rxLabeled("麻薬区分", narcStatus), rxLabeled("経路", route), rxLabeled("PCA有無", pcaStatus),
          basalAmt.node, rxLabeled("基礎流量単位", basalUnit), rxLabeled("時間基準", basalTime),
          bolusAmt.node, rxLabeled("ボーラス単位", bolusUnit), lockout.node,
          rxLabeled("容器・機器", container), rxLabeled("交付先", recipient),
          tamper.node, lock.node, req.node, order.node, confirm.block);
        syncPca();
        collectValue = () => {
          const confirmation = confirm.read();
          if (!confirmation) return null;
          const delivery_form = {
            container: container.value,
            recipient: recipient.value,
            tamper_evident_checked: tamper.input.checked,
            flow_lock_checked: lock.input.checked,
            patient_request_confirmed: req.input.checked,
            prescriber_order_confirmed: order.input.checked,
          };
          const out = {
            narcotic_status: narcStatus.value,
            route: route.value,
            pca_status: pcaStatus.value,
            delivery_form,
            confirmation,
          };
          if (basalAmt.input.value.trim()) {
            const ba = rxExactDecimal(basalAmt.input.value);
            if (!ba) {warn("基礎流量は先頭の0を省略せず正の数値で入力してください（例: 0.5）。", basalAmt.input); return null;}
            out.basal_rate = {amount: ba, numerator_unit: basalUnit.value, time_unit: basalTime.value};
          }
          if (pcaStatus.value === "enabled") {
            const bol = rxExactDecimal(bolusAmt.input.value);
            const lo = Number(lockout.input.value);
            if (!bol) {warn("PCAありではボーラス量を正の数値で入力してください。", bolusAmt.input); return null;}
            if (!Number.isInteger(lo) || lo < 1 || lo > 1440) {warn("ロックアウト時間（1〜1440分）を入力してください。", lockout.input); return null;}
            out.bolus = {amount: bol, unit: bolusUnit.value, basis: bolusUnit.value === "mL" ? "product" : "ingredient"};
            out.lockout_minutes = lo;
          }
          if (confirmation.status === "confirmed") {
            if (narcStatus.value !== "narcotic" || pcaStatus.value === "unknown" || recipient.value === "unknown") {
              warn("薬剤師確認済みとするには麻薬区分・PCA有無・交付先を確定してください。", narcStatus); return null;
            }
            if (recipient.value === "patient_or_family" && (container.value !== "tamper_evident_pump" || !tamper.input.checked || !lock.input.checked)) {
              warn("患者・家族へ交付する場合は改ざん防止ポンプと安全確認チェック2項目が必須です。", tamper.input); return null;
            }
            if (recipient.value === "nurse_proxy" && (!req.input.checked || !order.input.checked)) {
              warn("看護師代理受領では本人依頼と医師指示の確認が必須です。", req.input); return null;
            }
            if (recipient.value === "pharmacy_to_nurse" && !order.input.checked) {
              warn("薬局から看護師への引渡しでは医師指示の確認が必須です。", order.input); return null;
            }
          }
          return out;
        };
      } else if (kind === "injection") {
        const route = rxSelect("ix_inj_route", RX_IX_INJ_ROUTE_LABELS, v.route || "sc");
        const tech = rxSelect("ix_inj_tech", {
          single: "単回", intermittent: "間欠", drip: "点滴", continuous: "持続", self_injection: "自己注射",
        }, v.technique || "single");
        const site = txt("注射部位（任意）", "ix_inj_site", v.site || "", {maxLength: 80});
        const note = txt("補足（任意・200字まで）", "ix_inj_note", v.note || "", {maxLength: 200});
        detailArea.append(rxLabeled("投与経路", route), rxLabeled("手技", tech), site.node, note.node);
        collectValue = () => {
          const out = {route: route.value, technique: tech.value};
          if (site.input.value.trim()) out.site = site.input.value.trim();
          if (note.input.value.trim()) out.note = note.input.value.trim();
          return out;
        };
      } else if (kind === "injection_mix") {
        const mode = rxSelect("ix_imix_mode", {
          admixture: "混注", reconstitute_partial: "溶解後一部使用", dilute_add: "希釈液追加",
          dilute_to_volume: "全量規定希釈", single_fill: "単独充填", at_use: "用時調製",
        }, v.prep_mode || "admixture");
        const bags = txt("バッグ・本数", "ix_imix_bags", v.bags ?? "1", {inputMode: "numeric"});
        const totalVol = txt("総液量 mL（任意）", "ix_imix_vol", v.total_volume?.amount || "", {inputMode: "decimal"});
        const note = txt("補足（任意・200字まで）", "ix_imix_note", v.note || "", {maxLength: 200});
        detailArea.append(rxLabeled("調製モード", mode), bags.node, totalVol.node, note.node);
        collectValue = () => {
          const b = Number(bags.input.value);
          if (!Number.isInteger(b) || b < 1) {warn("バッグ・本数を1以上の整数で入力してください。", bags.input); return null;}
          const lineNos = targetChecks.filter(c => c.input.checked && c.key).map(c => rows.findIndex(r => r.dataset.key === c.key) + 1).filter(n => n > 0);
          const comps = (lineNos.length ? lineNos : [1]).map(line_no => ({
            line_no, role: "active", withdraw_volume: {amount: "1", unit: "mL", basis: "product", meaning: "preparation"},
          }));
          const out = {prep_mode: mode.value, bags: b, components: comps};
          if (totalVol.input.value.trim()) {
            const tv = rxExactDecimal(totalVol.input.value);
            if (!tv) {warn("総液量は正の数値で入力してください。", totalVol.input); return null;}
            out.total_volume = {amount: tv, unit: "mL", basis: "product", meaning: "preparation"};
          }
          if (note.input.value.trim()) out.note = note.input.value.trim();
          return out;
        };
      } else if (kind === "topical_mix") {
        const baseName = txt("基剤名（任意）", "ix_top_base", v.base?.name || "", {maxLength: 80});
        const siteLoc = txt("塗布部位（任意）", "ix_top_site", v.site?.location || "", {maxLength: 80});
        const contCount = txt("容器個数（任意）", "ix_top_count", v.containers?.count ?? "", {inputMode: "numeric"});
        const note = txt("補足（任意・200字まで）", "ix_top_note", v.note || "", {maxLength: 200});
        detailArea.append(baseName.node, siteLoc.node, contCount.node, note.node);
        collectValue = () => {
          const lineNos = targetChecks.filter(c => c.input.checked && c.key).map(c => rows.findIndex(r => r.dataset.key === c.key) + 1).filter(n => n > 0);
          const comps = (lineNos.length ? lineNos : [1]).map(line_no => ({line_no, ratio: "1", ratio_basis: "equal"}));
          const out = {method: "compound", components: comps};
          if (baseName.input.value.trim()) out.base = {name: baseName.input.value.trim(), mode: "added"};
          if (siteLoc.input.value.trim()) out.site = {location: siteLoc.input.value.trim()};
          if (contCount.input.value.trim()) out.containers = {count: Number(contCount.input.value)};
          if (note.input.value.trim()) out.note = note.input.value.trim();
          return out;
        };
      } else if (kind === "powder_liquid_mix") {
        const dform = rxSelect("ix_pl_form", {powder: "散剤", granule: "顆粒", dry_syrup: "ドライシロップ", liquid: "液剤"}, v.dosage_form || "powder");
        const pkt = txt("分包数（任意）", "ix_pl_packets", v.packets?.count ?? "", {inputMode: "numeric"});
        const note = txt("補足（任意・200字まで）", "ix_pl_note", v.note || "", {maxLength: 200});
        detailArea.append(rxLabeled("剤形", dform), pkt.node, note.node);
        collectValue = () => {
          const lineNos = targetChecks.filter(c => c.input.checked && c.key).map(c => rows.findIndex(r => r.dataset.key === c.key) + 1).filter(n => n > 0);
          const comps = (lineNos.length ? lineNos : [1]).map(line_no => ({
            line_no, product_quantity: {amount: "1", unit: "g", basis: "product", meaning: "day"},
          }));
          const out = {dosage_form: dform.value, components: comps};
          if (pkt.input.value.trim()) out.packets = {count: Number(pkt.input.value)};
          if (note.input.value.trim()) out.note = note.input.value.trim();
          return out;
        };
      } else {
        const method = rxSelect("ix_mix_method", {compound: "院内混合", at_use: "用時混合"}, v.method || "compound");
        const ratio = txt("比率（任意・40字まで）", "ix_mix_ratio", v.ratio_text || "", {maxLength: 40});
        const note = txt("補足（任意・100字まで）", "ix_mix_note", v.note || "", {maxLength: 100});
        detailArea.append(rxLabeled("混合方法", method), ratio.node, note.node);
        collectValue = () => {
          const out = {method: method.value};
          if (ratio.input.value.trim()) out.ratio_text = ratio.input.value.trim();
          if (note.input.value.trim()) out.note = note.input.value.trim();
          return out;
        };
      }
    };

    kindSelect.onchange = drawFields;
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
      const scope = scopeSelect.value;
      const chosen = targetChecks.filter(c => c.input.checked);
      if (scope !== "prescription" && !chosen.length) {
        return warn("対象を1つ以上選んでください。", targetChecks[0]?.input || scopeSelect);
      }
      if (startsOn.value && endsOn.value && startsOn.value > endsOn.value) {
        return warn("終了日には開始日以降の日付を入力してください。", endsOn);
      }
      const value = statusSelect.value === "confirmed" ? collectValue() : null;
      if (statusSelect.value === "confirmed" && !value) return;
      const entry = existing || {};
      entry.kind = kindSelect.value;
      entry.status = statusSelect.value;
      entry.origin = existing?.origin?.kind === "prescription" || existing?.origin?.kind === "dispensing"
        ? {kind: "corrected"} : (existing?.origin || {kind: "manual"});
      entry._scope = scope;
      entry._keys = scope === "line" ? chosen.map(c => c.key) : [];
      entry._rps = scope === "rp" ? chosen.map(c => c.rp) : [];
      entry._numbers = scope === "group" || scope === "mix" ? chosen.map(c => c.number) : [];
      entry._needsReconfirm = false;
      if (startsOn.value) entry.starts_on = startsOn.value; else delete entry.starts_on;
      if (endsOn.value) entry.ends_on = endsOn.value; else delete entry.ends_on;
      if (value) entry.value = value; else delete entry.value;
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
      detailArea,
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
