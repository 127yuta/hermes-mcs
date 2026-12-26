"use strict";
// A pharmacist's own day in place of a calculated one. It is never overwritten: the saved day is taken back first.
const SUPPLY_DATES = {next: "次回処方の見込み", runout: "薬が切れる見込み"};
const SUPPLY_STALE = "処方か補正が変わりました。保存していません。画面を読み直してください。";
const canCorrectSupply = () => canConfirmClinical() && rxProfession();
const supplySource = source => [`${longDay(source.issued_on)}の処方`, source.institution || "処方元の記録なし", source.department]
  .filter(Boolean).join("　");
const supplyDay = day => day ? longDay(day) : "計算できません";
const supplyStale = error => ["supply_adjustment_exists", "already_cancelled"].includes(error.code) ||
  error.code === "invalid_fields" && error.fields.includes("basis_prescription_id");
function supplyCorrections(patientId, sources, reload, day = "") {
  if (!sources?.length || hc.patient !== patientId) return null;
  const node = el("div", null, "supply-corrections"), guard = () => {
    const same = patientWriteGuard(patientId);
    return () => same() && canCorrectSupply();
  };
  const undo = recordActions("見込み日の補正", reload);
  for (const source of sources) {
    for (const [kind, label] of Object.entries(SUPPLY_DATES)) {
      const {correction, calculated} = source.dates[kind];
      if (!correction) continue;
      const clear = el("button", "補正を取り消す", "text-button", {type: "button", "aria-label": `${label}（${supplySource(source)}）の補正を取り消す`});
      clear.onclick = () => undo.submit({op: "pharmacy/supply.clear",
        body: {id: correction.adjustment_id, expected_version: correction.version},
        review: {title: "補正を取り消しますか？", accept: "補正を取り消す", fields: [rxPatient(patientId), ["処方", supplySource(source)],
          [label, longDay(correction.adjusted_on)], ["理由", correction.reason], ["取り消した後", `計算日　${supplyDay(calculated)}`]]},
        verify: ({record}) => record?.adjustment_id === correction.adjustment_id && record.cancelled_at != null,
        saved: "補正を取り消しました。", staleNotice: SUPPLY_STALE, isStale: supplyStale}, {guard: guard()});
      undo.controls.append(el("div", null, "supply-corrected", el("strong", `${label}　${longDay(correction.adjusted_on)}（補正）`),
        el("span", `${supplySource(source)}　計算日 ${supplyDay(calculated)}`), el("span", `理由　${correction.reason}`), clear));
    }
  }
  if (undo.controls.children.length) node.append(undo.box);
  const open = source => Object.keys(SUPPLY_DATES).some(kind => !source.dates[kind].correction);
  if (sources.some(open)) {
    const add = adder("見込み日を直す", () => supplyForm(patientId, sources, reload, day, guard()));
    node.append(add.button, add.area);
  }
  return restrictToActor(node, canCorrectSupply);
}
function supplyForm(patientId, sources, reload, day, guard) {
  const form = el("form", null, "period-form supply-form", {noValidate: true}), issues = formProblems(form);
  const {box, controls, message, submit} = recordActions("見込み日を直す", () => leaveEditors(form, reload));
  const several = sources.length > 1;
  const spec = [["kind", "直す日（必須）", "select", SUPPLY_DATES],
    ["basis", "もとにする処方（必須）", "select", {...(several ? {"": "処方を選択"} : {}),
      ...Object.fromEntries(sources.map(source => [source.prescription_id, supplySource(source)]))}],
    ["date", "新しい日付（必須）", "date"], ["reason", "理由（必須・200字まで）", "textarea"]];
  const only = !several && Object.keys(SUPPLY_DATES).find(kind => !sources[0].dates[kind].correction);
  const initial = {kind: only || "next", basis: several ? "" : sources[0].prescription_id, date: day, reason: ""};
  const inputs = {}, fields = el("div", null, "period-fields"), now = el("p", "", "hc-quiet", {role: "status"});
  for (const item of spec) {
    const group = field(item, initial[item[0]], "supply");
    inputs[item[0]] = group.querySelector(`[name="${item[0]}"]`);
    fields.append(group);
  }
  inputs.reason.rows = 2; inputs.reason.maxLength = 200;
  const chosen = () => {
    const source = sources.find(row => String(row.prescription_id) === inputs.basis.value);
    return {source, held: source?.dates[inputs.kind.value]};
  };
  const show = () => {
    const {held} = chosen();
    now.textContent = !held ? "" : held.correction ? `${longDay(held.correction.adjusted_on)}に補正済みです。先に補正を取り消してください。` :
      `いまの計算日　${supplyDay(held.calculated)}`;
  };
  inputs.kind.addEventListener("change", show);
  inputs.basis.addEventListener("change", show);
  show();
  controls.append(fields, now, el("button", "内容を確認", "button button-primary", {type: "submit"}));
  form.append(rxPatientHeading(patientId), issues.summary, box);
  form.focusEntry = () => inputs[several ? "basis" : "kind"].focus();
  const reset = guardForm(form, "見込み日を直す");
  form.onsubmit = event => {
    event.preventDefault();
    message.textContent = "";
    const {source, held} = chosen(), problems = [];
    const kind = inputs.kind.value, date = inputs.date.value, reason = inputs.reason.value.trim();
    if (!source) problems.push({input: inputs.basis, text: "もとにする処方を選んでください。"});
    if (held?.correction) problems.push({input: inputs.kind, text: "補正済みです。先に補正を取り消してください。"});
    if (inputs.date.validity?.badInput || !/^\d{4}-\d\d-\d\d$/.test(date)) problems.push({input: inputs.date, text: "日付を年・月・日まで入力してください。"});
    if (!reason) problems.push({input: inputs.reason, text: "理由を入力してください。"});
    if (issues.show(problems)) return;
    return submit({op: "pharmacy/supply.adjust",
      body: {patient: patientId, kind, date, reason, basis_prescription: source.prescription_id, expected_basis_version: source.version},
      review: {title: "見込み日を直しますか？", accept: "見込み日を直す", fields: [rxPatient(patientId), ["処方", supplySource(source)],
        ["直す日", SUPPLY_DATES[kind]], ["いまの計算日", supplyDay(held.calculated)], ["新しい日付", longDay(date)], ["理由", reason]]},
      verify: ({record}) => record?.patient_id === patientId && record.kind === kind && record.adjusted_on === date &&
        record.basis_prescription_id === source.prescription_id && record.cancelled_at == null,
      clearDraft: reset, saved: "見込み日を直しました。", staleNotice: SUPPLY_STALE, isStale: supplyStale}, {guard});
  };
  return form;
}
// The chosen day of the patient calendar. Nothing is read for an operator who cannot correct a day.
function supplyDayActions(patientId, day, current, changed) {
  if (!canCorrectSupply()) return null;
  return pharmacyPart("見込み日の補正", current, async () => {
    const data = await api("hc/pharmacy/expected-next", {patient_id: patientId});
    if (!Array.isArray(data?.correctable)) throw new Error();
    return data.correctable;
  }, sources => supplyCorrections(patientId, sources, changed, day) ||
    el("p", "直せる見込み日はありません。", "hc-quiet")).box;
}
// The one-page review compares the newest non-temporary prescription with the one before it of the same
// source only. A different source is never compared silently: the sheet says why and references it instead.
function previsitReview(patientId, current, readPart = api) {
  const title = "訪問前の1枚";
  const part = pharmacyPart(title, current, async () => {
    const [sheetData, expectedData] = await Promise.all([
      readPart("hc/pharmacy/previsit-sheet", {patient: patientId}),
      // A failed trend read is kept apart from "no trend": the calculation still shows, with a way to read again.
      readPart("hc/pharmacy/expected-next", {patient_id: patientId}).catch(error => ({failed: error})),
    ]);
    return {...sheetData, expected_width: expectedData?.expected ?? null, expected_failed: expectedData?.failed ?? null,
      correctable: expectedData?.correctable};
  }, ({sheet, expected_width: expectedWidth, expected_failed: expectedFailed, correctable}, reload) => {
    const diff = sheet.prescription_diff, carry = sheet.carryover;
    const area = el("div", null, "previsit-material");
    const change = el("div", null, "previsit-change", el("h4", "前回の処方との違い"));
    const states = {none: "比較できる処方の記録がありません。", first: "前回の処方がないため、まだ比較できません。",
      no_same_source: "同じ処方元の前回の処方はありません。処方元の違う処方とは比べていません。",
      unlinked: "処方元が記録されていないため、同じ処方元の前回の処方を確かめられません。",
      no_change: "比較した項目に違いはありません。"};
    if (diff.evidence.length === 2) change.append(el("p", "同じ処方元の前回の処方と比べています。処方元の違う処方とは比べていません。", "hc-quiet"));
    const unreadable = diff.state === "unreadable_direction";
    if (unreadable) change.append(readProblem("用法を読み取れない処方があり、比較できませんでした。処方の原本を確認してください。", null, reload));
    if (states[diff.state]) change.append(el("p", states[diff.state], "hc-quiet"));
    if (diff.items.length) {
      const list = el("ul");
      for (const item of diff.items) list.append(el("li", item));
      change.append(list);
    }
    if (diff.evidence.length === 2) {
      change.append(el("details", null, "hc-details", el("summary", "比較した項目"), el("p", RX_DIFF_FIELDS)),
        el("p", `${RX_DIFF_EXCLUDED}は比較していません。`, "hc-quiet"));
    }
    const evidenceRead = source => async () => {
      const {items} = await api("hc/pharmacy/prescriptions", {patient: patientId, id: source.prescription_id});
      const rx = items?.[0];
      return rx?.patient_id === patientId && rx.prescription_id === source.prescription_id &&
        rx.version === source.version && !rx.voided_at ? rxSummary(rx) : null;
    };
    diff.evidence.forEach((source, index) => {
      const label = [index ? "前回" : "今回", source.issued_on, source.institution, source.department]
        .filter(Boolean).join(" ・ ");
      change.append(pharmacyEvidence(label, evidenceRead(source), reload));
    });
    // The declined prescription of another source stays readable, plainly marked as not compared.
    if (diff.unchosen) {
      change.append(el("p", "比べていない近い日の処方があります。処方元が違う、または処方元の記録がないため、比較には使っていません。", "hc-quiet"));
      const source = diff.unchosen;
      const label = ["比較していない処方", source.issued_on, source.institution, source.department].filter(Boolean).join(" ・ ");
      change.append(pharmacyEvidence(label, evidenceRead(source), reload));
    }
    const next = el("div", null, "previsit-next", el("h4", "次回処方の見込み"));
    const expected = expectedNextNodes(expectedFailed ? null : expectedWidth,
      expectedWidth && !expectedFailed ? expectedWidth.expected : sheet.expected_next);
    next.append(...(expected.length ? expected : [el("strong", unreadable ? "見込み日を計算できません。" : "計算できる服用期間なし")]),
      el("p", "直近の処方の服用期間から計算します。予約日とは異なります。", "hc-quiet"));
    if (expectedFailed) next.append(readProblem("傾向による目安を読み込めませんでした。", expectedFailed, reload));
    const corrections = supplyCorrections(patientId, correctable, reload);
    if (corrections) next.append(corrections);
    const follow = el("div", null, "previsit-carry", el("h4", "直近の確定記録から"));
    const [source] = carry.evidence;
    if (source) {
      follow.append(el("p", `${visitWhen(source)} ・ ${VISIT_STATUS[source.visit_status]}`, "hc-quiet"));
      if (carry.items.length) follow.append(kv(carry.items.map(item =>
        [item.field === "patient_specific" ? "患者個別の確認結果" : item.label, item.text])));
      else follow.append(el("p", "持ち越し項目の記入はありません。", "hc-quiet"));
      follow.append(pharmacyEvidence("元の訪問記録を見る", async () => {
        const {records} = await api("hc/pharmacy/visit-records", {patient_id: patientId});
        const record = records.find(row => row.record_id === source.record_id && row.patient_id === patientId);
        return record && source.version === record.version && source.visit_version === record.visit_version ? pharmacyRecordContents(record) : null;
      }, reload));
    } else follow.append(el("p", "確定した訪問の記録がまだありません。", "hc-quiet"));
    area.append(change, next, follow);
    return area;
  });
  return {node: card(title, [part.box], {wide: true}), refresh: part.refresh};
}

