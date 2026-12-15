"use strict";
// These are registrations with an explicit source. An empty category is different from a recorded check.
const CONDITION_SOURCES = {prescription: "処方箋", doctor_document: "医師の指示・情報提供の文書", patient_family: "本人や家族", mcs_post: "MCS の投稿", other: "その他"};
const ALLERGY_KINDS = {allergy: "アレルギー", side_effect: "副作用"};
const CLINICAL_SOURCE = ["source", "情報源（必須）", "select", {"": "情報源を選択", ...CONDITION_SOURCES}];
const CONDITION_FORM = [["name", "病名（必須）"], CLINICAL_SOURCE, ["confirmed_on", "確認日", "date"],
  ["started_on", "開始日", "date"], ["note", "メモ", "textarea"]];
const ALLERGY_FORM = [["kind", "種類（必須）", "select", {"": "種類を選択", ...ALLERGY_KINDS}], ["cause", "原因（必須）"],
  ["symptom", "症状", "textarea"], ["timing", "時期"], CLINICAL_SOURCE, ["confirmed_on", "確認日", "date"], ["note", "メモ", "textarea"]];

function allergyText(row) {
  return [ALLERGY_KINDS[row.kind] || row.kind, row.cause, row.symptom].filter(Boolean).join("：");
}
function allergyLines(allergies) {
  const rows = allergies?.items || [], lines = rows.map(allergyText);
  for (const [kind, label] of Object.entries(ALLERGY_KINDS)) {
    const marker = allergies?.none?.[kind];
    if (marker && !rows.some(row => row.kind === kind)) lines.push(`${label}：確認してなし（${dayLabel(marker.confirmed_on)}確認）`);
  }
  return lines;
}
function allergyNotice(allergies, cls = "hc-caution") {
  const lines = allergyLines(allergies);
  return lines.length ? el("p", lines.join("　／　"), cls) : null;
}

// This read follows the prescription's actual target, including a draft copied to another patient.
function prescriptionAllergies(patientId) {
  const notice = el("div", null, "rx-allergies", {role: "status"});
  let turn = 0;
  const load = async () => {
    const request = ++turn;
    notice.replaceChildren(el("span", "アレルギー・副作用歴を確認しています。", "hc-quiet"));
    const data = await api("hc/patient", {patient: patientId}).catch(() => null);
    if (request === turn) notice.updateFor(patientId, data?.patient?.allergies ?? undefined);
  };
  notice.updateFor = (id, allergies) => {
    if (patientId !== id) return;
    ++turn;
    if (allergies === null) {
      notice.replaceChildren(el("span", "アレルギー・副作用歴を更新しています。", "hc-quiet"));
      return;
    }
    if (!Array.isArray(allergies?.items)) {
      notice.replaceChildren(el("span", "アレルギー・副作用歴を読み込めませんでした。", "state-note"),
        el("button", "読み直す", "text-button", {type: "button", onclick: load}));
      return;
    }
    notice.replaceChildren();
    for (const [kind, label] of Object.entries(ALLERGY_KINDS)) {
      const items = allergies.items.filter(row => row.kind === kind);
      const lines = allergyLines({items, none: {[kind]: allergies.none?.[kind]}});
      notice.append(el("p", lines.join("\n") || `${label}：確認の記録なし`, items.length ? "hc-caution" : "hc-quiet"));
    }
  };
  load();
  return notice;
}

