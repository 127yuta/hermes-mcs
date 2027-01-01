"use strict";
// Only the server may format a copy, and only after its output event has been stored.
// Manual entry and copying use the wide-screen gate. The QR review also runs on the phone that took the photo.
const RX_MOBILE_NOTE = "新しい処方の登録は、画面の広い端末で行えます。処方の参照と編集はこの画面で行えます。";
const RX_MISSING_TARGET_LABEL = "指示の対象薬が不明";
function rxHistoryProblem(rx) {
  if (rx?.lines?.some(rxUnreadableTiming)) return "服用時点を読み取れません。原本を確認してください。";
  return rx?.unreadable_targets ? RX_MISSING_TARGET_NOTICE : "";
}
function rxCanReusePrescription(rx) {
  return !rxHistoryProblem(rxCheckedTargets(rx)) && !rx.lines.some(line => line.unreadable_direction);
}
function rxPrepDetails(line, position, prep, copyFormat = "", edit = null) {
  const single = copyFormat === "line";
  const groups = prep.unreadable_targets ? [] : (prep.prep_groups || []).filter(group => group.positions.includes(position));
  const details = [];
  if (!copyFormat && (line.selectedIngredient || line.selectedProduct)) {
    const ingredient = line.selectedIngredient && !directoryKey(line.drug_name).includes(directoryKey(line.selectedIngredient))
      ? "一般名 " + line.selectedIngredient : "";
    // Match the prescription form to the master classification, as in pharmacy_rx_products.
    const included = {"1": "1", "4": "1", "3": "6", "5": "4"}[line.direction?.form];
    const code = String(line.selectedProduct?.form_code || "");
    const marks = [ingredient, line.selectedProduct?.generic === true && "後発", code !== included && RX_FORM_NAMES[code]];
    const info = marks.filter(Boolean).join("・");
    if (info) details.push(info);
  }
  if (!copyFormat && rxPublicDrugCode(line)) {
    const system = line.direction && RX_CODE_SYSTEMS[line.code_system];
    details.push((system || "コード") + " " + line.drug_code);
  }
  // A damaged timed group must never become an all-day packaging mark.
  const marks = prep.unreadable_targets ? [] : [line.one_pack && !groups.some(group => group.kind === "one_pack") && "一包化",
    line.mixing && !line.mix_no && "混合"].filter(Boolean);
  if (marks.length) details.push((single ? "" : "指示　") + marks.join("・"));
  for (const group of groups) {
    const kind = RX_PREP_KINDS[group.kind] || group.kind;
    const name = `${kind}${group.group_no}`, timings = rxTimings(group.timings);
    if (single) details.push(timings ? `${name}(${timings})` : name);
    else {
      const text = [name, group.label, timings, group.note].filter(Boolean).join("　");
      details.push(edit ? edit(text, {group}, "調剤グループ" + group.group_no) : text);
    }
  }
  if (line.pack_exclusion) {
    const reason = RX_PACK_EXCLUSIONS[line.pack_exclusion] || line.pack_exclusion;
    const text = single ? "包外" : ["包外", reason, line.pack_exclusion_note].filter(Boolean).join("　");
    details.push(edit ? edit(text, {exclusion: position}, "包外の理由") : text);
  }
  if (line.mix_no && !prep.unreadable_targets) {
    const mix = prep.mixes?.find(item => item.mix_no === line.mix_no);
    const text = single ? `混合${line.mix_no}` : [`混合${line.mix_no}`, mix?.ratio_text, mix?.note].filter(Boolean).join("　");
    details.push(edit && mix ? edit(text, {mix}, "混合" + line.mix_no) : text);
  }
  if (!copyFormat && line.comment) details.push("コメント　" + line.comment);
  return details;
}
// The read view of the lines: one row per drug, the rp number first; an as-needed count reads as 回分.
function rxTable(lines, prep = {}, copyFormat = "", edit = null) {
  // One 服用期間 column holds both dates, so the headings match the cells.
  const labels = ["剤", "薬剤名", "用量", "用法", "日数・回数", "服用期間", "区分"];
  const {table, body} = rowTable(labels, {label: "処方薬と服用期間", className: "rx-table"});
  const numbers = prep.rp_numbers?.length === lines.length ? prep.rp_numbers : rxRpNumbers(lines);
  let previous;
  lines.forEach((line, position) => {
    const row = el("tr", null, "", {role: "row"});
    const period = rxPeriodText(line.started_on, line.ended_on);
    const [amount, ...doseDetails] = rxDoseParts(line, prep, position + 1, copyFormat, rxPortionNote);
    const correct = edit && ((text, ref, label) => edit(text, ref, label, position));
    const timingProblem = rxUnreadableTiming(line);
    const unreadable = timingProblem || line.unreadable_direction;
    const details = [[], rxPrepDetails(line, position + 1, prep, copyFormat, correct), doseDetails,
      unreadable ? [] : rxUsageDetails(line)];
    const first = position === 0 || numbers[position - 1] !== numbers[position];
    const shared = [line.usage, rxLineCount(line), period, rxShownForm(line)];
    if (unreadable) shared[0] = timingProblem ? "服用時点を読み取れません" : "用法を読み取れません";
    // Keep the complete instruction in the DOM for mobile and assistive technology.
    const key = line.direction && JSON.stringify([line.direction, shared, details[3]]);
    const repeat = !first && key && key === previous;
    previous = key;
    [first ? `剤${numbers[position]}` : "", line.drug_name, amount, ...shared].forEach((value, column) => {
      const more = details[column] || [];
      const warning = column === 1 && !copyFormat && prep.unverified_products?.includes(position + 1);
      const start = first && correct && column === 5;
      const empty = !value && !more.length && !warning && !start;
      const repeated = repeat && column >= 3;
      const cell = el("td", null, [empty && "hc-none", repeated && "rx-rp-repeat"].filter(Boolean).join(" "), {role: "cell"});
      const content = repeated ? el("span", null, "rx-rp-value") : cell;
      if (correct && column === 1) content.append(correct(value, {row: {position: position + 1}}, "薬品名"));
      else if (start) content.append(correct(value || "開始日", {row: {position: position + 1}, period: true}, "服用開始日"));
      else content.textContent = value || (empty ? "—" : "");
      if (warning) content.append(el("small", "薬品未照合", "hc-caution rx-product-warning"));
      for (const text of more) content.append(typeof text === "string" ? el("small", text) : text);
      if (repeated) cell.append(content);
      cell.dataset.label = labels[column] === "日数・回数" ? (rxAsNeeded(line) ? "回数" : "日数") : labels[column];
      row.append(cell);
    });
    body.append(row);
  });
  return table;
}
function rxEntryInfo(rx) {
  // A matching date on a legacy row says nothing about the original source or the operator's choice.
  const details = [`交付日　${dayLabel(rx.issued_on)}（${rxIssueBasisLabel(rx.issued_on_basis)}）`];
  if (rx.dispensed_on) details.push("調剤日　" + dayLabel(rx.dispensed_on));
  else if (rx.read_source_kind === "techo") details.push("調剤日　記録なし");
  let method = rx.entry_method ? RX_METHODS[rx.entry_method] : "登録方法　未入力";
  if (rx.entry_method === "read") {
    const source = {techo: "電子お薬手帳QR", rx: "処方せんQR"}[rx.read_source_kind];
    method += `（${source || "読取元の記録なし"}）`;
  }
  const kind = rx.prescription_kind ? RX_KINDS[rx.prescription_kind] : "定期・臨時　未入力";
  details.push(kind + " ／ " + method);
  if (rx.copied_from && rx.copy_origin) {
    const how = rx.copy_origin.kind === "history" ? "履歴から指定" : "前回Do";
    details.push(`${how}　処方ID ${rx.copied_from}・第${rx.copy_origin.source_version}版から作成`);
  }
  if (rx.received_at) details.push("受付　" + rx.received_at.replace("T", " ") + "（日本時間）");
  if (rx.prescription_kind === "temporary") details.push("次回の見込み日には含めません");
  return el("p", null, "rx-entry-info hc-quiet", el("span", null, "rx-read-meta",
    details.map(text => el("span", text))));
}
function rxChangeImpact(patient, prescription, version, place) {
  return rxImpactPanel(patient, prescription, version, rxSummary, place, watchActionFocus, focusReadingStart);
}
function rxSummary(rx, comparison) {
  rx = rxCheckedTargets(rx);
  const box = el("div", null, "rx-summary"), head = el("div", null, "rx-head");
  head.append(el("b", dayLabel(rx.issued_on)), el("span", [rx.institution, rx.department, rx.prescriber].filter(Boolean).join(" · ") || "医療機関・処方医は未登録", "hc-quiet"));
  if (rx.voided_at) head.append(el("span", `取消し（${rxVoidKinds()[rx.void_kind] || rx.void_kind}）`, "hc-caution"));
  box.append(head, rxEntryInfo(rx), rxTable(rx.lines, rx));
  rxAppendInstructions(box, rx, comparison);
  if (rx.note) box.append(el("p", rx.note, "hc-note"));
  return box;
}

function rxAppendInstructions(box, rx, comparison) {
  // A surviving row number cannot identify the drug that the original instruction referred to.
  const problem = rxHistoryProblem(rx);
  if (problem) {
    box.prepend(el("p", problem, "hc-caution"));
    return;
  }
  const mark = rx.onetime;
  if (mark && rx.void_kind !== "wrong_patient") {
    // Quote the marked edition, never today's drug at a possibly reassigned position.
    const known = mark.prescription_id === rx.prescription_id && Number.isSafeInteger(mark.version) && mark.version > 0 &&
      mark.version <= rx.version && Array.isArray(mark.targets) && (mark.targets.length || mark.exclusions?.length) &&
      Array.isArray(mark.exclusions ?? []) && (mark.exclusions || []).every(e => e?.reason === "preference" &&
        Number.isSafeInteger(e.position) && e.position > 0 && Array.isArray(e.timings) && e.timings.length && rxTimings(e.timings)) &&
      mark.targets.every(t =>
        ["one_pack", "separate"].includes(t?.kind) && Array.isArray(t.positions) && t.positions.length &&
        t.positions.every(n => Number.isSafeInteger(n) && n > 0) && Array.isArray(t.timings) && rxTimings(t.timings));
    const summary = known && [...mark.targets.map(t =>
      t.positions.join("・") + "行目の" + rxTimings(t.timings) + "は" + RX_PREP_KINDS[t.kind]),
      ...(mark.exclusions || []).map(e => e.position + "行目の" + rxTimings(e.timings) + "は包外（本人や家族の希望）")].join("。");
    box.append(known ? el("p", `今回だけ（第${mark.version}版）　${summary}。`, "hc-note") :
      el("p", "「今回だけ」の対象を確認できません。", "hc-caution"));
  }
  const ixItems = Array.isArray(rx?.instructions) ? rx.instructions : [];
  if (!ixItems.length && rx?.prescription_id) {
    const state = rxInstructionState(rx);
    if (state === "empty") box.append(el("p", "追加指示なし", "hc-quiet"));
    else if (state === "cleared") box.append(el("p", "追加指示は解除済みです。", "hc-quiet"));
    else box.append(el("p", "追加指示の有無を確認できません。原本で確認してください。", "hc-caution"));
  }
  const changes = rx?.instruction_changes;
  const timeline = changes?.drug_timeline || changes;
  const changeItems = Array.isArray(comparison?.items)
    ? comparison.items.filter(entry => rxIsInfusion(entry) && entry.status !== "same")
    : Array.isArray(timeline?.items) ? timeline.items : [];
  const blocked = Array.isArray(rx?.blocked_reasons) ? rx.blocked_reasons
    : Array.isArray(changes?.dispensing_board?.blocking_reasons) ? changes.dispensing_board.blocking_reasons
    : Array.isArray(changes?.unconfirmed_items) ? changes.unconfirmed_items : [];
  if (ixItems.length || changeItems.length || blocked.length) {
    const ixBox = el("div", null, "rx-history-instructions");
    if (rx.voided_at) ixBox.append(el("strong", "取消し済みの処方です。", "hc-caution"));
    if (ixItems.length) {
      const ul = el("ul", null, "rx-ix-summary-list",
        ixItems.map((item, i) => {
          const summary = rxInstructionSummary(item, rx);
          return rxIsInfusion(item) ? el("li", comparison ? rxInstructionLine("追加指示" + (i + 1), summary) : summary,
            "hc-note rx-ix-infusion") : el("li", summary, "hc-note");
        }));
      const edition = ixItems.some(rxIsInfusion) && (rxInstructionEdition(rx) || "処方の版は不明");
      ixBox.append(el("h4", rxInstructionLine("追加指示", edition)), ul);
    }
    if (changeItems.length || blocked.length) {
      const tag = (text, tone) => el("span", text, `chip chip-${tone}`);
      const ul = el("ul", null, "rx-ix-changes-list",
        ...changeItems.map(entry => {
          const {kind, status, axes, where} = rxPriorInstructionLabel(entry, "比較元",
            {previous: comparison?.previous, current: ixItems});
          const state = entry.status === "uncomparable" ? "比較不可" : status;
          if (entry.previous_positions && entry.current_positions) {
            const unresolved = rxInstructionAxes(entry.uncomparable_axes);
            return el("li", null, "", tag(state, "warn"), el("span", rxInstructionLine(kind,
              rxInstructionAxes(entry.changed_axes), unresolved && (entry.status === "different" ? "比較不可 " : "") + unresolved,
              where)));
          }
          const message = entry.status === "different" && axes && !entry.unconfirmed ?
            (entry.label || kind) + axes : entry.summary || entry.label || kind;
          const side = entry.before_present && entry.after_present === false ? "比較元の指示" :
            entry.after_present && entry.before_present === false ? "今回の指示" : "";
          return el("li", null, "", tag(rxInstructionLine(state, entry.unconfirmed && "要確認"),
            entry.status === "same" && !entry.unconfirmed ? "muted" : "warn"),
            el("span", rxInstructionLine(side, message)));
        }),
        ...blocked.map(entry => el("li", null, "hc-caution",
          tag("確認待ち", "warn"),
          el("span", typeof entry === "string" ? entry : (entry.summary || `${entry.label || entry.kind || "追加指示"}：${entry.reason || "要確認"}`)))));
      ixBox.append(el("h4", "追加指示の変更・確認状態"), ul);
    }
    box.append(ixBox);
  }
}

const rxVoidKinds = () => codeLabels("pharmacy.prescription.void_kind", {wrong_patient: "患者の取り違え",
  entry_error: "入力の誤り", reissued: "出し直しで不要", duplicate: "二重の登録", other: "その他"});
function rxIdentity(rx) {
  return [rxPatient(rx.patient_id), ["処方", `${dayLabel(rx.issued_on)}（処方ID ${rx.prescription_id}）`],
    ["処方元", [rx.institution, rx.department, rx.prescriber].filter(Boolean).join(" ・ ")],
    ["薬剤", `${rx.lines.length}件`]];
}

// A history reload refreshes prescriptions, while the patient heading may still have the previous version.
function rxHistoryAction(actions, rx, request) {
  return actions.submit(async () => {
    const selected = ledgerPatient(rx.patient_id);
    const {patient} = await api("hc/patient", {patient: rx.patient_id});
    const check = rxPatientMatches(selected, patient) && rxPatientReview(rx.patient_id, patient, false);
    if (!check) return {notice: RX_PATIENT_CHANGED};
    const actor = hc.actor;
    const action = request({id: rx.prescription_id, expected_version: rx.version, ...check});
    action.verify = data => {
      const row = data?.record;
      if (!row || row.prescription_id !== rx.prescription_id || row.patient_id !== rx.patient_id ||
          row.version !== rx.version + 1) return false;
      if (action.op === "pharmacy/prescription.void") {
        return Number.isFinite(row.voided_at) && row.voided_at > 0 && row.void_kind === action.body.kind &&
          row.voided_by === actor && row.void_note === action.body.note && row.superseded_by === null;
      }
      return action.op === "pharmacy/prescription.restore" && row.voided_at === null && row.void_kind === null &&
        row.voided_by === null && row.void_note === "" && row.superseded_by === null;
    };
    return action;
  });
}
function rxVoidForm(rx, reload, onVoided = null) {
  const form = el("form", null, "rx-reason");
  const kind = pickList([["", "理由を選択"], ...Object.entries(rxVoidKinds())]);
  const note = el("textarea", null, "", {rows: 2, maxLength: 200});
  const actions = recordActions("処方の取消し", reload);
  const go = el("button", "取消しの内容を確認", "button", {type: "submit"});
  kind.required = true;
  const noteField = reviewField("理由のメモ", note);
  kind.onchange = () => {
    note.required = kind.value === "other";
    noteField.firstChild.textContent = note.required ? "理由のメモ（必須）" : "理由のメモ（任意）";
    note.setCustomValidity("");
  };
  note.oninput = () => note.setCustomValidity("");
  kind.dataset.draftChange = "true";
  actions.controls.append(reviewField("取り消す理由（必須）", kind), noteField, go);
  form.append(actions.box);
  const reset = guardForm(form, "処方を取り消す理由");
  bindEditorDraft(form, ["prescriptionVoid", rx.patient_id, rx.prescription_id, rx.version]);
  form.onsubmit = event => {
    event.preventDefault();
    if (!kind.value) {kind.focus(); return;}
    if (note.required && !note.value.trim()) {
      note.setCustomValidity("理由を入力してください。"); note.reportValidity(); return;
    }
    const body = {kind: kind.value, note: note.value.trim()};
    return rxHistoryAction(actions, rx, check => ({op: "pharmacy/prescription.void", body: {...check, ...body}, review: {
      title: "この処方を取り消しますか？",
      fields: [...rxIdentity(rx), ["理由", rxVoidKinds()[body.kind]], ["メモ", body.note]],
      description: rxHistoryProblem(rx) +
        "履歴に行と理由を残し、見込み日やお知らせの計算から外します。",
      controls: [rxTable(rx.lines, rx)], accept: "処方を取り消す",
    }, clearDraft: () => {reset(); onVoided?.();}, saved: "処方を取り消しました。"}));
  };
  return form;
}

