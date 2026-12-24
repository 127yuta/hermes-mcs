"use strict";

function rxDefaultPlan(grid, values) {
  const rows = grid.rows().filter(row => row.inputs.drug_name.value.trim());
  const {lines} = grid.collect(), groups = [], warnings = [], matched = new Set();
  const marks = new Map(), packs = values.packs.map(pack => ({...pack, kind: "one_pack", keys: []}));
  const note = [values.holder, values.print.length && "印字 " + values.print.join("・"), values.note].filter(Boolean).join("　");
  const crush = {kind: "crush", keys: []};
  const byDrug = new Map();
  lines.forEach((line, i) => {
    const row = rows[i], key = row.dataset.key;
    const drugs = values.drugs.filter(d => d.code_system === line.code_system && d.drug_code === line.drug_code);
    const outside = drugs.find(d => d.kind === "exclude");
    marks.set(row, {one_pack: null, pack_exclusion: outside?.reason || "", pack_exclusion_note: outside?.note || ""});
    for (const d of drugs) {
      matched.add(d);
      if (d.kind === "exclude") continue;
      if (!byDrug.has(d)) byDrug.set(d, {kind: d.kind, keys: [], note: [d.reason, d.note].filter(Boolean).join("　")});
      byDrug.get(d).keys.push(key);
    }
    if (line.direction?.form !== "1") return;
    if (values.crush_all && !drugs.some(d => d.kind === "crush")) crush.keys.push(key);
    if (!packs.length || outside || drugs.some(d => d.kind === "separate")) return;
    const {slots, fromCode} = rxDoseSlots(line, grid.rpOf(row).directions.selected());
    if (!slots?.length) {warnings.push("区切りを決められない薬　" + line.drug_name); return;}
    if (fromCode) warnings.push("用法コードの時点　" + line.drug_name + " " + slots.map(s => RX_TIMINGS[s]).join("・"));
    for (const pack of packs) if (!pack.timings.length || pack.timings.some(t => slots.includes(t))) pack.keys.push(key);
    if (slots.some(t => !packs.some(pack => !pack.timings.length || pack.timings.includes(t)))) {
      warnings.push("区切りに含まれない時点があります　" + line.drug_name);
    }
  });
  for (const d of values.drugs) if (!matched.has(d)) warnings.push("今回の処方に見当たらない薬　" + d.drug_name);
  for (const pack of packs) if (pack.keys.length) groups.push({...pack, note});
  if (!groups.length && note) warnings.push("一包化の指示に写せませんでした　" + note);
  if (crush.keys.length) groups.push(crush);
  groups.push(...byDrug.values());
  if (!rows.length) return {error: "薬を入力してから入れてください。"};
  if (groups.length > 20 || groups.some(g => [...(g.note || "")].length > 100)) {
    return {error: "調剤グループを20組以内、各指示を100字以内に直してから入れてください。"};
  }
  return {type: "defaults", groups, marks, warnings};
}

function rxDefaultBar(grid, patientId, active, edits) {
  const bar = el("div", null, "rx-default-bar", {role: "status"});
  const action = (label, onclick) => el("button", label, "button", {type: "button", onclick});
  let generation = 0;
  const offer = text => {
    bar.review = "";
    bar.replaceChildren(el("span", text), action("いつもの調剤方法を入れる", () => bar.apply()));
  };
  bar.apply = async () => {
    bar.review = "";
    const turn = ++generation, version = edits(), before = JSON.stringify(grid.collect());
    bar.replaceChildren(el("span", "いつもの調剤方法を読み込んでいます…"));
    try {
      const {items} = await api("hc/pharmacy/prep-defaults", {patient_id: patientId});
      if (turn !== generation || !bar.isConnected) return;
      if (!active() || version !== edits() || grid.prepInput || before !== JSON.stringify(grid.collect())) {
        offer("入力中のため、いつもの調剤方法は入れていません。"); return;
      }
      const item = items[0];
      if (!item) {offer("いつもの調剤方法は未登録です。"); return;}
      const plan = rxDefaultPlan(grid, item.values);
      if (plan.error) {offer(plan.error); return;}
      const original = {type: "defaults", groups: grid.prep.groups, marks: new Map(grid.rows().map(row => {
        const {one_pack, pack_exclusion, pack_exclusion_note} = row.line;
        return [row, {one_pack, pack_exclusion, pack_exclusion_note}];
      }))};
      rxApplyPrep(grid, plan);
      const signature = () => JSON.stringify([grid.prep.groups, grid.rows().map(row => [
        row.dataset.key, grid.mixMember(row), row.line.one_pack, row.line.pack_exclusion, row.line.pack_exclusion_note])]);
      const applied = signature();
      bar.review = ["いつもの調剤方法（" + item.effective_on + "の版）を入れました。", ...plan.warnings].join("　");
      bar.replaceChildren(el("span", bar.review), action("前回の調剤方法に戻す", () => {
        if (!active() || grid.prepInput || applied !== signature()) {
          bar.replaceChildren(el("span", "薬の行や調剤の入力が変わったため、元に戻せません。調剤の欄を確認してください。")); return;
        }
        rxApplyPrep(grid, original);
        offer("入れる前の調剤方法に戻しました。");
      }));
    } catch {
      if (turn === generation && bar.isConnected) offer("いつもの調剤方法を読めませんでした。もう一度お試しください。");
    }
  };
  offer("");
  return bar;
}

