"use strict";

// Rows are DOM nodes: moves and undo retain identity, even when a different product is chosen.
function rxReadReview(form, draft, changed) {
  const grid = form.grid, originals = grid.rows().slice();
  const ids = new Map(originals.map((row, i) => [row, i + 1]));
  const panel = el("fieldset", null, "rx-prep-editor rx-read-review", el("legend", "確かめる所"));
  const summary = el("p", "", "hc-caution", {role: "status"});
  panel.append(summary);
  if (draft.voided_before === true) panel.append(el("p", "以前に登録して取り消した処方があります。", "hc-caution"));
  const warning = el("p", "", "hc-caution", {role: "status"});
  panel.append(warning);
  const duplicate = item => {
    warning.hidden = !item;
    warning.textContent = item ? "同じ処方元・交付日・薬の処方があります（" + item.issued_on +
      "、処方ID " + item.prescription_id + "）。数量が異なる場合もあります。重複を確かめてください。" : "";
  };
  duplicate(draft.duplicate);
  // 処方箋のコードには交付日があり、調剤日が無い。お薬手帳のコードは調剤日を仮に入れる。
  const labels = {issued_on: draft.dispensed_on ? "交付日（調剤日を仮に入れています）" : "交付日（コードの値）", usage: "用法を選ぶ", form: "剤形", quantity: "調剤数量・単位", unknown: "読み取れない項目を原本で確かめてください",
    same_paper: "写真のコードが同じ紙のものか確かめる",
    drug_conflict: "薬名・規格を確かめて薬を選ぶ", drug_name: "読んだ薬名とマスターの薬名を見比べる",
    drug_candidate: "候補の薬が合っているか確かめる", instruction: "処方の指示（一包化・粉砕・分割など）を確かめる", drug: "薬を選ぶ", material: "材料を選ぶ", amount: "分量", unit: "単位", comment: "コメント",
    institution: "医療機関", department: "診療科", prescriber: "処方医", potency: "力価区分", patient: "患者を確かめてください"};
  const checks = [...draft.checks];
  if (!checks.some(c => c.kind === "issued_on")) checks.unshift({kind: "issued_on"});
  let visible = new Set(originals);
  const entries = checks.map(c => {
    const product = ["drug", "drug_conflict", "material"].includes(c.kind);
    const affected = originals.filter((row, i) => c.line ? i + 1 === c.line : c.rp && draft.record.lines[i].rp_no === c.rp);
    const target = () => {
      const row = affected.find(r => visible.has(r));
      if ((c.line || c.rp) && !affected.length) return form.firstChild;
      if (affected.length && !row) return null;
      if (c.line) return Object.hasOwn(labels, c.kind) && !product && (row.inputs[c.kind] || row.more[c.kind]) || row.inputs.drug_name;
      if (c.rp) {
        const inputs = grid.rpOf(row).inputs;
        if (c.kind === "quantity") return inputs.form.value === "1" ? inputs.days : inputs.form.value === "2" ? inputs.times : inputs.form;
        return Object.hasOwn(labels, c.kind) && inputs[c.kind] || inputs.usage;
      }
      return c.kind === "patient" ? form.firstChild : (Object.hasOwn(labels, c.kind) && form.querySelector('[name="' + c.kind + '"]')) || form.firstChild;
    };
    const prefix = c.line ? "読取" + c.line + "行目 " : c.rp ? "読取剤" + c.rp + " " : c.kind === "same_paper" ? c.count + "枚の" : "";
    const label = prefix + (Object.hasOwn(labels, c.kind) ? labels[c.kind] : "確かめてください");
    const jump = el("button", label, "text-button", {type: "button", onclick: () => {
      const field = target();
      if (field) {revealEditorField(field); field.focus();}
    }});
    const value = el("span");
    const confirm = el("input", null, "", {type: "checkbox"});
    const canRemember = draft.can_remember !== false && c.kind === "usage" && c.read && c.source !== "name" &&
      [...c.read].length <= 100 && !/^[ 　]|[ 　]$|[,\p{C}]/u.test(c.read);
    const remembered = canRemember ? el("input", null, "", {type: "checkbox", checked: true}) : null;
    confirm.setAttribute("aria-label", label + "　確認した");
    const action = el("span", "確認した");
    const line = el("div", null, "rx-prep-fields", jump, value, el("label", null, "", confirm, action));
    const choice = remembered && el("label", null, "", remembered, el("span", "この用法を覚える"));
    if (choice) line.append(choice);
    panel.append(line);
    const present = () => affected.filter(row => visible.has(row));
    const related = () => [...new Set(present().map(row => grid.rpOf(row)))];
    let previous = null;
    const update = () => {
      const field = target(), removed = affected.length && !field;
      line.hidden = Boolean(removed);
      if (removed) {
        previous = null;
        confirm.checked = false;
        if (remembered) remembered.disabled = true;
        return true;
      }
      const rps = related();
      const values = c.rp ? rps.map(rp => {
        const f = rp.inputs;
        return c.kind === "usage" ? [f.usage.value, rp.directions.direction().code, f.form.value] :
          c.kind === "quantity" && ["1", "2"].includes(f.form.value) ?
            [f.form.value === "2" ? f.times.value : f.days.value, f.form.value] : [f.form.value];
      }) : [[field?.value || ""]];
      if (product) {
        const row = present()[0];
        if (row) {
          values[0].push(row.inputs.drug_code.value, row.inputs.code_system.value);
          if (row.inputs.code_system.value === "mhlw_medicine") values[0].push(row.selectionDigest);
        }
      }
      const counts = c.kind === "usage" ? rps.map(rp => rp.inputs.per_day.value) : [];
      const signature = JSON.stringify([removed, values, counts, present().map(row => ids.get(row))]);
      if (previous !== signature) confirm.checked = false;
      previous = signature;
      const optional = ["comment", "institution", "department", "prescriber"].includes(c.kind);
      const ready = ["patient", "unknown", "same_paper"].includes(c.kind) ||
        (c.kind === "instruction" && !c.line && !c.rp) || !Object.hasOwn(labels, c.kind) ||
        (optional ? field.value.length <= field.maxLength : values.every(parts => parts.every(part => part?.trim())));
      confirm.disabled = !ready;
      jump.disabled = !field;
      const display = values.map(([first, form]) => {
        if (c.kind !== "quantity") return first;
        if (form) return first && first + (form === "2" ? "回分" : "日分");
        return first && "日数・回数の指定なし";
      });
      value.textContent = [c.kind === "issued_on" && draft.dispensed_on && "調剤日 " + draft.dispensed_on,
        c.kind === "usage" && c.per_day && "読取 1日" + c.per_day + "回",
        c.kind === "unknown" && c.count + "件", c.read && "読取 " + c.read, c.master && "マスター " + c.master, c.candidate && "候補 " + (c.candidate.name || c.candidate),
        product && values[0][2] === "mhlw_medicine" && !values[0][3] && "薬を検索して候補から選んでください。",
        c.kind === "usage" && c.source === "mapping" && "用法の対応", display.filter(Boolean).join("・")].filter(Boolean).join("　");
      if (remembered) remembered.disabled = !ready || new Set(values.map(parts => parts[1])).size !== 1 || values[0][1] === RX_EP_DUMMY ||
        (c.source === "mapping" && values[0][1] === draft.record.lines[ids.get(affected[0]) - 1].direction.code);
      if (choice) choice.hidden = remembered.disabled;
      return ready && confirm.checked;
    };
    confirm.onchange = () => changed();
    if (remembered) remembered.onchange = () => changed();
    return {c, update, confirm, remembered};
  });
  const removed = el("div");
  panel.append(removed);
  const excluded = rows => originals.filter(row => !rows.has(row)).map(row => ids.get(row));
  const excludedCheck = el("input", null, "", {type: "checkbox", onchange: () => changed()});
  let last = "";
  const remaining = () => {
    visible = new Set(grid.rows());
    const out = excluded(visible), key = out.join(",");
    if (last !== key) {
      last = key;
      excludedCheck.checked = false;
      removed.replaceChildren();
      if (out.length) removed.append(el("label", null, "", excludedCheck, el("span", "読取の" + out.join("・") + "行目を外すことを確認")));
    }
    const count = entries.filter(entry => !entry.update()).length + Number(Boolean(out.length && !excludedCheck.checked));
    summary.textContent = count ? "あと" + count + "か所を確かめてください。" : "確認が済みました。";
    return count;
  };
  const request = () => {
    const rows = grid.rows();
    visible = new Set(rows);
    const accepted = entries.filter(e => e.update() && e.confirm.checked);
    return {
      id: draft.read_id,
      checks: accepted.map(({c}) => ({kind: c.kind, ...(c.line ? {line: c.line} : {}), ...(c.rp ? {rp: c.rp} : {})})),
      row_ids: rows.filter(row => row.inputs.drug_name.value.trim()).map(row => ids.get(row) || null),
      excluded: excluded(visible),
      remember: entries.filter(e => e.remembered?.checked && !e.remembered.disabled).map(e => e.c.rp),
    };
  };
  return {panel, remaining, request, duplicate, original: row => ids.has(row)};
}