function rxRestore(rx, reload) {
  const actions = recordActions("処方の取消しを戻す", reload);
  const go = el("button", "取消しを戻す", "button", {type: "button"});
  go.onclick = () => rxHistoryAction(actions, rx, check => ({op: "pharmacy/prescription.restore",
    body: note => ({...check, note}),
    review: {title: "処方の取消しを戻しますか？", fields: [...rxIdentity(rx),
      ["取消しの理由", rxVoidKinds()[rx.void_kind]], ["理由のメモ", rx.void_note]],
    description: rx.lines.some(line => line.unreadable_direction)
      ? "処方を有効に戻します。用法を原本と照らし合わせて直してください。"
      : "見込み日やお知らせの計算に再び含めます。", controls: [rxTable(rx.lines, rx)],
    reason: {label: "戻す理由（必須）", limit: 200}, accept: "取消しを戻す"},
    saved: "処方の取消しを戻しました。"}));
  actions.controls.append(go);
  return actions.box;
}

const RX_DIFF_FIELDS = "薬剤名・薬剤コード（両方に同じ体系のコードがある場合）・区分・用量・1日量・1回量・不均等量（時点コードを含む）・力価・換算・用法・用法コード・用法補足・服用時点・1日の回数・間隔・日数・頓用回数・総量・経路・投与方法・包外の理由と補足・混合する薬と順序、比率、指示・調剤グループ（種類・組み合わせ・服用時点・指示・名前）";
const RX_DIFF_EXCLUDED = "グループに入らない薬剤の旧形式の一包化や混合の印・服用開始日と終了日・コメント";

function rxComparisonLabel(other, state) {
  if (other) return [other.issued_on, other.institution, other.department].filter(Boolean).join(" ・ ");
  const reasons = {temporary: "臨時の処方は前回の処方と比べていません。",
    unreadable_targets: "前回の処方で指示の対象の薬を特定できないため、今回の処方と比べていません。原本を確認してください。",
    unreadable_direction: "前回の処方の用法を読み取れないため、今回の処方と比べていません。",
    no_same_source: "同じ処方元の前回の処方はありません。処方元の違う処方とは比べていません。",
    unlinked: "処方元が記録されていないため、同じ処方元の前回の処方を確かめられません。"};
  return reasons[state] || "比べる前回の処方はありません。";
}
// A number or an edition the server did not give is never made up from the order or the wording of the rows.
const RX_NUMBER_MISSING = "処方IDは未取得";
const rxEditionKey = ({prescription_id: id, version} = {}) =>
  [id, version].every(n => Number.isSafeInteger(n) && n > 0) ? `${id}:${version}` : null;
const rxSameHeading = rx => JSON.stringify([rx.issued_on, rx.institution || "", rx.department || ""]);
// The list was read again and no longer has the edition the reader had open. Say so, once.
function rxReviewMoved(items, target, review) {
  const listed = new Set(items.map(rxEditionKey)), told = new Set();
  for (const name of [...review.expanded]) {
    const [, id, version] = name.match(/^rx(?:-more)?:(\d+):(\d+)$/) || [];
    if (!id || listed.has(`${id}:${version}`)) continue;
    review.expanded.delete(name);
    const label = `処方ID ${id}・第${version}版`, next = items.find(rx => rx.prescription_id === Number(id) && rxEditionKey(rx));
    if (told.has(label)) continue;
    told.add(label);
    target.append(el("p", next ? `${label}は第${next.version}版に更新されています。内容を確かめ直してください。` :
      `開いていた${label}を、いまの一覧で確認できません。「患者情報へ」から処方歴を確かめてください。`, "state-note", {role: "status"}));
  }
}
// The whole prescription stays out of the timeline until its row is opened. The post columns and the place in the
// timeline do not move, and only the edition the row speaks of may show its text there.
function rxReviewDetail(rx, edition, review) {
  const {patient} = review, id = rx.prescription_id, name = "rx:" + edition;
  const panel = pharmacyReadPanel(patient, "処方の内容を見る", async (_reload, _valid, _summary, original) => {
    const page = await rxPrescriptionDetail(patient, id, original), latest = page?.items?.[0];
    if (page?.items?.length !== 1 || latest.patient_id !== patient || latest.prescription_id !== id || !rxEditionKey(latest))
      return el("p", "処方を照合できません。「患者情報へ」から処方歴を確かめてください。", "state-note");
    if (!latest.voided_at && latest.version === rx.version) return rxReadView(latest);
    const again = el("button", "経過を更新", "text-button", {type: "button", onclick: () => {
      review.expanded.delete(name);
      review.anchor = "rx:" + id;
      return review.refresh();
    }});
    return el("div", null, "", el("p", latest.voided_at ? "この処方は取消済みです。" :
      `この処方は第${latest.version}版に更新されています。`, "state-note"), again);
  }, {current: review.current, cancelReads: true, loading: "処方の内容を読み込んでいます…", failure: "処方の内容を読み込めませんでした。"});
  const summary = panel.querySelector("summary"), load = panel.ontoggle;
  summary.setAttribute("aria-label", ["処方の内容を見る", dayLabel(rx.issued_on), rx.institution, rx.department,
    rxPrescriptionEditionLabel(rx)].filter(Boolean).join("　"));
  restoreReviewDisclosure(review, panel, name);
  const remember = panel.ontoggle;
  panel.ontoggle = () => {remember(); return load();};
  if (review.anchor === "rx:" + id) review.returnButton = summary;
  return panel;
}
// Use the same effective history and comparison selection as the prescription screen.
// An issue date identifies the day only. It cannot establish when a medicine was started.
function rxReviewEvents(data, target, review = null) {
  const events = data?.prescription_events;
  if (!Array.isArray(events?.items)) {
    target.append(el("p", "処方歴は未取得です。", "state-note"));
    return [];
  }
  if (events.truncated) target.append(el("p", "処方 " + events.total + "件のうち最新" + events.items.length + "件", "hc-quiet"));
  if (!events.items.length) target.append(el("p", "有効な処方の記録なし", "hc-quiet"));
  const {items} = events, only = (list, name) => list.filter(other => other === name).length === 1;
  const headings = items.map(rxSameHeading), editions = items.map(rxEditionKey);
  if (review) {
    rxReviewMoved(items, target, review);
    if (review.anchor?.startsWith("rx:") && !items.some(rx => review.anchor === "rx:" + rx.prescription_id)) review.anchor = null;
  }
  return items.map(rx => ({day: rx.issued_on || "", node: () => {
    const source = [rx.institution, rx.department].filter(Boolean).join(" ・ "), number = rxEditionKey(rx);
    const edition = review && number && only(editions, number) ? number : null;
    const node = el("article", null, "review-entry review-rx",
      el("div", null, "review-entry-top", el("strong", "処方発行"),
        el("span", source, "review-context")));
    // Prescriptions of one day and source look the same here. Add what the record itself says about each.
    if (!only(headings, rxSameHeading(rx))) node.append(el("small", [rx.prescriber && "医師　" + rx.prescriber,
      rx.received_at && "受付　" + rx.received_at.replace("T", " "), rxPrescriptionEditionLabel(rx) || RX_NUMBER_MISSING]
      .filter(Boolean).join(" ・ "), "review-origin"));
    const changes = rx.differences || [];
    const compared = rx.comparison_state === "ok" && rx.previous;
    if (compared) {
      const alike = items.some(other => other.prescription_id !== rx.previous.prescription_id &&
        rxSameHeading(other) === rxSameHeading(rx.previous));
      node.append(el("small", dayLabel(rx.previous.issued_on) + " 発行分" +
        (alike ? `（${rxPrescriptionEditionLabel(rx.previous) || RX_NUMBER_MISSING}）` : "") + "と比較", "review-origin"));
      if (!changes.length) node.append(el("p", "比較項目の変更なし"));
    }
    const unreadable = ["unreadable_targets", "unreadable_direction"].includes(rx.comparison_state);
    const caution = rx.comparison_caution || (rx.comparison_state === "unreadable_targets" ? RX_MISSING_TARGET_NOTICE : "");
    if (caution) node.append(el("p", caution, unreadable ? "hc-caution" : "state-note"));
    const lines = changes.length ? changes : rx.lines || [];
    const count = changes.length ? rx.difference_count : rx.body_line_count;
    const list = rows => el("ul", null, "review-rx-lines", rows.map(text => el("li", text)));
    if (lines.length) node.append(list(lines.slice(0, 2)));
    if (lines.length > 2) {
      const more = el("details", null, "", el("summary", "ほか" + (lines.length - 2) + "件"), list(lines.slice(2)));
      if (edition) restoreReviewDisclosure(review, more, "rx-more:" + edition);
      node.append(more);
    }
    if (count > lines.length) node.append(el("small", count + "件中" + lines.length + "件を表示", "review-origin"));
    if (!compared && !(unreadable && caution)) {
      node.append(el("small", rxComparisonLabel(null, rx.comparison_state), "review-origin"));
    }
    if (edition) node.append(rxReviewDetail(rx, edition, review));
    return node;
  }}));
}
function rxLineLabel(line, i, rx = {}) {
  const dose = rxDoseParts(line, rx, i + 1, "line").join(" ／ ");
  return [`${i + 1}行目　${line.drug_name}`, dose, line.direction && rxShownForm(line), line.usage, ...rxUsageDetails(line), rxLineCount(line),
    ...rxPrepDetails(line, i + 1, rx, "line")].filter(Boolean).join(" ・ ");
}
function rxCopyButtons(rx, reload) {
  const actions = recordActions("処方を写す", reload);
  const area = el("div", null, "rx-output");
  const clear = () => area.replaceChildren();
  const delivered = ({record}) => copyOrSelect(record.text, {area, message: actions.message, label: "写す内容（患者名を含む）",
    done: "患者名を含む内容を写しました。貼り付け先を確認してください。",
    fallback: "クリップボードに入れられませんでした。枠の文字を選択してコピーしてください。出力は記録済みです。",
    onClose: () => full.focus()});
  const choose = (format, index = null) => {
    clear();
    return actions.submit(async () => {
      const params = {id: rx.prescription_id, format};
      if (index !== null) params.position = index + 1;
      const info = await api("hc/pharmacy/prescription-copy", params);
      if (info.version !== rx.version || info.prescription_id !== rx.prescription_id ||
          info.patient.patient_id !== rx.patient_id || !info.digest) {
        return {stale: true, notice: "処方が変わりました。表示を更新して最新の記録を確認してから写してください。"};
      }
      const fields = [patientRef(info.patient), ...rxIdentity(rx).slice(1, 3)];
      if (rx.voided_at) fields.push(["状態", `取消し済み（${rxVoidKinds()[rx.void_kind]}）`]);
      if (format === "diff") {
        fields.push(["対象", "前回との違い"], ["比較する処方", rxComparisonLabel(info.previous, info.comparison_state)]);
        if (info.previous) fields.push(["比較項目", RX_DIFF_FIELDS], ["比較対象外", RX_DIFF_EXCLUDED]);
      } else if (format === "full") {
        fields.push(["対象", `処方全体（薬剤${rx.lines.length}件）`], ["処方のメモ", rx.note]);
      } else fields.push(["対象", rxLineLabel(rx.lines[index], index, rx)]);
      return {op: "pharmacy/prescription.copy-text", body: {...params, expected_digest: info.digest},
        review: {title: "患者名を含めて写しますか？", fields,
          description: "端末のクリップボードに写します。貼り付け先を確認してください。出力したことは記録に残ります。",
          controls: format === "full" ? [rxTable(rx.lines, rx, format)] : [], accept: "患者名を含めて写す"},
        progress: "出力を記録しています…", staleNotice: "確認中に内容が変わりました。出力を止めました。画面を更新して最新の記録を確認してください。",
        onResult: delivered};
    }, {guard: rxPaperReadGuard()});
  };
  const full = el("button", "全体を写す", "button", {type: "button", onclick: () => choose("full")});
  const diff = el("button", "前回との違いを写す", "button", {type: "button", onclick: () => choose("diff")});
  const lines = el("div", null, "rx-copy-lines");
  rx.lines.forEach((line, index) => lines.append(el("button", rxLineLabel(line, index, rx), "text-button",
    {type: "button", onclick: () => choose("line", index)})));
  actions.controls.append(el("div", null, "hc-inline", full, diff, el("span", "比較は同じ処方元のみ", "hc-quiet")),
    el("h4", "1行だけ写す"), lines);
  const caution = rx.void_kind === "wrong_patient" ? "取り違えで取り消した処方です。取消し前に登録された患者名が入ります。" :
    "どの書式にも患者名が入ります。";
  const box = el("div", null, "rx-copy", el("p", caution, "hc-caution"), actions.box, area);
  box.clearCopy = clear;
  return box;
}

// A draft is made only from this patient's own prescription (owner decision 2026-12-19). One voided for the wrong
// patient offers none: the right patient gets a new registration instead.
function rxCanDraftFrom(rx) {
  return rx.void_kind !== "wrong_patient" && (rx.voided_at == null || Object.hasOwn(rxVoidKinds(), rx.void_kind));
}

// A transfer is a reminder for the next prescription. It neither changes
// the course of treatment nor becomes a new decision when copying all rows.
function rxWholeTransferNotes(source) {
  const notices = [];
  for (const item of source?.medication_changes || []) {
    if (item.relation !== "care_transfer") continue;
    const drug = Number.isInteger(item.position) && source.lines?.[item.position - 1]?.drug_name;
    if (!drug || item.confirmation !== "confirmed" || item.evidence !== "pharmacist" ||
        !rxDoseValidDay(item.starts_on) || item.previous || item.role || item.timings?.length) {
      notices.push("写し元の転院の指定を照合できません。処方の履歴を確認してください。");
      continue;
    }
    notices.push(`${rxMedicationLabel(item)}　元の${item.position}行目 ${drug}　${rxMedicationTerms(item)}`);
  }
  return notices;
}

function rxDraftFrom(rx, reload) {
  const box = el("div", null, "rx-draft");
  if (!rxCanDraftFrom(rx)) {
    box.append(el("p", rx.void_kind === "wrong_patient" ?
      "患者の取り違えで取り消した処方からは作れません。正しい患者の処方として新しく登録してください。" :
      "取消しの理由を確認できません。処方の履歴を更新してください。", "hc-quiet"));
    return box;
  }
  const note = el("p", "", "state-note", {role: "status"});
  const go = el("button", "下書きを作る", "button", {type: "button"});
  const infusion = rx.instructions?.some(rxIsInfusion) ? "持続注射と麻薬PCAの設定は写さず、前回の指示を参考に表示します。" : "";
  box.append(el("p", `履歴で選んだ処方ID ${rx.prescription_id}・第${rx.version}版の全行を写します。臨時薬、調剤の指示、コメントも対象です。処方日と服用期間は空欄になり、` +
    infusion + "元の処方は変わりません。", "hc-quiet"));
  for (const notice of rxWholeTransferNotes(rx)) box.append(el("p", notice, "hc-caution"));
  go.onclick = async () => {
    if (go.disabled) return;
    const start = box.closest(".rx-register")?.rxStart;
    if (start && !start.allow()) return;
    const selected = ledgerPatient(rx.patient_id), id = selected?.patient_id;
    if (!id || !scopeAllowsPatient(id)) {note.textContent = "患者を確認できません。台帳の表示を更新してください。"; return;}
    if (!hc.actor) {note.textContent = HC_ERRORS.actor_required; focusOperator(); return;}
    const current = rxPaperReadGuard();
    go.disabled = true;
    note.textContent = "患者を確認しています…";
    try {
      const {patient} = await api("hc/patient", {patient: id});
      if (!box.isConnected || !current() || !scopeAllowsPatient(id)) return;
      if (!rxPatientMatches(selected, patient)) {
        note.textContent = "患者の情報が変わりました。台帳の表示を更新してください。"; return;
      }
      if (start && !start.idle()) {note.textContent = ""; return;}
      const draft = {...rx, prescription_id: null, issued_on: "", period_confirmed_at: null, period_confirmed_by: null,
        lines: rx.lines.map(line => ({...line, started_on: null, ended_on: null}))};
      const form = rxForm(id, draft, async saved => {
        showNotice(`${patientRef(patient)[1]}に処方を登録しました。`, "done");
        await reload(saved, {registered: true});
      }, {copiedFrom: {id: rx.prescription_id, version: rx.version, issued_on: rx.issued_on, patient},
        dispensingReads: start?.dispensingVersions});
      box.replaceChildren(form);
      box.classList.remove("rx-create-entry");
      box.parentElement?.querySelector(".rx-mobile-note")?.remove();
      start?.refresh();
      for (const row of form.grid.rows()) if (row.more.comment.value.trim()) {row.copiedComment = true; row.refreshMarks();}
      form.focusEntry();
    } catch {note.textContent = "患者の情報を確認できませんでした。もう一度お試しください。";}
    finally {
      go.disabled = false;
      if (box.isConnected && !current()) note.textContent = "操作者または画面が変わりました。もう一度お試しください。";
    }
  };
  box.append(go, note);
  return box;
}