function rxDefaultText(v) {
  return [...v.packs.map(p => "一包化 " + [p.label, p.timings.map(t => RX_TIMINGS[t]).join("・") || "全時点"].join(" ")),
    v.crush_all && "内服を全部粉砕", ...v.drugs.map(d => [d.drug_name, d.drug_code, RX_PREP_KINDS[d.kind] || "包外",
      d.kind === "exclude" ? RX_PACK_EXCLUSIONS[d.reason] : d.reason, d.note].filter(Boolean).join(" ")),
    v.holder, v.print.length && "印字 " + v.print.join("・"), v.note].filter(Boolean).join("　") || "指定なし";
}

function rxDefaultForm(patientId, latest, source, reload) {
  const v = latest?.values || {packs: [], drugs: [], print: []};
  const form = el("form", null, "visit-task-form"), actions = recordActions("いつもの調剤方法", reload);
  const box = el("div", null, "rx-prep-editor");
  const input = (name, value, maxLength) => el("input", null, "", {name, value: value || "", maxLength});
  const action = (text, onclick) => el("button", text, "button", {type: "button", onclick});
  const choices = (area, labels, selected) => {
    const items = Object.entries(labels).map(([key, label]) => {
      const check = el("input", null, "", {type: "checkbox", checked: selected.includes(key)});
      area.append(el("label", null, "", check, el("span", label)));
      return [key, check];
    });
    return () => items.filter(([, check]) => check.checked).map(([key]) => key);
  };
  const day = el("input", null, "", {name: "effective_on", type: "date", value: siteToday(), max: siteToday(),
    min: latest?.effective_on || "", required: true});
  const reason = input("reason", "", 200), note = input("note", v.note, 100);
  reason.required = Boolean(latest);
  const holder = rxSelect("holder", {"": "指定なし", "カレンダー": "カレンダー", BOX: "BOX"}, v.holder || "");
  const crush = el("input", null, "", {type: "checkbox", checked: Boolean(v.crush_all)});
  const packs = el("div"), drugs = el("div"), print = el("fieldset", null, "", el("legend", "印字"));
  const printing = choices(print, {"氏名": "氏名", "日付": "日付", "時点": "時点", "薬名": "薬名"}, v.print);
  const serial = input("changes", "0", 10);
  serial.type = "hidden";
  const touch = () => {serial.value = String(Number(serial.value) + 1); reset.compare();};
  const add = (area, row, read) => {
    row.read = read;
    row.append(action("この指定を外す", () => {row.remove(); touch(); day.focus();}));
    area.append(row);
  };
  const addPack = pack => {
    const label = input("pack_label", pack.label, 20);
    const row = el("fieldset", null, "", el("legend", "一包化（時点を選ばなければ全時点）"), rxLabeled("名前", label));
    const timings = choices(row, RX_TIMINGS, pack.timings || []);
    add(packs, row, () => ({label: label.value.trim(), timings: timings()}));
    return label;
  };
  const addDrug = d => {
    const system = rxSelect("code_system", {mhlw_medicine: "医薬品", mhlw_material: "材料", yj: "YJ", general_name: "一般名"}, d.code_system || "mhlw_medicine");
    const code = input("drug_code", d.drug_code, 12), name = input("drug_name", d.drug_name, 180);
    const kind = rxSelect("kind", {exclude: "包外", separate: "別包", crush: "粉砕"}, d.kind || "exclude");
    const exclusion = rxSelect("pack_exclusion", {"": "選択してください", ...RX_PACK_EXCLUSIONS}, d.kind === "exclude" ? d.reason : "");
    const why = input("drug_reason", d.kind === "exclude" ? "" : d.reason, 100), extra = input("drug_note", d.note, 100);
    const row = el("fieldset", null, "", el("legend", "薬ごとの指定"), rxLabeled("コード種別", system),
      rxLabeled("コード", code), rxLabeled("薬名", name), rxLabeled("扱い", kind), rxLabeled("包外の理由", exclusion),
      rxLabeled("理由", why), rxLabeled("補足（その他のとき必須）", extra));
    code.required = name.required = true;
    kind.onchange = () => {
      const outside = kind.value === "exclude";
      exclusion.parentNode.hidden = why.required = !outside;
      why.parentNode.hidden = exclusion.required = outside;
    };
    kind.onchange();
    add(drugs, row, () => ({code_system: system.value, drug_code: code.value.trim(), drug_name: name.value.trim(),
      kind: kind.value, reason: kind.value === "exclude" ? exclusion.value : why.value.trim(), note: extra.value.trim()}));
    return name;
  };
  v.packs.forEach(addPack);
  v.drugs.forEach(addDrug);
  box.append(rxLabeled("変更日", day), rxLabeled(latest ? "変更理由（必須）" : "理由", reason), packs,
    action("一包化の区切りを追加", () => {addPack({}).focus(); touch();}),
    el("label", null, "", crush, el("span", "内服を全部粉砕")), drugs,
    action("薬ごとの指定を追加", () => {addDrug({}).focus(); touch();}), rxLabeled("収納", holder), print,
    rxLabeled("一包化の指示", note), serial, el("button", "いつもの調剤方法を保存", "button button-primary", {type: "submit"}));
  actions.controls.append(box);
  form.append(actions.box);
  const reset = guardForm(form, "いつもの調剤方法");
  if (source) {
    for (const group of source.prep_groups || []) {
      if (group.kind === "one_pack") addPack(group);
      else for (const pos of group.positions) addDrug({...source.lines[pos - 1], kind: group.kind, note: group.note});
    }
    for (const line of source.lines) if (line.pack_exclusion) addDrug({...line, kind: "exclude", reason: line.pack_exclusion, note: line.pack_exclusion_note});
    box.prepend(el("p", "直近の処方から区切りと薬ごとの指定を写しました。理由、収納、印字、指示を確認してください。"));
    touch();
  }
  form.focusEntry = () => day.focus();
  form.onsubmit = event => {
    event.preventDefault();
    const values = {packs: [...packs.children].map(row => row.read()), drugs: [...drugs.children].map(row => row.read()),
      holder: holder.value, print: printing(), crush_all: crush.checked, note: note.value.trim()};
    const revision = latest?.revision || 0;
    return actions.submit({op: "pharmacy/prep-default.save", clearDraft: reset, saved: "いつもの調剤方法を保存しました。",
      body: {patient: patientId, effective_on: day.value, expected_revision: revision, reason: reason.value.trim(), values},
      review: {title: "いつもの調剤方法を確認", fields: [["変更日", day.value], ["理由", reason.value], ["調剤方法", rxDefaultText(values)]], accept: "保存する"},
      verify: ({record}) => record?.patient_id === patientId && record.revision === revision + 1});
  };
  return form;
}

