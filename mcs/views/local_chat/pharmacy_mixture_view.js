"use strict";

// A line or RP instruction can describe the same mixture, but a shared name,
// a partial overlap or a wider RP never identifies its finished preparation.
function rxMixtureEntries(rows) {
  const entries = [];
  for (const {item, number, stale, positions} of rows[0].instructions) {
    if (stale || item.status !== "confirmed" || item._needsReconfirm || !item.value ||
        !["mixing", "topical_mix", "powder_liquid_mix"].includes(item.kind) ||
        item.value.mix_scope === "single_agent") continue;
    const scope = item.targets[0].scope;
    if (!["mix", "line", "rp"].includes(scope) || positions.size !== rows.length ||
        !rows.every(row => positions.has(row.position))) continue;
    // A topical instruction for an RP may describe just one drug on that RP.
    const {components} = item.value;
    const parts = new Map((components || []).map(part => [part.line_no, part]));
    if (scope !== "mix" && components && parts.size !== rows.length) continue;
    entries.push({item, number, parts});
  }
  return entries;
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
  const text = part && rxInstructionComponent(part, item.value);
  const detail = el("span", null, "rx-mix-detail");
  if (jump) {
    const missing = item.kind === "powder_liquid_mix" ? "product_quantity_amount" : "quantity_amount";
    const ref = {number, component: row, field: field || missing};
    const action = el("button", label + "を直す", "text-button rx-mix-component", {
      type: "button", onclick: () => jump(ref),
      "aria-label": `${label}を直す　混合${row.mix.mix_no}　${row.position}行目　${row.line.drug_name}`,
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
    ratio_text && ratio_text !== mix.ratio_text && "指示の比率 " + ratio_text);
}

function rxMixtureFinish(value) {
  const {containers, packets} = value;
  const lines = rxInstructionMixture({...value, method: null, mix_scope: null});
  if (packets?.count) lines.push("分包数 " + packets.count + "包");
  if (containers && !containers.per_container) lines.push("容器ごとの量は未入力です。");
  if (packets && !packets.per_packet) lines.push("1包の量は未入力です。");
  if (value.note) lines.push("補足 " + value.note);
  return lines.filter(Boolean).join("\n");
}

function rxViewMixture(block, mix, model, jump) {
  const members = model.index.byMix.get(mix);
  if (!members || mix.change) return;
  const {rows, originalRps} = members;
  const heading = block.querySelector("h4"), nodes = block.querySelectorAll(".rx-pack-member");
  if (rows.length !== nodes.length || !Number.isInteger(rows[0].rp) || rows[0].rp < 1) {
    block.append(el("p", "混合する薬と剤を原本で確認してください。", "hc-caution"));
    return;
  }
  const shared = originalRps.size === 1 && rows.every(row => row.original?.rp);
  if (shared) heading.append(el("span", "元の剤" + rows[0].original.rp));
  rows.forEach(({original, position}, i) => {
    if (!original) return;
    const origin = rxInstructionLine(!shared && original.rp && "元の剤" + original.rp,
      original.position !== position && "元の" + original.position + "行目");
    if (origin) nodes[i].querySelector(".rx-view-caption").prepend(el("small", origin));
  });

  const entries = rxMixtureEntries(rows);
  for (const entry of entries) {
    const {item, number, parts} = entry, {components} = item.value;
    const described = components != null || item.kind !== "mixing";
    const duplicate = components && parts.size !== components.length;
    const incomplete = described && (duplicate || rows.some(row => !rxMixtureField(parts.get(row.position))));
    const title = "追加指示" + number;
    const link = jump ? el("button", title, "text-button", {type: "button", onclick: () => jump({number})})
      : el("strong", title + "　");
    const finish = incomplete ? "構成薬と処方行の対応を原本で確認してください。" : rxMixtureFinish(item.value);
    if (!finish) heading.append(link);
    if (!incomplete) {
      const description = rxInstructionLine(finish && entries.length > 1 && title, rxMixtureScope(item, mix));
      if (description) heading.append(el("span", description, "rx-mix-scope"));
    }
    if (described && !duplicate) rows.forEach((row, i) => {
      const cell = nodes[i].querySelector(".rx-view-caption");
      cell.append(rxMixtureComponent(row, parts.get(row.position), entry, jump, entries.length > 1));
    });
    if (finish) block.append(el("div", null, "hc-note rx-mix-finish", link,
      el("span", finish, incomplete ? "hc-caution" : "")));
  }
}