function rxHeadline(rx, reason = rxVoidKinds()[rx.void_kind] || rx.void_kind) {
  const caution = rx.lines.some(rxUnreadableTiming) ? "服用時点の確認が必要" :
    rx.unreadable_targets ? RX_MISSING_TARGET_LABEL : rx.lines.some(line => line.unreadable_direction) ? "用法の確認が必要" : "";
  const state = rx.voided_at ? `取消し済み（${reason}）` :
    caution || (rx.period_confirmed_at ? "服用期間 確定済み" : "服用期間 確定待ち");
  const from = [rx.institution, rx.department, rx.prescriber].filter(Boolean).join(" ・ ") || "処方元は未登録";
  return el("summary", null, "rx-headline",
    el("span", null, "rx-main-date", el("b", dayLabel(rx.issued_on))),
    el("span", from, "rx-origin"), el("span", `薬剤 ${rx.lines.length}件`), el("span", state, rx.voided_at || caution ? "hc-caution" : "hc-quiet"));
}
// The operator determines which reviewed dispensing links the detail can include.
function rxPrescriptionDetail(patient, id, read = api) {
  return read("hc/pharmacy/prescriptions", {patient, id, actor: hc.actor});
}
function rxHistoryMatches(rx, page, {legacy, editing}) {
  const record = page?.items?.[0], registered = record?.three_layer?.layers?.registered;
  const header = registered?.header;
  if (page?.items?.length !== 1 || record?.patient_id !== rx.patient_id ||
      record.prescription_id !== rx.prescription_id || record.version !== rx.version ||
      (header?.patient_id != null && header.patient_id !== rx.patient_id) ||
      (header?.prescription_id != null && header.prescription_id !== rx.prescription_id) ||
      (header?.version != null && header.version !== rx.version)) return false;
  if ((legacy || editing) && !rxEqual(record.lines, rx.lines)) return false;
  if (editing && (!Number.isSafeInteger(rx.version) || rx.version < 1 || record.voided_at ||
      rxCheckedTargets(record).unreadable_targets)) return false;
  // With neither a paper original nor a remaining link the API omits the projection.
  if (!record.three_layer) return !Object.hasOwn(record, "three_layer") && !rx.paper_origin && !record.paper_origin &&
    !record.has_linked_dispensing && !record.unreadable_targets && rxEqual(record.lines, rx.lines);
  if (!legacy) return true;
  if (!Array.isArray(registered?.lines) || registered.present === false ||
      registered.lines.length !== rx.lines.length) return false;
  return registered.lines.every((row, i) => {
    if (!row) return false;
    const codes = row.portion_codes;
    if (codes == null) return true;
    if (!Array.isArray(codes) || !codes.every(code => typeof code === "string")) return false;
    return !codes.length || codes.length === rxRegisteredPortionRow(rx.lines[i], record, i + 1)?.portions.length;
  });
}

// A correction can take over a pending read. Only a direct handoff to a legacy
// copy or draft can reuse a completed read: linked dispensing documents may
// change without a new prescription version.
function rxHistoryDetails(rx, {current, entry, versions, reload} = {}) {
  const legacy = !rx.three_layer && rx.paper_origin && !rx.paper_origin.trace &&
    rx.lines.some(line => line.portion_codes == null && line.dosage?.portions?.length);
  const {patient, view, mode, actor: listedBy} = hc, range = careRangeGuard();
  const allowed = () => patient === hc.patient && view === hc.view && mode === hc.mode && range() &&
    (!current || current()) && scopeAllowsPatient(rx.patient_id);
  let request;
  const clear = () => {
    request?.release?.();
    if (request) (entry || request.box).classList.remove("actor-restricted");
    request = null;
  };
  const interrupt = message => {
    const {box, read} = request;
    clear();
    // Retire a pending read or a copy choice, never an editor with its own leave guard.
    if (box?.isConnected && allowed() && !box.querySelector(".rx-workspace")) {
      box.replaceChildren(readProblem(message, null, read, allowed));
    }
  };
  const refreshActor = () => {
    if (request && request.actor !== hc.actor) interrupt("操作者が変わりました。処方の詳細を更新してください。");
  };
  const interruptEdit = () => {
    if (request?.editing) interrupt("訂正を中断しました。処方の詳細をもう一度読み込んでください。");
  };
  const load = (render, task = "read", deselect = null) => {
    const copy = task === "copy", editing = task === "edit";
    if (rx.three_layer && !versions && !editing) return render(rx);
    const box = el("div", null, "rx-source-comparison");
    let initial = !editing && rx.three_layer ? rx : null;
    // The entry outlives individual panels and observes even a switch away and back.
    const owner = entry || box;
    owner.refreshActor = owner.refreshActorRead = refreshActor;
    const read = async () => {
      if (!allowed() || (editing && patient !== rx.patient_id)) return;
      box.refreshDispensing = null;
      const start = editing ? entry.closest(".rx-register")?.rxStart : null;
      const {actor} = hc;
      const source = task !== "read" && request?.actor === actor ? request : null;
      // A new panel owns the response even when it is waiting on the same promise.
      request?.release?.();
      const pending = {actor, box, read, editing};
      if (start) pending.release = start.beginEdit(() => {
        clear();
        deselect();
      });
      request = pending;
      owner.classList.add("actor-restricted");
      const active = () => {
        if (request !== pending) return false;
        if (!allowed() || !box.isConnected || !owner.isConnected) clear();
        else refreshActor();
        return request === pending;
      };
      const mismatch = () => {
        clear();
        box.replaceChildren(el("p", "原指示と調剤資料を照合できません。処方履歴を更新してください。", "hc-caution"));
      };
      try {
        // A correction always rereads the edition it is about to change.
        let record = copy && source?.record || initial;
        initial = null;
        if (!record) {
          box.replaceChildren(el("p", "原指示と調剤資料を読み込んでいます。", "hc-quiet", {role: "status"}));
          pending.page = source?.page || rxPrescriptionDetail(rx.patient_id, rx.prescription_id);
          const page = await pending.page;
          if (!active()) return;
          if (!rxHistoryMatches(rx, page, {legacy, editing})) return mismatch();
          if (!page.items[0].three_layer && !editing) {
            clear();
            box.replaceChildren(el("p", "この処方と比較できる調剤資料は見つかりませんでした。", "hc-quiet", {role: "status"}));
            return;
          }
          record = {...rx, three_layer: page.items[0].three_layer};
        }
        if (editing && (!entry.open || !rxCanEnter(rx.patient_id) || (start && !start.idle()))) return interruptEdit();
        const books = record.three_layer?.dispensing_sources;
        if (versions && books?.length) {
          if (!versions.observePrescription(record)) return mismatch();
          // Invalidate the handoff as well as the visible comparison. A draft
          // already started from the prescription owns its own unsaved input.
          const retire = () => {
            if (!versions.superseded(books)) return false;
            box.refreshDispensing = null;
            if (request === pending || request?.record === record) clear();
            // A linked prescription must also recheck the link that opened it.
            if (!box.querySelector(".rx-workspace")) box.replaceChildren(readProblem(
              "調剤資料が更新されました。最新の内容を確認してください。", null, reload || read, allowed));
            return true;
          };
          if (retire()) return;
          box.refreshDispensing = retire;
        }
        const panel = render(record);
        box.replaceChildren(panel);
        if (!entry || !legacy || editing) clear();
        else request = copy ? {actor, record, box, read} : {actor, record};
        if (editing) {
          start?.refresh();
          const selected = entry.querySelector('.rx-nav button[aria-pressed="true"]');
          if (canFocusCareTarget() || (!document.hidden && document.activeElement === selected)) panel.focusEntry?.();
        }
      } catch {
        if (!active()) return;
        clear();
        box.replaceChildren(readProblem("原指示と調剤資料を読み込めませんでした。", null, read, allowed));
      }
    };
    read();
    return box;
  };
  const direct = render => {clear(); return render(rx);};
  return {load, clear, interruptEdit, forCopy: render => legacy ? load(render, "copy") : direct(render),
    forEdit: (render, deselect) => rx.paper_origin || rx.has_linked_dispensing || rx.three_layer?.layers?.dispensed?.present || listedBy !== hc.actor
      ? load(render, "edit", deselect) : direct(render)};
}

function rxReasonUsage(line) {
  const usage = line.unreadable_direction ? ["用法を読み取れません"] : [line.usage, ...rxUsageDetails(line)];
  return [...usage, rxLineCount(line)].filter(Boolean).join("　");
}
function rxReasonSide(label, row, absent) {
  const side = el("div", null, "", el("b", label));
  if (!row) {
    side.append(el("span", absent, "hc-quiet"));
    return side;
  }
  const line = row.line;
  side.append(el("div", null, "", el("strong", [line.drug_name, rxDoseParts(line, row.rx, row.displayPosition || row.position).join(" ／ ")].filter(Boolean).join("　")),
    el("span", rxReasonUsage(line)),
    line.started_on || line.ended_on ? el("div", [line.started_on || "開始未確認", line.ended_on || "終了未確認"].join(" 〜 ")) : null,
    el("div", [row.issued_on, row.institution, row.prescription_id ? "処方" + row.prescription_id + "・第" + row.version + "版" : "入力中",
      row.position + "行目"].filter(Boolean).join("　"), "hc-quiet")));
  return side;
}

// A medication decision belongs to one ordered pair of original instructions.
// Keep the two quantities separate even when the product codes match.
const RX_MED_ROLES = {continue: "継続", new: "新規", temporary: "臨時", bridge: "つなぎ", unknown: "指示不明"};
const RX_MED_RELATIONS = {none: "指定なし", add: "併用追加", total: "変更後の総量", replace: "期間限定の置換",
  switch: "恒久切替", resume: "明示再開", unknown: "関係不明"};
const RX_MED_STOPS = {stop: "中止", hold: "一時休止"};
const RX_MED_CONFIRM = {pending: "未確認", conflict: "矛盾", confirmed: "確認済み"};
const RX_MED_PENDING = {relation: "旧指示との関係", evidence: "根拠", period: "適用期間", timing: "服用時点", target: "対象薬", conflict: "指示の矛盾"};
const RX_MED_WITHDRAW = {withdrawn: "撤回", correction: "訂正", wrong_target: "対象違い"};
const RX_MED_SLOTS = ["waking", "morning", "noon", "evening", "bedtime"];

function rxMedicationLabel(item) {
  if (item.relation === "care_transfer") return "転院（次回要確認）";
  const relation = RX_MED_STOPS[item.relation] || RX_MED_RELATIONS[item.relation];
  return [RX_MED_ROLES[item.role], item.relation === "none" ? "" : relation,
    RX_MED_CONFIRM[item.confirmation] + (item.pending_reason ? "（" + RX_MED_PENDING[item.pending_reason] + "）" : "")]
    .filter(Boolean).join("・");
}

function rxMedicationTerms(item) {
  if (item.relation === "care_transfer") return item.confirmation === "confirmed" && item.evidence === "pharmacist" &&
    rxDoseValidDay(item.starts_on) ? `発効日 ${item.starts_on}　薬剤師が指定` : "転院の指定を確認してください。";
  const source = item.evidence === "prescription" ? "今回の処方" : item.evidence === "change_reason" ?
    `変更理由${item.reason_id}・第${item.reason_version}版` : "根拠不明";
  const start = item.starts_on ? item.starts_on + (RX_TIMINGS[item.first_timing] || "") + "から" : "開始日未確認";
  const end = item.ends_on && item.ends_on + (RX_TIMINGS[item.last_timing] || "") + "まで";
  const timings = RX_MED_SLOTS.filter(key => item.timings?.includes(key)).map(key => RX_TIMINGS[key]);
  return [start, end, timings.join("・") || "原指示の時点", source,
    ["hold", "replace"].includes(item.relation) && "再開には別の指示が必要です。"].filter(Boolean).join("　");
}

function rxMedicationPair(item, before, after) {
  if (item.relation === "care_transfer") return el("div", null, "rx-change-directions",
    rxReasonSide("対象薬", after, "対象を参照できません"));
  const ref = item.previous;
  const missing = ref && [(ref.prescription_id ? `処方${ref.prescription_id}・第${ref.version}版` : "今回"),
    ref.position + "行目を参照できません"].join("・");
  return el("div", null, "rx-change-directions",
    rxReasonSide("旧指示", before, missing || (item.relation === "unknown" ? "対象未確認" : "指定なし")),
    rxReasonSide("今回", after, item.position ? "対象を参照できません" : "薬品行なし"));
}

// The medication API uses display ordinals. The change-reason API uses stored positions,
// which can have gaps. Never use one as the other, or infer a row from a drug name.
function rxMedicationLineMatches(line, other) {
  return !!line?.drug_name && !!other && ["drug_name", "code_system", "drug_code", "rp_no", "line_kind", "direction",
    "usage", "usage_read", "timings", "per_day", "interval_days", "dose", "dosage", "portion_codes", "days", "times",
    "route", "administration",
    "daily_quantity", "quantity_unit", "total_quantity", "total_unit",
    "started_on", "ended_on", "unreadable_direction"].every(k => rxEqual(line[k] ?? null, other[k] ?? null));
}
function rxMedicationDetail(rx, data, version, on) {
  const id = rx.prescription_id;
  const same = version === rx.version;
  const matches = (ref, key, edition, position) => ref?.prescription_id === key && ref.version === edition &&
    ref.position === position && !!ref.line?.drug_name;
  if (data?.patient_id !== rx.patient_id || data.prescription_id !== id || data.version !== version ||
      data.on !== on || data.current_version !== rx.version || data.historical !== !same ||
      !Array.isArray(data.events) || !Array.isArray(data.withdrawals) || !Array.isArray(data.lines) ||
      same && (data.voided !== !!rx.voided_at || data.lines.length !== rx.lines.length ||
        data.events.filter(e => e.prescription_id === id).length !== (rx.medication_changes || []).length) ||
      data.lines.some((ref, i) => !matches(ref, id, version, i + 1) || same && !rxMedicationLineMatches(ref.line, rx.lines[i])) ||
      data.events.some(e => {
        const own = e.prescription_id === id, old = e.item.previous;
        const side = (ref, pos, key = e.prescription_id, edition = e.version) => !ref ? !pos || e.issues.includes("missing_row") :
          matches(ref, key, edition, pos) && (key !== id || edition !== version ||
            rxMedicationLineMatches(ref.line, data.lines[pos - 1]?.line));
        return (own ? e.version !== version || same && !rxEqual(rx.medication_changes?.[e.number - 1], e.item) :
          old?.prescription_id !== id || !same) || !side(e.after, e.item.position) ||
          !side(e.before, old?.position, old?.prescription_id, old?.version);
      }) || same && (rx.medication_changes || []).some((_, i) =>
        !data.events.some(e => e.prescription_id === id && e.number === i + 1))) {
    throw new Error("処方の版と薬の行を照合できません。処方履歴を更新してください。");
  }
  return data;
}

async function rxMedicationOriginals(rx, version = rx.version) {
  const on = siteToday(), {prescription_id: id, patient_id: patient} = rx;
  const response = await api("hc/pharmacy/prescriptions", {patient, id, version, on, part: "medication-changes"});
  const data = rxMedicationDetail(rx, response, version, on);
  if (data.voided !== false) throw new Error("有効な処方を確認できません。処方履歴を更新してください。");
  return {lines: data.lines, events: new Map(data.events.filter(e => e.prescription_id === id).map(e => [e.number, e]))};
}