function rxPrepWarning(count) {
  return el("p", `読み取れない処方が${count}件あるため、その前後の調剤方法の変更は示せません。`, "state-note");
}

function rxDefaultsSection(patientId, current, readPart) {
  return registerSection("いつもの調剤方法", async (box, reload) => {
    try {
      const {items} = await readPart("hc/pharmacy/prep-defaults", {patient_id: patientId});
      if (!current()) return;
      const latest = items[0], describe = item => el("p", [item.effective_on, rxDefaultText(item.values), item.reason].filter(Boolean).join("　"));
      const nodes = [latest ? describe(latest) : el("p", "いつもの調剤方法は未登録です。")];
      const editor = (label, source) => {
        const add = adder(label, () => rxDefaultForm(patientId, latest, source, reload));
        nodes.push(add.button, add.area);
      };
      if (!latest) {
        const [prior, info] = await Promise.all([readPart("hc/pharmacy/prescriptions", {patient: patientId}).catch(() => null),
          readPart("hc/patient", {patient: patientId}).catch(() => null)]);
        if (!current()) return;
        const source = prior?.items?.find(rx => rx.patient_id === patientId && !rx.voided_at);
        const support = info?.patient?.patient_id === patientId && info.patient.profile?.support;
        if (support?.length) nodes.push(el("p", "プロフィールの服薬支援（参考）　" + support.map(key =>
          ({pack: "一包化", calendar: "カレンダー", box: "BOX", crush: "粉砕", suspension: "簡易懸濁"})[key] || "その他").join("・")));
        if (source) editor("直近の処方から写して作る", source);
      }
      editor(latest ? "変更する" : "新しく作る");
      if (items.length > 1) nodes.push(el("details", null, "", el("summary", "前の版"), ...items.slice(1).map(describe)));
      const history = el("details", null, "hc-details", el("summary", "調剤方法の変更履歴"));
      const events = el("div");
      history.append(events);
      history.ontoggle = async () => {
        if (!history.open) return;
        events.textContent = "読み込んでいます…";
        try {
          const result = await readPart("hc/pharmacy/prep-changes", {patient_id: patientId});
          if (!current() || !history.isConnected) return;
          events.replaceChildren(...result.items.map(item => el("p", [item.date,
            item.kind === "default" ? "いつもの調剤方法" : "処方", item.text, item.reason].join("　"))));
          if (result.unreadable) events.prepend(rxPrepWarning(result.unreadable));
          else if (!result.items.length) events.textContent = "変更の記録はありません。";
        } catch (error) {events.replaceChildren(readProblem("変更の履歴を読めませんでした。", error, history.ontoggle));}
      };
      box.replaceChildren(...nodes, history);
    } catch (error) {box.replaceChildren(readProblem("いつもの調剤方法を読めませんでした。", error, reload));}
  });
}
