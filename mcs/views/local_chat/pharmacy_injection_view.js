"use strict";

function rxInjectionLine(line) {
  return line.direction ? line.direction.form === "5" : line.line_kind === "injection";
}

function rxInjectionFacts(fields, strong = "") {
  return el("div", null, "rx-injection-facts", strong ? el("strong", strong) : null,
    ...fields.filter(Boolean).map(text => el("span", text)));
}

// Compare only explicitly recorded mL, as in _check_injection_volume. Keep the
// exact subtotal private: neither a missing withdrawal nor a target is an addend.
function rxInjectionVolumeProblem(v) {
  const {components, diluent, total_volume: total, prep_mode: mode} = v;
  const expected = {dilute_add: "added", dilute_to_volume: "q_s_to_total"}[mode];
  if (diluent && (!["added", "q_s_to_total"].includes(diluent.mode) || expected && diluent.mode !== expected)) {
    return "調製方法と希釈液の加え方を確認してください。";
  }
  const target = diluent?.mode === "q_s_to_total" && diluent.volume;
  const parts = components.map(c => c.withdraw_volume);
  if (diluent && !target) parts.push(diluent.volume);
  const valid = (q, spans) => q?.basis === "product" && q.unit === "mL" && spans.includes(q.meaning) &&
    typeof q.amount === "string" && rxDoseRatio(q.amount)[0] !== null;
  if (total && !valid(total, ["preparation", "container"]) || diluent && !diluent.volume ||
      [...parts, target].some(q => q && !valid(q, ["preparation", "single"]))) {
    return "液量の数値・単位・基準を確認してください。";
  }
  const compare = ([n, d], q) => {
    const [amount, divisor] = rxDoseRatio(q.amount);
    return n * divisor - amount * d;
  };
  if (target && total && target.meaning === total.meaning && compare(rxDoseRatio(target.amount), total) !== 0n) {
    return "指定の全量と仕上がり液量が合いません。";
  }
  const known = parts.filter(Boolean).reduce(([n, d], q) => {
    const [amount, divisor] = rxDoseRatio(q.amount);
    return [n * divisor + amount * d, d * divisor];
  }, [0n, 1n]);
  if (target && compare(known, target) > 0n) return "記載のある液量だけで指定の全量を超えています。";
  if (total && compare(known, total) > 0n) return "記載のある液量だけで仕上がり液量を超えています。";
  if (parts.some(q => !q)) return "採取量に未記載の薬があり、液量の合計を確認できません。";
  const solvent = components.some(c => c.role === "diluent");
  const exact = diluent || mode === "dilute_add" && solvent || ["admixture", "single_fill"].includes(mode);
  if (total && !target && exact && compare(known, total) !== 0n) {
    return diluent ? "採取量と追加した希釈液の合計が仕上がり液量と合いません。" : "採取量の合計が仕上がり液量と合いません。";
  }
  if (expected && !diluent && !solvent) return "希釈液の指示を確認してください。";
  return "";
}

function rxInjectionSupplyProblem(supply) {
  const {count, per_unit: per, total_quantity: total} = supply || {};
  if (!per || per.meaning !== "container" || !total) return "";
  const [each, divisor] = rxDoseRatio(String(per.amount)), [sum, denominator] = rxDoseRatio(String(total.amount));
  if (per.unit !== total.unit || per.basis !== total.basis || !Number.isSafeInteger(count) || !each || !sum ||
      each * BigInt(count) * denominator !== sum * divisor) return "交付数・1容器分の内容量と交付総量が合いません。";
  return "";
}

// A route applies to the same explicit Rp, only for overlapping periods and times.
// Keep every instruction separate, including different techniques on the same drug.
function rxInjectionRouteProblem(model, entry, targets, overlaps) {
  const {item} = entry, {route, technique} = item.value;
  if (!RX_ROUTES[route] || !RX_INJECTION_TECHNIQUES[technique]) return "投与経路・手技を確認してください。";
  for (const {line} of targets) {
    if (line.route && line.route !== route) return "処方行と追加指示の投与経路が異なります。";
    const dir = line.direction, master = line.direction_master || model.rx.direction_masters?.[dir?.code];
    if (route !== "other" && dir?.edition === RX_EP_EDITION && dir.code && dir.code !== RX_EP_DUMMY &&
        master?.code === dir.code && master.name === line.usage &&
        (master.forbidden_routes?.includes(route) || master.routes?.length && !master.routes.includes(route))) {
      return "用法と追加指示の投与経路が異なります。";
    }
  }
  const rps = new Set(targets.map(row => row.line.rp_no).filter(Boolean));
  const conflict = model.instructions.some(other => {
    const b = other.item;
    if (other === entry || other.stale || b.status !== "confirmed" ||
        !["injection", "continuous_infusion", "narcotic_pca"].includes(b.kind) || !overlaps(item, b) ||
        item.timings?.length && b.timings?.length && !item.timings.some(t => b.timings.includes(t))) return false;
    return (route !== b.value?.route || b.kind === "injection" && technique !== b.value?.technique) &&
      [...other.keys].some(key => entry.keys.has(key) || rps.has(model.index.byKey.get(key)?.line.rp_no));
  });
  return conflict ? "同じ剤で投与経路または手技が異なります。" : "";
}

