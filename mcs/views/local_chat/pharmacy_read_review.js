"use strict";

// What the code said, beside the field it belongs to. It asks for no answer: a value that could not be settled was left
// empty, and the fields required of a typed prescription are what stop the registration.
const RX_READ_DRUG = ["drug", "drug_conflict", "drug_name", "drug_candidate", "material"];
const RX_READ_HEADER = {institution: "医療機関", department: "診療科", prescriber: "処方医"};
const rxReadDrug = c => {
  const label = {receipt: "レセプト電算", mhlw: "薬価基準", yj: "YJ", hot: "HOT"}[c.code_type];
  const type = label && !["drug", "material"].includes(c.kind) ? label : "";
  const name = c.read || (c.code ? `${type}コード ${c.code}（薬名の記載なし）` : "薬名の記載なし");
  return "読取 " + name + (c.unit ? "　単位 " + c.unit : "");
};
const RX_READ_TEXT = {
  drug: c => {
    const reason = {generic: "一般名", excluded: "選択対象外"}[c.reason] || "薬品を特定できません";
    return `${rxReadDrug(c)}（${reason}）`;
  },
  material: c => rxReadDrug(c) + "（材料）",
  drug_name: c => c.read || c.code ? rxReadDrug(c) : "コードに薬名の記載がありません",
  drug_candidate: c => {
    const why = c.basis === "code" ? "コードが一致した薬" : c.basis === "name" ? "名前が一致した薬" : "候補の薬";
    return c.read || c.code ? `${rxReadDrug(c)}（${why}）` : why;
  },
  drug_conflict: c => {
    const reason = {name: "薬名", strength: "規格", unit: "単位", form: "剤形"}[c.reason] || "規格";
    const unit = c.master_unit ? "　単位 " + c.master_unit : "";
    return `${rxReadDrug(c)}　マスター ${c.master}${unit}（${reason}が違います）`;
  },
  amount: c => c.read ? "読取 " + c.read : "用量の記載がありません",
  // The official name is already in the field.
  usage: c => {
    if (c.source === "name" || !(c.read || c.per_day || c.reason)) return "";
    const reason = {form: "剤形", frequency: "1日の回数", code: "用法コード"}[c.reason];
    return ["読取", c.read, c.per_day && `1日${c.per_day}回`, reason && `（${reason}が一致しません）`].filter(Boolean).join(" ");
  },
  form: c => ({"6": "読取 浸煎", "7": "読取 湯"})[c.read] || (c.name ? "読取 " + c.name : "剤形の記載が分かりません"),
  comment: () => "コメントが200字を超えています。「内訳」で短くしてください。",
  patient: () => "患者の氏名か生年月日を照合できませんでした。患者を見直してください。",
  unknown: c => `読み取れない項目が${c.count}件ありました。原本を見てください。`,
  same_paper: c => `${c.count}枚の写真をつないで読みました。別の紙のコードが混じっていないか見てください。`,
};
const rxReadText = c => RX_READ_HEADER[c.kind] ? RX_READ_HEADER[c.kind] + "が長すぎます。短くしてください。" :
  Object.hasOwn(RX_READ_TEXT, c.kind) ? RX_READ_TEXT[c.kind](c) : c.read && "読取 " + c.read;