function rxReadQueue(area, drafts, close, active, patientId, reload) {
  const next = () => {
    if (!active()) return;
    const draft = drafts[0];
    if (!draft) {close(); return;}
    const count = el("p", drafts.length > 1 ? "この処方のほかに未保存の処方が" + (drafts.length - 1) + "件あります。" : "この処方は未保存です。", "state-note", {role: "status"});
    const record = {...draft.record, lines: draft.record.lines.map((line, i) => {
      const copy = {...line};
      if (draft.checks.some(c => c.line === i + 1 && ["drug_conflict", "drug", "material"].includes(c.kind))) {
        Object.assign(copy, {drug_name: "", drug_code: "", code_system: "", selection_digest: null});
      }
      if (draft.checks.some(c => c.line === i + 1 && c.kind === "potency")) copy.dosage = {...line.dosage, potency: ""};
      if (draft.checks.some(c => c.kind === "usage" && c.rp === line.rp_no && !["mapping", "name"].includes(c.source))) {
        copy.direction = {...line.direction, code: ""};
        copy.usage = "";
      }
      return copy;
    })};
    const form = rxForm(patientId, record, async saved => {
      if (!active() || saved?.patient_id !== patientId) return;
      drafts.shift();
      area.replaceChildren(el("p", "処方を登録しました。", "state-note", {role: "status"}));
      if (drafts.length) {
        const more = el("button", "次の処方を開く（未保存 " + drafts.length + "件）", "button", {type: "button", onclick: next});
        area.append(more);
        more.focus();
      } else close();
      await reload?.(saved);
    }, {origin: {kind: "read", label: "お薬手帳"}, read: draft});
    area.replaceChildren(count, form);
    form.focusEntry();
  };
  next();
}