// Packet evidence belongs to the saved edition. Never turn a dose count into a packet count.
function rxPacketScope(data, events, visit) {
  const {slots, places, pending, unconfirmed} = data;
  if (!slots.length && !pending.length && !data.incomplete_history && !unconfirmed.length) return null;
  const reason = {period_unknown: "期間不明", timing_unknown: "時点不明", place_unknown: "場所不明",
    no_observation: "現物の記録なし", partial_target_confirmation: "一部の薬だけ確認",
    place_overlap: "場所の記録が重複", not_direct: "現認なし", empty_packet: "空包の記録", unclear_result: "現物の区別がつきません",
    legacy_without_packet: "包の内訳なし", packet_count_unknown: "包数不明", stale_observation: "旧記録",
    schedule_unknown: "予定日不明", target_unknown: "対象薬不明", change_unknown: "変更内容を要確認"};
  const reasons = rows => [...new Set(rows.map(row => reason[row.reason] || "現物を要確認"))].join("、");
  const key = line => [line.prescription_id, line.prescription_version, line.position, line.instruction_version].join("/");
  const names = new Map(data.companion_names.map(line => [key(line), line.drug_name]));
  const companions = lines => [...new Set(lines.map(line => names.get(key(line)) ||
    `処方${line.prescription_id}・第${line.prescription_version}版・${line.position}行目`))].join("、");
  const moment = (slot, from) => {
    const date = from && slot.day.slice(0, 4) === from.day.slice(0, 4) ? slot.day.slice(5) : slot.day;
    return date + (RX_TIMINGS[slot.timing] || "（時点未確認）");
  };
  const range = rows => {
    if (!rows.length) return "対象日未確認";
    return moment(rows[0]) + (rows.length > 1 ? "〜" + moment(rows.at(-1), rows[0]) : "");
  };
  // Medication events use display ordinals. Packet targets use stored positions, which can have gaps.
  const eventKey = row => [row.prescription_id, row.version, row.number].join("/");
  const byNumber = new Map(events.map(event => [eventKey(event), event]));
  const slotKey = slot => slot.day + "/" + slot.timing;
  const linesBySlot = new Map();
  let first;
  for (const slot of slots) {
    const lines = new Map();
    for (const {change, target, drug_name, planned_companions} of slot.changes) {
      const event = byNumber.get(eventKey(change));
      if (!event?.before || event.item.relation !== change.relation ||
          event.before.prescription_id !== target.prescription_id || event.before.version !== target.prescription_version ||
          (event.after?.line.drug_name ?? null) !== change.current_drug_name || event.before.line.drug_name !== drug_name) {
        throw new Error();
      }
      first ||= event;
      const other = companions(planned_companions);
      lines.set(eventKey(change) + "/" + key(target), ["変更薬　" + drug_name + "　" + rxMedicationLabel(event.item) +
        (event.after ? " → " + event.after.line.drug_name : ""), other && "予定上の同包薬　" + other].filter(Boolean));
    }
    if (!lines.size) throw new Error();
    linesBySlot.set(slotKey(slot), lines);
  }
  const area = el("div", null, "rx-pack-scope");
  if (slots.length) area.append(el("strong", "旧包の最初の対象　" + moment(slots[0])));
  if (pending.length || data.incomplete_history) area.append(el("p",
    "旧包の対象には未確認の範囲があります。" + reasons(pending), "hc-caution"));
  const detail = el("details", null, "", el("summary", "変更薬と同包薬を確認"));
  bindDisclosureEscape(detail);
  const headers = ["場所", "服用予定", "対象包の候補", "現物確認日"];
  const locations = rowTable(headers, {className: "rx-pack-places", label: "場所ごとの予定と現物"});
  const located = new Set();
  const lineKey = (slot, line) => slotKey(slot) + "/" + key(line);
  const breakdown = (site, rows) => {
    if (!rows.length) return;
    const group = el("section", null, "", el("strong", site?.place || "場所未確認"));
    const actual = new Map();
    for (const packet of site?.candidates || []) {
      const id = slotKey(packet);
      if (!actual.has(id)) actual.set(id, []);
      actual.get(id).push(packet);
    }
    // Keep each date explicit even for an intermittent course. Share only identical explanations.
    let previous, dates, firstDate;
    for (const slot of rows) {
      const id = slotKey(slot), planned = linesBySlot.get(id);
      const lines = [], targets = new Map();
      for (const {change, target, drug_name} of slot.changes) {
        const description = planned.get(eventKey(change) + "/" + key(target));
        if (!description) throw new Error();
        located.add(lineKey(slot, target));
        targets.set(key(target), drug_name);
        lines.push(...description);
      }
      const packets = actual.get(id) || [], confirmed = new Set();
      for (const packet of packets) {
        const matched = packet.matched_targets.map(line => {
          const name = targets.get(key(line));
          if (!name) throw new Error();
          confirmed.add(key(line));
          return name;
        });
        if (!matched.length) throw new Error();
        const seen = companions(packet.copacked_lines);
        lines.push((packets.length > 1 ? "別包　" : "現物　") + matched.join("、") +
          "　1回" + packet.packets + "包の候補" + (seen ? "　同包薬　" + seen : ""));
      }
      const unknown = [...targets].filter(([id]) => !confirmed.has(id)).map(([, name]) => name);
      if (unknown.length) lines.push("現物未確認　" + unknown.join("、") + "（予定のみ）");
      const signature = JSON.stringify(lines);
      if (previous === signature) dates.append("、" + moment(slot, firstDate));
      else {
        firstDate = slot;
        dates = el("p", moment(slot), "hc-note");
        group.append(dates, ...lines.map(text => el("p", text)));
        previous = signature;
      }
    }
    detail.append(group);
  };
  for (const place of places) {
    const known = place.candidate_packet_count;
    const count = known == null ? "包数不明" : known + "包" + (place.unconfirmed.length || !data.complete ? "（確認分）" : "");
    const schedule = el("span", range(place.slots));
    if (place.slots.length) schedule.append("　", el("span", place.slots.length + "回", "rx-pack-count"));
    const amount = el("span", count);
    const names = new Map(place.slots.flatMap(slot => slot.changes.map(row => [key(row.target), row.drug_name])));
    const missingDrugs = [...new Set(place.unconfirmed.flatMap(row =>
      row.target_lines.map(line => names.get(key(line))).filter(Boolean)))];
    const missing = reasons(place.unconfirmed);
    if (missing && missing !== count) {
      const prefix = known != null && missingDrugs.length ? missingDrugs.join("、") + "　" : "";
      amount.append(el("span", prefix + missing, "hc-caution"));
    }
    const dates = [...new Set(place.candidates.map(c => c.observed_at?.slice(0, 10)).filter(Boolean))];
    const row = plainRow([place.place, schedule, amount, dates.join("、") || "未確認"], {rowHeader: true});
    for (const [index, cell] of Array.from(row.children).entries()) cell.dataset.label = headers[index];
    locations.body.append(row);
    breakdown(place, place.slots);
  }
  if (places.length) area.append(locations.table);
  if (!places.length && slots.length) area.append(el("p", "予定" + slots.length + "回　現物の場所・包数は未確認です。", "hc-caution"));
  const unknown = unconfirmed.filter(row => !row.place);
  if (unknown.length) area.append(el("p", "場所未確認　" + reasons(unknown), "hc-caution"));
  breakdown(null, slots.map(slot => ({...slot,
    changes: slot.changes.filter(row => !located.has(lineKey(slot, row.target)))})).filter(slot => slot.changes.length));
  detail.append(el("p", "回収・再セット・服用　未確認", "hc-quiet"));
  const go = el("button", "影響一覧へ", "text-button", {type: "button", onclick: () => visit(go)});
  if (slots.length) area.append(detail);
  area.append(go);
  return {first, area};
}

function rxMedicationHistory(rx, impact, change) {
  let on = change?.day || siteToday(), version = rx.version, resume;
  const states = {future: "適用前", unaffected: "対象外", active: "適用中", ended: "終了", awaiting_resume: "再開待ち",
    superseded: "後の指示に変更済み", pending: "未確認", conflict: "矛盾", unavailable: "参照不能"};
  const applies = {before: "旧指示", after: "今回", both: "旧指示と今回", none: "該当なし", review: "要確認"};
  const issues = {previous_changed: "旧指示の版が変わりました", missing_row: "対象の行を参照できません",
    unreadable_direction: "旧指示の用法や服用時点を読み取れません", reason_unavailable: "変更理由を再確認してください", voided: "取消済みの処方です"};
  const render = async (reload, valid, summary) => {
    impact?.clearPacketReturn?.();
    const returning = resume;
    resume = null;
    const date = el("input", null, "", {type: "date", value: on});
    const edition = el("input", null, "", {type: "number", min: "1", max: String(rx.version), value: String(version)});
    const result = el("div", null, "rx-med-events");
    const box = el("div", null, "rx-med-history");
    const run = el("button", "この日で照合", "button", {type: "button"});
    const check = () => {
      if (!valid()) return;
      if (!date.value || date.validity?.valid === false) return date.focus();
      if (!Number.isInteger(+edition.value) || +edition.value < 1 || +edition.value > rx.version) return edition.focus();
      version = +edition.value;
      on = date.value;
      summary.focus();
      return reload();
    };
    run.onclick = check;
    for (const field of [edition, date]) field.addEventListener("input", () => {
      impact?.clearPacketReturn?.();
      result.replaceChildren(el("p", "「この日で照合」で指定した版と日の指示を確認できます。", "hc-quiet"));
    });
    box.append(el("div", null, "rx-med-fields", rxLabeled("照合日", date),
      rx.version > 1 ? rxLabeled(`処方の版（1〜${rx.version}）`, edition) : null, run), result);
    const page = await api("hc/pharmacy/prescriptions", {patient: rx.patient_id, part: "medication-changes",
      id: rx.prescription_id, version, on});
    if (!valid()) return;
    const data = rxMedicationDetail(rx, page, version, on);
    result.append(el("p", `照合日 ${on}　処方${rx.prescription_id}・第${version}版` +
      (data.historical ? "（当時の記録）" : "") + (data.voided ? "（取消済み）" : ""), "hc-note"));
    if (!data.events.length) result.append(el("p", "この版に関連する薬ごとの変更は見つかりません。", "hc-quiet"));
    let packets;
    if (impact && !data.historical && !data.voided && data.events.some(e => e.item.previous)) {
      const allowed = () => !impact.hidden && impact.canReadPackets();
      const unavailable = () => el("p", "旧包の範囲を取得できません。現物と処方の版を確認してください。", "hc-caution");
      if (!allowed()) result.append(el("p", "旧包の照合には薬剤師のログインが必要です。", "hc-quiet"));
      else try {
        const response = await api("hc/pharmacy/change-impact", {patient: rx.patient_id,
          prescription: rx.prescription_id, version, part: "packets"});
        if (!valid() || !allowed()) return;
        if (response.patient_id !== rx.patient_id || response.prescription_id !== rx.prescription_id ||
            response.version !== version || response.voided_at || !response.revision) throw new Error();
        packets = rxPacketScope(response, data.events, target => {
          if (!valid() || !allowed() || !result.contains(target)) return;
          const expanded = packets.area.querySelector("details")?.open;
          impact.openFromPacket(target, () => {
            if (!valid() || !allowed() || !result.contains(target)) return;
            resume = {expanded};
            summary.focus();
            return reload();
          });
        });
        if (packets && !packets.first) result.append(packets.area);
      } catch (error) {
        if (reload.onDenied(error) || !valid()) return;
        if (error?.code === "version_conflict") throw error;
        result.append(unavailable());
      }
    }
    let selected;
    for (const event of data.events) {
      const {prescription_id, version: recorded, number, item, before, after, issues: warnings, timings} = event;
      const match = change && prescription_id === rx.prescription_id && recorded === rx.version && number === change.number &&
        item.starts_on === on && item.confirmation === "confirmed";
      const title = el("strong", `処方${prescription_id}・第${recorded}版　変更${number}　${match ? on : "照合日"}の服用時点`);
      if (match) selected = el("p", null, "", title);
      const entry = el("section", null, "rx-change-entry", match ? selected : title);
      for (const issue of warnings) entry.append(el("p", issues[issue] || "原指示を確認してください。", "hc-caution"));
      for (const slot of RX_MED_SLOTS) {
        const value = timings[slot];
        const warning = !states[value?.state] || !applies[value?.applies] || value.applies === "review";
        entry.append(el("p", [RX_TIMINGS[slot], states[value?.state] || acquisitionLabel("not_fetched"), applies[value?.applies] || "要確認"].join("　"),
          warning ? "hc-caution" : ""));
      }
      entry.append(el("p", "記録時の指示　" + rxMedicationLabel(item), "hc-note"),
        el("p", rxMedicationTerms(item)));
      if (packets?.first === event) entry.append(packets.area);
      entry.append(rxMedicationPair(item, before, after));
      result.append(entry);
    }
    for (const row of data.withdrawals) result.append(el("button",
      `第${row.version}版・変更${row.number}（${RX_MED_WITHDRAW[row.reason]}）の記録を見る`, "text-button", {
        type: "button", onclick: () => {edition.value = String(row.version); return check();}}));
    if (change) {
      if (!selected) throw new Error("指図の変更日と変更番号を照合できません。指図を開き直してください。");
      box.orderFocus = selected;
      change = null;
    }
    if (returning && packets) box.afterMount = () => {
      const detail = packets.area.querySelector("details");
      if (detail && returning.expanded) detail.open = true;
      const target = packets.area.querySelector("button");
      target.focus();
      target.scrollIntoView?.({block: "nearest"});
    };
    return box;
  };
  const panel = pharmacyReadPanel(rx.patient_id, "薬ごとの変更と服用時点を照合", (reload, valid, summary) => {
    const read = () => render(reload, valid, summary);
    return change ? change.read(summary, valid, read) : read();
  }, {className: "review-evidence rx-med-details"});
  if (impact) {
    panel.onReferenceInvalid = error => impact.onReferenceInvalid?.(error);
    panel.addEventListener("toggle", () => {
      if (!panel.open) {change = null; impact.clearPacketReturn();}
    });
  }
  return panel;
}

// A referenced prescription or reason can change independently of this edition.
// Check every link in one read for this review, never one request per row.
async function rxPeriodReferences(rx, checks) {
  const anchor = checks[0].status;
  const {visible} = rxWriteScope(anchor, rx.patient_id);
  // reviewAction mounts these controls synchronously. Lock only this dialog's
  // submit action, leaving the return button and timing table available.
  await Promise.resolve();
  if (!visible()) return;
  const dialog = anchor.closest("dialog");
  if (!dialog) return;
  const submit = Array.from(dialog.querySelectorAll("button")).find(button => button.type === "submit" && !button.disabled);
  if (submit) submit.disabled = true;
  const result = await rxMedicationOriginals(rx).catch(() => null);
  if (!visible()) return;
  let ready = true;
  for (const {number, status, label} of checks) {
    const event = result?.events.get(number), issues = event?.issues;
    const unreadable = event?.before?.line?.unreadable_direction || Array.isArray(issues) && issues.includes("unreadable_direction");
    if (Array.isArray(issues) && !issues.length && !unreadable) {
      status.textContent = label + "を照合しました。";
      status.className = "hc-note";
      continue;
    }
    ready = false;
    if (!Array.isArray(issues)) {
      status.textContent = label + "を照合できません。処方履歴を更新してください。";
    } else if (unreadable || issues.includes("previous_changed") || issues.includes("missing_row")) {
      const problem = unreadable ? "旧指示の用法や服用時点を読み取れない" : "旧指示を確認できない";
      status.textContent = `薬の変更${number}　現在は要確認です。${problem}ため、服用期間を確定できません。処方を訂正してください。`;
    } else if (issues.includes("reason_unavailable")) {
      status.textContent = "現在は要確認です。変更理由を参照できないため、服用期間を確定できません。処方を訂正してください。";
    } else {
      status.textContent = "現在は要確認です。旧指示と変更理由を再確認してください。";
    }
  }
  if (submit && ready) submit.disabled = false;
}

// Keep decisions visible beside the timing table even when it is closed.
// An old-only stop or hold can refer to a drug absent from this edition.
function rxSavedDoseTables(read, {history = false} = {}) {
  const rx = read(), tables = [rxTable(rx.lines, rx)];
  if (rx.prescription_id && rx.version && rx.void_kind !== "wrong_patient") {
    const checks = [];
    for (const [index, item] of (rx.medication_changes || []).entries()) {
      const {previous, position} = item, pos = position || previous?.position;
      const target = !position && previous?.prescription_id ?
        `旧指示　処方${previous.prescription_id}・第${previous.version}版・${previous.position}行目` :
        [!position && "旧指示", pos + "行目", rx.lines[pos - 1]?.drug_name || "対象を参照できません"].filter(Boolean).join("　");
      const note = el("p", null, item.confirmation === "confirmed" ? "rx-med-note hc-note" : "rx-med-note hc-caution");
      if (!history && (item.reason_id || previous)) {
        const label = [previous && "旧指示", item.reason_id && "変更理由"].filter(Boolean).join("と");
        const status = el("strong", label + "を照合中です。", "hc-caution", {role: "status"});
        checks.push({number: index + 1, status, label});
        note.append(status, "　");
      }
      note.append([target, "記録時", rxMedicationLabel(item), rxMedicationTerms(item)].join("　"));
      tables.push(note);
    }
    if (checks.length) rxPeriodReferences(rx, checks);
  }
  // Keep the original drugs and decisions visible without projecting a partial schedule.
  if (!rx.lines.some(rxUnreadableTiming)) tables.push(rxDoseTable(read));
  return tables;
}

const rxNeedsSourceRead = rx => !rx.three_layer && (rx.paper_origin || rx.has_linked_dispensing) &&
  !rx.lines.some(rxUnreadableTiming);