function clinicalFacts(row, pairs = []) {
  return kv([...pairs, ["情報源", CONDITION_SOURCES[row.source] || row.source || "未記入"],
    ["確認日", row.confirmed_on && longDay(row.confirmed_on)], ["メモ", row.note]]);
}
function conditionEntry(patient, row, primary, reload) {
  const entry = el("article", null, "clinical-entry"), title = el("h4", row.name);
  if (row.primary_flag) title.prepend(chip("主な病名", "info"));
  const facts = clinicalFacts(row, [["開始日", row.started_on && longDay(row.started_on)], ["終了日", row.ended_on && longDay(row.ended_on)]]);
  entry.append(title, facts);
  if (row.ended_on) return entry;
  const actions = recordActions(`${row.name}の操作`, reload);
  const edit = adder("編集", () => recordForm("condition", CONDITION_FORM, row, reload));
  const mark = el("button", row.primary_flag ? "主な病名から外す" : "主な病名にする", "button", {type: "button"});
  const end = el("button", "終了日を記録", "text-button", {type: "button"});
  mark.onclick = () => actions.submit({
    op: "condition.set-primary",
    body: {patient: patient.patient_id, id: row.primary_flag ? "" : row.condition_id, expected_version: row.version,
      expected_primary: primary ? {id: primary.condition_id, version: primary.version} : {}},
    review: {title: "主な病名を変更しますか", fields: [patientRef(patient),
      ["変更前", primary?.name || "指定なし"], ["変更後", row.primary_flag ? "指定なし" : row.name]],
      description: "訪問カードに表示する主な病名を変更します。登録済みの病名と履歴は残ります。", accept: "変更を保存"},
    saved: "主な病名の指定を変更しました。",
  });
  end.onclick = () => {
    const date = reviewDate("終了日", siteToday(), {min: row.started_on});
    actions.submit({
      op: "condition.end", body: ended_on => ({id: row.condition_id, expected_version: row.version, ended_on}),
      review: {title: "既往歴に移しますか", fields: [patientRef(patient), ["病名", row.name],
        ["開始日", row.started_on && longDay(row.started_on)], ["情報源", CONDITION_SOURCES[row.source]]],
        controls: [date.node], collect: () => date.input.value,
        description: row.primary_flag ? "主な病名の指定も外れます。記録は既往歴に残ります。" : "記録は既往歴に残ります。",
        accept: "終了日を記録"},
      saved: "終了日を記録し、既往歴に移しました。",
    });
  };
  actions.controls.append(edit.button, mark, end);
  entry.append(actions.box, edit.area);
  return entry;
}
function renderConditions(patient, conditions, reload) {
  const active = conditions.filter(row => !row.ended_on), history = conditions.filter(row => row.ended_on);
  const primary = active.find(row => row.primary_flag);
  const rows = active.map(row => conditionEntry(patient, row, primary, reload));
  if (!rows.length) rows.push(el("p", "現在の病名は未登録です。", "hc-quiet"));
  if (history.length) rows.push(el("details", null, "clinical-history", el("summary", `既往歴　${history.length}件`),
    history.map(row => conditionEntry(patient, row, primary, reload))));
  return rows;
}

const reviewedMarker = marker => marker ? {confirmed_on: marker.confirmed_on, note: marker.note || ""} : {};

