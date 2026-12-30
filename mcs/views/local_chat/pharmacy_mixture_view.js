"use strict";

function rxMixtureCandidate(model, entry) {
  if (!entry || entry.stale || entry.positions.size < 2) return;
  const {item, number, positions} = entry, scope = item.targets[0].scope;
  if (item.status !== "confirmed" || item._needsReconfirm || !item.value || item.value.mix_scope === "single_agent" ||
      !["mixing", "topical_mix", "powder_liquid_mix"].includes(item.kind) || !["mix", "line", "rp"].includes(scope)) return;
  const rows = model.rows.filter(row => positions.has(row.position));
  const {rp, mix: first} = rows[0];
  if (!Number.isInteger(rp) || rp < 1 || rows.some(row => row.rp !== rp)) return;
  const {components} = item.value;
  const parts = new Map((components || []).map(part => [part.line_no, part]));
  const duplicate = components && parts.size !== components.length;
  if (scope !== "mix" && duplicate) return;
  // A line or RP target may include unrelated drugs. Compare only the named
  // components, excluding separate packets, before deciding what can be grouped.
  const members = scope !== "mix" && components ? rows.filter(row => parts.has(row.position)) : rows;
  if (members.length < 2) return;
  const mixed = new Set(members.filter(row => parts.get(row.position)?.separate_pack !== true));
  const candidate = {item, number, label: "追加指示" + number, mixed};
  if (members.length !== rows.length) return candidate;

  const mix = first && model.index.byMix.get(first)?.rows.length === rows.length && rows.every(row => row.mix === first)
    ? first : null;
  const groupable = !!mix || !!components && rows.every(row => row.line.mix_no == null && !row.line.pendingMixRelease);
  const described = components != null || item.kind !== "mixing";
  const incomplete = described && (duplicate || rows.some(row => !rxMixtureField(parts.get(row.position))));
  return {...candidate, rows, mix, groupable, parts, incomplete, editable: described && !duplicate};
}

// Compare before grouping: line and RP instructions can outlive a numbered
// mixture being released. They still constrain other instructions in the draft.
function rxMixtureEntries(model) {
  const candidates = model.instructions.map(instruction => rxMixtureCandidate(model, instruction)).filter(Boolean);
  const covered = new Set(candidates.map(entry => entry.mix));
  for (const [mix, {rows}] of model.index.byMix) {
    // A numbered mixture can stand on its own, without an additional instruction.
    if (!covered.has(mix)) candidates.push({label: rows[0].mixLabel, item: mix, mixed: new Set(rows)});
  }
  const active = new Map(), conflicts = [];
  const overlaps = (a, b) => {
    // Keep separate packets in the details, but only compare mixtures of at least two drugs each.
    if (a === b || a.mixed.size < 2 || b.mixed.size < 2) return false;
    if (!rxPeriodsOverlap(a.item, b.item) || !rxPrepTimingsOverlap(a.item, b.item)) return false;
    let shared = 0;
    for (const row of a.mixed) if (b.mixed.has(row)) shared++;
    return shared > 0 && (shared !== a.mixed.size || shared !== b.mixed.size);
  };
  for (const entry of candidates) {
    if (candidates.some(other => overlaps(entry, other))) conflicts.push(entry.label);
    else if (entry.groupable) active.set(entry.number, entry);
  }
  return {active, conflicts};
}

function rxMixtureGroups(model, active) {
  const numbered = new Map(), separate = [];
  for (const mix of model.mixes) {
    if (!mix.change) numbered.set(mix, {mix, rows: model.index.byMix.get(mix)?.rows || [], entries: []});
  }
  for (const entry of active.values()) {
    if (entry.mix) numbered.get(entry.mix).entries.push(entry);
    else separate.push({rows: entry.rows, entries: [entry]});
  }
  return [...numbered.values(), ...separate];
}

function rxMixtureField(part) {
  if (part?.product_quantity) return "product_quantity_amount";
  if (part?.ingredient_quantity) return "ingredient_quantity_amount";
  if (part?.quantity) return "quantity_amount";
  if (part?.ratio) return "ratio";
  if (part?.tube_size) return "tube_size_amount";
}

