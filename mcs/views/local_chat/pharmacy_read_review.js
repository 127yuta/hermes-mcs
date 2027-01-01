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
    if (c.reason === "generic_name") {
      return `${rxReadDrug(c)}（一般名 ${c.generic_name || "記載なし"}）　マスター ${c.master || "該当なし"}（一般名 ${c.master_generic_name || "記載なし"}）　一般名が違います`;
    }
    const reason = {name: "薬名", strength: "規格", unit: "単位", form: "剤形"}[c.reason] || "規格";
    const unit = c.master_unit ? "　単位 " + c.master_unit : "";
    return `${rxReadDrug(c)}　マスター ${c.master}${unit}（${reason}が違います）`;
  },
  amount: c => c.read ? "読取 " + c.read : "用量の記載がありません",
  conversion: c => {
    const reasons = {
      invalid_conversion: "換算係数が不正です",
      potency_conflict: "力価区分と単位が矛盾しています",
      no_target: "換算先のマスター品目を特定できません",
      same_unit: "表記単位と標準単位が同じです",
      conversion: "品目の換算規則と一致しません",
      standard_unit: "標準単位が一致しません",
      unit: "単位が一致しません",
    };
    const why = reasons[c.reason] || "換算内容を確認してください";
    return `読取 単位変換係数 ${c.read || "記載なし"}（${why}）`;
  },
  portions: c => {
    const reasons = {
      sum_mismatch: "内訳の合計が1日量と一致しません",
      form: "内服以外の剤形には不均等を設定できません",
      amount: "1日量を確認できません",
    };
    const codes = Array.isArray(c.portion_codes) && c.portion_codes.some(Boolean)
      ? `［補足コード ${c.portion_codes.map(v => v || "なし").join("・")}］` : "";
    const why = c.reason ? `（${reasons[c.reason] || "内訳を確認してください"}）` : "";
    return `読取 不均等用量 ${c.read || ""}${codes}${why}`;
  },
  single: c => {
    const reasons = {form: "内服以外の剤形です", unparsed: "数値として解釈できません"};
    const why = reasons[c.reason] || "1回量を確認してください";
    return `読取 1回服用量 ${c.read || ""}（${why}）`;
  },
  prep: c => {
    const label = {one_pack: "一包化", crush: "粉砕"}[c.prep_kind] || c.prep_kind || "調剤方法";
    if (c.reason === "ambiguous_scope") return `備考の${label}指示（複数の内服剤があるため自動設定していません。原本を確認して対象を選んでください）`;
    if (c.reason === "no_oral_rp") return `備考の${label}指示（内服剤がないため自動設定していません。原本を確認してください）`;
    return c.read ? "読取 " + c.read : `調剤方法（${label}）を確認してください`;
  },
  instruction_unresolved: c => {
    // Record 81 can also arrive as a prep check. Keep its wording and scope identical.
    if (c.scope === "prescription" && ["ambiguous_rx_scope", "no_oral_rp"].includes(c.reason) &&
        ["packing", "processing"].includes(c.instruction_kind)) {
      return RX_READ_TEXT.prep({prep_kind: c.instruction_kind === "packing" ? "one_pack" : "crush",
        reason: c.reason === "ambiguous_rx_scope" ? "ambiguous_scope" : c.reason});
    }
    const where = c.line ? `原本の${c.line}行目` : c.rp ? `原本の剤${c.rp}` : "処方箋の備考";
    if (c.reason === "processing_unconfirmed") return where + "　読取時は粉砕の可否が未確認です。薬剤師が原本を確認してください。";
    if (c.reason === "titration_steps_missing") return where + "　漸減の段階は未確定です。各段階の量と日数を原本で確認してください。";
    if (c.reason === "free_text_requires_review") {
      const kind = Object.hasOwn(RX_IX_KINDS, c.instruction_kind) ? RX_IX_KINDS[c.instruction_kind].split("（")[0] : "追加指示";
      return where + "　自由記載のため、" + kind + "の指示の有無と内容を原本で確認してください。";
    }
    return where + "　追加指示を読み取れませんでした。原本を確認してください。";
  },
  expires_on: c => (c.date || c.read)
    ? `使用期限 ${c.date || c.read}（受付可否は原本で確認してください）` : "使用期限の記載があります",
  refill: c => c.count ? `リフィル処方箋（総使用回数 ${c.count}回）` : (c.read || "リフィル処方箋"),
  split: c => c.total && c.current ? `分割調剤（${c.total}回中 ${c.current}回目）` : (c.read || "分割調剤"),
  residual: c => c.instruction === "inquiry"
    ? "残薬時の指示　保険医療機関へ疑義照会した上で調剤"
    : c.instruction === "reduce_inform"
      ? "残薬時の指示　調剤する薬剤を減量した上で、保険医療機関へ情報提供"
      : (c.read ? "残薬時の指示　" + c.read : ""),
  paper_conflict: c => {
    if (c.reason === "same_scan_legacy_projection") {
      return `同じ撮影内に旧方式の照合値が一致する別の処方箋が${c.count || 2}件あります。期限やリフィル回数を見比べて対象を選んでください。`;
    }
    const ref = c.own && c.shown ? `（交付日 ${c.shown.issued_on}、処方ID ${c.shown.prescription_id}）` : "";
    return `旧方式の照合値が一致する登録済み処方があります${ref}。別の処方箋かどうか確認してから登録してください。`;
  },
  // The official name is already in the field.
  usage: c => {
    if (c.source === "name" || !(c.read || c.per_day || c.reason)) return "";
    const reason = {form: "剤形", frequency: "1日の回数", code: "用法コード"}[c.reason];
    return ["読取", c.read, c.per_day && `1日${c.per_day}回`, reason && `（${reason}が一致しません）`].filter(Boolean).join(" ");
  },
  form: c => ({"6": "読取 浸煎", "7": "読取 湯"})[c.read] || (c.name ? "読取 " + c.name : "剤形の記載が分かりません"),
  comment: () => "コメントが200字を超えています。「内訳」で短くしてください。",
  patient: () => "患者の氏名か生年月日を照合できませんでした。患者を見直してください。",
  creator_unavailable: () => "作成者の欄がない旧形式です。薬と用法を原本で確認してください。",
  not_transcribed: c => {
    const label = {281: "薬品補足", 291: "薬品注意", 311: "用法補足", 391: "用法注意", 401: "服用注意",
      411: "医療機関などの提供情報", 421: "残薬確認", 501: "備考", 601: "患者などの記入"}[c.record] || "その他の項目";
    return label + " " + c.count + "件";
  },
  unknown: c => `読み取れない項目が${c.count}件ありました。原本を見てください。`,
  same_paper: c => `${c.count}枚の写真をつないで読みました。別の紙のコードが混じっていないか見てください。`,
};
const rxReadText = c => RX_READ_HEADER[c.kind] ? RX_READ_HEADER[c.kind] + "が長すぎます。短くしてください。" :
  Object.hasOwn(RX_READ_TEXT, c.kind) ? RX_READ_TEXT[c.kind](c) : c.read && "読取 " + c.read;

