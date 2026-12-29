"use strict";

function rxPrnIntervalField(item, saved, bindPrnMinutes, readInteger, reject) {
  let key = Object.hasOwn(saved, "min_interval_minutes") ? "min_interval_minutes" : "min_interval_hours";
  const input = el("input", null, "", {type: "text", inputMode: "numeric",
    value: String(saved[key] ?? ""), autocomplete: "off"});
  const choices = Object.fromEntries(Object.entries(RX_PRN_INTERVALS).map(([name, spec]) => [name, spec.unit]));
  const unit = rxSelect("ix_min_interval_unit", choices, key);
  const field = rxLabeled("最短間隔", input), unitField = rxLabeled("単位", unit);
  const note = el("span", null, "hc-note", {role: "status", hidden: true});
  unit.setAttribute("aria-label", "最短間隔の単位");
  item.block.append(el("div", null, "hc-field rx-detail-group rx-prn-interval", field, note));
  const locked = "分指定の最短間隔は読み取り専用です。入力した内容は残っています。";
  let previous = null;
  const refresh = () => {
    const label = "最短間隔（" + choices[key] + "）";
    input.name = "ix_" + key;
    input.setAttribute("aria-label", label);
    input.readOnly = unit.disabled && key === "min_interval_minutes";
    field.firstElementChild.textContent = unit.disabled ? label : "最短間隔";
    const before = previous ? "変更前は" + previous.raw + choices[previous.key] + "です。" : "";
    const action = previous && !unit.disabled ?
      choices[key] + "で入力するか、単位を「" + choices[previous.key] + "」に戻してください。" : "";
    note.textContent = before + (input.readOnly ? locked : action);
    note.hidden = !note.textContent;
  };
  bindPrnMinutes(enabled => {
    unit.disabled = !enabled;
    if (enabled) field.after(unitField);
    else {
      if (document.activeElement === unit) input.focus({preventScroll: true});
      unitField.remove();
    }
    refresh();
  });
  // A unit change never reinterprets the digits. Selecting the original unit cancels a pending change.
  unit.onchange = () => {
    if (unit.disabled || unit.value === key || !Object.hasOwn(choices, unit.value)) return;
    const raw = input.value.trim();
    if (raw) {
      previous = {key, raw};
      input.value = "";
    } else if (previous?.key === unit.value) {
      input.value = previous.raw;
      previous = null;
    }
    key = unit.value;
    refresh();
    rxNotify(input);
    input.focus();
  };
  return out => {
    if (input.readOnly) reject(locked, input);
    if (input.value.trim()) {
      const {unit: label, max} = RX_PRN_INTERVALS[key];
      out[key] = readInteger(input, "最短間隔（" + label + "）", max);
    } else if (previous) reject("最短間隔を入力してください。", input);
    return input;
  };
}