function pharmacyRunDiff(visit, current, form) {
  const input = form?.querySelector('[name="guidance"]');
  return pharmacyPart("処方の違い", current, () => api("hc/pharmacy/previsit-sheet", {patient: visit.patient_id}),
    ({sheet}, reload) => {
      if (sheet.patient_id !== visit.patient_id) throw new Error();
      const diff = sheet.prescription_diff;
      if (diff.state === "unreadable_direction")
        return readProblem("用法を読み取れません。処方の原本を確認してください。", null, reload);
      if (!diff.items.length) return el("p", diff.state === "no_change" ? "処方の違いはありません。" :
        "比較できる処方がそろっていません。", "hc-quiet");
      if (!form) return el("ul", null, "note-group", diff.items.map(text => el("li", text)));
      const box = el("fieldset", null, "note-group", el("legend", "処方の違い"),
        el("p", "確かめた項目に印を付けると、下書きの「指導の内容」に入ります。", "hc-quiet"));
      const message = el("p", "", "hc-quiet", {role: "status"});
      for (const text of diff.items) {
        const check = el("input", null, "", {type: "checkbox", checked: false});
        const line = "処方の違いを確認　" + text;
        let added = false;
        check.onchange = () => {
          if (!current() || !form.isConnected || input.closest("fieldset.record-actions")?.disabled ||
              form.getAttribute("aria-busy") === "true") {check.checked = !check.checked; return;}
          const lines = input.value ? input.value.split("\n") : [];
          if (check.checked) {
            added = !lines.includes(line);
            if (added) lines.push(line);
          } else if (added && lines.includes(line)) lines.splice(lines.lastIndexOf(line), 1);
          const value = lines.join("\n");
          if (value.length > input.maxLength) {
            message.textContent = "「指導の内容」の字数を超えるため、追加できません。";
            check.checked = false;
            added = false;
            return;
          }
          input.value = value;
          input.dispatchEvent(new Event("input", {bubbles: true}));
          message.textContent = check.checked ? "「指導の内容」に入れました。" : "印を外しました。編集した文は残ります。";
        };
        box.append(el("label", null, "hc-check", check, el("span", text)));
      }
      box.append(message);
      return box;
    }).box;
}