function rxReadView(rx, {dispense, impact, change, details = rxHistoryDetails(rx), targetWarningShown = false, cautionNode, numbered = true} = {}) {
  rx = rxCheckedTargets(rx);
  const info = rxEntryInfo(rx);
  // The patient sheet names a prescription by its date and origin, not an internal number.
  const edition = numbered ? rxPrescriptionEditionLabel(rx) : "";
  const heading = [edition ? el("strong", edition) : null, info];
  const header = dispense ? el("div", null, "rx-dispense", el("div", null, "", heading), dispense) : heading;
  const tables = rxSavedDoseTables(() => rx, {history: true});
  const view = el("div", null, "rx-read", header, ...tables);
  if (!targetWarningShown) rxAppendInstructions(view, rx);
  if (rx.prescription_id && rx.version && rx.void_kind !== "wrong_patient") {
    view.append(rxMedicationHistory(rx, impact, change));
  }
  if (rx.three_layer || rxNeedsSourceRead(rx)) view.append(details.load(record => {
    // Keep the search hit, keyboard focus and an open timing table in place.
    rx = record;
    for (const note of tables.flatMap(node => [...node.querySelectorAll(".rx-portion-note")])) {
      const position = Number(note.dataset.position);
      note.textContent = rxPortionLabel(rx.lines[position - 1], rx, position);
    }
    return rxThreeLayerView(rx.three_layer);
  }));
  // The patient's own cautions sit on the same screen as every prescription detail:
  // a note about the person changes how the lines are read.
  const caution = ledgerPatient(rx.patient_id)?.caution_note;
  if (cautionNode) view.prepend(cautionNode);
  else if (caution) view.prepend(el("p", `患者の注意事項　${caution}`, "rx-patient-caution"));
  if (rx.lines.some(line => line.unreadable_direction && !rxUnreadableTiming(line))) {
    const advice = rxHistoryProblem(rx) || targetWarningShown ? "" : rx.voided_at
      ? "取消しを戻すときは、原本で用法を確認してください。" : "「直す」で原本と照らし合わせて入力してください。";
    view.prepend(el("p", "一部の用法を読み取れません。" + advice, "hc-caution"));
  }
  if (rx.note) view.append(el("p", rx.note, "hc-note"));
  return view;
}
function rxSheetEntry(rx, expanded) {
  const headline = rxHeadline(rx), entry = el("details", null, "rx-record", headline);
  const current = rxPaperReadGuard();
  const show = () => {
    if (entry.childElementCount !== 1 || !current()) return false;
    entry.append(rxReadView(rx, {numbered: false}));
    return true;
  };
  // Wait for the initial toggle before starting a read: the sheet may restore this row as closed first.
  entry.ontoggle = () => {if (entry.open && entry.isConnected) show();};
  entry.open = expanded;
  if (expanded && !rxNeedsSourceRead(rx)) show();
  const {patient_id: patient, prescription_id: id, version} = rx, edition = rxEditionKey(rx);
  const label = rxPrescriptionEditionLabel(rx) || RX_NUMBER_MISSING;
  // The patient sheet keeps an open row open by these, across a re-read. See sheetDetailsKey.
  entry.sheetRecord = {key: edition && `rx:${patient}:${edition}`, id: edition && `rx:${patient}:${id}`,
    edition: `第${version}版`, label: edition ? label : `${dayLabel(rx.issued_on)}の処方（${label}）`,
    heading: rxSameHeading(rx) + (rx.prescriber || ""), recheck: "「処方歴を開く」で確かめてください。", show,
    showNumber: () => headline.querySelector(".rx-main-date").append(el("small", label, "hc-quiet"))};
  return entry;
}
// Rule-based date candidates for the next visit after a prescription arrived (#690).
// The rules only offer; a person adopts anything in the schedule itself. A candidate only opens that day's schedule.
function scheduleDayButton(label, day, accessible = label) {
  const button = el("button", label, "text-button", {type: "button"});
  button.setAttribute("aria-label", accessible);
  button.onclick = () => setScreen("visits", {date: day});
  return button;
}
function rxVisitCandidates(rx, reload) {
  const box = el("div", null, "rx-visit-candidates");
  // The live region is in place before the read so the loading text is announced.
  const status = el("p", "", "hc-quiet", {role: "status"}), result = el("div");
  box.append(status, result);
  let turn = 0;
  const load = async () => {
    const now = ++turn;
    status.textContent = "訪問候補を読み込んでいます…";
    result.replaceChildren();
    try {
      const reply = await api("hc/pharmacy/visit-candidates", {prescription_id: rx.prescription_id, expected_version: rx.version});
      if (turn !== now || !box.isConnected) return;
      status.textContent = "";
      const data = reply?.candidates;
      const validDay = day => typeof day === "string" && Number.isFinite(dayOf(day).getTime()) && shiftDay(day, 0) === day;
      if (!Array.isArray(data?.candidates) || (data.first_dosing_day !== null && !validDay(data.first_dosing_day)) ||
          !data.candidates.every(slot => validDay(slot?.date) && slot.date <= data.first_dosing_day &&
            /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(slot.start) && Number.isSafeInteger(slot.staff_id) && slot.staff_id > 0)) {
        result.replaceChildren(readProblem("訪問候補を読み込めませんでした。", null, load));
        return;
      }
      if (data.prescription_id !== rx.prescription_id || data.patient_id !== rx.patient_id ||
          !Number.isInteger(data.version) || data.version !== rx.version) {
        result.replaceChildren(readProblem("処方と候補を照合できませんでした。処方の記録の表示を更新してください。", null, reload));
        return;
      }
      const start = data.first_dosing_day ? dayLabel(data.first_dosing_day) : "未定";
      const basis = data.derived_from_issue ? `開始日未入力　交付翌日（${start}）まで` : `服用開始　${start}`;
      const nodes = [el("p", basis + (data.patient_absent ? "　不在日は除外" : ""), "hc-note")];
      const candidates = data.candidates;
      if (!candidates.length) {
        const day = data.first_dosing_day && data.first_dosing_day > siteToday() ? data.first_dosing_day : siteToday();
        const past = data.first_dosing_day && data.first_dosing_day < siteToday();
        nodes.push(el("p", past ? "候補の対象期間は過ぎています。" : "空きの候補はありませんでした。", "hc-quiet"),
          scheduleDayButton("予定表で別の日を探す", day, `予定表で別の日を探す（${longDay(day)}から）`));
      } else {
        const list = el("ul", null, "hc-list");
        for (const candidate of candidates) {
          list.append(el("li", null, "", [dayLabel(candidate.date), candidate.start, staffLabel(candidate.staff_id)].join("　"), " ",
            scheduleDayButton("この日で予定表を開く", candidate.date, `${longDay(candidate.date)}の予定表を開く`)));
        }
        nodes.push(list);
      }
      result.replaceChildren(...nodes);
    } catch (error) {
      if (turn !== now || !box.isConnected) return;
      status.textContent = "";
      if (["version_conflict", "prescription_voided", "not_found"].includes(error?.code)) {
        result.replaceChildren(readProblem("処方が変更または取り消された可能性があります。処方の記録の表示を更新してください。", null, reload));
      } else {
        result.replaceChildren(readProblem("訪問候補を読み込めませんでした。", error, load));
      }
    }
  };
  load();
  return box;
}

function rxCanEnter(patientId) {
  return hc.enabled && hc.meta?.modules?.some(module => module.name === "pharmacy") &&
    canWriteNonclinical() && scopeAllowsPatient(patientId);
}

// The saved prescription and dispensing order open the same review. A draft has
// neither the server edition nor this write path.
function rxZeroDispenseReview(rx, current, {focusKey = null, onSaved = null} = {}) {
  const {patient_id: patient, prescription_id: prescription, version} = rx;
  const summary = el("summary", "今回記載のない薬を確認");
  const status = el("p", "", "hc-quiet", {role: "status"}), body = el("div");
  const root = el("details", null, "rx-record rx-estimate-source rx-zero-review actor-restricted", summary, status, body);
  const reads = sectionRuntime({turn: 0}, "turn");
  const permitted = () => root.isConnected && root.open && current() && scopeAllowsPatient(patient) &&
    !rx.voided_at && rx.patient_id === patient && rx.prescription_id === prescription && rx.version === version;
  const clinical = () => hc.resident && canConfirmClinical() && rxProfession();
  const read = async (get, signal) => {
    const data = await get("hc/pharmacy/zero-dispense-followups", {patient, prescription, version}, {signal});
    if (data.status === "ok" && (data.current_id !== prescription ||
        data.display_context?.patient_id !== patient || rx.issued_on && data.display_context.issued_on !== rx.issued_on ||
        !data.issue_versions?.some(([id, v]) => id === prescription && v === version))) throw new Error();
    return data;
  };
  const clear = () => {
    reads.cancel();
    status.textContent = "";
    body.replaceChildren();
  };
  const same = (item, ref) => rxUnlistedKey(item) === rxUnlistedKey(ref) && item.revision === ref.revision;
  const load = async (returnKey = null) => {
    clear();
    if (!permitted()) return;
    const scope = careOperatorReadGuard(), authorized = clinical();
    const request = reads.begin(() => permitted() && scope() && authorized === clinical());
    const valid = request.current;
    const denied = error => {
      if (!valid() || !pharmacyReferenceDenied(error)) return false;
      clear();
      root.open = false;
      root.replaceChildren(el("summary", "閲覧権限を確認してください。"));
      root.ontoggle = null;
      root.onReferenceInvalid?.(error);
      return true;
    };
    const get = async (...args) => {
      try {return await api(...args);}
      catch (error) {denied(error); throw error;}
    };
    status.textContent = "今回の記載を照合しています…";
    const refresh = () => load(returnKey);
    try {
      const data = await read(get, request.signal);
      if (!valid()) return;
      const review = rxUnlistedReview(data);
      if (review.status !== "ok") {
        status.textContent = "";
        body.append(readProblem(rxUnlistedStatus(review), null, refresh));
        return;
      }
      const selected = list => list.filter(item => item.source_info && (!focusKey || same(item, focusKey)));
      const items = selected(review.items), done = selected(review.confirmed);
      if (focusKey && items.length + done.length !== 1) {
        summary.textContent = "今回記載のない薬を確認";
        status.textContent = "この薬の確認対象か根拠が変わりました。最新の処方と調整の記録を確認してください。";
        return;
      }
      status.textContent = rxUnlistedStatus(focusKey ? {status: "ok", items, confirmed: done, held: []} : review, true);
      if (!focusKey) body.append(...rxUnlistedHeld(review.held));
      const history = el("details", null, "rx-estimate-source", el("summary", "確認の記録を見る"));
      const names = new Map();
      for (const row of [...review.items, ...review.confirmed]) {
        const name = rxSourceFold(row.source_info?.drug_name);
        names.set(name, (names.get(name) || 0) + 1);
      }
      let destination;
      for (const item of [...items, ...done]) {
        const confirmed = done.includes(item);
        const [heading, ...notes] = rxUnlistedEvidence(item);
        const area = el("section", null, "rx-evidence", heading, ...notes);
        if (confirmed) area.append(el("p", "確認済み　" + (item.review?.reason || "理由未取得")));
        const returning = returnKey && rxUnlistedKey(item) === returnKey;
        if (returning) {destination = heading; history.open = confirmed;}
        (confirmed ? history : body).append(area);
        if (item.inquiry?.issue) area.append(el("p", authorized ?
          "照会先の処方か回答が変わりました。関連付けを取り消して選び直してください。" :
          "照会先の処方か回答が変わりました。薬剤師が確認します。", "hc-caution"));
        if (item.inquiry) area.append(pharmacyEvidence("照会を見る", async () => {
          if (!valid()) return null;
          const {items} = await get("hc/pharmacy/inquiries", {patient, id: item.inquiry.inquiry_id});
          const row = items?.length === 1 && items[0];
          if (!valid() || row?.patient_id !== patient || row.inquiry_id !== item.inquiry.inquiry_id ||
              row.version !== item.inquiry.version || row.kind !== "inquiry" || row.category !== "residual" ||
              row.target_wrong_patient || row.reflected_wrong_patient) return null;
          const entry = inquiryEntry(row, null, {readOnly: true});
          entry.open = true;
          return entry;
        }, refresh));
        if (authorized) area.append(rxZeroDispenseActions(rx, item, confirmed, data.issue_versions, {
          active: () => valid() && clinical() && area.isConnected && (!confirmed || history.open),
          unique: names.get(rxSourceFold(item.source_info.drug_name)) === 1,
          read: () => read(get, request.signal), get, denied, refresh: () => load(rxUnlistedKey(item)), onSaved: record => {
            if (permitted() && scope() && clinical()) return onSaved?.(record);
          },
        }));
        else if (!confirmed) area.append(el("p", "薬剤師が確認します。", "hc-quiet"));
      }
      if (done.length) body.append(history);
      if (returnKey && document.activeElement === document.body) (destination || summary).focus();
    } catch (error) {
      if (!valid()) return;
      status.textContent = "";
      body.replaceChildren(readProblem("今回の記載を照合できませんでした。", error, refresh));
    }
  };
  root.ontoggle = () => load();
  root.refreshActor = root.refreshActorRead = root.refreshStaff = () => {
    clear();
    root.open = false;
    summary.textContent = "今回記載のない薬を確認";
  };
  root.entryVisibility = covered => covered ? clear() : root.open && load();
  bindDisclosureEscape(root);
  return root;
}

function rxZeroDispenseActions(rx, item, confirmed, editions, {active, unique, read, get, denied, refresh, onSaved}) {
  const {source_prescription_id, source_prescription_version, source_position, revision, source_info: source} = item;
  const {patient_id, prescription_id, version: prescription_version} = rx;
  const target = {patient_id, prescription_id, prescription_version, source_prescription_id,
    source_prescription_version, source_position, revision};
  const actions = recordActions("今回の記載を確認", refresh);
  const changed = decision => {
    const action = {confirm: "確認済み", inquire: "照会に関連付け済み", withdraw: "確認・関連付けの取消済み"}[decision?.action];
    const prior = action && decision.created_by ? staffLabel(decision.created_by) + "の記録は「" + action + "」です。" : "";
    return "確認の根拠が変わりました。" + prior + "最新の記録を確認してください。";
  };
  const perform = (action, label, inquiry) => el("button", label, "button", {type: "button", onclick: () =>
    actions.submit(async () => {
      const latest = rxUnlistedReview(await read());
      const live = (confirmed ? latest.confirmed : latest.items).find(row => rxUnlistedKey(row) === rxUnlistedKey(item));
      if (!live || live.revision !== revision || live.state !== item.state ||
          live.inquiry?.inquiry_id !== item.inquiry?.inquiry_id || live.inquiry?.version !== item.inquiry?.version ||
          live.review?.review_id !== item.review?.review_id) {
        const other = [...latest.items, ...latest.confirmed].find(row => rxUnlistedKey(row) === rxUnlistedKey(item));
        return {notice: changed(other?.state === "pending" && other.review?.action !== "withdraw" ? null : other?.review), stale: true};
      }
      const key = newRequestKey();
      if (!key) return {notice: "保存に必要な操作番号を作れません。接続環境を確認してください。"};
      const fields = [rxPatient(patient_id), ["今回の処方日", rx.issued_on], ["薬", [source.drug_name, source.strength].filter(Boolean).join(" ")],
        ["元の処方", [source.issued_on, source.institution, source.department, "第" + source_prescription_version + "版・" + source_position + "行目"].filter(Boolean).join("　")]];
      const review = {title: label, fields, accept: label};
      const values = {...target, action};
      if (inquiry) {
        fields.push(["照会", inquiry.content], ["照会日時", inquiry.sent_at]);
        Object.assign(values, {inquiry_id: inquiry.inquiry_id, inquiry_version: inquiry.version});
      } else if (action === "withdraw") review.reason = {label: "取り消す理由（必須）", limit: 200};
      else {
        const reason = pickList([["", "理由を選択"], ["原本を照合", "原本を照合"], ["照会の回答を確認", "照会の回答を確認"], ["その他", "その他"]]);
        const note = el("textarea", null, "", {rows: 2, maxLength: 200});
        review.controls = [reviewField("確認理由（必須）", reason), reviewField("補足（その他は必須）", note)];
        review.collect = problems => {
          const text = note.value.trim(), result = [reason.value, text].filter(Boolean).join("　");
          const issues = !reason.value ? [{input: reason, text: "確認理由を選んでください。"}] :
            reason.value === "その他" && !text ? [{input: note, text: "確認理由を補足してください。"}] :
            result.length > 200 ? [{input: note, text: "理由と補足を合わせて200字以内にしてください。"}] : [];
          return problems.show(issues) ? null : result;
        };
      }
      return {op: "pharmacy/zero-dispense.review", review, onDenied: denied, staleNotice: error => changed(error.priorDecision),
        isStale: error => error.code === "bad_transition" ||
          error.code === "invalid_fields" && error.fields.includes("inquiry_id"),
        body: reason => ({request_key: Date.now() + "-" + key, values: {...values, reason: inquiry ? "" : reason}}),
        verify: ({record}) => record?.review_id > 0 && Object.keys(values).every(k => record[k] === values[k]),
        onResult: async ({record}) => {
          actions.controls.disabled = true;
          await refresh();
          await onSaved(record);
        }};
    }, {guard: active})});
  if (confirmed || item.state === "inquiring" || item.state === "answered") {
    if (item.state !== "inquiring") actions.controls.append(perform(confirmed ? "withdraw" : "confirm",
      confirmed ? "確認を取り消す" : "確認結果を記録"));
    if (!confirmed) actions.controls.append(perform("withdraw", "照会との紐付けを取り消す"));
  } else if (item.state === "pending") {
    actions.controls.append(perform("confirm", "確認結果を記録"));
    if (!unique) {
      actions.controls.append(el("p", "同じ名前の薬が複数あるため、照会を特定できません。", "hc-quiet"));
      return actions.box;
    }
    actions.controls.append(pharmacyEvidence("既存の照会を選ぶ", async () => {
      const choices = el("div");
      let reviewed = false, unknown = false;
      const sources = new Map([...editions, [source_prescription_id, source_prescription_version]]);
      for (const [prescription, version] of sources) {
        let offset = 0, revision;
        while (active()) {
          const result = await get("hc/pharmacy/inquiries.of-prescription", {patient: patient_id, prescription, offset});
          if (!active() || !result.items.length && result.more ||
              offset && (!revision || revision !== result.history_revision)) return null;
          revision = result.history_revision;
          for (const row of result.items) {
            if (row.patient_id !== patient_id || row.prescription_id !== prescription || row.sent_prescription_version !== version ||
                row.kind !== "inquiry" || row.status !== "sent" || row.category !== "residual" || row.target_wrong_patient ||
                row.target_voided_at || row.reflected_wrong_patient || row.target_current_version !== version ||
                rxSourceFold(row.target_drug) !== rxSourceFold(source.drug_name)) continue;
            // Withdrawing releases the medicine for review, never the inquiry's history.
            if (row.zero_dispense_reviewed === true) {reviewed = true; continue;}
            if (row.zero_dispense_reviewed !== false) {unknown = true; continue;}
            choices.append(inquiryEntry(row, null, {readOnly: true}), perform("inquire", "照会" + row.inquiry_id + "に結ぶ", row));
          }
          if (!result.more) break;
          offset += result.items.length;
        }
      }
      if (unknown) choices.append(readProblem("照会の関連付け履歴を確認できませんでした。", null, refresh));
      else if (!choices.childElementCount) choices.append(el("p", reviewed ?
        "関連付け済みの照会は、取り消した後も再選択できません。" :
        "元の処方と今回の処方に、関連付けられる照会が見つかりません。"));
      return choices;
    }, refresh));
  }
  return actions.box;
}

