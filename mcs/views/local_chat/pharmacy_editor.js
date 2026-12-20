"use strict";
// Only a saved prescription can have its dates confirmed. The save and the confirmation have separate reviews.
const RX_MAX_LINES = 60;
const RX_KINDS = {"": "未入力", regular: "定期", temporary: "臨時"};
const RX_METHODS = {"": "未入力", manual: "手入力", copy: "複製", import: "取込", read: "読み取り"};
const RX_FORM = [["issued_on", "処方日（必須）", "date"], ["received_at", "受付日時（日本時間）", "datetime-local"],
  ["prescription_kind", "定期・臨時", "select", RX_KINDS], ["institution", "医療機関"], ["department", "診療科"],
  ["prescriber", "処方医"], ["note", "メモ", "textarea"]];
function rxPatient(patientId) {
  const person = ledgerPatient(patientId);
  return person ? patientRef(person) : ["患者", `患者ID ${patientId}`];
}
function rxPatientHeading(patientId) {
  return el("p", rxPatient(patientId)[1], "rx-person");
}
function rxSourceLabel(source) {return [source.name, source.department].filter(Boolean).join(" ・ ");}
function rxSourcePicker(form, patientId) {
  const area = el("div", null, "rx-source-picker", {hidden: true});
  const load = async () => {
    try {
      const data = await api("hc/pharmacy/sources", {patient: patientId, purpose: "entry"});
      if (!form.isConnected) return;
      const choices = new Map();
      for (const source of [...(data.patient_items || []), ...(data.items || [])]) {
        if (!source.merged_into && !choices.has(source.source_id)) choices.set(source.source_id, source);
      }
      area.replaceChildren(); area.hidden = !choices.size;
      const institution = rxInput(form, "institution");
      if (data.institutions?.length) {
        const list = el("datalist", null, "", {id: institution.id + "-names"});
        list.append(...data.institutions.map(value => el("option", null, "", {value})));
        institution.setAttribute("list", list.id);
        area.append(list);
      }
      if (!choices.size) return;
      const select = pickList([["", "選択してください"], ...[...choices].map(([id, source]) => [String(id), rxSourceLabel(source)])]);
      const button = el("button", "処方元を入力", "button", {type: "button", disabled: true});
      select.onchange = () => {button.disabled = !select.value;};
      button.onclick = () => {
        const row = choices.get(Number(select.value));
        if (!row) return;
        const department = rxInput(form, "department");
        institution.value = row.name; department.value = row.department || "";
        institution.dispatchEvent(new Event("input", {bubbles: true}));
        department.dispatchEvent(new Event("input", {bubbles: true}));
        select.value = ""; button.disabled = true; institution.focus();
      };
      area.append(reviewField("過去の処方元", select), button);
    } catch (error) {
      if (!form.isConnected) return;
      area.hidden = false;
      area.replaceChildren(readProblem("過去の処方元を取得できません。医療機関と診療科は直接入力できます。", error, load));
    }
  };
  load();
  return area;
}
function rxLineList(identity, initial, problems) {
  const list = el("div", null, "rx-lines"), count = el("h4", "薬剤", "", {tabIndex: -1});
  const add = el("button", "＋ 薬剤を追加", "text-button rx-add-line", {type: "button"});
  const limit = el("p", "", "state-note", {role: "status"});
  const master = el("input", null, "", {type: "date", "aria-label": "服用開始日（まとめて）"});
  // The column headings carry the labels; each input keeps its own visually hidden label.
  const heads = el("div", null, "rx-line-heads", {ariaHidden: "true"});
  for (const text of ["薬剤名", "用量", "用法", "区分", "日数", "服用開始日", "服用終了日", ""]) {
    heads.append(el("span", text));
  }
  const container = el("div", null, "rx-medicines", count,
    reviewField("服用開始日（この処方）", master, "空いている行すべてに入ります。薬剤ごとに変更できます。"), heads, list, limit,
    el("div", null, "rx-line-actions", add,
      el("span", "頓服・外用・注射は、薬が切れる見込み日の計算に入りません。", "hc-quiet")));
  // A deletion has no input control left. Track the composition of the list as well as its values.
  const order = el("input", null, "", {type: "hidden"});
  container.append(order);
  let serial = 0;
  const renumber = () => {
    const rows = [...list.querySelectorAll(".rx-line")];
    count.textContent = `薬剤（${rows.length} / ${RX_MAX_LINES}）`;
    rows.forEach((row, i) => {
      row.querySelector("legend").textContent = `薬剤 ${i + 1}`;
      const remove = row.querySelector(".rx-line-remove");
      remove.disabled = rows.length < 2;
      remove.setAttribute("aria-label", `薬剤 ${i + 1} を削除`);
    });
    order.value = rows.map(row => row.dataset.key).join(",");
    add.disabled = rows.length >= RX_MAX_LINES;
    for (const button of list.querySelectorAll(".rx-undo")) button.disabled = add.disabled;
    limit.textContent = rows.length > RX_MAX_LINES ? rxOverLimit(rows.length) :
      add.disabled ? `上限の${RX_MAX_LINES}行です。追加や復元には空きが必要です。` : "";
  };
  const remove = async row => {
    if (list.querySelectorAll(".rx-line").length < 2) return;
    const name = rxInput(row, "drug_name").value.trim();
    if (name && !await reviewAction({title: "入力中の薬剤を外しますか？", fields: [identity(),
      [row.querySelector("legend").textContent, name], ["用量", rxInput(row, "dose").value], ["用法", rxInput(row, "usage").value]],
      description: "この変更が記録に反映されるのは、処方を保存した後です。", accept: "薬剤を外す"})) return;
    if (!row.isConnected || list.querySelectorAll(".rx-line").length < 2) return;
    const undo = el("button", "削除を取り消す", "text-button rx-undo", {type: "button"});
    const removed = el("div", null, "rx-removed", el("span", `${name || "空欄の薬剤"}を外しました。`), undo);
    undo.onclick = () => {
      if (undo.disabled || !removed.isConnected) return;
      problems.clear(); removed.after(row); removed.remove(); renumber();
      row.restartReads?.();
      row.refreshPeriod?.();
      order.dispatchEvent(new Event("input", {bubbles: true}));
      rxInput(row, "drug_name").focus();
    };
    row.closeDrugPicker();
    row.after(removed);
    problems.clear(); row.remove(); renumber();
    order.dispatchEvent(new Event("input", {bubbles: true}));
    (undo.disabled ? count : undo).focus();
  };
  const insert = line => {
    const row = rxLineRow(line, remove);
    row.dataset.key = String(++serial);
    list.append(row);
    return row;
  };
  for (const line of initial?.length ? initial : [{}]) insert(line);
  renumber();
  const applyStart = row => {
    const input = rxInput(row, "started_on");
    if (master.value && !input.value && !input.validity?.badInput) {input.value = master.value; row.refreshPeriod();}
  };
  master.addEventListener("input", () => {for (const row of list.querySelectorAll(".rx-line")) applyStart(row);});
  add.onclick = () => {
    if (add.disabled) return;
    const row = insert({});
    applyStart(row); renumber();
    order.dispatchEvent(new Event("input", {bubbles: true}));
    rxInput(row, "drug_name").focus();
  };
  return container;
}