// The schedule, packing and processing controls share the prescription's exact quantities.
function rxScheduleFields({area, value, kind, section, common, reject, startsOn, endsOn, patterns, weekdays, confirm, selected,
  readInteger, bindPrnMinutes}) {
  if (kind === "packing") {
    const main = common("一包化・別包・包外", "ix_pack_");
    const method = main.pick("method", "区分", {one_pack: "一包化", separate: "別包", excluded: "包外"});
    const label = main.text("group_label", "グループ名", 40);
    const reason = main.pick("reason", "別包の理由", {powder: "散剤", crushed_separate: "粉砕後に別包", timing: "服用時点",
      dosage_form: "剤形", physician: "医師の指示", preference: "本人や家族の希望", other: "その他"});
    const note = main.text("note", "別包の補足", 100);
    const exclusion = main.pick("exclusion_reason", "包外の理由", {...RX_PACK_EXCLUSIONS, crushed_separate: "粉砕後に別包"});
    const detail = main.text("exclusion_note", "包外の補足", 100);
    method.onchange = () => {
      label.closest("label").hidden = !method.value || method.value === "excluded";
      reason.closest("label").hidden = note.closest("label").hidden = method.value !== "separate";
      exclusion.closest("label").hidden = detail.closest("label").hidden = method.value !== "excluded";
    };
    method.onchange();
    return () => {
      const out = main.read();
      main.required(out, "method", "区分");
      if (out.method === "excluded") delete out.group_label;
      for (const [type, code, memo] of [["separate", "reason", "note"], ["excluded", "exclusion_reason", "exclusion_note"]]) {
        if (out.method !== type) {delete out[code]; delete out[memo]; continue;}
        if (out[memo]) main.required(out, code, "理由");
        if (out[code] === "other") main.required(out, memo, "「その他」の内容");
      }
      return out;
    };
  }
  if (kind === "processing") {
    const main = common("加工する薬と方法", "ix_proc_");
    main.pick("method", "加工方法", {crush: "粉砕", divide: "半割", decapsulate: "脱カプセル", suspend: "簡易懸濁"});
    main.pick("route", "投与経路", {oral: "経口", enteral_tube: "経管（胃ろう・経鼻）", other: "その他"});
    main.quantity("quantity", "加工量（1薬だけの場合）", undefined, undefined, "single day total");
    main.text("note", "加工メモ", 100);
    const verification = confirm(value.confirmation);
    area.append(verification.block);
    return () => {
      const out = main.read();
      main.required(out, "method", "加工方法");
      if (out.quantity && selected().length !== 1) reject("加工量を入力する場合は薬を1つ選んでください。", main.inputs.quantity);
      if (value.product_digest) out.product_digest = value.product_digest;
      const check = verification.read();
      if (!check) return null;
      if (value.confirmation || check.status !== "unconfirmed" || Object.keys(check).length > 1) out.confirmation = check;
      return out;
    };
  }
  const main = common("服用スケジュール", "ix_");
  const pattern = main.pick("pattern", "パターン", patterns);
  main.pick("start_basis", "開始の根拠", {specified_date: "指定日", after_current_finish: "手元の薬が終了後", first_dose: "初回服用", unknown: "不明"});
  main.integer("calendar_days", "暦日数", 3650);
  main.integer("dose_days", "実服用日数", 3650);
  const dateInPeriod = (date, control) => {
    if (date && ((startsOn.value && date < startsOn.value) || (endsOn.value && date > endsOn.value))) {
      reject("日付は適用期間内で指定してください。", control);
    }
  };
  const cards = new Map();
  const panel = el("div", null, "rx-ix-confirm");
  area.append(panel);
  function build(type) {
    const parent = el("div"), saved = value.pattern === type ? value : {};
    const steps = type === "alternating" || type === "titration", titrate = type === "titration";
    const item = section(parent, patterns[type], "ix_", saved);
    let interval;
    const checks = [];
    if (steps) {
      if (titrate) item.pick("direction", "増減の方向", {increase: "漸増", decrease: "漸減", custom: "個別に指定"});
    } else {
      item.quantity("quantity", "指示量", undefined, undefined, type === "prn_conditional" ? "single total" : "single day total");
      if (type !== "prn_conditional") item.integer("per_day", "1日の回数", 24);
    }
    if (type === "weekdays") {
      for (const [key, label] of Object.entries(weekdays)) {
        const input = el("input", null, "", {type: "checkbox", name: "ix_wd_" + key, checked: Boolean(saved.weekdays?.includes(key))});
        item.block.append(el("label", null, "", input, el("span", label)));
        checks.push({key, input});
      }
    } else if (type === "cycle") {
      item.integer("on_days", "服用日数", 365);
      item.integer("off_days", "休薬日数", 365);
      item.integer("cycles", "周期数", 365);
      item.pick("phase", "開始時点", {on: "服用から", off: "休薬から", unknown: "不明"});
    } else if (type === "prn_conditional") {
      item.text("condition", "頓用条件", 120);
      item.integer("max_times", "投与可能回数");
      item.integer("max_per_day", "1日の上限回数", 24);
      interval = rxPrnIntervalField(item, saved, bindPrnMinutes, readInteger, reject);
    }
    const rows = [];
    if (steps || type === "specific_dates") {
      const list = el("div"), limit = steps ? 20 : 60, minimum = steps ? 2 : 1;
      const add = el("button", steps ? "段階を追加" : "指定日を追加", "text-button", {type: "button"});
      const refresh = () => {
        rows.forEach(({block, remove}, index) => {
          block.querySelector("legend").textContent = steps ? "第" + (index + 1) + "段階" : "指定日" + (index + 1);
          remove.disabled = rows.length <= minimum;
        });
        add.disabled = rows.length >= limit;
      };
      let sequence = 0;
      const append = (before = {}) => {
        const prefix = "ix_step_" + (++sequence) + "_";
        const group = section(list, "", prefix, before);
        const timings = [];
        if (steps) {
          group.quantity("quantity", "指示量", undefined, undefined, "single day total");
          group.integer("per_day", "1日の回数", 24);
          if (titrate) {
            group.integer("days", "日数", 3650);
            group.text("starts_on", "開始日", 10, "date");
            group.text("ends_on", "終了日", 10, "date");
          }
          for (const [key, label] of Object.entries(RX_TIMINGS)) {
            const input = el("input", null, "", {type: "checkbox", name: prefix + key, checked: Boolean(before.timings?.includes(key))});
            group.block.append(el("label", null, "", input, el("span", label)));
            timings.push({key,input});
          }
        } else group.text("date", "服用日", 10, "date");
        const remove = el("button", steps ? "この段階を外す" : "この日を外す", "text-button", {type: "button", onclick: () => {
          if (rows.length <= minimum) return;
          rows.splice(rows.indexOf(group), 1);
          group.root.remove();
          refresh();
          add.focus();
        }});
        group.block.append(remove);
        rows.push(Object.assign(group, {remove, timings}));
        refresh();
        return group;
      };
      parent.append(list, add);
      const loaded = steps ? saved.steps : saved.dates?.map(date => ({date}));
      for (const row of loaded || []) append(row);
      while (rows.length < minimum) append();
      add.onclick = () => {if (rows.length < limit) Object.values(append().inputs)[0].focus();};
    }
    return {parent, read() {
      const out = {...main.read(), ...item.read()};
      if (out.start_basis === "specified_date" && !startsOn.value) reject("適用開始日を指定してください。", startsOn);
      if (out.start_basis === "unknown" && startsOn.value) reject("適用開始日と開始の根拠を確認してください。", startsOn);
      const span = (from, to) => from && to ? (Date.parse(to) - Date.parse(from)) / 86400000 + 1 : 0;
      const days = span(startsOn.value, endsOn.value);
      if (days && out.calendar_days && days !== out.calendar_days) reject("暦日数と適用期間を確認してください。", main.inputs.calendar_days);
      if (out.dose_days && out.dose_days > (days || out.calendar_days)) reject("実服用日数が暦日数を超えています。", main.inputs.dose_days);
      if (type === "weekdays") {
        out.weekdays = checks.filter(c => c.input.checked).map(c => c.key);
        if (!out.weekdays.length) reject("曜日を1つ以上選んでください。", checks[0].input);
      } else if (type === "cycle") {
        item.required(out, "on_days", "服用日数");
        item.required(out, "off_days", "休薬日数");
      } else if (type === "prn_conditional") {
        item.required(out, "condition", "頓用条件");
        const input = interval(out);
        if (rxPrnInterval(out).conflict) reject("最短間隔と1日の上限回数が合いません。原本を確認してください。", input);
      } else if (type === "specific_dates") {
        const dates = new Set();
        for (const row of rows) {
          const {date} = row.read();
          if (!date || dates.has(date)) reject("服用日を重複なく指定してください。", row.inputs.date);
          dateInPeriod(date, row.inputs.date);
          dates.add(date);
        }
        out.dates = [...dates].sort();
        if (out.dose_days && out.dose_days !== out.dates.length) reject("指定日と実服用日数が一致しません。", main.inputs.dose_days);
      } else if (steps) {
        const spans = [];
        out.steps = rows.map(row => {
          const step = row.read();
          row.required(step, "quantity", "各段階の指示量");
          const times = row.timings.filter(t => t.input.checked).map(t => t.key).sort();
          if (times.length) step.timings = times;
          const {starts_on: from, ends_on: to} = step;
          if (from || to) {
            dateInPeriod(from, row.inputs.starts_on);
            dateInPeriod(to, row.inputs.ends_on);
            if (from && to && step.days && span(from, to) !== step.days) reject("段階の日数と期間が一致しません。", row.inputs.days);
            const start = from || "0000-01-01", end = to || "9999-12-31";
            if (start > end || spans.some(([s,e]) => start <= e && end >= s)) reject("段階の日付が逆か、ほかの段階と重なっています。", row.inputs.starts_on);
            spans.push([start,end]);
          }
          return step;
        });
        if (out.calendar_days && out.steps.every(s => s.days) && out.steps.reduce((sum,s) => sum + s.days, 0) > out.calendar_days) {
          reject("各段階の日数の合計が暦日数を超えています。", main.inputs.calendar_days);
        }
      }
      return out;
    }};
  }
  pattern.onchange = () => {
    const type = pattern.value;
    panel.hidden = !type;
    if (!type) {panel.replaceChildren(); return;}
    if (!cards.has(type)) cards.set(type, build(type));
    panel.replaceChildren(cards.get(type).parent);
  };
  pattern.onchange();
  return () => {
    if (!cards.has(pattern.value)) reject("服用パターンを選んでください。", pattern);
    return cards.get(pattern.value).read();
  };
}
