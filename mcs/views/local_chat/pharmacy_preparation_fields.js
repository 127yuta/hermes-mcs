"use strict";

// The quantity contract is shared by schedules and preparation instructions.
// Keep numbers as exact strings. A fixed dimension is shown in the label and
// is emitted only with an explicitly entered amount.
function rxPreparationFields({area, kind, value, scope, selected, canOmitComponent, isOriginal,
  startsOn, endsOn, selectedTimings, resetInfusion, warn, patterns, weekdays, confirm, bindPrnMinutes}) {
  const units = "錠 カプセル 包 枚 個 本 袋 mg g μg mL 単位";
  const basis = {product: "製剤量", ingredient: "原薬量", potency: "力価"};
  const meaning = {single: "1回量", day: "1日量", total: "全量", preparation: "1調製分", container: "1容器分"};
  const methods = {compound: "調剤時に混合", at_use: "用時混合"};
  const addition = {added: "指定量を加える", q_s_to_total: "指定の全量にする"};
  const omit = {};
  let checking = false;
  const reject = (message, input) => {
    const detail = input?.closest("details");
    if (!checking && detail) detail.open = true;
    if (!checking) warn(message, input);
    throw omit;
  };
  const choose = (name, labels, initial) => rxSelect(name, {"": "選択", ...labels}, String(initial ?? ""));
  const entries = (keys, labels = {}) => Object.fromEntries(keys.split(" ").map(k => [k, labels[k] || k]));
  const exact = (input, label, fraction = true) => {
    const amount = rxReviewedAmount(input.value.trim());
    if ((fraction ? rxDoseRatio(amount)[0] : rxDoseUnits(amount)) !== null) return amount;
    reject(label + "は正の数で入力してください。小数は先頭の0を省略せずに入力してください。", input);
  };
  const readInteger = (input, label, max) => {
    const n = input.value.trim().normalize("NFKC");
    if (!/^\d+$/.test(n) || Number(n) < 1 || Number(n) > max) reject(label + "は1～" + max + "の整数で入力してください。", input);
    return Number(n);
  };
  function section(parent, title, prefix, source = {}, optional = false) {
    const block = el("fieldset", null, "rx-detail-group", el("legend", title));
    const root = optional ? el("details", null, "", {open: Boolean(Object.keys(source).length)},
      el("summary", title), block) : block;
    if (optional) block.querySelector("legend").className = "sr-only";
    parent.append(root);
    const readers = new Map(), inputs = {}, drafts = new Map();
    function add(key, label, input, convert = node => node.value.trim()) {
      inputs[key] = input;
      block.append(rxLabeled(label, input));
      readers.set(key, () => {
        if (input.validity?.badInput) reject(label + "を最後まで入力してください。", input);
        return input.value.trim() ? convert(input) : undefined;
      });
      return input;
    }
    const text = (key, label, maxLength = 80, type = "text") => add(key, label,
      el("input", null, "", {name: prefix + key, type, maxLength, value: String(source[key] ?? ""), autocomplete: "off"}));
    const integer = (key, label, max = 999) => add(key, label,
      el("input", null, "", {name: prefix + key, type: "text", inputMode: "numeric", value: String(source[key] ?? "")}),
      input => readInteger(input, label, max));
    const decimal = (key, label, fraction = true) => add(key, label,
      el("input", null, "", {name: prefix + key, type: "text", value: source[key] ?? ""}), input => exact(input, label, fraction));
    const pick = (key, label, labels) => add(key, label, choose(prefix + key, labels, source[key]));
    const flag = (key, label) => {
      const input = choose(prefix + key, {true: "あり", false: "なし"}, source[key]);
      const checked = () => input.value === "true";
      drafts.set(key, checked);
      return add(key, label, input, checked);
    };
    const required = (obj, key, label) => {
      if (obj[key] == null) reject(label + "を指定してください。", inputs[key]);
    };
    const quantity = (key, label, allowed = units, bases = "product ingredient potency",
      meanings = "single day total preparation", fraction = true) => {
      const original = source[key] || {}, name = prefix + key + "_";
      const amount = el("input", null, "", {name: name + "amount", type: "text", value: original.amount ?? ""});
      inputs[key] = amount;
      const fields = el("fieldset", null, "rx-detail-group", el("legend", label), rxLabeled("数量", amount));
      const options = {}, fixed = {};
      const dimension = (field, title, list) => {
        const keys = Object.keys(list);
        if (keys.length === 1) {
          fixed[field] = keys[0];
          fields.append(el("span", list[keys[0]]));
          return () => keys[0];
        }
        const select = choose(name + field, list, original[field]);
        options[field] = select;
        fields.append(rxLabeled(title, select));
        return () => select.value || reject(label + "の" + title + "を選んでください。", select);
      };
      const unit = dimension("unit", "単位", entries(allowed, {hour: "時間", day: "日", minute: "分"}));
      const base = bases && dimension("basis", "量の基準", entries(bases, basis));
      const span = meanings && dimension("meaning", "どの量か", entries(meanings, meaning));
      block.append(fields);
      drafts.set(key, () => {
        const q = {...fixed, amount: amount.value.trim()};
        for (const [field, input] of Object.entries(options)) q[field] = input.value;
        return q;
      });
      readers.set(key, () => {
        if (!amount.value.trim() && !Object.values(options).some(input => input.value)) return;
        const q = {amount: exact(amount, label, fraction), unit: unit()};
        if (base) q.basis = base();
        if (span) q.meaning = span();
        return q;
      });
      return options;
    };
    const read = () => {
      const result = {};
      for (const [key, getter] of readers) {
        const field = getter();
        if (field !== undefined) result[key] = field;
      }
      return result;
    };
    // Show the current text, even mid-edit. Reading for submission validates
    // and may focus an incomplete field, which must never happen in a label.
    const draft = () => {
      const out = {};
      for (const [key, input] of Object.entries(inputs)) {
        if (input.value.trim()) out[key] = drafts.get(key)?.() ?? input.value.trim();
      }
      return out;
    };
    return {root, block, text, integer, pick, flag, decimal, quantity, required, read, draft, inputs};
  }
  const optional = (obj, key, group, required = {}) => {
    const data = group.read();
    if (!Object.keys(data).length) return;
    for (const [name, title] of Object.entries(required)) group.required(data, name, title);
    obj[key] = data;
  };
  let update = () => {}, componentText;
  const common = (title, prefix) => section(area, title, prefix, value);
  const checkInjectionRoute = (main, out) => {
    if (kind !== "injection_mix") main.required(out, "route", "投与経路");
    // A previously inconsistent route must remain editable. Validate all current targets on apply.
    if (checking) return;
    for (const {rp, number} of selected()) {
      const line = rp.values();
      if (line.line_kind !== "injection") reject(number + "行目は注射ではありません。対象に注射の薬を選んでください。", scope);
      if (out.route && line.route && line.route !== out.route) {
        reject(number + "行目の処方と追加指示の投与経路が異なります。原本を確認してください。", main.inputs.route);
      }
    }
  };
  function injection() {
    const main = common("投与方法", "ix_inj_");
    main.pick("route", "投与経路", RX_ROUTES);
    main.pick("technique", "手技", RX_INJECTION_TECHNIQUES);
    main.pick("device", "器具", {pen: "ペン", cartridge: "カートリッジ", vial: "バイアル", ampoule: "アンプル",
      syringe: "シリンジ", bag: "バッグ", pump: "ポンプ", other: "その他"});
    main.pick("administrator", "投与者", {patient: "本人", family: "家族", nurse: "看護師", physician: "医師", unknown: "不明"});
    main.text("site", "注射部位");
    const supply = section(area, "交付する製品", "ix_inj_supply_", value.dispensed_units);
    supply.integer("count", "交付数");
    supply.pick("unit", "交付単位", entries("本 筒 袋 バッグ シリンジ アンプル バイアル ペン カートリッジ 個"));
    const legacy = value.dispensed_units?.per_unit?.meaning === "total";
    if (legacy) supply.block.append(el("p", "要確認：旧記録の内容量は「全量」です。原本で1容器分と交付総量を確認してください。", "hc-caution"));
    const perFields = supply.quantity("per_unit", "製品1本などの内容量", "mL mg μg g 単位", undefined,
      legacy ? "container total" : "container");
    supply.quantity("total_quantity", "交付総量", "mL mg μg g 単位", undefined, "total");
    function checkSupply({count, per_unit: per, total_quantity: total}) {
      if (!per) return;
      if (per.meaning !== "container") {
        reject("原本どおりの1容器分を指定してください。交付総量だけを記録する場合は、内容量の各欄を空にしてください。", perFields.meaning);
      }
      if (!total) return;
      if (per.unit !== total.unit || per.basis !== total.basis) {
        reject("内容量と交付総量の単位・量の基準をそろえてください。", supply.inputs.total_quantity);
      }
      const [each, divisor] = rxDoseRatio(per.amount), [sum, denominator] = rxDoseRatio(total.amount);
      if (each * BigInt(count) * denominator !== sum * divisor) {
        reject("1容器分の内容量と交付数から求めた量が交付総量と合いません。原本を確認してください。", supply.inputs.total_quantity);
      }
    }
    const use = common("使用する量", "ix_inj_");
    use.quantity("dose", "投与量", "単位 mL mg μg g 本 筒 アンプル バイアル", undefined, "single day");
    use.quantity("concentration", "濃度", "mg/mL μg/mL 単位/mL g/mL % mEq/mL", null, null, false);
    const interval = section(area, "投与の間隔", "ix_inj_interval_", value.interval);
    interval.pick("pattern", "間隔", {once: "1回のみ", daily: "毎日", every_n_hours: "時間ごと", every_n_days: "日ごと",
      weekly: "毎週", prn: "必要時", continuous: "持続"});
    interval.integer("every", "何時間・何日ごとか", 365);
    interval.integer("times_per_day", "1日の回数", 24);
    interval.text("condition", "投与の条件", 120);
    use.text("note", "補足", 200);
    return () => {
      const out = {...main.read(), ...use.read()};
      checkInjectionRoute(main, out);
      main.required(out, "technique", "手技");
      optional(out, "dispensed_units", supply, {count: "交付数", unit: "交付単位"});
      if (out.dispensed_units && !checking) checkSupply(out.dispensed_units);
      optional(out, "interval", interval, {pattern: "投与の間隔"});
      if (out.interval) {
        const pattern = out.interval.pattern;
        if (["every_n_hours", "every_n_days"].includes(pattern)) interval.required(out.interval, "every", "間隔の数値");
        else if (out.interval.every) reject("時間ごと・日ごとの場合だけ間隔の数値を入力してください。", interval.inputs.every);
        if (["once", "continuous"].includes(pattern) && out.interval.times_per_day) reject("1日の回数と投与の間隔を確認してください。", interval.inputs.times_per_day);
      }
      if (["continuous_iv", "continuous_sc"].includes(out.route) &&
          (out.technique !== "continuous" || (out.interval && out.interval.pattern !== "continuous")) ||
          out.route === "peripheral_iv_drip" && !["drip", "intermittent", "continuous"].includes(out.technique) ||
          out.technique === "self_injection" && ["central_venous", "epidural"].includes(out.route)) {
        reject("投与経路と手技・間隔が一致しません。原本を確認してください。", main.inputs.technique);
      }
      return out;
    };
  }

  function mixture() {
    const injection = kind === "injection_mix", topical = kind === "topical_mix", mixing = kind === "mixing";
    const main = common(injection ? "調製単位" : "混合方法", injection ? "ix_imix_" : topical ? "ix_top_" : mixing ? "ix_mix_" : "ix_pl_");
    if (injection) {
      main.pick("prep_mode", "調製方法", RX_INJECTION_MODES);
      main.pick("container", "容器", RX_INJECTION_CONTAINERS);
      main.integer("bags", "調製個数");
      main.quantity("total_volume", "仕上がり液量", "mL", "product", "preparation container");
    } else {
      main.pick("method", "混合方法", methods);
      if (topical || mixing) main.pick("finish_mode", "仕上がりの指定", {each_amount: "各製剤の量", total_amount: "全量",
        q_s_to_total: "全量まで加える", equal_ratio: "等量", as_needed: "適量"});
      else main.pick("dosage_form", "剤形", {powder: "散剤", granule: "顆粒", dry_syrup: "ドライシロップ", liquid: "液剤"});
    }
    if (mixing) {
      main.pick("mix_scope", "構成", {same_rp: "同じ剤の混合", explicit_split: "混合する薬を指定", single_agent: "単剤"});
      main.text("ratio_text", "原本の比率", 40);
      main.quantity("quantity", "調製量", units, undefined, "container preparation", false);
      main.quantity("finish_quantity", "仕上がり量", units, undefined, "preparation total container", false);
    }
    const list = el("div", null, "rx-ix-confirm");
    area.append(list);
    const extras = !mixing && section(area, injection ? "希釈液" : topical ? "基剤" : "賦形剤", "ix_extra_",
      injection ? value.diluent : topical ? value.base : value.excipient, true);
    if (extras) extras.text("name", injection ? "希釈液名" : topical ? "基剤名" : "賦形剤名");
    if (extras) extras.pick("mode", "加え方", addition);
    let updateDiluent, diluentLine;
    if (injection) {
      const volume = extras.quantity("volume", "希釈液量", "mL", "product", "preparation single");
      const line = extras.pick("line_no", "対象の薬から希釈液を選ぶ（任意）", {});
      line.parentNode.classList.add("rx-ix-diluent");
      const reason = el("p", "", "hc-caution", {role: "status", id: `rx-diluent-${++recordControlId}`});
      area.append(reason);
      line.setAttribute("aria-describedby", reason.id);
      // Row numbers are fixed for this editor. Keep each draft with its row,
      // including while a removed target is absent from the select.
      const drafts = new Map(), fields = [extras.inputs.name, extras.inputs.volume, volume.meaning];
      const originalLine = String(value.diluent?.line_no ?? "");
      diluentLine = originalLine;
      updateDiluent = rows => {
        const found = rows.find(row => String(row.number) === diluentLine);
        const missing = diluentLine && !found;
        const changed = found && drafts.size && diluentLine !== originalLine;
        line.replaceChildren(el("option", "選択", "", {value: ""}),
          ...rows.map(row => el("option", row.label, "", {value: String(row.number)})));
        line.value = found ? diluentLine : "";
        reason.hidden = !diluentLine;
        reason.className = missing || changed ? "hc-caution" : "hc-quiet";
        reason.textContent = missing ?
          `希釈液に指定した${diluentLine}行目が対象外です。対象に戻すか、別の希釈液を選んでください。` :
          found ? "希釈液　" + found.label + (changed ? "。希釈液名と量を原本で確認してください。" : "") : "";
        if (missing) extras.root.open = true;
      };
      line.onchange = () => {
        if (line.value === diluentLine) return;
        // A new instruction may have been filled in before its first row selection.
        if (diluentLine || value.diluent || drafts.size) {
          drafts.set(diluentLine, fields.map(input => input.value));
          const draft = drafts.get(line.value);
          fields.forEach((input, i) => {input.value = draft?.[i] ?? "";});
        }
        diluentLine = line.value;
        updateDiluent(ordered());
      };
    } else if (!mixing) {
      extras.quantity("quantity", topical ? "基剤の量" : "賦形量", units, topical ? undefined : "product",
        topical ? "preparation total" : undefined);
    }
    let site, result;
    if (topical) {
      site = section(area, "塗布部位と条件", "ix_site_", value.site, true);
      site.text("location", "塗布部位");
      site.pick("laterality", "左右", {left: "左", right: "右", bilateral: "両側", unspecified: "指定なし"});
      site.text("frequency", "回数", 60);
      site.text("condition", "塗布条件", 120);
      main.quantity("finish_quantity", "仕上がり量", units, undefined, "preparation total container", false);
      result = section(area, "調製後の容器", "ix_container_", value.containers, true);
      result.integer("count", "容器数");
      result.pick("kind", "容器の種類", {jar: "軟膏容器", tube: "チューブ", bottle: "ボトル", pump: "ポンプ", other: "その他"});
      result.quantity("per_container", "容器ごとの量", units, undefined, "container preparation");
      result.flag("dispensing_changed", "調剤時の容器変更");
    } else if (!injection && !mixing) {
      main.quantity("finish_quantity", "調製後の量", units, "product");
      result = section(area, "分包と計量", "ix_packets_", value.packets, true);
      result.integer("count", "分包数");
      result.integer("packets_per_dose", "1回の包数", 20);
      result.flag("uneven", "不均等な分包");
      result.pick("measure_unit", "計量単位", entries("包 mL g 本 回"));
      result.quantity("per_packet", "1包の量", units, "product", "preparation container single");
    }
    main.text("note", "補足", mixing ? 100 : 200);
    const cache = new Map();
    if (!injection) componentText = number => {
      const part = cache.get(number)?.draft();
      return part ? rxInstructionComponentFields(part, value).join(" ") : "";
    };
    function component({label, number}) {
      const stored = value.components?.find(c => c.line_no === number);
      const group = section(list, label, "ix_line_" + number + "_", stored);
      if (!mixing) group.text("strength", "規格・濃度", 60);
      if (injection) {
        group.pick("role", "役割", {active: "主薬", base_solution: "基本液", additive: "添加剤", diluent: "希釈液"});
        group.quantity("withdraw_volume", "採取量", "mL", "product", "preparation single");
        group.quantity("ingredient_amount", "成分量", RX_INJECTION_INGREDIENT_UNITS.join(" "), "ingredient potency", "preparation single");
        group.integer("dispensed_units_used", "使用本数");
      } else if (mixing) {
        group.integer("order", "混ぜる順番", 20);
        group.pick("role", "役割", {active: "主薬", base: "基剤", diluent: "希釈剤", additive: "添加剤", other: "その他"});
        group.quantity("quantity", "配合量");
        group.decimal("ratio", "比率");
        group.pick("ratio_basis", "比率の基準", {mass: "質量", volume: "体積", equal: "等量", other: "その他"});
      } else if (topical) {
        group.quantity("quantity", "配合量", units, undefined, "preparation total single");
        group.decimal("ratio", "比率");
        group.pick("ratio_basis", "比率の基準", {mass: "質量", volume: "体積", equal: "等量"});
        group.quantity("tube_size", "市販チューブの量", units, undefined, "container total");
        group.integer("tube_count", "使用するチューブ数");
      } else {
        group.quantity("product_quantity", "製剤量", units, "product");
        group.quantity("ingredient_quantity", "原薬量・力価", units, "ingredient potency");
        group.pick("reconstitution", "溶解の前後", {before: "溶解前", after: "溶解後"});
        group.flag("separate_pack", "別包");
      }
      return group;
    }
    const ordered = () => {
      const order = new Map((value.components || []).map((c, i) => [c.line_no, i]));
      return selected().sort((a, b) => (order.get(a.number) ?? Infinity) - (order.get(b.number) ?? Infinity));
    };
    update = () => {
      const rows = ordered();
      updateDiluent?.(rows);
      if (!rows.length || rows.length > 20) {
        list.replaceChildren(el("p", "対象の薬を1～20行選んでください。", "hc-caution"));
        return;
      }
      for (const row of rows) if (!cache.has(row.number)) cache.set(row.number, component(row));
      list.replaceChildren(...rows.map(row => cache.get(row.number).root));
    };
    update();
    return () => {
      const out = main.read(), rows = ordered();
      if (!rows.length || rows.length > 20 || rows.some(r => !cache.has(r.number))) reject("対象の薬を1～20行選び、各薬の量を確認してください。");
      if (injection) {
        checkInjectionRoute(main, out);
        main.required(out, "prep_mode", "調製方法");
        main.required(out, "bags", "調製個数");
        const number = Number(diluentLine);
        if (extras.inputs.line_no.value !== diluentLine || diluentLine && !rows.some(r => r.number === number)) {
          reject("希釈液は対象の薬から選んでください。", extras.inputs.line_no);
        }
        if (diluentLine && Object.keys(cache.get(number).read()).length) {
          reject("希釈液の処方行は成分と重複して登録できません。", extras.inputs.line_no);
        }
        optional(out, "diluent", extras, {volume: "希釈液量", name: "希釈液名", mode: "加え方"});
        if (diluentLine) out.diluent.line_no = number;
      } else if (mixing) {
        main.required(out, "method", "混合方法");
        const invalid = out.mix_scope === "single_agent" ? rows.length !== 1 :
          out.mix_scope === "explicit_split" ? !["line", "mix"].includes(scope.value) || rows.length < 2 || new Set(rows.map(r => r.rp)).size > 1 :
          out.method === "compound" && scope.value !== "mix";
        if (invalid) reject("対象範囲と混合する薬の構成を確認してください。", main.inputs.mix_scope);
      } else if (topical) {
        optional(out, "base", extras, {name: "基剤名"});
        optional(out, "site", site, {location: "塗布部位"});
        optional(out, "containers", result, {count: "容器数"});
      } else {
        main.required(out, "dosage_form", "剤形");
        optional(out, "excipient", extras, {name: "賦形剤名", quantity: "賦形量"});
        optional(out, "packets", result, {count: "分包数"});
      }
      if (mixing && !value.components && !rows.some(r => Object.keys(cache.get(r.number).read()).length)) return out;
      out.components = [];
      let omitted;
      for (const row of rows) {
        if (out.diluent?.line_no === row.number) continue;
        const group = cache.get(row.number), current = group.read();
        // On opening, compare just the fields actually present. A missing component can be
        // supplied on apply, whereas an unrendered stored field must still fail the round trip.
        const missing = !Object.keys(current).length && !value.components?.some(c => c.line_no === row.number);
        if (checking) {
          if (!missing) out.components.push({line_no: row.number, ...current});
          continue;
        }
        if (missing && value.components?.length && canOmitComponent(row.number)) {
          omitted ||= group;
          continue;
        }
        if (injection) {
          group.required(current, "role", "各薬の役割");
          if (!current.withdraw_volume && !current.ingredient_amount) reject("採取量か成分量を入力してください。", group.inputs.withdraw_volume);
        } else if (topical || mixing) {
          if (!current.quantity && !current.ratio && !current.tube_size) reject(mixing ? "配合量か比率を入力してください。" : "配合量、比率、市販チューブの量のいずれかを入力してください。", group.inputs.quantity);
          if (current.ratio && !current.ratio_basis && !value.components?.some(c => c.line_no === row.number && c.ratio === current.ratio && !c.ratio_basis)) {
            reject("比率の基準を選んでください。", group.inputs.ratio_basis);
          }
        } else {
          if (!current.product_quantity && !current.ingredient_quantity) reject("製剤量か原薬量・力価を入力してください。", group.inputs.product_quantity);
          if (current.reconstitution && !["dry_syrup", "liquid"].includes(out.dosage_form)) reject("溶解の前後は液剤・ドライシロップで指定します。", group.inputs.reconstitution);
        }
        out.components.push({line_no: row.number, ...current});
      }
      if (checking) return out;
      if (omitted && kind === "powder_liquid_mix" && !isOriginal(out)) {
        reject("指示を変更する場合は、対象の薬ごとに製剤量か原薬量・力価を入力してください。", omitted.inputs.product_quantity);
      }
      if (!out.components.length || out.prep_mode === "admixture" && out.components.length < 2 ||
          out.prep_mode === "single_fill" && out.components.length !== 1) {
        reject("混注は2薬以上、単独充填は1薬を選んでください。", main.inputs.prep_mode);
      }
      if (mixing && out.mix_scope !== "single_agent" && out.components.length < 2) reject("混合する薬を2つ以上選んでください。", main.inputs.mix_scope);
      if (topical && out.components.length > 1 && new Set(rows.map(row => row.rp)).size > 1) reject("外用混合は同じ剤の薬を選んでください。");
      return out;
    };
  }

  const kit = {area, value, kind, section, common, optional, reject, checkInjectionRoute, startsOn, endsOn, patterns, weekdays,
    readInteger, bindPrnMinutes,
    confirm: initial => confirm(initial, () => checking), checking: () => checking, selected};
  const read = kind === "injection" ? injection() :
    ["mixing", "injection_mix", "topical_mix", "powder_liquid_mix"].includes(kind) ? mixture() :
    rxIsInfusion({kind}) ? rxInfusionFields({...kit, scope, selectedTimings, resetInfusion,
      onTargetsChanged: sync => {update = sync;}}) : rxScheduleFields(kit);
  // A field introduced by a newer writer must not disappear on a round trip.
  // Check before the first edit, so removing an optional field remains intentional.
  let supported = true;
  if (Object.keys(value).length) {
    checking = true;
    try {supported = rxEqual(read(), value);}
    catch (error) {if (error !== omit) throw error; supported = false;}
    finally {checking = false;}
  }
  const unavailable = "元の指示をすべて表示できません。「やめる」で戻り、原本と対応する入力欄を確認してください。";
  if (!supported) area.prepend(el("p", unavailable, "hc-caution", {role: "alert"}));
  return {update, componentText, supported, read() {
    if (!supported) {warn(unavailable); return null;}
    try {
      if (kind === "schedule" && !["line", "rp", "prescription"].includes(scope.value) ||
          ["processing", "packing"].includes(kind) && scope.value === "mix" ||
          kind === "injection" && !["line", "rp"].includes(scope.value) ||
          ["continuous_infusion", "narcotic_pca", "injection_mix", "topical_mix", "powder_liquid_mix"].includes(kind) &&
            !["line", "rp", "mix"].includes(scope.value)) reject("この指示に対応する対象範囲を選んでください。", scope);
      return read();
    } catch (error) {
      if (error !== omit) throw error;
      return null;
    }
  }};
}