function rxOverLimit(count) {
  return `薬剤は${RX_MAX_LINES}行までです。${count - RX_MAX_LINES}行分の空きが足りません。内容を確認して行数を減らしてください。`;
}
function rxProblems(form, serverFields = [], askDate = false) {
  const rows = [...form.querySelectorAll(".rx-line")], issues = new Map();
  const issue = (input, text, prefix = "") => {
    if (input && !issues.has(input)) issues.set(input, {input, text, prefix});
  };
  if (!askDate && !rxInput(form, "issued_on").value) issue(rxInput(form, "issued_on"), "処方日を入力してください。");
  const received = rxInput(form, "received_at");
  if (received.validity?.valid === false) issue(received, "受付日時を分まで入力してください。");
  if (rows.length > RX_MAX_LINES) issue(rxInput(rows[RX_MAX_LINES], "drug_name"), rxOverLimit(rows.length));
  rows.forEach((row, i) => {
    const get = name => rxInput(row, name);
    const mark = (key, hint) => issue(get(key), hint, `薬剤 ${i + 1}　`);
    if (!get("drug_name").value.trim()) mark("drug_name", "薬剤名を入力してください。");
    if ([...get("comment").value.trim()].length > 200) mark("comment", "コメントは200字以内で入力してください。");
    for (const key of ["started_on", "ended_on"]) {
      if (get(key).validity?.badInput) mark(key, "日付を最後まで入力してください。");
    }
    if (get("days").validity?.valid === false) mark("days", "日数は1〜365の整数で入力してください。");
    if (get("started_on").value && get("ended_on").value && get("started_on").value > get("ended_on").value) {
      mark("ended_on", "終了日には開始日以降の日付を入力してください。");
    }
    if (get("per_day").validity?.valid === false) mark("per_day", "1日の回数は1〜24の整数で入力してください。");
    if (get("interval_days").validity?.valid === false) mark("interval_days", "間隔は1〜31の整数で入力してください。");
    const quantity = get("daily_quantity");
    if (quantity.validity?.valid === false || (quantity.value && !(Number(quantity.value) > 0))) {
      mark("daily_quantity", "1日の量は0より大きい数で入力してください。");
    }
    if (quantity.value && !get("quantity_unit").value.trim()) mark("quantity_unit", "1日の量の単位を入力してください。");
  });
  for (const key of serverFields) {
    const [top, index, name] = key.split(".");
    const row = top === "lines" && rows[Number(index) - 1];
    if (row) issue(rxInput(row, name || "drug_name") || rxInput(row, "drug_name"), "入力を確認してください。", `薬剤 ${index}　`);
    else if (RX_FORM.some(([key]) => key === top)) issue(rxInput(form, top), "入力を確認してください。");
  }
  return [...issues.values()];
}