function rxReadNotes(form, draft) {
  const grid = form.grid, lines = draft.record.lines;
  // Rows are DOM nodes: moves and undo retain identity, even when a different product is chosen.
  const originals = grid.rows().slice(), ids = new Map(originals.map((row, i) => [row, i + 1]));
  const top = el("div", null, "rx-read-notices"), duplicated = el("p", "", "hc-caution", {role: "status"}), notes = [top];
  const described = new Map();
  const duplicate = item => {
    duplicated.textContent = item ? `同じ処方元・交付日・薬の処方があります（${item.issued_on}、処方ID ${item.prescription_id}）。` +
      "数量が異なる場合もあります。" : "";
  };
  duplicate(draft.duplicate);
  // A handbook code has the day of dispensing only. Say what stands in the field for as long as it stands there.
  if (draft.dispensed_on) {
    const issued = rxInput(form, "issued_on"), field = issued.closest(".rx-field");
    const day = el("p", "", "hc-quiet rx-kind-note", {role: "status"}), box = el("div", null, "rx-kind-field");
    const sync = () => {day.textContent = issued.value === draft.dispensed_on ? "調剤日を入れています" : "";};
    field.parentNode.insertBefore(box, field);
    box.append(field, day);
    for (const type of ["input", "change"]) issued.addEventListener(type, sync);
    sync();
    notes.push(day);
  }
  if (draft.voided_before === true) top.append(el("p", "以前に登録して取り消した処方があります。", "hc-caution"));
  top.append(duplicated);
  for (const c of draft.checks) {
    const text = rxReadText(c);
    if (!text) continue;
    if (!c.line && !c.rp) {
      top.append(el("p", c.kind === "instruction" ? "処方全体の指示　" + c.read : text, "hc-caution"));
      continue;
    }
    const row = originals[c.line ? c.line - 1 : lines.findIndex(line => line.rp_no === c.rp)];
    if (!row) continue;
    const note = el("p", text, "rx-read-text");
    const field = RX_READ_DRUG.includes(c.kind) ? row.inputs.drug_name : c.kind === "usage" ? grid.rpOf(row).inputs.usage : null;
    if (field) {
      const previous = field.getAttribute("aria-describedby");
      if (!described.has(field)) described.set(field, previous);
      note.id = row.inputs.drug_name.id + "-read-" + notes.length;
      field.setAttribute("aria-describedby", [previous, note.id].filter(Boolean).join(" "));
    }
    if (c.rp) {
      const tools = grid.rpOf(row).querySelector(".rx-instruction-meta");
      tools.parentNode.insertBefore(note, tools);
    } else row.querySelector(["amount", "unit"].includes(c.kind) ? ".rx-c-qty" : ".rx-c-name").append(note);
    notes.push(note);
  }
  const drugChecks = lines.map((_, i) => draft.checks.find(c => c.line === i + 1 && RX_READ_DRUG.includes(c.kind)));
  const names = lines.map((line, i) => drugChecks[i]?.read || line.drug_name);
  // What the staff should see once more before registering. The read name stands beside the drug that replaced it.
  const review = checked => {
    const kept = new Set(grid.rows()), removed = [], renamed = [];
    originals.forEach((row, i) => {
      const now = row.inputs.drug_name.value.trim();
      if (!kept.has(row)) {
        const label = names[i] || (drugChecks[i]?.code ? "コード " + drugChecks[i].code : "");
        if (label) removed.push(label);
      } else if (names[i] && rxDrugKey(names[i]) !== rxDrugKey(now)) renamed.push(`${names[i]} → ${now}`);
    });
    return [["調剤日", draft.dispensed_on],
      ["重複の確認", checked.duplicate && `同じ処方元・交付日・薬の処方があります。数量が異なる場合もあります。交付日 ${checked.duplicate.issued_on}　処方ID ${checked.duplicate.prescription_id}`],
      ["外した薬", removed.join("、")], ["読み取った名前と違う薬", renamed.join("、")],
      ["次から自動で入る用法", (checked.remember || []).map(item => `${item.read} → ${item.usage}`).join("、")],
    ].filter(([, text]) => text);
  };
  const request = () => {
    const rows = grid.rows(), kept = new Set(rows);
    const named = rows.filter(row => row.inputs.drug_name.value.trim());
    const selected = named.filter(row => ids.has(row) && grid.rpOf(row).directions.chosenFor(row)).map(row => ids.get(row));
    return {id: draft.read_id, row_ids: named.map(row => ids.get(row) || null),
      ...(selected.length ? {selected_usage_rows: selected} : {}),
      excluded: originals.filter(row => !kept.has(row)).map(row => ids.get(row))};
  };
  const remove = () => {
    for (const note of notes) note.remove();
    for (const [field, previous] of described) {
      if (previous) field.setAttribute("aria-describedby", previous);
      else field.removeAttribute("aria-describedby");
    }
  };
  return {top, duplicate, request, review, original: row => ids.has(row), remove};
}

function rxReadQueue(area, drafts, close, active, patientId, reload) {
  const next = () => {
    if (!active()) return;
    const draft = drafts[0];
    if (!draft) {close(); return;}
    const count = el("p", drafts.length > 1 ? "この処方のほかに未保存の処方が" + (drafts.length - 1) + "件あります。" : "この処方は未保存です。", "state-note", {role: "status"});
    const form = rxForm(patientId, draft.record, async saved => {
      if (!active() || saved?.patient_id !== patientId) return;
      drafts.shift();
      area.replaceChildren(el("p", "処方を登録しました。", "state-note", {role: "status"}));
      if (drafts.length) {
        const more = el("button", "次の処方を開く（未保存 " + drafts.length + "件）", "button", {type: "button", onclick: next});
        area.append(more);
        more.focus();
      } else close();
      await reload?.(saved);
    }, {origin: {kind: "read", label: draft.dispensed_on ? "お薬手帳" : "処方箋のコード"}, read: draft});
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
      if (!box.children.length) box.append(el("p", "覚えた対応はありません。"));
    } catch (error) {
      if (expected === turn && current()) box.replaceChildren(readProblem("用法の対応を読めませんでした。", error, load));
    }
  };
  return card("用法の対応", [el("p", "お薬手帳や処方箋から読み取った用法と、登録のときに選んだ用法の組み合わせです。次から自動で入ります。", "hc-quiet"),
    el("button", "一覧を開く", "button", {type: "button", onclick: load}), box]);
}