function allergyEntry(patient, row, reload) {
  const label = ALLERGY_KINDS[row.kind];
  const entry = el("article", null, "clinical-entry", el("h5", row.cause),
    clinicalFacts(row, [["症状", row.symptom], ["時期", row.timing]]));
  const actions = recordActions(`${label}の記録の操作`, reload);
  const edit = adder("編集", () => {
    const form = recordForm("allergy", ALLERGY_FORM, row, reload);
    const kind = form.querySelector('[name="kind"]');
    kind.disabled = true;
    kind.parentNode.append(el("small", "登録後は種類を変更できません。", "hc-quiet"));
    return form;
  });
  const end = el("button", "登録を終了", "text-button", {type: "button"});
  end.onclick = () => actions.submit({
    op: "allergy.end", body: {id: row.allergy_id, expected_version: row.version},
    review: {title: `${label}の登録を終了しますか`, fields: [patientRef(patient),
      ["原因", row.cause], ["症状", row.symptom], ["情報源", CONDITION_SOURCES[row.source]]],
      description: "この記録は訪問や処方の画面から外れます。履歴は残り、「確認してなし」にはなりません。", accept: "登録を終了"},
    saved: `${label}の登録を終了しました。`,
  });
  actions.controls.append(edit.button, end);
  entry.append(actions.box, edit.area);
  return entry;
}
function allergyCheck(patient, kind, marker, reload) {
  const label = ALLERGY_KINDS[kind], actions = recordActions(`${label}の確認`, reload);
  const button = el("button", marker ? "確認日とメモを更新" : "「確認してなし」を記録", "button", {type: "button"});
  button.onclick = () => {
    const date = reviewDate("確認日", siteToday());
    const note = el("textarea", null, "", {rows: 2, maxLength: 200, autocomplete: "off"});
    note.value = marker?.note || "";
    actions.submit({
      op: "allergy.none",
      body: values => ({patient: patient.patient_id, kind, ...values, expected_none: reviewedMarker(marker)}),
      review: {title: `${label}の確認結果を記録しますか`, fields: [patientRef(patient),
        ["確認結果", `${label}：確認してなし`], ["前回の確認日", marker && longDay(marker.confirmed_on)]],
        description: `${label}がないことを実際に確かめた場合だけ記録してください。`,
        controls: [date.node, reviewField("メモ（任意）", note, "200文字以内")], accept: "確認結果を記録",
        collect: () => ({confirmed_on: date.input.value, note: note.value})},
      saved: `${label}の確認結果を記録しました。`,
    });
  };
  actions.controls.append(button);
  return actions.box;
}
function renderAllergies(patient, allergies, reload) {
  return Object.entries(ALLERGY_KINDS).map(([kind, label]) => {
    const rows = allergies.items.filter(row => row.kind === kind), marker = allergies.none?.[kind];
    const title = el("h4", label), group = el("section", null, "allergy-group", title);
    if (rows.length) {
      title.append(chip(`登録 ${rows.length}件`, "warn"));
      group.append(...rows.map(row => allergyEntry(patient, row, reload)));
    } else {
      title.append(chip(marker ? "確認してなし" : "確認の記録なし", "muted"));
      if (marker) group.append(kv([["確認日", longDay(marker.confirmed_on)], ["メモ", marker.note]]));
      group.append(allergyCheck(patient, kind, marker, reload));
    }
    return group;
  });
}
function newAllergy(patient, currentMarkers, saved, refresh) {
  return recordForm("allergy", ALLERGY_FORM, null, saved, {
    fixed: {patient_id: patient.patient_id},
    prepare: async values => {
      const marker = currentMarkers()?.[values.kind];
      if (marker && !await reviewAction({title: `${ALLERGY_KINDS[values.kind]}を登録しますか`,
        fields: [patientRef(patient), ["現在の記録", `確認してなし（${longDay(marker.confirmed_on)}）`],
          ["前回のメモ", marker.note], ["登録する原因", values.cause], ["情報源", CONDITION_SOURCES[values.source]]],
        description: "「確認してなし」の表示が外れ、登録する内容が訪問や処方の画面に表示されます。", accept: "登録する"})) return null;
      return {expected_none: reviewedMarker(marker)};
    },
    onConflict: refresh,
  });
}

function clinicalSections(patient, current) {
  const id = patient.patient_id;
  function section(kind, title, label, render) {
    const isAllergy = kind === "allergies";
    let turn = 0, state = patient[kind];
    const body = el("div", null, "hc-section-body");
    const updateNotices = value => {
      if (isAllergy) for (const notice of body.closest(".hc-register")?.querySelectorAll(".rx-allergies") || []) notice.updateFor(id, value);
    };
    const reload = async () => {
      const request = ++turn;
      updateNotices(null);
      const fresh = await api("hc/patient", {patient: id}).catch(() => null);
      if (request !== turn || !current()) return;
      state = fresh?.patient?.[kind];
      updateNotices(state ?? undefined);
      draw();
      const target = body.closest(".card")?.querySelector("h3");
      if (target) {target.tabIndex = -1; target.focus();}
    };
    const add = adder(label, () => {
      const saved = async () => {add.close(); await reload();};
      return isAllergy ? newAllergy(patient, () => state?.none, saved, reload) :
        recordForm("condition", CONDITION_FORM, null, saved, {fixed: {patient_id: id}});
    });
    const draw = () => {
      const available = Array.isArray(isAllergy ? state?.items : state);
      add.button.disabled = !available;
      body.replaceChildren(...(available ? render(patient, state, reload) :
        [readProblem(`${title}の記録を読み込めませんでした。`, null, reload)]));
    };
    draw();
    return card(title, [add.area, body], {wide: true, actions: [add.button]});
  }
  return [section("conditions", "病名", "＋ 病名を登録する", renderConditions),
    section("allergies", "アレルギー・副作用歴", "＋ アレルギー・副作用歴を登録する", renderAllergies)];
}