function rxProfession() {
  const staff = hc.staff.find(row => row.staff_id === hc.actor);
  return !!staff?.active && staff.qualifications?.includes("pharmacy.pharmacist");
}
function rxConfirmation(patientId, record, onSaved, form) {
  const area = el("div", null, "rx-period-status");
  if (record.period_confirmed_at) {
    area.append(el("p", "服用期間は確定済みです。日数や日付を変えると再度の確定が必要です。", "hc-quiet"));
    return area;
  }
  const missing = record.lines.filter(line => !line.started_on).length;
  const label = el("p", missing ? `服用期間は未確定です。開始日を入力して保存してください（残り${missing}件）。` :
    "服用期間は未確定です。薬剤師が保存済みの期間を確認して確定します。", "hc-caution");
  area.append(label);
  if (missing) return area;
  const confirm = el("button", "服用期間を確定する（薬剤師）", "button", {type: "button"});
  const ready = () => rxProfession() && !hasEditors(form) && form.getAttribute("aria-busy") !== "true";
  confirm.onclick = async () => {
    if (!ready()) {label.textContent = "編集中の処方を保存してから、服用期間を確定してください。"; return;}
    const actor = hc.actor;
    const accepted = await reviewAction({title: "保存済みの服用期間を確認", fields: [rxPatient(patientId), ["処方日", record.issued_on],
      ["薬剤", `${record.lines.length}件`]], controls: [rxTable(record.lines)], accept: "服用期間を確定"});
    if (!accepted || !confirm.isConnected || actor !== hc.actor || !ready()) return;
    confirm.disabled = true;
    try {
      await hcPost("pharmacy/prescription.confirm-periods", {id: record.prescription_id, expected_version: record.version});
    } catch (error) {
      label.textContent = error.message;
      confirm.disabled = ["version_conflict", "outcome_unknown"].includes(error.code);
      return;
    }
    label.textContent = "服用期間を確定しました。";
    await refreshAfterWrite(onSaved);
  };
  area.append(restrictToActor(confirm, rxProfession));
  return area;
}