// A handbook records the dispensing day only. Typing that date and explicitly
// choosing it have different meanings even when the displayed values match.
function rxIssueChoice(form, draft) {
  const issued = rxInput(form, "issued_on"), field = issued.closest(".rx-field");
  const date = draft.dispensed_on;
  const [, month, day] = date.split("-");
  const pick = el("button", `調剤日 ${Number(month)}/${Number(day)} を使う`, "button", {
    type: "button", "aria-pressed": "false", title: "交付日が調剤日と同じ場合だけ使います（" + date + "）"});
  const box = el("div", null, "rx-kind-field rx-issue-choice");
  field.parentNode.insertBefore(box, field);
  box.append(field, el("div", null, "rx-issue-source",
    el("span", "原本で同日と確認したら", "hc-quiet"), pick));
  issued.max = date;
  let chosen = false;
  const sync = selected => {
    chosen = selected;
    pick.setAttribute("aria-pressed", String(selected));
  };
  const edited = event => {if (!event.rxFilled) sync(false);};
  for (const type of ["input", "change"]) issued.addEventListener(type, edited);
  pick.onclick = () => {
    if (issued.disabled || issued.readOnly || pick.disabled || !form.isConnected) return;
    issued.value = date;
    sync(true);
    rxNotify(issued, {byStaff: true});
  };
  return {
    chosen: () => chosen && issued.value === date,
    remove: () => {
      for (const type of ["input", "change"]) issued.removeEventListener(type, edited);
      issued.removeAttribute("max");
      box.parentNode.insertBefore(field, box);
      box.remove();
    },
  };
}
function rxIssueBasisLabel(basis) {
  return {manual: "手入力", same_as_dispensed: "調剤日と同日を指定", rx_51: "処方せんQR",
    corrected: "訂正"}[basis] || "由来の記録なし";
}
function rxReadDates(header, source) {
  const fields = [["交付日", header.issued_on], ["交付日の決め方", rxIssueBasisLabel(header.issued_on_basis)]];
  if (source.dispensed_on || (source.read_source_kind || source.source_kind) === "techo") {
    fields.push(["調剤日", source.dispensed_on || "記録なし"]);
  }
  return fields;
}