function rxMixtureComponent(row, part, entry, jump, multiple) {
  const {item, number} = entry;
  const field = rxMixtureField(part);
  const label = (multiple ? "追加指示" + number + "の" : "") + "原料";
  const text = part && rxInstructionComponentFields(part, item.value).join(" ");
  const detail = el("span", null, "rx-mix-detail");
  if (jump) {
    const missing = item.kind === "powder_liquid_mix" ? "product_quantity_amount" : "quantity_amount";
    const ref = {number, component: row, field: field || missing};
    const action = el("button", label + "を直す", "text-button rx-mix-component", {
      type: "button", onclick: () => jump(ref),
      "aria-label": `${label}を直す　${row.mixLabel || "追加指示" + number}　${row.position}行目　${row.line.drug_name}`,
    });
    action.rxSource = row.source;
    action.rxInstructionNumber = number;
    detail.append(action);
  } else detail.append(el("strong", label + "　"));
  if (text) detail.append(el("span", text));
  if (!field) detail.append(el("span", "原料の量は未入力です。", "hc-caution"));
  return detail;
}

function rxMixtureScope(item, mix) {
  const {method, mix_scope, ratio_text, dosage_form, site} = item.value;
  const side = {left: "左", right: "右", bilateral: "両側", unspecified: "左右指定なし"}[site?.laterality];
  const form = {powder: "散剤", granule: "顆粒", dry_syrup: "ドライシロップ", liquid: "液剤"}[dosage_form];
  return rxInstructionLine(rxTimings(item.timings),
    item.starts_on && "適用開始 " + item.starts_on, item.ends_on && "適用終了 " + item.ends_on, form,
    site?.location && "部位 " + site.location + (side ? "（" + side + "）" : ""),
    ...rxInstructionMixture({method, mix_scope}),
    ratio_text && ratio_text !== mix?.ratio_text && "指示の比率 " + ratio_text);
}

function rxMixtureFinish(value) {
  const {containers, packets} = value;
  const lines = rxInstructionMixture({...value, method: null, mix_scope: null});
  if (packets?.count) lines.push("分包数 " + packets.count + "包");
  if (containers && !containers.per_container && value.finish_quantity?.meaning !== "container") lines.push("容器ごとの量は未入力です。");
  if (packets && !packets.per_packet) lines.push("1包の量は未入力です。");
  if (value.note) lines.push("補足 " + value.note);
  return lines.filter(Boolean).join("\n");
}

function rxViewMixture(block, {mix, rows, entries}, jump) {
  if (!rows.length) return;
  const heading = block.querySelector("h4"), nodes = block.querySelectorAll(".rx-pack-member");
  if (rows.length !== nodes.length || !Number.isInteger(rows[0].rp) || rows[0].rp < 1) {
    block.append(el("p", "混合する薬と剤を原本で確認してください。", "hc-caution"));
    return;
  }
  const shared = rows[0].original?.rp && rows.every(row => row.original?.rp === rows[0].original.rp);
  if (shared) heading.append(el("span", "元の剤" + rows[0].original.rp));
  rows.forEach(({original, position}, i) => {
    if (!original) return;
    const origin = rxInstructionLine(!shared && original.rp && "元の剤" + original.rp,
      original.position !== position && "元の" + original.position + "行目");
    if (origin) nodes[i].querySelector(".rx-view-caption").prepend(el("small", origin));
  });

  for (const entry of entries) {
    const {item, number, parts, incomplete, editable} = entry;
    const title = "追加指示" + number;
    // Without a mixture number the heading itself opens the instruction.
    const link = !mix ? null : jump ? el("button", title, "text-button", {type: "button", onclick: () => jump({number})})
      : el("strong", title + "　");
    const finish = incomplete ? "構成薬と処方行の対応を原本で確認してください。" : rxMixtureFinish(item.value);
    if (!finish && link) heading.append(link);
    if (!incomplete) {
      const description = rxInstructionLine(finish && entries.length > 1 && title, rxMixtureScope(item, mix));
      if (description) heading.append(el("span", description, "rx-mix-scope"));
    }
    if (editable) rows.forEach((row, i) => {
      const cell = nodes[i].querySelector(".rx-view-caption");
      cell.append(rxMixtureComponent(row, parts.get(row.position), entry, jump, entries.length > 1));
    });
    if (finish) block.append(el("div", null, "hc-note rx-mix-finish", link,
      el("span", finish, incomplete ? "hc-caution" : "")));
  }
}