function rxKindSwitch(value) {
  // 定期・臨時 is a two-way switch, not a dropdown: the choice is always visible — and so is
  // its absence, since an unchosen kind stays a valid record the reading treats as estimated.
  const hidden = el("input", null, "", {type: "hidden", name: "prescription_kind", value: value || ""});
  const box = el("div", null, "rx-kind-switch", {role: "group", "aria-label": "定期・臨時"});
  const note = el("p", "", "hc-quiet rx-kind-note");
  const sync = () => {
    for (const button of box.querySelectorAll("button")) {
      const on = button.dataset.kind === hidden.value;
      button.setAttribute("aria-pressed", String(on));
    }
    note.textContent = hidden.value ? "" : "未選択です。区別のない処方は推定として扱われます。";
  };
  for (const [kind, label] of [["regular", "定期"], ["temporary", "臨時"]]) {
    const button = el("button", label, "rx-kind", {type: "button", "aria-pressed": "false"});
    button.dataset.kind = kind;
    button.onclick = () => {
      hidden.value = hidden.value === kind ? "" : kind;
      sync();
      hidden.dispatchEvent(new Event("input", {bubbles: true}));
    };
    box.append(button);
  }
  sync();
  const wrap = el("div", null, "rx-kind-field", el("span", "定期・臨時", "rx-kind-label"), box, note, hidden);
  return wrap;
}

function rxRailDiff(patientId, form, exclude = null) {
  // Before anything is saved, the lines being typed are compared with the patient's previous prescription.
  const box = el("section", null, "rx-rail-block rx-rail-diff", el("h4", "前回との違い"));
  const body = el("div", null, "rx-diff-body");
  box.append(body);
  let token = 0, timer = null;
  const render = async () => {
    const turn = ++token;
    const lines = rxLines(form).filter(line => line.drug_name.trim());
    if (!lines.length) {
      body.replaceChildren(el("p", "薬剤を入力すると、前回の処方との違いがここに出ます。", "hc-quiet"));
      return;
    }
    // The pairing is the same-source one the saved comparison will use — never a silent
    // cross-source answer — so before the institution is known there is nothing honest to compare with.
    const institution = rxInput(form, "institution")?.value.trim() || "";
    if (!institution && !exclude) {
      body.replaceChildren(el("p", "医療機関を入れると、その処方元の前回の処方と比べます。", "hc-quiet"));
      return;
    }
    try {
      const {ok, data} = await csrfPost("api/hc/pharmacy/comparison.preview", {
        patient: patientId, lines, ...(exclude ? {exclude} : {}),
        institution, department: rxInput(form, "department")?.value.trim() || "",
        prescription_kind: rxInput(form, "prescription_kind")?.value || "",
        issued_on: rxInput(form, "issued_on")?.value || ""}, hc.csrf);
      if (turn !== token || !form.isConnected) return;
      if (!ok || !data) throw new Error("bad_response");
      const parts = [];
      if (data.basis) {
        const at = [data.basis.institution, data.basis.department].filter(Boolean).join("・");
        parts.push(el("p", `前回の処方　${dayLabel(data.basis.issued_on)}${at ? " " + at : ""}`, "hc-quiet rx-diff-basis"));
      } else if (data.state === "temporary") {
        parts.push(el("p", "臨時の処方は前回の処方と比べません。", "hc-quiet rx-diff-basis"));
      } else {
        parts.push(el("p", "比べられる前回の処方はありません。", "hc-quiet rx-diff-basis"));
      }
      if (data.rows?.length) {
        const list = el("ul", null, "rx-diff-rows");
        for (const row of data.rows) list.append(el("li", row));
        parts.push(list);
      } else if (data.basis) {
        parts.push(el("p", "前回から変わりはありません。", "hc-quiet"));
      }
      body.replaceChildren(...parts);
    } catch {
      if (turn !== token || !form.isConnected) return;
      body.replaceChildren(el("p", "前回との違いを読み込めませんでした。保存の前の確認画面でも内容を確かめられます。", "hc-quiet"));
    }
  };
  const schedule = () => {
    token++;  // the input moved on: an answer for the older lines must not paint next to them
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => {
      timer = null;
      if (form.isConnected) render();
    }, 700);
  };
  form.addEventListener("input", event => {
    // The pairing follows the entered source: a new institution means a different comparison partner.
    if (event.target?.closest?.(".rx-medicines") || ["institution", "department", "issued_on", "prescription_kind"].includes(event.target?.name)) schedule();
  });
  render();
  return box;
}