function rxInjectionDose(body, model, entry, targets, overlaps) {
  const v = entry.item.value, {route, technique, delivery, dose} = rxInjectionParts(v);
  const legacy = v.dispensed_units?.per_unit;
  if (delivery.length) {
    const supplied = rxInjectionFacts(delivery);
    if (legacy && legacy.meaning !== "container") supplied.classList.add("hc-caution");
    body.append(supplied);
  }
  body.append(rxInjectionFacts([route && "経路 " + route, technique && "手技 " + technique], dose || "投与量の記載なし"));
  const use = rxInjectionUseFields(v);
  if (use.length) body.append(rxInjectionFacts(use));
  for (const issue of [rxInjectionSupplyProblem(v.dispensed_units), rxInjectionRouteProblem(model, entry, targets, overlaps)]) {
    if (issue) body.append(el("p", "要確認　" + issue, "hc-caution"));
  }
}

function rxInjectionMix(body, entry, targets, drug) {
  const {item, number} = entry, v = item.value, components = v.components || [], diluent = v.diluent;
  const container = RX_INJECTION_CONTAINERS[v.container];
  const unit = v.container === "other" ? "個（その他の容器）" : container || "個";
  body.append(rxInjectionFacts([v.bags ? "調製数 " + v.bags + unit : "調製数を要確認",
    v.total_volume ? "仕上がり " + rxInstructionDose(v.total_volume) : "仕上がり液量の記載なし"], rxInjectionModeLabel(v.prep_mode)));
  const members = new Map(targets.map(row => [row.position, row]));
  const numbers = components.map(c => c.line_no);
  if (diluent?.line_no != null) numbers.push(diluent.line_no);
  const duplicate = new Set(numbers).size !== numbers.length;
  if (!components.length || v.prep_mode === "single_fill" && components.length !== 1 ||
      v.prep_mode === "admixture" && components.length < 2 ||
      item.targets[0].scope === "mix" && numbers.length !== targets.length ||
      components.some(c => !["active", "base_solution", "additive", "diluent"].includes(c.role))) {
    body.append(el("p", "要確認　構成薬の数と役割を確認してください。", "hc-caution"));
  }
  const issue = duplicate ? "構成薬・希釈液に同じ処方行が重複しています。" : rxInjectionVolumeProblem({...v, components});
  if (issue) body.append(el("p", "要確認　" + issue, "hc-caution"));
  if (diluent) {
    const name = members.get(diluent.line_no)?.line.drug_name;
    body.append(rxInjectionFacts(rxInstructionAdditionFields("希釈液", diluent, name)));
  }
  if (!components.length) return;
  const detail = el("details", null, "rx-injection-parts",
    el("summary", "構成薬と採取量（追加指示" + number + "）"));
  bindDisclosureEscape(detail);
  for (const part of components) {
    const q = part.ingredient_amount;
    if (q && !RX_INJECTION_INGREDIENT_UNITS.includes(q.unit)) {
      body.append(el("p", `要確認　${part.line_no}行目の成分量（${rxRecordedQuantity(q.amount, q.unit)}）の単位を原本で確認してください。`, "hc-caution"));
    }
    detail.append(el("div", null, "rx-injection-part", drug(members.get(part.line_no)),
      rxInjectionFacts(rxInstructionComponentFields(part, v))));
  }
  if (diluent?.line_no) detail.append(el("div", null, "rx-injection-part", drug(members.get(diluent.line_no)),
    el("span", "希釈液の指定行")));
  if (v.prep_mode === "reconstitute_partial") body.append(el("p",
    "溶解前の規格と溶解後の全量・採取量は原本で確認してください。", "hc-quiet"));
  body.append(detail);
}

function rxInjectionStatus(item) {
  if (item.status === "confirmed") return item.value ? "" : "指示の内容を確認できません。";
  return RX_IX_STATES[item.status] || "状態不明（要確認）";
}

function rxInjectionNotice(related, state, lostTarget, pending) {
  if (related.length) {
    const notices = el("span");
    for (const [index, {number, item}] of related.entries()) {
      if (index) notices.append("　");
      const check = rxInstructionConfirmation(item);
      const rate = item.status === "confirmed" && (item.value?.rate || item.value?.basal_rate);
      const warning = rxInstructionLine(check && check.status !== "confirmed" && rxInstructionConfirmationLabel(check, true),
        rxRateNeedsWeight(rate) && "体重未記載・流量比較不可");
      const status = rxInjectionStatus(item) || warning;
      const message = !status && !item._needsReconfirm ? "追加指示" + number + "で投与方法を確認" :
        rxInstructionLine(`追加指示${number}（${RX_IX_KINDS[item.kind].split("（")[0]}）`, status,
          item._needsReconfirm && "原本で再確認してください。");
      notices.append(warning ? el("span", message, "hc-caution") : message);
    }
    return notices;
  }
  if (pending) return el("span", "追加指示を確認できません。");
  if (["unreadable", "unavailable"].includes(state) || lostTarget) return el("span", "追加指示を確認できません。原本を確認してください。");
  if (state === "cleared") return el("span", "追加指示を解除済みです。");
  return el("span", "注射の追加指示に投与量の記載なし");
}