// R08: 紙の原指示・登録処方・手帳の調剤結果を混ぜずに3層で分離表示する。
function rxThreeLayerView(view, preview = false, checked = null) {
  const restrictionLabels = {
    generic_prohibited: "後発品変更不可",
    form_prohibited: "剤形変更不可",
    strength_prohibited: "含量規格変更不可",
    form_and_strength_prohibited: "剤形・含量規格変更不可",
  };
  const diffFieldLabels = {drug: "薬品", amount: "用量", days: "日数", times: "回数", usage: "用法"};
  const lineText = (line, source, position) => {
    const parts = [line.drug_name || "薬名なし"];
    if (line.amount || line.unit) parts.push(line.amount ? rxRecordedQuantity(line.amount, line.unit) : line.unit);
    if (Array.isArray(line.portions) && line.portions.length) {
      parts.push("不均等 " + rxPortionText(line.portions, line.portion_codes));
    }
    if (line.single) parts.push(`1回量 ${line.single}`);
    if (source) parts.push(...rxConversionDetails(line, source, position));
    if (line.usage) parts.push(line.usage);
    if (line.days != null) parts.push(`${line.days}日分`);
    if (line.times != null) parts.push(`${line.times}回分`);
    if (line.days == null && line.times == null && line.quantity != null) parts.push(`${line.quantity}${line.quantity_unit || ""}`);
    if (line.split_current != null && line.split_total != null) {
      parts.push(`分割 今回${line.split_current}／総数${line.split_total}`);
    }
    if (Array.isArray(line.change_restrictions) && line.change_restrictions.length) {
      parts.push(line.change_restrictions.map(r => restrictionLabels[r] || r).join("・"));
    }
    if (line.brand_preference) parts.push("先発医薬品患者希望");
    return parts.join("　");
  };
  const panelOf = (layerKey, title, layer, metaItems, emptyText) => {
    const panel = el("div", null, "rx-three-layer-panel", {"data-layer": layerKey});
    panel.append(el("h4", title));
    if (!layer || !layer.present) {
      panel.append(el("p", emptyText, "hc-quiet"));
      return panel;
    }
    const meta = metaItems.filter(([, v]) => v != null && v !== "");
    if (meta.length) panel.append(el("p", null, "hc-quiet rx-read-meta", meta.map(([k, v]) => el("span", `${k} ${v}`))));
    const list = el("ul", null, "rx-three-layer-lines");
    // Unverified positions belong to the reviewed prescription, never to the original paper.
    const source = layerKey === "registered" && checked
      ? {...layer, unverified_products: checked.unverified_products} : layer;
    for (const [index, line] of (layer.lines || []).entries()) {
      let label = "";
      if (layerKey === "paper_origin") label = `原本${index + 1}行目　`;
      if (layerKey === "registered") {
        // A null row in a saved trace is an addition. Older editions may simply lack a mapping.
        const traced = layer.trace?.row_ids?.[index];
        const origin = traced === undefined ? line.origin_position : traced;
        if (Number.isSafeInteger(origin) && origin > 0) label = `登録${index + 1}行目（原本${origin}行目）　`;
        else if (traced === null) label = `登録${index + 1}行目（追加）　`;
      }
      list.append(el("li", label + lineText(line, layerKey === "dispensed" ? null : source, index + 1)));
    }
    if (!list.children.length) list.append(el("li", "明細なし", "hc-quiet"));
    panel.append(list);
    if (layerKey === "registered" && layer.trace?.excluded?.length) {
      panel.append(el("p", `原本${layer.trace.excluded.join("・")}行目を除外`, "hc-quiet"));
    }
    return panel;
  };
  const layers = view?.layers || {};
  const paper = layers.paper_origin || null;
  const reg = layers.registered || null;
  const disp = layers.dispensed || null;
  const comps = view?.comparisons || {};
  const wf = view?.workflow || {};
  const root = el("section", null, "rx-three-layer", {"aria-label": "原指示・登録処方・調剤結果の3層表示"});
  root.append(el("h3", "原指示・登録処方・調剤結果の比較"));

  const pHead = paper?.header || {};
  const instructions = head => {
    const {residual_instruction: residual, split, refill_count: refill} = head;
    return [
      ["使用期限", head.expires_on],
      ["残薬時指示", residual === "inquiry" ? "疑義照会の上調剤" : residual === "reduce_inform" ? "減量後情報提供"
        : residual === null && pHead.residual_instruction ? "登録値なし" : ""],
      ["分割", split?.total && split.current ? `${split.total}回中${split.current}回目` : ""],
      ["リフィル", refill ? `総使用${refill}回` : refill === null && pHead.refill_count ? "登録値なし" : ""],
    ];
  };
  root.append(panelOf("paper_origin", "1. 紙の原指示", paper, [
    ["交付日", pHead.issued_on],
    ...instructions(pHead),
  ], "紙の原指示はありません。"));

  const rHead = reg?.header || {};
  root.append(panelOf("registered", preview ? "2. 登録する処方（確認中）" : "2. 登録処方（確定値）", reg, [
    ["処方ID", rHead.prescription_id],
    ["版", rHead.version ? `第${rHead.version}版` : ""],
    ["交付日", rHead.issued_on],
    ["決め方", rHead.issued_on_basis ? rxIssueBasisLabel(rHead.issued_on_basis) : ""],
    ...instructions(rHead),
  ], "未登録です。"));

  const sources = view.dispensing_sources;
  for (const source of sources?.length ? sources : [{layer: disp}]) {
    const dHead = source.layer?.header || {};
    root.append(panelOf("dispensed", "3. 手帳の調剤結果", source.layer, [
      ["調剤日", dHead.dispensed_on], ["薬局", dHead.pharmacy],
      ["資料ID", source.read_source_id && `${source.read_source_id}・第${source.version}版`],
      ["照合先", source.prescription_id && `処方ID ${source.prescription_id}・第${source.prescription_version}版`],
    ], "手帳の調剤結果はありません。"));
    if (Array.isArray(source.comparisons) || source.instruction_comparison) root.append(rxDispensingDifferences({
      ...source, unmatched: (source.pairs || []).filter(pair => pair.unmatched_reason),
    }));
  }

  const summary = el("div", null, "rx-three-layer-summary");
  const ovr = comps.origin_vs_registered;
  if (ovr) {
    summary.append(el("p", ovr.recheck_required
      ? `原指示と登録処方に作業影響のある違いがあります（変更対象 ${ovr.affected_targets?.length || 0}件・再確認対象）。`
      : "原指示と登録処方の間に調剤作業へ影響する違いはありません。", ovr.recheck_required ? "hc-caution" : "hc-quiet"));
  }
  const dispComp = comps.registered_vs_dispensed || comps.origin_vs_dispensed;
  // Reviewed edges are already shown by rxDispensingDifferences. The legacy one-to-one view
  // has explicit row indices only. An unknown field must never be called a match.
  if (dispComp && !sources?.length && dispComp.rows?.every(row => row.index && row.status !== "unknown")) {
    const label = comps.registered_vs_dispensed ? "登録処方と調剤結果" : "紙の原指示と調剤結果";
    if (dispComp.has_differences) {
      const notes = (dispComp.rows || []).filter(r => r.status !== "same").map(r => {
        if (r.status === "dispensed_only") return `${r.index}行目 調剤のみ（${r.dispensed?.drug_name || ""}）`;
        if (r.status === "not_in_dispensed") return `${r.index}行目 調剤結果に記載なし（${r.prescribed?.drug_name || ""}）`;
        const fields = (r.changed_fields || []).map(f => diffFieldLabels[f] || f).join("・");
        return `${r.index}行目 ${fields}が異なります`;
      });
      summary.append(el("p", `${label}に違いがあります（理由は推測せず原本を確認）：${notes.join(" ／ ")}`, "hc-caution"));
    } else {
      summary.append(el("p", `${label}の明細は一致しています。`, "hc-quiet"));
    }
  }
  const counts = wf.projected_counts;
  if (counts) {
    summary.append(el("p", `増える記録の見込み　処方 ${counts.prescriptions || 0}件 ・ 調剤作業 ${counts.orders || 0}件 ・ 調剤資料 ${counts.dispensing_documents || 0}件`, "hc-quiet"));
  }
  if (summary.children.length) root.append(summary);
  return root;
}
// The same evidence is required for a QR medicine at reuse and before preview.
const rxReadNeedsDrugSelection = row => row.inputs.code_system.value === "mhlw_medicine" && !row.selectionDigest;