function rxRailState(current) {
  const box = el("section", null, "rx-rail-block", el("h4", "状態"));
  if (!current) {
    box.append(el("p", "新しい処方です。保存すると服用期間は「確定待ち」になり、確定は薬剤師が行います。", "hc-quiet"));
  } else if (current.period_confirmed_at) {
    box.append(el("p", "服用期間は確定済みです。日数や日付を変えると再度の確定が必要です。", "hc-quiet"));
  } else {
    box.append(el("p", "服用期間は確定待ちです。薬剤師が保存済みの期間を確認して確定します。", "hc-quiet"));
  }
  return box;
}
function rxRailGuidance() {
  return el("section", null, "rx-rail-block", el("h4", "確かめること"),
    el("ul", null, "rx-rail-notes",
      el("li", "服用開始日は交付日・訪問日ではなく、飲み始める日です。"),
      el("li", "服用終了日は開始日を1日目として自動で入ります。直すと自動の印が消えます。"),
      el("li", "一包化・混合・コメントや用法の内訳は、行の「詳細」にあります。")));
}
function rxForm(patientId, record, onSaved, copiedFrom = null) {
  const form = el("form", null, "rx-form", {noValidate: true});
  const problems = formProblems(form), message = el("p", null, "state-note", {role: "status"});
  // The reading order follows the work: receive it, enter the lines, check the periods, save.
  const header = el("fieldset", null, "rx-main", el("legend", "処方を受け取る"));
  // A copied draft can belong to a patient outside the current sidebar search.
  const identity = () => copiedFrom ? patientRef(copiedFrom.patient) : rxPatient(patientId);
  const allergies = prescriptionAllergies(patientId, copiedFrom?.patient.allergies);
  form.append(el("p", identity()[1], "rx-person"), allergies, problems.summary);
  if (copiedFrom) form.append(el("p", "処方を複製しました。処方日、受付日時、服用期間と期間の確定は引き継いでいません。", "state-note"));
  const kindWrap = rxKindSwitch(record?.prescription_kind);
  for (const spec of RX_FORM) {
    const key = spec[0];
    if (key === "prescription_kind") {
      header.append(kindWrap, rxSourcePicker(form, patientId));
      continue;
    }
    header.append(field(spec, record?.[key], "rx"));
  }
  for (const [name, length] of [["institution", 100], ["department", 60], ["prescriber", 60], ["note", 500]]) {
    rxInput(header, name).maxLength = length;
  }
  rxInput(header, "issued_on").required = true;
  let current = record && !copiedFrom ? record : null;
  const pharmacist = rxProfession();
  const save = el("button", current ? "保存" : pharmacist ? "処方を登録" : "保存して、薬剤師に確定を頼む",
    "button button-primary", {type: "submit"});
  const data = el("div", null, "rx-data", header, rxLineList(identity, record?.lines, problems));
  const tools = el("div", null, "rx-save", save, el("span", "次の画面で内容を確認します。", "hc-quiet"));
  const rail = el("aside", null, "rx-rail");
  const columns = el("div", null, "rx-columns", el("div", null, "rx-form-main", data, tools), rail);
  form.append(columns, message);
  // The diff reads the rows through the form, so it is wired only once every part is attached.
  rail.append(rxRailState(current), rxRailDiff(patientId, form, current?.prescription_id || null), rxRailGuidance());
  if (current) form.append(rxConfirmation(patientId, current, onSaved, form));
  const reset = guardForm(form, "処方");
  if (copiedFrom) trackEditor(form, true, "写した処方");
  const values = () => ({...formValues(form, RX_FORM), lines: rxLines(form)});
  const lock = busy => {data.inert = busy; form.setAttribute("aria-busy", String(busy)); save.disabled = busy;};
  const submit = async (askDate = false) => {
    if (save.disabled) return;
    if (!hc.actor) {message.textContent = HC_ERRORS.actor_required; $("hc-actor").focus(); return;}
    const actor = hc.actor;
    problems.clear(); message.textContent = ""; message.dataset.tone = "";
    lock(true);
    try {
      // Committing from a field can trigger its blur read. Review the completed values, never a second live read.
      const rows = [...form.querySelectorAll(".rx-line")];
      await Promise.all(rows.map(row => row.settleReads()));
      if (actor !== hc.actor) {message.textContent = "操作者が変わりました。もう一度、入力内容を確認してください。"; lock(false); return;}
      if (problems.show(rxProblems(form, [], askDate)) || !form.isConnected) {lock(false); return;}
      const input = values(), before = JSON.stringify(input);
      const day = askDate && reviewDate("処方日", "");
      const details = [identity()];
      if (!day) details.push(["処方日", input.issued_on]);
      const method = current ? current.entry_method : copiedFrom ? "copy" : "manual";
      details.push(["受付日時（日本時間）", input.received_at.replace("T", " ")], ["定期・臨時", RX_KINDS[input.prescription_kind]],
        ["登録方法", RX_METHODS[method || ""]], ["医療機関", input.institution], ["診療科", input.department],
        ["処方医", input.prescriber], ["メモ", input.note], ["薬剤", `${rows.length}件`]);
      if (copiedFrom && !current) {
        if (record.patient_id !== patientId) details.push(["写し元の患者", rxPatient(record.patient_id)[1]]);
        details.push(["写し元の処方", `処方ID ${copiedFrom.id}`]);
      }
      const accepted = await reviewAction({
        title: current ? "処方の変更を確認" : "処方の登録を確認", fields: details,
        controls: [...(day ? [allergies.cloneNode(true), day.node] : []), rxTable(input.lines)],
        accept: current ? "変更を保存" : "処方を登録",
        collect: day ? () => day.input.value || null : null,
        description: day ? "処方日を入力し、内容を確認してください。受付日時と服用期間は空欄です。変更する場合は「戻る」で編集できます。" :
          "薬剤名、用量、用法、指示、服用期間を確認してください。",
      });
      const unchanged = form.isConnected && actor === hc.actor && before === JSON.stringify(values());
      if (day && unchanged) {
        // Keep the entered day when returning to edit or when the version check rejects this save.
        rxInput(header, "issued_on").value = input.issued_on = day.input.value;
      }
      if (!accepted || !unchanged || (day && !input.issued_on)) {
        lock(false);
        if (accepted) message.textContent = "入力内容か操作者が変わりました。再度確認してください。";
        if (form.isConnected) (day ? rxInput(header, "issued_on") : save).focus();
        return;
      }
      const op = current ? "pharmacy/prescription.update" : "pharmacy/prescription.create";
      const body = current ? {id: current.prescription_id, values: input, expected_version: current.version} : {
        values: {...input, patient_id: patientId, ...(copiedFrom ? {copied_from: copiedFrom.id} : {})},
        ...(copiedFrom ? {expected_source_version: copiedFrom.version, expected_patient_version: copiedFrom.patient.version} : {}),
      };
      const result = await saveRecord(op, body, "prescription_id", current, patientId);
      current = result.record;
    } catch (error) {
      lock(false);
      saveFailed(error, save, message, !current);
      problems.show(rxProblems(form, error.fields));
      return;
    }
    for (const removed of form.querySelectorAll(".rx-removed")) removed.remove();
    reset();
    form.querySelector(".rx-period-status")?.remove();
    await afterSave(save, message, () => onSaved(current));
    lock(false);
  };
  form.onsubmit = event => {event.preventDefault(); return submit();};
  if (copiedFrom) form.reviewCopy = () => submit(true);
  return form;
}
