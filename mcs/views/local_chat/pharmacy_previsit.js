"use strict";
// The one-page review compares the newest non-temporary prescription with the one before it of the same
// source only. A different source is never compared silently: the sheet says why and references it instead.
function pharmacyEvidence(label, read, refresh) {
  const details = el("details", null, "review-evidence", el("summary", label));
  const body = el("div", null, "pharmacy-evidence");
  details.append(body);
  // The live region is in place before the first read so the loading text is announced.
  const status = el("p", "", "hc-quiet", {role: "status"}), result = el("div");
  body.append(status, result);
  let turn = 0;
  const load = async () => {
    const now = ++turn;
    if (!details.open) {status.textContent = ""; result.replaceChildren(); return;}
    status.textContent = "元の記録を読み込んでいます…";
    result.replaceChildren();
    try {
      const value = await read();
      if (turn !== now || !details.isConnected) return;
      status.textContent = "";
      result.replaceChildren(value || readProblem("表示後に記録が変わりました。最新の記録を読み直してください。", null, refresh));
    } catch (error) {
      if (turn !== now || !details.isConnected) return;
      status.textContent = "";
      result.replaceChildren(readProblem("元の記録を読み込めませんでした。", error, load));
    }
  };
  details.ontoggle = load;
  return details;
}
function previsitReview(patientId, current, readPart = api) {
  const title = "訪問前の1枚";
  const part = pharmacyPart(title, current, async () => {
    const [sheetData, expectedData] = await Promise.all([
      readPart("hc/pharmacy/previsit-sheet", {patient: patientId}),
      // A failed trend read is kept apart from "no trend": the calculation still shows, with a way to read again.
      readPart("hc/pharmacy/expected-next", {patient_id: patientId}).catch(error => ({failed: error})),
    ]);
    return {...sheetData, expected_width: expectedData?.expected ?? null, expected_failed: expectedData?.failed ?? null};
  }, ({sheet, expected_width: expectedWidth, expected_failed: expectedFailed}, reload) => {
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
  const input = form.querySelector('[name="guidance"]');
  return pharmacyPart("処方の違い", current, () => api("hc/pharmacy/previsit-sheet", {patient: visit.patient_id}),
    ({sheet}, reload) => {
      if (sheet.patient_id !== visit.patient_id) throw new Error();
      const diff = sheet.prescription_diff;
      if (diff.state === "unreadable_direction")
        return readProblem("用法を読み取れません。処方の原本を確認してください。", null, reload);
      if (!diff.items.length) return el("p", diff.state === "no_change" ? "処方の違いはありません。" :
        "比較できる処方がそろっていません。", "hc-quiet");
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