function rxEntry(rx, reload, initial = "read", invalidate = null, current = null, versions = null) {
  rx = rxCheckedTargets(rx);
  const item = el("details", null, "rx-record");
  item.registerVersion = rx.version;
  const scope = careRangeGuard();
  function clearVoidedSelection() {
    if (!current?.() || !scope() || !scopeAllowsPatient(rx.patient_id)) return;
    const target = pharmacyTarget(rx.patient_id, current);
    if (target.prescription !== rx.prescription_id) return;
    pharmacySelectWork(current, {...pharmacyWithoutPrescription(target), current: scope});
  }
  if (rx.voided_at) clearVoidedSelection();
  function dispense() {
    if (!scope() || !scopeAllowsPatient(rx.patient_id) || (current && !current())) return;
    const target = current ? pharmacyTarget(rx.patient_id, current) : {patient: rx.patient_id};
    const selected = {...target, prescription: rx.prescription_id, prescriptionVersion: rx.version};
    if (target.prescription === rx.prescription_id) return pharmacyDispensingTarget(selected);
    return pharmacyDispensingTarget({...selected, order: null, orderKind: null, sourceOnly: Boolean(target.visit)});
  }
  // Replace this entire history entry: all its actions close over the same reviewed version.
  const openLatest = latest => {
    invalidate?.();
    versions?.observePrescription(latest);
    const next = rxEntry(latest, reload, latest.voided_at || rxHistoryProblem(latest) ? "read" : "edit", invalidate, current, versions);
    item.parentNode.insertBefore(next, item);
    item.remove();
    next.open = true;
    next.querySelector("summary")?.focus();
  };
  const actor = hc.staff.find(person => person.staff_id === rx.voided_by);
  const headline = rxHeadline(rx);
  const reference = [rx.prescription_kind && RX_KINDS[rx.prescription_kind], "処方ID " + rx.prescription_id];
  headline.querySelector(".rx-main-date").append(el("small", reference.filter(Boolean).join(" ・ "), "hc-quiet"));
  const content = el("div", null, "rx-content");
  item.append(headline, content);
  item.openRegisterLine = (work, number) => {
    if (!current?.() || !work?.current?.() || current.workTarget !== work || work.section !== "prescriptions" ||
        !scopeAllowsPatient(rx.patient_id) || work.patient !== rx.patient_id || work.prescription !== rx.prescription_id ||
        work.prescriptionVersion !== rx.version || !Number.isSafeInteger(rx.version) || rx.version < 1 || rx.voided_at ||
        initial !== "read" || content.childElementCount || !Number.isSafeInteger(number) || number < 1 ||
        number > RX_MAX_LINES || !rx.lines[number - 1]) return null;
    // The native toggle event arrives later. Build the same read view now, while the register still owns focus.
    item.open = true;
    showContent();
    const row = content.querySelector(".rx-table").querySelector("tbody").children[number - 1];
    row.tabIndex = -1;
    row.classList.add("register-search-hit");
    row.children[1].append(el("small", `処方ID ${rx.prescription_id} 第${rx.version}版・${number}行目`, "hit-reason"));
    return row;
  };
  function orderChange(work, ref) {
    if (!ref.change || work.prescription !== rx.prescription_id || work.prescriptionVersion !== rx.version) return null;
    const active = () => item.open && current() && current.workTarget === work && work.current() &&
      ref.current() && hc.patient === work.patient && hc.resident && rxProfession() && scopeAllowsPatient(work.patient);
    const {number, day, timing} = ref.change;
    if (ref.destination === "change_history") return {number, day, current: active, read};
    if (ref.destination !== "pack_review") return null;
    const saved = rx.medication_changes?.[number - 1];
    // The impact list has the original change fields, but no change number or stored packet position.
    const sameChange = candidate => saved?.confirmation === "confirmed" &&
      ["confirmation", "relation", "previous", "timings", "starts_on", "first_timing", "ends_on", "last_timing"]
        .every(key => rxEqual(candidate[key], saved[key]));
    const unique = saved && rx.medication_changes.filter(sameChange).length === 1;
    const matches = candidate => unique && sameChange(candidate) &&
      (saved.previous?.prescription_id == null || candidate.origin_position === saved.previous.position);
    return {...ref.change, patient: work.patient, prescription: rx.prescription_id, version: rx.version,
      kind: "pack_review", label: `変更${number}　${day}${RX_TIMINGS[timing]}`, current: active, matches, read, focus};

    // Keep the loading position stable. Only reveal the result (or the retry below the
    // summary) if the operator is still waiting here, including on a manual retry.
    function focus(target) {
      if (!active() || item.closest("[hidden]") || !target?.isConnected) return;
      target.tabIndex = -1;
      focusReadingStart(target);
    }
    async function read(summary, valid, render) {
      const origin = document.activeElement;
      const finish = watchActionFocus(origin, {reading: true});
      let result;
      try {
        if (!active()) throw new Error("指図の確認先を開き直してください。");
        result = await render();
        if (!active()) throw new Error("指図の確認先を開き直してください。");
        return result;
      } finally {
        if (finish() && valid() && active() && !item.closest("[hidden]") &&
            (origin === summary || origin === document.body || origin?.closest(".read-problem"))) {
          if (!result) focusReadingStart(summary);
          else if (result.orderFocus) result.afterMount = () => focus(result.orderFocus);
        }
      }
    }
  }
  const details = rxHistoryDetails(rx, {current, entry: item, versions});
  // A patient refresh or a change of panel cannot revive a refused prescription edition.
  const period = {};
  // The row survives tasks without a confirmation panel. Keep the hold, but
  // never let a read from before another interruption release it.
  item.entryVisibility = covered => {
    if (covered && period.check) period.check = {...period.check, reading: null};
  };
  item.ontoggle = showContent;
  function showContent() {
    if (!item.open) {
      details.interruptEdit();
      content.querySelector(".rx-copy")?.clearCopy();
      content.querySelector(".rx-zero-review")?.refreshActorRead();
      return;
    }
    if (content.childElementCount) {
      // Opening a folded correction directly must also park the scan first.
      if (content.querySelector(".rx-workspace")?.hidden && !item.closest(".rx-register")?.rxStart?.resumeEntry()) {
        item.open = false;
      }
      return;
    }
    if (rx.voided_at && (rx.void_note || actor)) content.append(el("p", [
      rx.void_note && `取消しメモ　${rx.void_note}`, actor && `記録者　${staffRef(actor)[1]}`
    ].filter(Boolean).join(" ／ "), "hc-caution"));
    const readable = rxCanReusePrescription(rx);
    const writable = rxCanEnter(rx.patient_id);
    const correctable = writable && !rxHistoryProblem(rx);
    // recordTasks builds a panel only after the user has agreed to leave any editor.
    const otherTask = (label, make) => [label, () => {
      details.clear();
      return make();
    }];
    const panels = new Map([["read", otherTask("内容", () => {
      const action = readable && !rx.voided_at && el("button", writable ? "この処方で調剤" : "調剤ボードを見る",
        "button", {type: "button", onclick: dispense});
      const work = current?.workTarget;
      const ref = work?.orderReference;
      const selected = ref && work.order && work.patient === rx.patient_id && ref.prescription === rx.prescription_id &&
        ref.version === rx.version && !rx.voided_at && current() && work.current() && ref.current() && hc.resident && rxProfession();
      const change = selected && orderChange(work, ref);
      const place = change?.kind === "pack_review" ? change :
        selected && ref.destination === "inquiry" ? {patient: work.patient, prescription: rx.prescription_id,
          version: rx.version, kind: "inquiry", id: ref.inquiry, current: ref.current} : work?.impact;
      const impact = rxChangeImpact(rx.patient_id, rx.prescription_id, rx.version, place);
      const view = rxReadView(rx, {dispense: action, details, impact,
        change: ref?.destination === "change_history" ? change : null});
      if (!rx.voided_at && readable) view.append(rxZeroDispenseReview(rx,
        () => item.open && scope() && (!current || current())));
      view.append(rxChartReference(impact, rx.patient_id, current, item),
        rxInquiryLinks(rx), rxPaperList("この処方の受取", "receipts.of-prescription", rx.patient_id,
        () => true, receiptEntry, null, {prescription: rx.prescription_id}));
      if (readable && !rx.voided_at && !rx.period_confirmed_at) {
        const status = rxConfirmation(rx.patient_id, rx, reload, view, null, openLatest, period);
        const header = status.startPosition && view.querySelector(".rx-dispense");
        if (header) header.after(status);
        else view.append(status);
      }
      // A line link has no orderReference. It still belongs to the order we came from.
      const samePrescription = !ref && work?.patient === rx.patient_id && work.prescription === rx.prescription_id &&
        work.prescriptionVersion === rx.version;
      if (action && (selected || samePrescription) && current() && work.current() &&
          [work.order, work.orderVersion].every(n => Number.isSafeInteger(n) && n > 0)) {
        action.textContent = "指図 " + work.order + " に戻る";
        action.onclick = () => action.isConnected && current() && current.workTarget === work && work.current() &&
          (!ref || ref.current() && hc.resident && rxProfession()) && scopeAllowsPatient(work.patient) &&
          pharmacyDispensingTarget(work);
      }
      if (selected) {
        delete work.orderReference;
        const panel = {change_history: view.querySelector(".rx-med-details"),
          period_confirmation: view.querySelector(".rx-period-status"), inquiry: impact, residual: impact,
          pack_review: impact, followup: impact}[ref.destination];
        if (panel) {
          if (panel.matches("details")) panel.open = true;
          Promise.resolve().then(() => {
            if (!item.open || !panel.isConnected || !current() || !work.current() || current.workTarget !== work) return;
            const focus = panel.querySelector("summary") || panel;
            if (focus === panel) focus.tabIndex = -1;
            if (change && !change.current()) return;
            focus.focus();
            focus.scrollIntoView?.({block: "nearest"});
          });
        }
      }
      // A period confirmation owns its safety band. Reference-only rows can
      // share the note already checked in the active handbook, including a deletion.
      if (!view.reviewPatient) {
        view.refreshCaution = () => {
          const previous = view.querySelector(".rx-patient-caution");
          const note = item.closest(".rx-register")?.querySelector(".rx-read-queue")?.patientCaution?.(previous);
          if (!note || note === previous) return;
          previous?.remove();
          view.prepend(note);
        };
        view.refreshCaution();
      }
      return view;
    })]]);
    if (correctable && !rx.voided_at) panels.set("edit", ["直す", (_, deselect) =>
      details.forEdit(source => rxForm(rx.patient_id, source, reload, {openLatest, period, dispensingReads: versions}), deselect)]);
    // Only the launch action uses the narrow-screen gate. Keep an opened draft on rotation.
    if (writable && readable && rxCanDraftFrom(rx)) panels.set("draft", ["この処方から作る", () => details.forCopy(source => {
      const draft = rxDraftFrom(source, reload);
      draft.className += " rx-create-entry";
      return el("div", null, "", el("p", "この処方から作る登録は、画面の広い端末で行えます。", "hc-quiet rx-mobile-note"), draft);
    })]);
    if (writable && readable) panels.set("copy", ["写す", () => details.forCopy(source => rxCopyButtons(source, reload))]);
    if (readable && !rx.voided_at) panels.set("candidates", otherTask("訪問候補", () => rxVisitCandidates(rx, reload)));
    const canMove = to => writable && canChange("pharmacy.prescription", rx.voided_at ? "voided" : "effective", to);
    if (rx.voided_at && correctable && canMove("effective")) panels.set("restore", otherTask("取消しを戻す", () => rxRestore(rx, reload)));
    if (!rx.voided_at && canMove("voided")) panels.set("void", otherTask("取り消す", () => rxVoidForm(rx, reload, () => {
      // The cancelled entry may stay mounted if another draft holds the list or a read fails.
      content.querySelector(".rx-nav")?.remove();
      clearVoidedSelection();
    })));
    const start = item.closest(".rx-register")?.rxStart;
    const task = initial === "edit" && start && !start.idle() ? "read" : initial;
    const buttons = recordTasks(content, `処方ID ${rx.prescription_id}`, "rx", panels, task, reload);
    if (!start) return;
    content.querySelector(".rx-nav").append(el("button", "入力に戻る", "text-button rx-resume-entry",
      {type: "button", onclick: () => start.resume()}));
    for (const [key, button] of buttons) {
      const show = button.onclick;
      const editing = key === "edit" || key === "draft";
      if (editing) button.className += " rx-edit-entry";
      button.onclick = async () => {
        if ((editing || item.querySelector(".rx-workspace")) && !start.allow(item)) return;
        await show();
        start.refresh();
        if (editing) item.querySelector(".rx-workspace")?.focusEntry();
      };
    }
    start.refresh();
    if (initial === "edit") item.querySelector(".rx-workspace")?.focusEntry();
  }
  return registerRecord(item, rx, "prescription_id");
}

function rxSourceManagement(readPart = api) {
  const box = el("div", null, "rx-sources");
  const name = row => `${rxSourceLabel(row)}（処方元ID ${row.source_id}）`;
  const load = async () => {
    try {
      const found = await readPart("hc/pharmacy/sources");
      if (!box.isConnected) return;
      const sources = new Map(found.items.map(row => [row.source_id, row]));
      const merged = found.items.filter(row => row.merged_into);
      const section = el("details", null, "rx-source-tasks");
      const pairs = (found.candidates || []).length;
      if (!pairs && !merged.length) {box.replaceChildren(); return;}
      section.append(el("summary", `処方元の表記　候補 ${pairs}組・統合済み ${merged.length}件`),
        el("p", "事業所全体で使う処方元を整理します。登録した処方の表記は変わりません。", "hc-quiet"));
      const item = (from, into, undo) => {
        const label = undo ? "分けて戻す" : "1つにまとめる";
        if (!into) return el("p", "まとめ先の情報を取得できませんでした。", "hc-caution");
        const pair = el("span", `${name(from)} → ${name(into)}`);
        if (!canWriteNonclinical()) return el("p", null, "hc-quiet", pair);
        const actions = recordActions(label, load);
        const go = el("button", label, "button", {type: "button"});
        go.onclick = () => actions.submit({op: undo ? "pharmacy/source.unmerge" : "pharmacy/source.merge",
          body: note => ({...(undo ? {id: from.source_id} : {from: from.source_id, into: into.source_id}),
            note, expected_version: from.version}),
          review: {title: undo ? "処方元を分けて戻しますか？" : "処方元を1つにまとめますか？",
            fields: [["範囲", "事業所全体"], [undo ? "戻す表記" : "まとめる表記", name(from)],
              [undo ? "今のまとめ先" : "まとめ先", name(into)]],
            reason: {label: undo ? "戻す理由（必須）" : "まとめる理由（必須）", limit: 200}, accept: label},
          failure: error => error.code === "invalid_fields" ? "処方元の組み合わせを変更できません。画面を更新して候補を確認してください。" : error.message,
          saved: undo ? "処方元を分けて戻しました。" : "処方元をまとめました。"});
        actions.controls.append(pair, go);
        return actions.box;
      };
      if (pairs) section.append(el("h4", "同じ処方元の候補"));
      for (const pair of found.candidates || []) section.append(item(pair.from, pair.into, false));
      if (merged.length) section.append(el("h4", "まとめた処方元"));
      for (const row of merged) section.append(item(row, sources.get(row.merged_into), true));
      section.open = !!box.querySelector("details")?.open;
      box.replaceChildren(section);
    } catch (error) {
      if (box.isConnected) box.replaceChildren(readProblem("処方元の候補を読み込めませんでした。", error, load));
    }
  };
  load();
  return box;
}