function rxReadNotes(form, draft) {
  const grid = form.grid, lines = draft.record.lines;
  // Rows are DOM nodes: moves and undo retain identity, even when a different product is chosen.
  const originals = grid.rows().slice(), ids = new Map(originals.map((row, i) => [row, i + 1]));
  const top = el("div", null, "rx-read-notices"), duplicated = el("p", "", "hc-caution", {role: "status"});
  const notes = [], shared = new Map(), attached = new Map();
  function describe(text, field) {
    const note = el("p", text, "rx-read-text");
    if (field) {
      note.id = "rx-read-" + ++recordControlId;
      field.setAttribute("aria-describedby", [field.getAttribute("aria-describedby"), note.id].filter(Boolean).join(" "));
    }
    return {note, remove() {
      note.remove();
      if (!field) return;
      const other = (field.getAttribute("aria-describedby") || "").split(" ").filter(id => id && id !== note.id);
      if (other.length) field.setAttribute("aria-describedby", other.join(" "));
      else field.removeAttribute("aria-describedby");
    }};
  }
  const duplicate = item => {
    duplicated.textContent = item ? `同じ処方元・交付日・薬の処方があります（${item.issued_on}、処方ID ${item.prescription_id}）。` +
      "数量が異なる場合もあります。" : "";
  };
  duplicate(draft.duplicate);
  const choice = draft.source_kind === "techo" && draft.date_basis === "dispensed" && draft.dispensed_on
    ? rxIssueChoice(form, draft) : null;
  if (draft.voided_before === true) top.append(el("p", "以前に登録して取り消した処方があります。", "hc-caution"));
  top.append(duplicated);
  if (draft.three_layer) top.append(rxThreeLayerView(draft.three_layer));
  const omitted = draft.checks.filter(c => c.kind === "not_transcribed").map(rxReadText);
  if (omitted.length) top.append(el("p", "転記していない項目　" + omitted.join("、") + "。原本を確認してください。", "hc-caution"));
  const prepNotices = new Set();
  for (const c of draft.checks) {
    if (c.kind === "not_transcribed") continue;
    const text = rxReadText(c);
    if (!text) continue;
    if (!c.line && !c.rp) {
      if (c.kind === "prep" || c.kind === "instruction_unresolved") {
        if (prepNotices.has(text)) continue;
        prepNotices.add(text);
      }
      top.append(el("p", c.kind === "instruction" ? "処方全体の指示　" + c.read : text, "hc-caution"));
      continue;
    }
    if (c.rp) {
      if (!shared.has(c.rp)) shared.set(c.rp, []);
      shared.get(c.rp).push({kind: c.kind, text});
      continue;
    }
    const row = originals[c.line - 1];
    if (!row) continue;
    const field = RX_READ_DRUG.includes(c.kind) || c.kind === "instruction_unresolved" ? row.inputs.drug_name :
      c.kind === "portions" ? row.inputs.amount :
      Object.hasOwn(row.inputs, c.kind) ? row.inputs[c.kind] : Object.hasOwn(row.more, c.kind) ? row.more[c.kind] : null;
    const entry = describe(text, field);
    row.querySelector(["amount", "unit", "conversion", "portions", "single"].includes(c.kind)
      ? ".rx-c-qty" : ".rx-c-name").append(entry.note);
    notes.push(entry);
  }
  // A split can put the same source directions in two places. A join can bring two different sources together.
  const relocate = () => {
    if (!shared.size) return;
    const active = new Set(grid.rps());
    for (const [rp, entries] of attached) if (!active.has(rp)) {
      entries.forEach(entry => entry.remove());
      attached.delete(rp);
    }
    for (const rp of active) {
      const sources = new Set(grid.rowsOf(rp).map(row => lines[ids.get(row) - 1]?.rp_no));
      const wanted = [];
      for (const source of sources) for (const item of shared.get(source) || []) {
        const field = item.kind === "instruction_unresolved" ? rp.inputs.usage :
          item.kind === "quantity" ? (rp.inputs.form.value === "2" ? rp.inputs.times : rp.inputs.days) :
          Object.hasOwn(rp.inputs, item.kind) ? rp.inputs[item.kind] : null;
        const text = sources.size > 1 && item.kind !== "instruction_unresolved" ? "元の剤" + source + "　" + item.text : item.text;
        wanted.push({field, text, kind: item.kind});
      }
      const prior = attached.get(rp) || [];
      if (prior.length === wanted.length && wanted.every(({text, field}, i) =>
        prior[i].field === field && prior[i].text === text)) continue;
      prior.forEach(entry => entry.remove());
      const tools = rp.querySelector(".rx-instruction-meta");
      attached.set(rp, wanted.map(({text, field, kind}) => {
        const entry = describe(text, field);
        tools.parentNode.insertBefore(entry.note, tools);
        return {...entry, text, field, kind};
      }));
    }
  };
  relocate();
  const drugChecks = lines.map((_, i) => draft.checks.find(c => c.line === i + 1 && RX_READ_DRUG.includes(c.kind)));
  const names = lines.map((line, i) => drugChecks[i]?.read || line.drug_name);
  // What the staff should see once more before registering. The read name stands beside the drug that replaced it.
  const review = checked => {
    const kept = new Set(grid.rows()), removed = [], renamed = [], unchecked = [];
    originals.forEach((row, i) => {
      const now = row.inputs.drug_name.value.trim();
      if (!kept.has(row)) {
        removed.push(names[i] || (drugChecks[i]?.code ? "コード " + drugChecks[i].code : `読取の${i + 1}行目（薬名なし）`));
        return;
      }
      if (names[i] && rxDrugKey(names[i]) !== rxDrugKey(now)) renamed.push(`${names[i]} → ${now}`);
      if (["drug", "drug_conflict", "material"].includes(drugChecks[i]?.kind)) {
        unchecked.push(`読取の${i + 1}行目　${rxReadText(drugChecks[i])} → ${now}`);
      }
    });
    return [["重複の確認", checked.duplicate && `同じ処方元・交付日・薬の処方があります。数量が異なる場合もあります。交付日 ${checked.duplicate.issued_on}　処方ID ${checked.duplicate.prescription_id}`],
      ["外した薬", removed.join("、")], ["読み取った名前と違う薬", renamed.join("、")],
      ["原本と照合する薬", unchecked.join("、")], ["転記していない項目", omitted.join("、")],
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
  const usageChecks = new Map(), formUnresolved = new Set(), specialRps = new Set(), specialLines = new Set();
  // A 111 or 181 cannot identify one medicine in a multi-drug Rp, even
  // after a split or deletion. A 281 stays attached to its original row.
  const onlyDrug = new Map();
  lines.forEach(({rp_no}, i) => onlyDrug.set(rp_no, onlyDrug.has(rp_no) ? null : originals[i]));
  let specialPrescription = false;
  const markSpecialTarget = (scope, rpNo, lineNo) => {
    if (scope === "prescription" || (!rpNo && !lineNo)) specialPrescription = true;
    else if (scope === "rp" && rpNo) specialRps.add(rpNo);
    else if (scope === "line" && lineNo) specialLines.add(lineNo);
    else if (rpNo) specialRps.add(rpNo);
    else if (lineNo) specialLines.add(lineNo);
  };
  for (const c of draft.checks || []) {
    if (c.kind === "usage" && c.rp) {
      if (!usageChecks.has(c.rp)) usageChecks.set(c.rp, []);
      usageChecks.get(c.rp).push(c);
      if (c.has_special_supplement) specialRps.add(c.rp);
    } else if (c.kind === "form" && c.rp) formUnresolved.add(c.rp);
    else if (c.kind === "instruction_unresolved" && !RX_USAGE_PREPARATIONS.has(c.instruction_kind)) {
      markSpecialTarget(c.scope, c.rp, c.line);
    }
  }
  for (const item of draft.record?.paper_instruction_extract?.unresolved || []) {
    if (!item || RX_USAGE_PREPARATIONS.has(item.kind)) continue;
    markSpecialTarget(item.scope, item.scope === "rp" ? item.number : null, item.scope === "line" ? item.number : null);
  }
  for (const site of draft.record?.paper_instruction_extract?.sites || []) {
    if (site?.rp_no) specialRps.add(site.rp_no);
  }
  const pendingProduct = row => !row.inputs.drug_name.value.trim() || !row.inputs.code_system.value ||
    !row.inputs.drug_code.value.trim() || rxReadNeedsDrugSelection(row) || row.editingProduct || row.composingDrug || row.amountCheck;
  // Resolve the entire instruction against the scan before checking live products.
  // A deleted target loses the correspondence. An edit on that same row does not.
  const instructionsFor = origLineNos => {
    const {prep_groups = [], mixes = []} = draft.record, related = [];
    for (const item of draft.record.instruction_drafts || []) {
      if (!item?.targets?.length) return null;
      const positions = rxViewTargets(item, draft.record, prep_groups, mixes, n => lines[n - 1], n => originals[n - 1]);
      if (!positions) return null;
      if (!item.targets.some(t => t.scope === "prescription") && !origLineNos.some(n => positions.has(n))) continue;
      const targets = Array.from(positions, n => originals[n - 1]);
      if (targets.some(target => !grid.table.contains(target))) return null;
      const groups = prep_groups.filter(g => item.targets.some(t => t.scope === "group" && t.number === g.group_no));
      related.push({item, targets, groups});
    }
    return related;
  };
  // A cleared 241 or 221 is still required by the scan. A conflicting 221
  // may have left the draft blank, with only the original slot count known.
  const missingDose = no => {
    const row = originals[no - 1], dose = lines[no - 1].dosage;
    const counts = rxReadDoseCounts(row);
    if ((dose?.single || counts?.singleCount) && !row.more.single.value.trim()) return true;
    const slots = dose?.portions?.length || counts?.readCount;
    if (!slots) return false;
    const parts = rxPortions(row);
    return parts.length !== slots || parts.some(part => !part);
  };
  // Joining Rps changes which drugs share a field, not which QR readings it must agree with.
  const usageOrigin = no => {
    const line = lines[no - 1], srcRpNo = line?.rp_no;
    const checks = usageChecks.get(srcRpNo) || [], [check] = checks;
    const read = typeof check?.read === "string" ? check.read.trim() : "";
    const form = line?.direction?.form || "", rawPerDay = check?.per_day ?? line?.per_day;
    const perDay = Number.isInteger(rawPerDay) && rawPerDay > 0 ? rawPerDay : null;
    const code = typeof check?.code === "string" ? check.code.trim() : "";
    const matchKey = draft.read_id && srcRpNo && !formUnresolved.has(srcRpNo) && checks.length === 1 && read && form && perDay
      ? JSON.stringify([draft.read_id, read, form, perDay, code]) : null;
    return {srcRpNo, read, form, perDay, code, matchKey, reason: check?.reason, decidedByMapping: Boolean(check?.source)};
  };
  form.readUsageInfo = {
    readId: draft.read_id || "",
    contextOf: (rp, entry) => {
      const rows = grid.rowsOf(rp), origRows = rows.filter(row => ids.has(row));
      const origLineNos = origRows.map(row => ids.get(row));
      const origins = origLineNos.map(usageOrigin);
      const rpNos = new Set(origins.map(origin => origin.srcRpNo));
      const [srcRpNo] = rpNos;
      const row = rows.length === 1 ? onlyDrug.get(srcRpNo) : null;
      const instructions = instructionsFor(origLineNos);
      const specialDraft = perDay => !instructions || instructions.some(({item, targets, groups}) =>
        targets.some(pendingProduct) || rxUsageInstructionConflict(item, targets, groups, perDay, entry));
      const hasFreeInstructions = Array.isArray(draft.free_instructions);
      const freeSource = hasFreeInstructions ? draft.free_instructions :
        (draft.checks || []).filter(c => c.kind === "instruction").map(c => ({...c, text: c.read}));
      const instructionNotes = freeSource.filter(c =>
        (c.rp ? rpNos.has(c.rp) : c.line ? origLineNos.includes(c.line) : true));
      // Paper QR 81 exposes only a label. It cannot rule out a dosing restriction.
      const specialNote = perDay => instructionNotes.some(c =>
        (hasFreeInstructions && draft.source_kind === "rx" && !c.rp && !c.line) ||
        rxUsageHasSchedule(c.text, perDay, entry, {row: c.rp ? row : c.line ? originals[c.line - 1] : null}));
      const restricted = perDay => specialPrescription || specialDraft(perDay) || specialNote(perDay);
      if (!origRows.length) return {isRead: false, hasSpecial: restricted(null)};
      const [origin] = origins;
      const hasSpecial = restricted(origin.perDay) ||
        rxUsageHasSchedule(origin.read, origin.perDay, entry, {original: true, row}) ||
        origLineNos.some(no => specialLines.has(no) || missingDose(no)) || [...rpNos].some(no => specialRps.has(no));
      // Only one unambiguous source can supply a suggestion. Keep every origin for conflict checks.
      if (rpNos.size !== 1 || !origin.matchKey || origins.some(o => o.matchKey !== origin.matchKey)) {
        return {isRead: true, eligible: false, hasSpecial, origins};
      }
      const corresponds = origRows.length === rows.length && !origin.reason && instructions !== null;
      const eligible = corresponds && !hasSpecial && !origRows.some(pendingProduct);
      // A 281 can be the only evidence for a rule. Keep its original row even
      // when the rule conflicts with the pick and currently prevents reuse.
      const instructionTargets = new Set(instructions?.flatMap(rule => rule.targets));
      for (const note of instructionNotes) {
        if (note.line) instructionTargets.add(originals[note.line - 1]);
        else for (const target of note.rp ? origRows : originals) instructionTargets.add(target);
      }
      for (const no of origLineNos) if (specialLines.has(no)) instructionTargets.add(originals[no - 1]);
      return {isRead: true, corresponds, eligible, hasSpecial, instructionTargets, readId: draft.read_id, origins, ...origin};
    },
  };
  const remove = () => {
    delete form.readUsageInfo;
    choice?.remove();
    top.remove();
    for (const note of notes) note.remove();
    for (const entries of attached.values()) entries.forEach(entry => entry.remove());
  };
  const terms = () => ({read: request(), ...(choice?.chosen() ? {use_dispensed_on: true} : {})});
  const matchesDate = (header, body) => {
    if (choice) return header.issued_on_basis === (body.use_dispensed_on ? "same_as_dispensed" : "manual");
    return draft.source_kind === "rx" && draft.date_basis === "issued" &&
      header.issued_on_basis === (header.issued_on === draft.record.issued_on ? "rx_51" : "corrected");
  };
  return {top, duplicate, request, terms, matchesDate, review, original: row => ids.has(row), remove,
    source: {draft, originals, ids, names, relocate,
      sharedInstructions: rp => (attached.get(rp) || []).filter(item => item.kind === "instruction_unresolved").map(item => item.text)}};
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
  return card("用法の対応", [el("p", "処方せんQRや電子お薬手帳QRから読み取った用法と、登録のときに選んだ用法の組み合わせです。次から自動で入ります。", "hc-quiet"),
    el("button", "一覧を開く", "button", {type: "button", onclick: load}), box]);
}

// A missing medicine belongs to an earlier edition. Its ordinal is never a draft row.
function rxUnlistedKey(source) {
  const parts = [source?.source_prescription_id, source?.source_prescription_version, source?.source_position];
  return parts.every(n => Number.isSafeInteger(n) && n > 0) ? parts.join("/") : null;
}

function rxUnlistedReview(data, plan = null) {
  const unavailable = status => ({status, items: [], confirmed: [], keys: new Set(), held: []});
  if (data?.status !== "ok") return unavailable(data?.status || "not_requested");
  const {candidates, confirmed = [], unresolved, excluded = []} = data;
  if (![candidates, confirmed, unresolved, excluded].every(Array.isArray)) return unavailable("failed");
  const keys = new Set(), items = [], done = [];
  for (const [records, target] of [[candidates, items], [confirmed, done]]) {
    for (const entry of records) {
      const key = rxUnlistedKey(entry);
      if (!key || typeof entry.revision !== "string" || !entry.revision || !entry.source_info?.drug_name ||
          !Array.isArray(entry.evidence) || !entry.evidence.length ||
          entry.evidence.some(e => !["not_dispensed", "removed"].includes(e?.outcome))) return unavailable("failed");
      if (keys.has(key)) {
        if (target.some(other => rxUnlistedKey(other) === key && other.revision === entry.revision)) continue;
        return unavailable("stale");
      }
      keys.add(key);
      target.push(entry);
    }
  }
  const held = [];
  for (const entry of unresolved) {
    const key = rxUnlistedKey(entry);
    if (key && keys.has(key)) return unavailable("stale");
    // A hold alone has no replacement name or heading for the prior-only row.
    held.push(entry);
  }
  for (const entry of excluded) {
    const key = rxUnlistedKey(entry);
    if (key && entry.reason === "confirmed" && !keys.has(key)) {
      keys.add(key);
      done.push(entry);
    }
  }
  if (plan && (plan.status !== "ok" || plan.revision !== data.revision || !Array.isArray(plan.targets) ||
      !plan.revision || plan.count !== items.length || plan.targets.length !== items.length || plan.held_count !== held.length ||
      plan.targets.some((ref, i) => rxUnlistedKey(ref) !== rxUnlistedKey(items[i]) || ref.revision !== items[i].revision)))
    return unavailable("stale");
  return {status: "ok", items, confirmed: done, keys, held};
}

function rxUnlistedStatus({status, items, held, confirmed}, showEmpty = false) {
  if (status !== "ok") {
    const reason = {failed: acquisitionLabel("fetch_failed"), stale: acquisitionLabel("not_fetched") + "（版が変わりました）", expired: "版が失効しました",
      not_requested: "未照合", denied: "閲覧できません"}[status] || acquisitionLabel("not_fetched");
    return "今回記載のない薬　" + reason;
  }
  const parts = [items.length && "未確認 " + items.length + "薬", held.length && "照合保留 " + held.length + "件",
    confirmed.length && "確認済み " + confirmed.length + "薬"].filter(Boolean);
  return parts.length || showEmpty ? "今回記載のない薬　" + (parts.join("・") || "照合済み、確認候補なし") : "";
}

function rxUnlistedHeld(held) {
  const reasons = {scope_unknown: "調整の対象範囲が不明です", origin_unknown: "調整の元の薬を特定できません",
    unreadable: "原本を読み取れません", source_changed: "元の処方や処方元を確認してください",
    previous_changed: "調整した処方の版を確認してください", answer_changed: "照会の回答を確認してください",
    continuation_unknown: "継続予定を確認してください", period_unknown: "処方日の順序を確認してください",
    product_unknown: "薬名・規格を照合できません", decision_unknown: "薬の変更を確認してください",
    delivery_conflict: "交付の記録と非交付の記録が一致しません", delivery_changed: "交付の記録が変わりました"};
  return held.map(item => {
    const note = el("p", reasons[item?.reason] || "元の処方と調整の記録を確認してください", "hc-caution");
    if (!rxUnlistedKey(item) || !item.evidence?.length) return note;
    const src = item.source_info;
    const name = [src?.drug_name, src?.strength, src?.issued_on].filter(Boolean).join("　");
    return el("div", null, "", note, el("details", null, "", el("summary", [name, "元の薬を確認"].filter(Boolean).join("　"), "text-button"),
      el("p", "元の処方" + item.source_prescription_id + "・第" + item.source_prescription_version + "版・" + item.source_position + "行目"),
      item.evidence.map(e => el("p", "処方" + e.prescription_id + "・第" + e.prescription_version +
        "版　調整" + e.adjustment_id + "・第" + e.version + "版"))));
  });
}

// Saved source comparisons and the review endpoint describe the same original line.
function rxUnlistedEvidence(entry) {
  const src = entry.source || entry.source_info;
  const ref = entry.source || entry;
  const origin = "元の処方" + ref.source_prescription_id + "・第" + ref.source_prescription_version +
    "版・" + ref.source_position + "行目";
  const title = [src.drug_name || "薬名不明", src.strength || "規格不明"].join("　");
  const heading = el("h4", title, "", {tabIndex: -1});
  const notes = [heading, el("p", ["元の処方日　" + (src.issued_on || "不明"), src.institution, src.department, src.usage]
    .filter(Boolean).join("　"), "hc-quiet")];
  const references = el("details", null, "", el("summary", "処方と調整の番号", "text-button",
    {"aria-label": "処方と調整の番号　" + origin}));
  if (src.drug_name) references.append(el("p", origin));
  else notes.push(el("p", origin));
  for (const basis of entry.non_dispensed_basis || entry.evidence) {
    const outcome = {removed: "処方から除外", not_dispensed: "非交付"}[basis.outcome];
    const inquiry = basis.inquiry_id && "照会" + basis.inquiry_id + "・第" + basis.inquiry_version + "版";
    notes.push(el("p", [basis.issued_on || "処方日不明", outcome ? "残薬調整で" + outcome : "調整結果を確認",
      basis.reason, inquiry].filter(Boolean).join("　")));
    references.append(el("p", "処方" + basis.prescription_id + "・第" + basis.prescription_version +
      "版　" + (outcome || "非交付の区分未確認") + "（調整" + basis.adjustment_id + "・第" + basis.version + "版）"));
  }
  notes.push(references, el("p", "今回の処方に記載なし", "hc-quiet"));
  if (entry.state === "inquiring" || entry.state === "answered") {
    notes.push(el("p", entry.state === "inquiring" ? "薬剤師が照会中" : "照会の回答あり・今回の記載は未確認", "hc-caution"));
  }
  return notes;
}

function rxUnlistedSummary(data) {
  if (data.unlisted_status !== "ok") return "";
  const count = data.unlisted.length, held = data.unlisted_held;
  const done = data.unlisted_confirmed;
  return count || held || done ? ["今回記載のない薬", count && count + "薬", held && "照合保留 " + held + "件",
    done && "確認済み " + done + "薬"]
    .filter(Boolean).join("　") : "";
}

// Only the server decides which evidence can be compared. Keep equal values, warnings and unknowns visible.
function rxSavedEvidence(item, data) {
  const roles = {previous_regular: "前回の定期", previous_temporary: "前回の臨時", do_source: "Do元", paper_qr: "処方せんQR",
    original: "原指示", effective: "照会後の指示", draft: "入力", saved: "保存版", proposal: "交付案", actual: "調剤実績",
    notebook_actual: "電子お薬手帳QR", residual_applied: "残薬充当", supply_reduction: "交付減"};
  const flags = {cancelled: "取消済み", same_day_cancelled: "同日取消", other_source: "処方元が異なる",
    other_prescription: "別の処方・版", unidentified: "対応未確認", latest_is_other_temporary: "直近の臨時とは別",
    temporary_order_unknown: "臨時との順序は未確認"};
  const fields = {days: "日数", quantity: "数量", times: "回数", dose: "1回量"};
  const states = {blank: "空欄", unfetched: acquisitionLabel("not_fetched"), unconfirmed: "未確認"};
  const reasons = {no_base: "原指示を確認できません", no_input: "入力を確認できません",
    type_mismatch: "形式が異なります", value_conflict: "記録が一致しません"};
  const title = {manual_only: "手入力のみ", notebook_only: "電子お薬手帳QRの調剤記録のみ"}[item.input_path];
  const result = title ? [el("strong", title)] : [];
  const table = el("div", null, "rx-evidence-table", {role: "table", "aria-label": "根拠別の記録"},
    el("div", null, "", {role: "row"}, el("span", "根拠・日付", "", {role: "columnheader"}),
      el("span", "項目・値", "", {role: "columnheader"})));
  for (const e of item.evidence) {
    const notebook = e.role === "notebook_actual";
    const source = el("div", null, "", {role: "rowheader"}, el("strong", roles[e.role] || "種別未確認"),
      el("small", notebook ? "調剤日 " + (e.issued_on || "未確認") : e.issued_on || "日付未確認", "hc-quiet"));
    if (e.prescription_id) source.append(el("small", "処方" + e.prescription_id +
      (e.prescription_version ? "・第" + e.prescription_version + "版" : ""), "hc-quiet"));
    for (const key of e.flags) source.append(el("span", flags[key] || "要確認", "hc-caution"));
    const value = e.state === "recorded" || e.state === "explicit_zero" ?
      String(e.value) + (e.unit || "") + (e.state === "explicit_zero" ? "（明示ゼロ）" : "") : states[e.state] || "未確認";
    const field = fields[e.field] || e.field;
    const cell = el("div", null, "", {role: "cell"},
      el("small", notebook ? "調剤記録・" + field : field, "hc-quiet"), el("strong", value));
    if (notebook) cell.append(el("small", "交付実績", "hc-quiet"), el("strong", "未確認"));
    table.append(el("div", null, "", {role: "row"}, source, cell));
  }
  if (item.evidence.length) result.push(table);
  for (const entry of item.not_compared) result.push(el("p", (fields[entry.field] || entry.field) + "　" +
    (reasons[entry.reason] || "比較できません"), "hc-caution"));
  if (item.excluded_entries) result.push(el("p", "対象外の記録 " + item.excluded_entries + "件", "hc-quiet"));
  // This section never adds an editable row or assumes the earlier prescription was regular.
  const unlisted = rxUnlistedSummary(data);
  if (unlisted) {
    const heading = el("summary", unlisted, "text-button");
    const box = el("details", null, "", {open: Boolean(data.unlisted.length)}, heading);
    for (const entry of data.unlisted) box.append(...rxUnlistedEvidence(entry));
    if (data.unlisted_holds?.length) box.append(...rxUnlistedHeld(data.unlisted_holds));
    else if (data.unlisted_held) box.append(el("p", "照合保留の薬は元の処方と調整の記録を確認してください。", "hc-caution"));
    box.append(el("button", "今回記載のない薬を閉じる", "text-button", {type: "button", onclick: () => {
      box.open = false;
      heading.focus({preventScroll: true});
      heading.scrollIntoView?.({block: "nearest", inline: "nearest"});
    }}));
    result.push(box);
  } else result.push(el("p", rxUnlistedStatus({status: data.unlisted_status, items: [], held: [], confirmed: []}, true), "hc-quiet"));
  return result;
}

// A saved position can have gaps. Match the original ordinal through the edition's position map,
// never by the order of the edited table, a name search, or the index of the returned summary.
function rxSavedComparison(grid, rail, record) {
  const reads = sectionRuntime({turn: 0}, "turn");
  let active;
  const collapse = () => {
    active.panel.remove();
    active.button.setAttribute("aria-expanded", "false");
    active.button.removeAttribute("aria-controls");
  };
  const clear = () => {
    if (!active) return;
    reads.cancel();
    collapse();
    active.summary.textContent = "";
    active = null;
  };
  const check = () => {
    if (active && !active.live()) clear();
  };
  const place = () => {
    check();
    if (!active?.panel.parentNode) return;
    const {panel, host} = active;
    const destination = typeof getComputedStyle === "function" && getComputedStyle(rail).display !== "none" ? rail : host;
    if (panel.parentNode === destination) return;
    const field = panel.contains(document.activeElement) ? document.activeElement :
      document.activeElement === document.body && active.displaced;
    active.displaced = null;
    destination.insertBefore(panel, destination === rail ? rail.firstElementChild : null);
    if (field) field.focus({preventScroll: true});
    if (field) field.scrollIntoView?.({block: "nearest"});
  };
  const bind = (row, eligible, residual) => {
    const rx = record(), ordinal = row.loadedPosition, saved = rx.lines[ordinal - 1];
    const button = el("button", "保存版を比較", "text-button", {type: "button", "aria-expanded": "false"});
    const summary = el("span", "", "", {role: "status"});
    const host = el("div", null, "rx-evidence-host", summary, button);
    row.moreLabel.after(host);
    const panel = el("section", null, "rx-evidence", {id: "rx-evidence-" + ++recordControlId, "aria-label": saved.drug_name + "の根拠"});
    const allowed = () => hc.resident && hc.staff.some(staff => staff.staff_id === hc.actor && staff.active) && eligible();
    let shown = false;
    const back = field => {
      if (active?.panel !== panel) return;
      if (!active.live()) return clear();
      collapse();
      if (rxShown(field)) {
        field.focus({preventScroll: true});
        field.scrollIntoView?.({block: "nearest", inline: "nearest"});
      }
    };
    const close = el("button", "薬に戻る", "text-button", {type: "button", onclick: () => back(button)});
    // A container query can hide the rail and blur its button before the resize observer runs.
    panel.addEventListener("focusout", event => {
      if (active?.panel === panel && !event.relatedTarget && panel.parentNode === rail &&
          getComputedStyle(rail).display === "none") active.displaced = event.target;
    });
    panel.addEventListener("keydown", event => {
      if (event.key !== "Escape" || rxEditingKey(event) || event.target.closest("details")?.open) return;
      event.preventDefault();
      back(button);
    });
    async function load(expand) {
      const scope = grid.operationScope();
      const live = () => scope() && allowed() && record() === rx && rxShown(button) && grid.table.contains(row) &&
        row.closest("form")?.entryResume.ready();
      if (!live()) return;
      const revision = active?.panel === panel && active.revision;
      clear();
      active = {host, panel, summary, button, live};
      const read = reads.begin();
      summary.textContent = "保存版を照合中…";
      try {
        const data = await api("hc/pharmacy/prescriptions", {part: "source-comparison", patient: rx.patient_id,
          id: rx.prescription_id, version: rx.version, ...(revision && {revision})}, {signal: read.signal});
        if (!read.current()) return;
        if (!live()) return clear();
        const {positions, rows} = data;
        if (data.disabled !== false || data.patient_id !== rx.patient_id || data.prescription_id !== rx.prescription_id ||
            data.version !== rx.version || typeof data.revision !== "string" || !data.revision || revision && data.revision !== revision ||
            positions.length !== rx.lines.length || rows.length !== positions.length || data.row_count !== rows.length ||
            new Set(positions).size !== positions.length || positions.some((p, i) => !Number.isSafeInteger(p) || p < 1 ||
              rx.lines[i].position != null && rx.lines[i].position !== p)) throw new Error();
        const position = positions[ordinal - 1], matches = rows.filter(r => r.line_no === position), [item] = matches;
        if (matches.length !== 1 || item.drug_name !== saved.drug_name) throw new Error();
        active.revision = data.revision;
        const comparison = item.summary || (item.summary_status === "unchanged" ? "比較した項目は同じです" : "比較できません");
        summary.textContent = [comparison, rxUnlistedSummary(data)].filter(Boolean).join("　");
        if (!expand) return;
        const ref = item.return_ref;
        panel.replaceChildren(el("div", null, "rx-evidence-head", el("strong", saved.drug_name), close),
          ...rxSavedEvidence(item, data));
        if (rxShown(residual) && ref && ref.prescription_id === rx.prescription_id && ref.version === rx.version && ref.old_line === position)
          panel.append(el("button", "残薬調整へ", "text-button", {type: "button", onclick: () => back(residual)}));
        button.setAttribute("aria-controls", panel.id);
        button.setAttribute("aria-expanded", "true");
        host.append(panel);
        place();
        if (document.activeElement === button) {
          close.focus({preventScroll: true});
          panel.scrollIntoView?.({block: "start", inline: "nearest"});
        }
      } catch {
        if (!read.current()) return;
        if (!live()) return clear();
        active.revision = null;
        summary.textContent = "照合できません。処方の版を確認し、再度比較してください。";
      }
    }
    button.onclick = () => panel.parentNode ? back(button) : load(true);
    const refresh = () => {
      host.hidden = !allowed() || record() !== rx;
      button.setAttribute("aria-label", row.drugLabel + " " + saved.drug_name + "の保存版を比較");
      if (!host.hidden && !shown && rxShown(button)) load(false);
      shown = !host.hidden;
      check();
    };
    return {refresh, dispose: () => {
      if (active?.panel === panel) clear();
      host.remove();
    }};
  };
  return {record, bind, place, check, clear};
}