function rxReadMappings(current) {
  const box = el("div", null, "rx-read-mappings");
  let turn = 0;
  const load = async () => {
    const expected = ++turn;
    try {
      const data = await api("hc/pharmacy/read-mappings");
      if (expected !== turn || !current()) return;
      box.replaceChildren();
      for (const row of data.items.filter(item => !item.removed_at)) {
        const label = row.source_text + " → " + row.usage_name;
        const actions = recordActions("用法の対応", load);
        actions.controls.append(el("span", label + (row.current ? "" : "（版を確認）")),
          el("button", "外す", "button", {type: "button", onclick: () => actions.submit({
            op: "pharmacy/read-mapping.remove", body: {id: row.mapping_id, expected_version: row.version},
            review: {title: "用法の対応を外す", fields: [["対応", label]], accept: "外す"},
            saved: "用法の対応を外しました。", verify: ({record}) => record?.mapping_id === row.mapping_id && Boolean(record.removed_at),
          })}));
        box.append(actions.box);
      }
      if (!box.children.length) box.append(el("p", "登録した対応はありません。"));
    } catch (error) {
      if (expected === turn && current()) box.replaceChildren(readProblem("用法の対応を読めませんでした。", error, load));
    }
  };
  return card("用法の対応", [el("button", "一覧を開く", "button", {type: "button", onclick: load}), box]);
}