// The comparison partner and the latest prescription (including temporary ones) never
// authorize a regular copy. Only the dated, scoped history read supplies those positions.
const RX_REGULAR_REASONS = {
  issued_on_required: "今回の処方日を入力してください", source_unknown: "処方元を特定できません",
  department_changed: "診療科が異なります", source_after_start: "開始日より後の処方です",
  same_day: "今回と同じ処方日の記録があります", multiple_papers: "同日の処方が複数あります",
  kind_unknown: "途中の処方の区分が未入力です", newer_regular: "より新しい定期処方があります",
  fill_review: "別紙・分割調剤・リフィルなどの確認が必要です", unreadable: "処方を読み取れません",
  temporary: "臨時薬", bridge: "つなぎ", already_used: "この受付で使用済み", ended_prn: "終了した頓服",
  stop: "中止", hold: "休止", switch: "切替", replace: "一時変更", total: "総量の変更", resume: "再開",
  care_transfer: "転院のため次回要確認",
  ended: "期間終了", superseded: "変更済み", pending: "未確認", conflict: "指示の競合", unavailable: "照合不可",
  future: "適用開始前", period: "期間外", awaiting_resume: "再開待ち", continuation_unknown: "継続未確認",
  intervening_change: "途中に変更指示あり", previous_changed: "元の処方が変更済み",
  bridge_overlap: "つなぎと重複", relation_missing: "同じ薬との関係が未確認", ambiguous_line: "同じ明細が複数",
  prn: "頓服", timing: "時点が不明", timing_count: "服用回数と時点・用量を確認",
  product: "製品が不明", direction: "用法が不明", dosage: "用量が不明",
  unknown: "薬の役割・変更内容が未確認", missing_row: "対象の行が見つかりません",
  no_previous_regular: "該当する定期処方なし", other_copy_origin: "選んだ写し元と別の版",
  unlinked_copy_row: "写し元の行に対応なし", no_unique_match: "一致する行を特定できません", new: "新規",
};
const rxRegularReason = reason => Object.hasOwn(RX_REGULAR_REASONS, reason) ? RX_REGULAR_REASONS[reason] : "原本の確認が必要です";
const rxSourceEdition = source => `処方ID ${source.prescription_id}・第${source.version}版`;
const rxRegularIssue = issue => [issue.issued_on && dayLabel(issue.issued_on),
  issue.prescription_id && rxSourceEdition(issue), rxRegularReason(issue.reason)].filter(Boolean).join("　");
const rxRegularUnresolved = issues => issues.map(issue => el("div",
  ["前回の定期を保留", (issue.institution || issue.department) && rxDoSourceTitle(issue),
    rxRegularIssue(issue)].filter(Boolean).join("　"), "hc-caution"));
// These lines belong to separate prescriptions. They never enter the copy's
// row numbers, eligibility counts or mapping of start dates.
function rxRegularIntervening(item) {
  const editions = new Map();
  if (item.skipped === undefined && item.skipped_count === undefined) return editions;
  if (!Array.isArray(item.skipped) || item.skipped.length !== item.skipped_count) throw new Error();
  for (const row of item.skipped) {
    if (![row.prescription_id, row.version, row.position].every(n => Number.isSafeInteger(n) && n > 0) ||
        row.prescription_id === item.prescription_id || !rxDoseValidDay(row.issued_on) || !row.line?.drug_name ||
        !["temporary_prescription", "kind_unknown"].includes(row.reason)) throw new Error();
    const key = rxSourceEdition(row);
    if (!editions.has(key)) editions.set(key, {date: row.issued_on, reason: row.reason, lines: new Map()});
    const group = editions.get(key);
    if (group.date !== row.issued_on || group.reason !== row.reason || group.lines.has(row.position)) throw new Error();
    group.lines.set(row.position, row.line.drug_name);
  }
  return editions;
}
function rxRegularExceptions(item, render = text => text, {includeSharedHolds = false} = {}) {
  const other = rxRegularIntervening(item);
  const issues = item.issues.filter(issue => other.get(rxSourceEdition(issue))?.reason !== issue.reason)
    .map(issue => render(rxRegularIssue(issue)));
  const shared = new Set(item.issues.map(issue => issue.reason));
  for (const row of item.rows || []) {
    if (row.status === "eligible") continue;
    const reasons = new Set(row.checks.flatMap(check => check.reasons).filter(reason => !shared.has(reason)));
    // The chooser needs a drug to open its continuity check. Text-only reviews list a shared reason once.
    if (!reasons.size && shared.size && !(includeSharedHolds && row.status === "review")) continue;
    const label = row.status === "excluded" ? "除外" : "保留";
    const detail = [...reasons].map(reason => {
      const text = rxRegularReason(reason);
      return reason === "care_transfer" && row.status === "review" && row.transfer_evidence === "pharmacist" &&
        rxDoseValidDay(row.transfer_on) ? `${text}　発効日 ${row.transfer_on}　薬剤師が指定` : text;
    });
    const reason = detail.length ? `（${detail.join("・")}）` : "";
    issues.push(render(`${label}　元の${row.position}行目 ${row.line.drug_name}${reason}`, row));
  }
  if (other.size) issues.push(render(`間にある別処方 ${item.skipped_count}行`));
  for (const [edition, group] of other) {
    const kind = group.reason === "temporary_prescription" ? "臨時" : "区分未入力";
    const rows = [...group.lines].map(([position, name]) => `${position}行目 ${name}`);
    issues.push(render([dayLabel(group.date), edition, kind, rows.join("、")].join("　")));
  }
  return issues;
}
const rxRegularCount = item => (item.positions.length ? `${item.positions.length}薬を写す` : "写せる薬なし") +
  `・除外${item.excluded_count}薬・保留${item.review_count}薬`;

// A response for another day, edition or patient is never a fallback, even for the headings.
async function rxReadRegular(patient, issued, used, on = issued, through = on) {
  const data = await api("hc/pharmacy/prescriptions", {patient, part: "previous-regular", issued_on: issued,
    ...(used ? {used} : {}), ...(on !== issued || through !== on ? {regular_window: [on, through].join(",")} : {})});
  const validId = n => Number.isSafeInteger(n) && n > 0;
  if (data?.patient_id !== patient || data.issued_on !== issued || data.on !== on || data.through !== through ||
      !Array.isArray(data.items) || !Array.isArray(data.unresolved)) throw new Error();
  const keys = new Set(), ids = new Set();
  for (const item of data.items) {
    const series = JSON.stringify([item.source_key, rxSourceFold(item.department)]);
    if (item.patient_id !== patient || !validId(item.prescription_id) || !validId(item.version) || item.voided_at ||
        item.prescription_kind !== "regular" || !isDayValue(item.issued_on) || item.source_key !== rxDoSourceKey(item) ||
        ids.has(item.prescription_id) || keys.has(series) || !Array.isArray(item.issues) || !Array.isArray(item.positions)) throw new Error();
    ids.add(item.prescription_id);
    keys.add(series);
    if (!issued) {
      if (item.positions.length) throw new Error();
      continue;
    }
    rxRegularIntervening(item);
    if (item.issued_on >= issued || !/^[0-9a-f]{64}$/.test(item.revision) || !Array.isArray(item.rows) ||
        item.rows.length !== item.drug_count || item.rows.some((row, i) => row.position !== i + 1 || row.issued_on !== item.issued_on ||
          row.prescription_id !== item.prescription_id || row.version !== item.version || !row.line?.drug_name ||
          !["eligible", "excluded", "review"].includes(row.status) || !row.checks?.length ||
          row.checks.some(check => !Array.isArray(check.reasons) ||
            row.status === "eligible" && (check.status !== "eligible" || check.reasons.length))) ||
        item.excluded_count !== item.rows.filter(row => row.status === "excluded").length ||
        item.review_count !== item.rows.filter(row => row.status === "review").length ||
        !rxEqual(item.positions, item.rows.filter(row => row.status === "eligible").map(row => row.position)) ||
        item.positions.length && (item.issues.length || !validId(item.effective_source_id))) throw new Error();
  }
  return data;
}

function rxRegularMatches(refs, request, patientId) {
  const {values} = request;
  return request.regular_references && refs.patient_id === patientId &&
    (request.id ? refs.current === request.id && refs.current_version === request.expected_version :
      values.patient_id === patientId && refs.current == null && refs.current_version == null) &&
    Array.isArray(refs.unresolved) && refs.unresolved.every(issue => typeof issue?.reason === "string") &&
    Array.isArray(refs.matches) && refs.matches.length === values.lines.length &&
    refs.matches.every(({position, reasons, source}, i) => {
      if (position !== i + 1 || !Array.isArray(reasons)) return false;
      if (!source) return reasons.length > 0;
      return !reasons.length && [source.prescription_id, source.version, source.position, source.stored_position]
        .every(n => Number.isSafeInteger(n) && n > 0) &&
        (!values.copied_from || source.prescription_id === values.copied_from && source.version === request.expected_source_version) &&
        (!values.regular_copy || source.position === values.regular_copy.positions[i]);
    });
}

// Compare like pharmacy_sources.fold_of (NFKC, case folding, no whitespace).
// Uppercasing also pairs ß with SS and both forms of sigma, but must leave dotless ı distinct.
const rxSourceFold = value => (value || "").normalize("NFKC").toLowerCase()
  .replace(/[\p{White_Space}\u001c-\u001f]/gu, "").replace(/[^ı]+/gu, part => part.toUpperCase());

const rxDifferentDepartment = item => item.merged_institution && rxSourceFold(item.merged_department) !== rxSourceFold(item.department);

// A merge changes the source key, never the department recorded on the prescription.
// Blank fields are wildcards only while looking for a source.
function rxRegularSource(item, institution, department, partial = false) {
  const spellings = [{institution: item.institution || "", department: item.department || ""}];
  if (item.effective_source_id != null && Array.isArray(item.source_aliases)) {
    for (const alias of item.source_aliases) spellings.push({institution: alias, department: item.department || ""});
  }
  if (item.merged_institution && !rxDifferentDepartment(item)) {
    spellings.unshift({institution: item.merged_institution, department: item.merged_department || ""});
  }
  const name = institution.value.trim(), dept = department.value.trim();
  const matches = (input, value) => (partial && !input) || rxSourceFold(input) === rxSourceFold(value);
  const found = spellings.find(row => matches(name, row.institution) && matches(dept, row.department));
  return found && {institution: name || found.institution, department: dept || found.department};
}

const rxRegularDates = ({on, through}) => on === through ? on : `${on}〜${through}`;

const rxRegularRpNumbers = record => record.rp_numbers || rxRpNumbers(record.lines);

// A start belongs to the whole RP. Show it for newly eligible members before
// replacing, using only dates entered on retained rows of this same edition.
function rxRegularReplacement(item, terms, starts, record) {
  const fields = [["照合した開始日", rxRegularDates(terms)]];
  const keep = new Map(), follow = new Set();
  const numbers = rxRegularRpNumbers(record), shared = new Map();
  for (const n of item.positions) {
    if (starts[n]?.day) shared.set(numbers[n - 1], starts[n]);
  }
  for (const {position, line, status} of item.rows) {
    const was = Object.hasOwn(starts, position), eligible = status === "eligible";
    const label = `元の${position}行目 ${line.drug_name}`;
    const start = was ? starts[position] : shared.get(numbers[position - 1]);
    const date = start?.day;
    if (was && !eligible) fields.push(["対象から外す薬", label + (date ? `（開始日 ${date}）` : "")]);
    if (!eligible) continue;
    if (date) {
      keep.set(position, date);
      if (start.follow) follow.add(position);
      fields.push(was ? ["開始日を残す薬", `${label}　${date}`] : ["追加する薬", `${label}（同じ剤の開始日 ${date}）`]);
    } else fields.push([was ? "開始日未入力" : "追加する薬", label + (was ? "" : "（開始日未入力）")]);
  }
  for (const reason of rxRegularExceptions(item)) fields.push(["除外・保留の理由", reason]);
  return {fields, keep, follow};
}

// Source line IDs stay in the original edition. References within a draft use the
// compacted line, RP, group and mixture numbers. Never narrow a shared instruction.
function rxRegularDraft(record, item, starts) {
  const all = rxStoredLines(record), numbers = rxRegularRpNumbers(record);
  const line = new Map(item.positions.map((n, i) => [n, i + 1]));
  const rp = new Map(), group = new Map(), mix = new Map();
  const complete = positions => positions.every(n => line.has(n));
  const shared = positions => positions.some(n => line.has(n)) && !complete(positions);
  const lines = item.positions.map(n => {
    const old = all[n - 1], key = numbers[n - 1];
    if (!rp.has(key)) rp.set(key, rp.size + 1);
    return {...old, rp_no: rp.get(key), comment: "", started_on: starts?.get(n) || null, ended_on: null};
  });
  if (lines.some((row, i) => i && row.rp_no === lines[i - 1].rp_no && row.started_on !== lines[i - 1].started_on)) {
    return {problem: "同じ剤に戻す薬の開始日が異なります。"};
  }
  const groups = [], mixes = [], instructions = [];
  for (const old of record.prep_groups || []) {
    if (shared(old.positions)) return {problem: "除外・保留の薬と同じ調製グループです。"};
    if (!complete(old.positions)) continue;
    group.set(old.group_no, group.size + 1);
    groups.push({...old, group_no: group.size, positions: old.positions.map(n => line.get(n))});
  }
  for (const old of record.mixes || []) {
    const members = [...rxTargetLines([{scope: "mix", number: old.mix_no}], record).positions];
    if (shared(members)) return {problem: "除外・保留の薬と同じ混合です。"};
    if (!members.length || !complete(members)) continue;
    mix.set(old.mix_no, mix.size + 1);
    mixes.push({...old, mix_no: mix.size, rp_no: rp.get(old.rp_no)});
  }
  for (const drug of lines) if (drug.mix_no) drug.mix_no = mix.get(drug.mix_no);
  for (const original of record.instructions || []) {
    const targets = [...rxTargetLines(original.targets, record).positions];
    if (shared(targets)) return {problem: "除外・保留の薬と共通の追加指示があります。"};
    if (!targets.length || !complete(targets)) continue;
    const order = JSON.parse(JSON.stringify(original));
    for (const t of order.targets) if (t.scope !== "prescription") t.number = ({line, rp, group, mix})[t.scope].get(t.number);
    for (const part of [...(order.value?.components || []), order.value?.diluent]) {
      if (!part?.line_no) continue;
      if (!line.has(part.line_no)) return {problem: "調製に必要な成分か希釈液が除外・保留されています。"};
      part.line_no = line.get(part.line_no);
    }
    instructions.push(order);
  }
  return {lines, prep_groups: groups, mixes, instructions, rp_numbers: lines.map(drug => drug.rp_no)};
}

function rxSupportsMobileEntry() {
  return globalThis.CSS?.supports?.("container-type", "inline-size") &&
    typeof globalThis.HTMLDialogElement?.prototype?.showModal === "function";
}