// Each group belongs to one projection entry, never to a drug name, a prep mode
// or a common time. The caller owns all navigation and its scope/version guard.
function rxInjectionView(model, rows, {drug, caption, instruction, overlaps}) {
  const section = el("section", null, "rx-pack-set rx-injections", el("h4", "注射薬の交付と投与"),
    el("p", "受領数、使用済み・未開封の本数、手持ちの量は、処方だけでは確認できません。", "hc-quiet"));
  const shown = new Set(), keys = new Set(rows.map(row => row.key));
  const isOrder = ({item}) => item.kind === "injection" || item.kind === "injection_mix";
  const isRelated = entry => isOrder(entry) || rxIsInfusion(entry.item);
  // A course or PCA change keeps the affected RP known, but grants no link to the
  // old dose. A lost target cannot safely narrow the warning for unlinked drugs.
  const pendingRps = new Map();
  let lostTarget = false;
  for (const entry of model.instructions) {
    if (!entry.stale || !isRelated(entry)) continue;
    if (entry.stale === "target") {lostTarget = true; continue;}
    const {positions} = rxTargetLines(entry.item.targets || [], model.rx);
    if (!positions.size) lostTarget = true;
    const kind = RX_IX_KINDS[entry.item.kind].split("（")[0];
    for (const n of positions) {
      const rp = model.rows[n - 1]?.rp;
      if (!rp) {lostTarget = true; continue;}
      if (!pendingRps.has(rp)) pendingRps.set(rp, new Set());
      pendingRps.get(rp).add(`追加指示${entry.number}（${kind}）`);
    }
  }
  // An unknown or omitted instruction can cover the entire prescription. Keep
  // it in the common list if narrowing it to the injected drugs would lose rows.
  const dedicated = new Set(model.instructions.filter(entry =>
    isOrder(entry) && !entry.stale && [...entry.keys].every(key => keys.has(key))));
  const notice = (row, related) => rxInjectionNotice(related, model.index.state, lostTarget, pendingRps.has(row.rp));
  const source = (row, extra) => el("div", null, "rx-injection-source", drug(row), caption(row),
    pendingRps.has(row.rp) ? el("div", `この剤の${[...pendingRps.get(row.rp)].join("、")}を原本で再確認してください。`, "hc-caution") : null,
    extra ? el("div", "構成薬・希釈液の指定なし", "hc-quiet") : null,
    row.line.comment ? el("div", "コメント　" + row.line.comment, "hc-note") : null);
  for (const row of rows) {
    const entries = row.instructions.filter(entry => dedicated.has(entry));
    if (!entries.length) {
      section.append(el("div", null, "rx-pack-member", source(row), notice(row, row.instructions.filter(isRelated))));
    }
    for (const entry of entries) {
      if (shown.has(entry)) continue;
      shown.add(entry);
      const {item, number} = entry, targets = [...entry.keys].map(key => model.index.byKey.get(key)).sort((a, b) => a.position - b.position);
      const where = rxTargetLines(item.targets, model.rx).labels.join("・");
      const body = el("div", null, "rx-injection-order", el("div", null, "rx-injection-heading", instruction(number),
        el("span", rxInstructionLine(where, rxTimings(item.timings), item.starts_on && "適用開始 " + item.starts_on,
          item.ends_on && "適用終了 " + item.ends_on))));
      if (item._needsReconfirm) body.append(el("p", "前回Do再確認要", "hc-caution"));
      const state = rxInjectionStatus(item);
      if (state) {
        body.append(el("span", rxInstructionLine(RX_IX_KINDS[item.kind].split("（")[0], state),
          ["none", "not_applicable", "omitted"].includes(item.status) ? "" : "hc-caution"));
      } else {
        if (item.kind === "injection") rxInjectionDose(body, model, entry, targets, overlaps);
        else rxInjectionMix(body, entry, targets, drug);
        if (item.value.note) body.append(el("div", "補足　" + item.value.note, "hc-note"));
      }
      const origin = rxInstructionOrigin(item);
      if (origin) body.append(el("span", origin, "hc-quiet"));
      const parts = item.status === "confirmed" && item.kind === "injection_mix" && item.value?.components;
      const sources = targets.map(target => {
        const extra = parts && item.value.diluent?.line_no !== target.position && !parts.some(c => c.line_no === target.position);
        const node = source(target, extra);
        const infusions = target.instructions.filter(({item}) => rxIsInfusion(item));
        if (infusions.length) node.append(notice(target, infusions));
        return node;
      });
      section.append(el("div", null, "rx-pack-member", el("div", null, "", ...sources), body));
    }
  }
  return {section, shown};
}