// All ways into the patient's prescription editor share the same mounted form or scan.
// A folded entry still owns its input. A late history response only changes the choices.
function rxEntryActions(section, patientId, allowed, openEntry) {
  const actions = section.querySelector(".card-actions"), area = section.querySelector(".hc-adder");
  const manual = actions.querySelector(".rx-create-entry");
  const copy = el("button", "前回Do", "button rx-open-do rx-create-entry", {type: "button", hidden: true});
  const resume = el("button", "入力に戻る", "button rx-open-current", {type: "button", hidden: true});
  const parkedBar = el("div", null, "rx-unsaved-parked", {role: "region", "aria-label": "中断した入力", hidden: true});
  actions.append(copy, resume);
  const menu = rxMenu(actions);
  actions.addEventListener("keydown", event => menu.key(event));
  let previous = [], needsChoice = false;
  // Previous-source headers may omit the warning on the corresponding full history record.
  const missingTargets = new Set();
  const canCopy = source => !rxHistoryProblem(source) && !missingTargets.has(source.prescription_id);
  const scanPanel = () => section.querySelector(".rx-scan-entry")?.firstChild;
  // The scan keeps its own queue of mounted forms, including ones hidden behind the choices.
  const entryForm = () => [...section.querySelectorAll(".rx-workspace")].find(form => !form.closest(".rx-scan"));
  const idle = () => allowed() && !scanPanel() && !entryForm();
  // Only a pending correction can be displaced. A mounted editor keeps its leave guard.
  let pendingEdit;
  const beginEdit = interrupt => {
    pendingEdit?.();
    pendingEdit = interrupt;
    return () => {if (pendingEdit === interrupt) pendingEdit = null;};
  };
  // Parked work still blocks a new entry, but only a visible task can own focus.
  const canFocusReceipt = continuing => {
    if (!allowed() || document.hidden) return false;
    const scan = scanPanel();
    if (scan && !scan.hidden) return false;
    if (continuing) return canFocusCareTarget();
    const form = entryForm();
    // sectionAdder returns focus to the manual button when it closes the saved form.
    return (!form || !rxShown(form, section)) && (canFocusCareTarget() || document.activeElement === manual);
  };
  // An enclosing residual-use panel can remove a history editor without changing its task.
  let owner = null;
  const removal = typeof MutationObserver === "function" ? new MutationObserver(() => {
    if (owner && !section.contains(owner)) refresh();
  }) : null;
  const held = form => form?.rxComposing || form?.holdEntry?.();
  const parkEntry = () => {
    const form = entryForm();
    if (!allowed() || held(form)) return false;
    form?.entryResume?.park();
    const row = form?.closest(".rx-record");
    if (row) {
      form.hidden = true;
      row.open = false;
    } else if (form) {
      area.hidden = true;
      manual.setAttribute("aria-expanded", "false");
    }
    return true;
  };
  const reveal = area.reveal;
  const showEntry = form => {
    if (!allowed() || !form) return false;
    const scan = scanPanel();
    if (scan && !scan.hidden && !scan.park()) return false;
    const row = form.closest(".rx-record");
    if (row) {
      form.hidden = false;
      row.open = true;
    } else if (area.hidden) reveal();
    form.refreshDispensing?.();
    revealEditorField(form);
    refresh();
    form.entryVisibility?.(false);
    return true;
  };
  const resumeEntry = () => {
    const form = entryForm();
    if (!showEntry(form)) return false;
    form.focusEntry();
    return true;
  };
  // The shared unsaved-input guard can also reveal an adder after a cancelled navigation.
  area.reveal = () => area.firstChild ? showEntry(area.firstChild) : reveal();
  const resumeScan = () => scanPanel()?.resume?.();
  const parkedRow = (label, action, cls, onclick) => el("div", null, "rx-parked-row",
    el("span", label), el("button", action, "button " + cls, {type: "button", onclick}));
  const launch = parkedRow("今の入力を残したままQR読み取りを開始できます。", "別の処方をQRで撮る",
    "rx-park-and-scan", () => section.rxStart.launchScan());
  const back = parkedRow("", "", "rx-parked-resume", resumeEntry);
  const scanBack = parkedRow("中断中のQR読み取り", "QR読み取りに戻る", "rx-parked-scan-resume", resumeScan);
  const refreshParked = (form, scan, scanReady, name, parked) => {
    if (!parkedBar.parentNode) section.insertBefore(parkedBar, section.firstChild.nextElementSibling);
    const items = [];
    if (allowed()) {
      if (parked) {
        const named = form.grid.rows().filter(r => r.inputs.drug_name.value.trim()).length;
        const status = ["saved", "saved_history_failed"].includes(form.dataset.rxStatus) ? "登録済みの処方" : "未保存の" + name;
        back.firstChild.textContent = status + "（" + named + "薬）";
        back.lastChild.textContent = name + "に戻る";
        items.push(back);
      }
      if (form && !scan && scanReady) items.push(launch);
      if (scan?.hidden) items.push(scanBack);
    }
    // Keep the focused return button mounted when another action becomes available after a save.
    for (const row of [...parkedBar.children]) if (!items.includes(row)) row.remove();
    items.forEach((row, i) => {
      if (parkedBar.children[i] !== row) parkedBar.insertBefore(row, parkedBar.children[i] || null);
    });
    parkedBar.hidden = !items.length;
  };
  const refresh = (initial = false) => {
    const active = area.firstChild, scan = section.querySelector(".rx-open-scan");
    const panel = scanPanel(), editing = entryForm();
    if (editing || panel) pendingEdit?.();
    const permitted = allowed(), reading = Boolean(panel && !panel.hidden);
    const ready = initial || (permitted && !panel && !editing);
    const row = editing?.closest(".rx-record");
    const name = !row ? "手入力" : editing.closest(".rx-draft") ? "下書き" : "訂正";
    if (row !== owner) {
      removal?.disconnect();
      owner = row;
      if (row) removal?.observe(section, {childList: true, subtree: true});
    }
    // A history editor stays folded after the final scan. Keep its return action
    // mounted so a save response cannot take focus from the operator.
    const parked = editing && (reading || (row ? editing.hidden : area.hidden));
    resume.hidden = !row || !permitted || parked;
    resume.textContent = !resume.hidden ? name + "に戻る" : "入力に戻る";
    // History links return to the active task. A folded form already has its own return button.
    for (const jump of section.querySelectorAll(".rx-resume-entry")) {
      jump.hidden = !permitted || (!reading && area.hidden);
      jump.textContent = reading ? "QR読み取りに戻る" : name + "に戻る";
    }
    const scanReady = section.scanEnabled && hc.resident && hc.actor;
    const note = section.querySelector(".rx-mobile-note");
    if (note) {
      note.hidden = Boolean(editing);
      note.textContent = scanReady ? "手入力と前回Doは、画面の広い端末で行えます。" : RX_MOBILE_NOTE;
    }
    // When the editor is mounted, the same button folds the input instead of starting another.
    area.classList.toggle("rx-create-entry", !active);
    manual.classList.toggle("rx-create-entry", !active);
    if (scan) scan.hidden = !ready || !scanReady;
    manual.hidden = !ready && !(permitted && active && !area.hidden);
    manual.textContent = active ? "入力をたたむ" : "手入力";
    if (active) manual.removeAttribute("aria-label");
    else manual.setAttribute("aria-label", "手入力で処方を受け付ける");
    const receipt = section.querySelector(".rx-saved-next")?.querySelector("button");
    receipt?.classList.toggle("button-primary", ready);
    manual.classList.toggle("button-primary", ready && !scanReady && !receipt);
    scan?.classList.toggle("button-primary", ready && !!scanReady && !receipt);
    copy.hidden = !ready || !previous.length;
    if (copy.hidden) menu.close(false);
    refreshParked(editing, panel, scanReady, name, parked);
    panel?.refreshAlternatives?.();
  };
  const allow = item => {
    if (!allowed()) return false;
    const scan = scanPanel(), form = entryForm();
    if (scan && (!scan.hidden || !form)) {
      resumeScan();
      return false;
    }
    if (!form) return true;
    if (!showEntry(form) || held(form)) return false;
    if (item?.contains(form)) return true; // recordTasks still guards any change of panel.
    form.focusEntry();
    return false;
  };
  resume.onclick = () => allow();
  const start = options => {
    if (!allow()) return;
    openEntry(area, options);
    const discard = area.lastChild, close = discard.onclick;
    discard.onclick = async () => {
      if (area.hidden || held(area.firstChild)) return;
      await close();
      refresh();
      if (!area.firstChild && scanPanel()?.hidden && (canFocusCareTarget() || document.activeElement === manual)) {
        scanBack.lastChild.focus();
      }
    };
    refresh();
    area.firstChild?.focusEntry?.();
  };
  manual.onclick = () => {
    if (manual.hidden || !allowed()) return;
    if (!area.firstChild) return start();
    if (!parkEntry()) return;
    refresh();
    back.lastChild.focus();
  };
  copy.onclick = () => {
    if (copy.hidden || !previous.length || !allow()) return;
    if (!needsChoice && (previous[0].prescription_kind === "temporary" || rxDifferentDepartment(previous[0]))) return start();
    if (!needsChoice) return start({doFrom: previous[0], onlyPrevious: true});
    rxPreviousMenu(menu, actions, copy, [...previous, null],
      source => source ? rxDoSummary(source) + "（全行）" : "前回の定期を探す（今回の処方日を指定）",
      source => source ? previous.includes(source) && start({doFrom: source}) : start());
  };
  section.className += " rx-register";
  // CSS handles width changes. The compact editor also needs its layout and review primitives.
  if (rxSupportsMobileEntry()) section.dataset.rxMobile = "enabled";
  section.openPrevious = (source, listSelection = null) => {
    if (source?.patient_id === patientId && canCopy(source)) start({doFrom: source, fromList: true, listSelection});
  };
  section.openReceipt = row => {
    if (row.patient_id === patientId && !row.prescription_id && row.cancelled_at == null) {
      start({receipt: {...row, channelLabel: RECEIPT_CHANNELS[row.channel]}});
    }
  };
  return {allow, idle, beginEdit, canFocusReceipt, refresh, parkEntry, resumeEntry, resume: resume.onclick,
    hasEntry: () => Boolean(entryForm()), hasPrevious: () => previous.length > 0, sources(rows, records = [], omitted = false) {
    menu.close(false);
    missingTargets.clear();
    for (const rx of records) if (rxHistoryProblem(rx)) missingTargets.add(rx.prescription_id);
    previous = (rows || []).filter(canCopy);
    // Keep the choice explicit when the server or this page filtered out another source.
    needsChoice = previous.length > 0 && (rows.length > 1 || omitted || previous[0].fill_basis?.review);
    if (needsChoice) copy.setAttribute("aria-haspopup", "menu");
    else copy.removeAttribute("aria-haspopup");
    refresh();
  }, switchTo(method) {
    const button = method === "copy" ? copy : method === "manual" ? manual : null;
    if (!button || button.hidden || button.getClientRects?.().length === 0) return false;
    button.click();
    return true;
  }};
}

function rxHistory(patientId, current, refreshBrief, readPart = api, historyChanged = null) {
  const scope = careRangeGuard();
  const writable = rxCanEnter(patientId);
  const requestedWork = current.workTarget;
  // A save that leaves another source of 前回Do keeps its form open with 「続けて …をDo」 and only redraws the list.
  let redraw = null;
  const receipt = el("div", null, "rx-saved-next", {role: "status"});
  const focusReceipt = (continuing = false) => {
    if (section.rxStart?.canFocusReceipt(continuing)) {
      focusReadingStart(receipt.querySelector("button"), receipt);
    }
  };
  let generation = 0, reading = false;
  const invalidate = (retryDefaults = true) => {
    generation++;
    reading = false;
    section.rxStart?.sources([]);
    if (retryDefaults) historyChanged?.(null, redraw);
  };
  const fetchPage = async (offset, id, live) => {
    // Resident pages already carry the signed-in staff context, including the prefetched register page.
    const data = await (id ? rxPrescriptionDetail(patientId, id, readPart) : readPart("hc/pharmacy/prescriptions",
      {patient: patientId, offset, previous: offset ? null : "1", ...(!hc.resident && hc.actor ? {actor: hc.actor} : {})}));
    const records = [...data.items, ...(data.previous || [])];
    if (records.some(rx => rx.patient_id !== patientId)) {
      throw new Error("患者と処方を照合できませんでした。");
    }
    // A dirty editor can defer replacing the list, but not retiring an obsolete comparison.
    if (live()) for (const rx of records) versions.observePrescription(rx);
    return data;
  };
  let opening;
  // Every save path tells the views beside the list at once (the timeline reads again), even while another editor
  // holds the list back; a newly registered one is offered on the dispensing board.
  const saved = (rx, register = true) => {
    if (!current() || !scope() || !scopeAllowsPatient(patientId)) return;
    invalidate();
    receipt.replaceChildren();
    if (register && rx?.patient_id === patientId && registerRecordKey(rx, "prescription_id")) {
      const previous = pharmacyTarget(patientId, current);
      const target = {...previous, prescription: rx.prescription_id, prescriptionVersion: rx.version, order: null, orderKind: null,
        sourceOnly: Boolean(previous.visit), registeredOrder: rx.prescription_id, current: scope};
      pharmacySelectWork(current, target);
      // The write already succeeded. Keep its destination even if the history read fails or waits for another draft.
      const open = el("button", "登録した処方を調剤ボードで開く", "button button-primary", {type: "button", onclick: () => {
        if (!open.isConnected || !current() || !scope() || !scopeAllowsPatient(patientId)) return;
        const selected = pharmacyTarget(patientId, current);
        if (selected.prescription === rx.prescription_id && selected.prescriptionVersion === rx.version)
          return pharmacyDispensingTarget({...selected, registeredOrder: rx.prescription_id});
      }});
      receipt.dataset.prescription = String(rx.prescription_id);
      receipt.append(el("strong", "処方ID " + rx.prescription_id + " を登録しました"), open);
    }
    section.rxStart?.refresh();
    refreshBrief?.();
  };
  const section = registerSection("処方", async (box, reload, initial) => {
    redraw = reload;
    const turn = ++generation;
    const {actor, patient} = hc;
    const sameChart = () => current() && scope() && patient === hc.patient && scopeAllowsPatient(patientId);
    const live = () => turn === generation && sameChart() && actor === hc.actor;
    if (!initial) historyChanged?.();
    if (!scopeAllowsPatient(patientId)) {
      box.replaceChildren(el("p", PATIENT_OUT_OF_SCOPE, "hc-quiet"));
      return;
    }
    reading = true;
    try {
      const data = await fetchPage(0, null, live);
      if (!live()) return;
      if (preserveEditors(box, reload, "処方")) {invalidate(); return;}
      const list = el("div", null, "rx-history");
      const afterEntry = (rx, options) => {
        saved(rx, options?.registered === true);
        return reload();
      };
      if (writable) list.append(el("p", RX_MOBILE_NOTE, "rx-mobile-note hc-quiet"));
      else list.append(el("p", "閲覧のみです。処方の登録や変更はできません。", "hc-quiet"));
      if (!data.items.length) list.append(el("p", "処方の記録はまだありません。", "hc-quiet"));
      // An older list can still be paged during a refresh. Only its own first page can go stale.
      const continued = async (offset, id) => {
        const selected = hc.actor;
        const page = await fetchPage(offset, id, () => selected === hc.actor && sameChart());
        if (selected !== hc.actor) throw new Error("操作者が変わりました。もう一度読み込んでください。");
        if (offset && turn === generation && current() && page.history_revision !== data.history_revision) invalidate();
        return page;
      };
      const more = historyPages(list, data, rx => rxEntry(rx, afterEntry, "read", invalidate, current, versions), continued, "以前の処方を表示",
        sameChart, reload, "prescription_id");
      box.replaceChildren(list, more, rxSourceManagement(readPart), rxAdoptedEntry(), rxUsagePresetsEntry());
      section.rxStart?.sources(data.previous, data.items, Boolean(data.previous_omitted));
      historyChanged?.(data, reload);
    } catch (error) {
      if (!live()) return;
      // Until the first page is visible, only the history retry can reopen the requested prescription.
      const refreshing = !initial && Boolean(box.querySelector(".rx-history"));
      invalidate(refreshing);
      if (refreshing) throw error;
      const notice = readProblem("処方の記録を読み込めませんでした。", error, async () => {
        if (!sameChart() || box.firstChild !== notice) return;
        const retryHit = actor === hc.actor && section.retryRegisterHit;
        const follow = retryHit && watchActionFocus(document.activeElement, {reading: true});
        let canFocus;
        try {await reload();}
        finally {canFocus = follow?.();}
        if (canFocus && sameChart() && actor === hc.actor && requestedWork === current.workTarget &&
            box.querySelector(".rx-history")) await retryHit(section);
      });
      notice.dataset.retryHistory = "prescription_id";
      box.replaceChildren(notice);
    } finally {if (turn === generation) reading = false;}
  }, writable ? {label: "手入力", cls: "rx-create-entry", form: added => rxForm(patientId, null, async (rx, {remaining} = {}) => {
    saved(rx);
    if (remaining?.length && redraw) {
      // This form stays mounted for the next source. Focus the receipt before the history read can lag.
      focusReceipt(true);
      await redraw();
    } else {
      await added();
      section.rxStart.refresh();
      focusReceipt();
    }
  }, {...opening, dispensingReads: versions})} : null);
  const versions = rxDispensingVersions(patientId, section);
  const flow = pharmacyRegisterFlow(section, patientId, current, "prescriptions");
  flow.after(receipt, rxMentionReview(patientId));
  let operator = hc.actor;
  section.className += " actor-restricted";
  section.refreshActorRead = () => {
    if (operator === hc.actor) return false;
    operator = hc.actor;
    section.querySelector(".rx-scan")?.leave();
    // The chart already on screen is shared, including the source used by the preparation defaults.
    // Only an in-flight read belongs to the previous operator.
    if (!reading) {section.rxStart?.refresh(); return false;}
    invalidate();
    return true;
  };
  section.refreshActor = () => {
    if (section.refreshActorRead() && section.isConnected && current() && scope() && hc.patient === patientId) {
      Promise.resolve(redraw()).catch(fail);
    }
  };
  if (!writable) return section;
  const allowed = () => section.isConnected && current() && scope() && hc.patient === patientId && rxCanEnter(patientId);
  section.rxStart = rxEntryActions(section, patientId, allowed, (area, options) => {
    opening = options;
    try {area.reveal();} finally {opening = undefined;}
  });
  section.rxStart.refreshHistory = () => redraw?.();
  section.rxStart.dispensingVersions = versions;
  // A registered read no longer has a form to display a failed history refresh.
  // The receipt survives and can retry the list alone, never the registration.
  const readSaved = rx => {
    const actor = hc.actor;
    saved(rx);
    focusReceipt();
    const valid = () => allowed() && actor === hc.actor && receipt.dataset.prescription === String(rx.prescription_id);
    let notice;
    const refresh = async () => {
      try {
        await redraw?.();
        notice?.remove();
      } catch (error) {
        if (!valid() || notice) return;
        notice = readProblem("処方履歴を更新できませんでした。", error, refresh, valid);
        receipt.append(notice);
      }
    };
    return refresh();
  };
  section.rxStart.launchScan = rxScanEntry(section, patientId, allowed, (area, drafts, close, active) =>
    rxReadQueue(area, drafts, close, active, patientId, readSaved));
  section.rxStart.refresh(true);
  return section;
}
