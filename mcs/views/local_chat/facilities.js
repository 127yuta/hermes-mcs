"use strict";
// A directory is cheap to open. Only the selected facility and task get controls or start requests.
const facilityRef = facility => ["施設", `${facility.name}（施設ID ${facility.facility_id}）`];

function availableFacility(facility) {
  if (hc.scope === "all") return facility;
  const stays = scopedRows(facility.residencies, "patient");
  const unit = facility.units.find(row => hc.scope === `unit:${row.unit_id}`);
  if (!stays.length && !unit && hc.scope !== `facility:${facility.facility_id}`) return null;
  const here = stays.filter(stay => stay.started_on <= siteToday());
  return {...facility, residencies: stays, residents: here.length, absent: here.filter(row => row.absence_kind).length};
}

async function showFacilities(selected = null, section = "") {
  const reload = () => showFacilities(selected, section);
  if (preserveEditors(hc.page, reload, "施設の一覧")) return;
  shell.heading("施設");
  const change = scopeRequest;
  const host = el("div", "施設を読み込んでいます…", "facility-directory", {"aria-busy": "true"});
  hcMain(host);
  try {
    const [data, register] = await Promise.all([api("hc/facilities"), api("hc/patients").catch(() => null)]);
    if (!host.isConnected) return;
    // The just-saved site or unit must also be available in the global scope selector.
    const select = $("hc-scope");
    if (change === scopeRequest && select.value === hc.scope) {
      const options = scopeChoices(data.items);
      if (options.some(option => option.value === hc.scope)) {
        select.replaceChildren(...options);
        select.value = hc.scope;
        $("scope-name").textContent = options.find(option => option.value === hc.scope).textContent;
      }
      if (selected && hc.scope !== "all" && !await applyScope(hc.scope)) {
        if (host.isConnected) host.replaceChildren(readProblem("変更後の患者の範囲を確認できませんでした。", null, reload));
        return;
      }
    }
    if (!host.isConnected) return;
    const facilities = data.items.map(availableFacility).filter(Boolean);
    const patients = register ? scopedRows(register.items, "patient") : null;
    const tools = el("div", null, "facility-tools");
    const search = el("input", null, "", {type: "search", autocomplete: "off", placeholder: "施設名・住所・ユニット",
      "aria-label": "施設名・住所・ユニットで探す"});
    const count = el("p", "", "hc-quiet", {role: "status"});
    const list = el("div", null, "hc-card-list facility-list");
    tools.append(search);
    host.replaceChildren(tools);
    const add = adder("施設を登録", () => facilityForm(null, record => showFacilities(record.facility_id)));
    if (hc.scope === "all") {
      const group = adder("同じ住所の患者から登録", facilitySuggestions);
      tools.append(add.button, group.button);
      host.append(add.area, group.area);
    } else {
      host.append(el("p", "選択した範囲の患者と入居先を表示しています。施設の新規登録や施設全体の変更は、範囲の「全体」から行えます。", "hc-quiet"));
    }
    host.append(count, list);
    if (!patients) host.append(readProblem("患者一覧が取得できないため、入居の登録を休止しています。", null, reload));
    const rows = facilities.map(facility => {
      const current = selected === facility.facility_id || (selected == null && facilities.length === 1);
      const card = facilityCard(facility, patients, current ? section || "board" : "", "pending");
      list.append(card);
      const key = directoryKey([facility.name, facility.address, facility.facility_id, ...facility.units.map(row => row.name)].join(" "));
      return {card, key, active: facility.active, id: facility.facility_id};
    });
    const filter = () => {
      const key = directoryKey(search.value);
      let shown = 0;
      for (const {key: name, card} of rows) {
        card.hidden = !name.includes(key) && !hasEditors(card);
        if (!card.hidden) shown++;
      }
      count.textContent = !rows.length ? "表示できる施設はありません。" : key ?
        shown ? `${shown} / ${rows.length}施設を表示（編集中の施設を含む）` : "該当する施設はありません。入力を短くしてお試しください。" :
        `${rows.filter(row => row.active).length}施設を利用中` + (rows.some(row => !row.active) ? `　利用終了 ${rows.filter(row => !row.active).length}施設` : "");
    };
    search.oninput = filter;
    filter();
    // The waiting counts are an MCS read over the whole scope: the directory does not wait for it, and a
    // failure leaves each card saying 未取得.
    api("facility-board", scopeParams()).catch(() => null).then(waiting => {
      for (const {card, id} of rows) card.showWaiting?.(waiting ? waiting.items.find(row => row.facility_id === id) || {residents: 0} : null);
    });
    if (selected) {
      const current = rows.find(row => row.card.open)?.card;
      current?.querySelector("summary")?.focus({preventScroll: true});
      current?.scrollIntoView({block: "nearest"});
    }
  } catch (error) {
    if (host.isConnected) host.replaceChildren(readProblem("施設を読み込めませんでした。", error, reload));
  } finally {host.setAttribute("aria-busy", "false");}
}

// ``waiting``: the facility's row of api/facility-board, null when that read failed, "pending" while it runs
// (``showWaiting`` fills it in later), undefined when not asked.
function facilityCard(facility, patients, initial = "people", waiting = undefined) {
  const box = el("details", null, "card facility-card");
  const label = el("div", null, "facility-name", el("strong", facility.name), el("span", `施設ID ${facility.facility_id}`, "hc-quiet"));
  if (!facility.active) label.append(chip("利用終了"));
  const away = facility.residencies.filter(stay => stay.absence_kind && stay.started_on <= siteToday());
  const head = el("summary", null, "facility-heading", label);
  if (facility.address) head.append(el("span", facility.address, "facility-address"));
  const counts = el("div", null, "facility-counts", el("span", `入居中 ${facility.residents}人`));
  if (facility.absent) counts.append(chip(`今日不在 ${facility.absent}人`, "warn"));
  const future = facility.residencies.filter(stay => stay.started_on > siteToday()).length;
  if (future) counts.append(chip(`入居予定 ${future}人`));
  if (waiting !== undefined) {
    const slot = el("span", null, "facility-waiting");
    box.showWaiting = summary => {const node = facilityWaitingChip(summary); slot.replaceChildren(...(node ? [node] : []));};
    if (waiting === "pending") slot.append(chip("対応待ち 確認中", "muted"));
    else box.showWaiting(waiting);
    counts.append(slot);
  }
  if (facility.next_round !== undefined && facility.active) counts.append(el("span", nextRoundLabel(facility.next_round), "facility-next"));
  head.append(counts);
  const content = el("div", null, "facility-content");
  box.append(head, content);
  function mount() {
    if (content.firstChild) return;
    const names = residentNamer(facility.residencies);
    const facilitiesOnly = hc.scope === "all" || hc.scope === `facility:${facility.facility_id}`;
    const panels = new Map();
    if (facility.active) {
      panels.set("board", ["ボード", () => facilityBoard(facility)]);
      panels.set("people", ["入居者", reload => {
        const people = residentsPanel(facility, patients, reload);
        if (away.length) people.prepend(el("p", `今日不在　${away.map(row => `${names(row)}（${absentLabel(row.absence_kind)}）`).join("、")}`, "visit-caution"));
        return people;
      }]);
      if (facilitiesOnly || hc.scope.startsWith("unit:")) panels.set("plan", ["巡回を登録", reload => roundForm(facility, reload)]);
      panels.set("contacts", ["連絡先", reload => contactList(facility, reload)]);
      if (hc.scope === "all") panels.set("units", ["ユニット", reload => unitList(facility, reload)]);
    }
    panels.set("info", ["施設情報", reload => facilityInfo(facility, reload)]);
    recordTasks(content, facility.name, "facility", panels, initial, key => showFacilities(facility.facility_id, key));
  }
  box.ontoggle = () => {if (box.open) mount();};
  if (initial) {box.open = true; mount();}
  return box;
}

function nextRoundLabel(round) {
  if (!round) return "次の施設訪問　予定なし";
  return `次の施設訪問　${dayLabel(round.round_date)}` + (round.start_time ? ` ${round.start_time}` : "") + (round.unit_name ? `　${round.unit_name}` : "");
}
// A count that could not be read is never shown as zero.
function facilityWaitingChip(summary) {
  if (!summary) return chip(`対応待ち ${acquisitionLabel("not_fetched")}`, "muted");
  if (!summary.residents) return null;
  const known = summary.waiting_people ? `対応待ち ${summary.waiting_people}人（${summary.waiting}件）` : summary.uncounted ? "" : "対応待ちなし";
  const parts = [known, summary.incomplete ? "取得不足あり" : "", summary.uncounted ? `未集計 ${summary.uncounted}人` : ""].filter(Boolean);
  return chip(parts.join("・"), summary.waiting_people ? "warn" : summary.uncounted ? "muted" : "");
}

// Mirrors facility_board._known: a zero from an incomplete fetch is not a known count.
function facilityCountKnown(row) {
  return row.waiting != null && (row.complete || row.waiting > 0);
}
// The facility board: residents unit by unit with their open items and the last seven days.
const FACILITY_ROW_REASONS = {unlinked: "MCSの部屋が未連携", on_hold: "MCSの部屋を確認中", missing: "MCSの部屋を読み込めません"};
function facilityRowWaiting(row) {
  if (row.waiting == null) return `対応待ち 未集計（${FACILITY_ROW_REASONS[row.state] || "集計していません"}）`;
  if (!row.complete) return row.waiting ? `対応待ち ${row.waiting}件（取得不足あり）` : "対応待ち 未確定（取得不足）";
  return row.waiting ? `対応待ち ${row.waiting}件` : "対応待ちなし";
}
function facilityUnitSummary(unit, computed) {
  const parts = [`入居 ${unit.residents}人`];
  if (computed === false) parts.push("対応待ち 未集計");
  else parts.push(unit.waiting_people ? `対応待ちあり ${unit.waiting_people}人（${unit.waiting}件）` : "対応待ちあり 0人");
  if (unit.absent) parts.push(`不在 ${unit.absent}人`);
  if (unit.uncounted && computed !== false) parts.push(`未集計 ${unit.uncounted}人`);
  return parts.join("・");
}
function facilityBoardRow(row) {
  const tr = el("tr"), name = el("th");
  tr.setAttribute("role", "row"); name.scope = "row"; name.setAttribute("role", "rowheader");
  const person = el("button", null, "board-person", el("b", row.display_name || row.name), el("span", row.room_label ? `居室 ${row.room_label}` : "居室未登録"));
  person.type = "button";
  person.setAttribute("aria-label", `${row.display_name || row.name}（患者ID ${row.patient_id}）の患者情報を開く`);
  person.onclick = () => openPatient(row.patient_id);
  name.append(person);
  if (row.absence_kind) name.append(chip(absentLabel(row.absence_kind), "warn"));
  name.append(el("div", facilityRowWaiting(row), row.waiting ? "board-status facility-waiting-count" : "board-status"));
  if (row.status) name.append(el("div", row.status, "board-status"));
  tr.append(name);
  if (row.days?.length) {
    const subject = {...row, patient_name: row.display_name || row.name};
    tr.append(...row.days.map(day => boardDay(subject, day)));
  } else {
    const cell = el("td", null, "board-day", el("span", FACILITY_ROW_REASONS[row.state] || acquisitionLabel("not_fetched"), "board-missing"));
    cell.colSpan = 7; cell.setAttribute("role", "cell");
    tr.append(cell);
  }
  return tr;
}
function facilityBoardView(data) {
  const box = el("div", null, "facility-board-body");
  const units = data.units || [], rows = data.items || [];
  const unitPick = pickList([["", `すべてのユニット　${rows.length}人`], ...units.map(unit => [String(unit.unit_id ?? "none"), `${unit.name}　${unit.residents}人`])]);
  unitPick.setAttribute("aria-label", "表示するユニット");
  const waitingPick = pickList([["all", "全員"], ["waiting", `対応待ちあり　${data.totals?.waiting_people ?? 0}人`]]);
  waitingPick.setAttribute("aria-label", "対応待ちで絞り込み");
  const tools = el("div", null, "board-tools", el("strong", `${dayLabel(data.days[0])} 〜 ${dayLabel(data.days[data.days.length - 1])}`), unitPick, waitingPick);
  box.append(tools);
  const notes = el("div", null, "facility-board-notes");
  if (data.open_computed === false) notes.append(el("p", "対応待ちの件数はまだ集計されていません。0件ではありません。", "visit-caution"));
  if (data.outside) notes.append(el("p", `MCSの部屋が表示範囲の外の入居者　${data.outside}人（この画面には表示しません）`, "hc-quiet"));
  if (data.not_selected) notes.append(el("p", `選択中の範囲の外の入居者　${data.not_selected}人`, "hc-quiet"));
  notes.append(el("p", "「取得不足」は一部または全部が未取得、「未確認」はその日の終わりまで取得できたか不明です。未集計の方は対応待ちの件数に含みません。", "board-help"));
  box.append(notes);
  const status = el("p", "", "hc-quiet", {role: "status"});
  const sections = units.map(unit => {
    const members = rows.filter(row => (unit.patient_ids || []).includes(row.patient_id));
    const table = el("table", null, "patient-board facility-board-table");
    table.setAttribute("role", "table"); table.setAttribute("aria-label", `${unit.name}の入居者と直近7日の変化`);
    const body = el("tbody");
    body.setAttribute("role", "rowgroup");
    const items = members.map(row => ({row, node: facilityBoardRow(row)}));
    body.append(...items.map(item => item.node));
    table.append(boardHeader(data.days, "入居者", "居室・対応待ち"), body);
    const section = el("section", null, "facility-board-unit", el("h4", unit.name), el("p", facilityUnitSummary(unit, data.open_computed), "facility-board-unit-summary"),
      members.length ? table : el("p", "このユニットの入居者はいません。", "hc-quiet"));
    return {unit, section, items};
  });
  const apply = () => {
    const onlyWaiting = waitingPick.value === "waiting";
    let shown = 0, skipped = 0;
    for (const {unit, section, items} of sections) {
      const inUnit = !unitPick.value || unitPick.value === String(unit.unit_id ?? "none");
      let visible = 0;
      for (const item of items) {
        item.node.hidden = !inUnit || onlyWaiting && !item.row.waiting;
        if (!item.node.hidden) visible++;
        if (inUnit && onlyWaiting && !facilityCountKnown(item.row)) skipped++;
      }
      section.hidden = !inUnit || onlyWaiting && !visible;
      shown += visible;
    }
    status.textContent = (onlyWaiting ? `対応待ちあり　${shown}人を表示` : `${shown}人を表示`) +
      (skipped ? `　対応待ちが未集計の${skipped}人は含みません。「全員」で確認できます。` : "");
  };
  unitPick.onchange = waitingPick.onchange = apply;
  box.append(status, ...sections.map(item => item.section));
  if (!rows.length) box.append(el("p", "表示できる入居者はいません。", "hc-quiet"));
  apply();
  return box;
}
function facilityBoard(facility) {
  const host = el("div", null, "board-panel facility-board", {"aria-busy": "true"});
  const read = async () => {
    host.setAttribute("aria-busy", "true");
    host.replaceChildren(el("p", "施設ボードを読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const data = await api("facility-board", scopeParams({facility: facility.facility_id}));
      host.replaceChildren(facilityBoardView(data));
    } catch (error) {
      host.replaceChildren(readProblem("施設ボードを読み込めませんでした。", error, read));
    } finally {host.setAttribute("aria-busy", "false");}
  };
  read();
  return host;
}

// The facility-kind choices come from api/hc/meta. The free text is the detail of "other" and the
// designated-facility answer belongs to the two housing kinds only; the wiring hides and clears both elsewhere.
function facilitySpec() {
  return [["name", "施設名（必須）"],
          ["kind_code", "種別", "select", {"": "（未登録）", ...hc.meta.facility_kinds}],
          ["kind", "種別の内容（その他のときだけ）"],
          ["specified", "特定施設の指定", "select", {"": "（未回答）", ...hc.meta.specified_labels}],
          ["postal_code", "郵便番号"], ["address", "住所"], ["visit_cycle", "訪問周期"], ["note", "メモ", "textarea"]];
}
function wireFacilityKind(form) {
  const code = form.querySelector('[name="kind_code"]'), text = form.querySelector('[name="kind"]'), answer = form.querySelector('[name="specified"]');
  if (!code || !text || !answer) return;
  const apply = () => {
    const other = code.value === "other", housing = (hc.meta.specified_kinds || []).includes(code.value);
    text.closest(".hc-field").hidden = !other; if (!other) text.value = "";
    answer.closest(".hc-field").hidden = !housing; if (!housing) answer.value = "";
  };
  code.addEventListener("change", apply); apply();
}
const CONTACT_FORM = [["role", "役割（必須）"], ["name", "連絡先名"], ["phone", "電話番号（必須）", "tel"], ["time_band", "時間帯"],
  ["note", "メモ"], ["active", "この連絡先を使う（外すと一覧から消えます）", "checkbox", true]];

function facilityForm(facility, saved) {
  const form = recordForm("facility", facilitySpec(), facility, saved, {createLabel: "施設を登録",
    review: values => reviewAction({title: facility ? "施設情報の変更を確認" : "施設の登録を確認",
      fields: [...(facility ? [facilityRef(facility)] : []), [facility ? "変更後の名称" : "施設名", values.name],
        ["住所", [values.postal_code, values.address].filter(Boolean).join(" ") || "未登録"],
        ["種別", values.kind || hc.meta.facility_kinds?.[values.kind_code] || "未登録"],
        ["特定施設の指定", hc.meta.specified_labels?.[values.specified] || "未回答"],
        ["訪問周期", values.visit_cycle || "未登録"], ["メモ", values.note || "なし"]],
      accept: facility ? "施設情報を保存" : "施設を登録"})});
  wireFacilityKind(form);
  limitFacilityFields(form, {name: 100, kind: 30, postal_code: 8, address: 200, visit_cycle: 100, note: 500});
  return form;
}

function limitFacilityFields(form, limits) {
  for (const [key, limit] of Object.entries(limits)) {
    const input = form.querySelector(`[name="${key}"]`);
    input.maxLength = limit;
    if (input.getAttribute("aria-required") === "true") input.required = true;
  }
}

function facilityInfo(facility, reload) {
  const kind = facility.kind_code === "other" ? facility.kind || "その他" : hc.meta.facility_kinds?.[facility.kind_code];
  const info = el("div", null, "facility-info");
  const facts = el("dl", null, "facility-facts");
  for (const [label, value] of [["種別", kind], ["特定施設の指定", hc.meta.specified_labels?.[facility.specified]],
    ["住所", [facility.postal_code, facility.address].filter(Boolean).join(" ")], ["訪問周期", facility.visit_cycle], ["メモ", facility.note]]) {
    if (value) facts.append(el("dt", label), el("dd", value));
  }
  info.append(facts.childElementCount ? facts : el("p", "詳しい施設情報は未登録です。", "hc-quiet"));
  if (hc.scope === "all") {
    const edit = adder("施設の情報を編集", () => facilityForm(facility, reload));
    info.append(edit.button, edit.area, changeFacilityStatus(facility, null, reload));
  }
  return info;
}

function changeFacilityStatus(facility, unit, reload) {
  const target = unit || facility;
  const label = unit ? unit.active ? "ユニットを終える" : "ユニットを再開する" :
    facility.active ? "施設の利用を終える" : "施設の利用を再開する";
  const actions = recordActions(label, reload);
  const toggle = el("button", label, "text-button", {type: "button"});
  actions.controls.append(toggle);
  toggle.onclick = () => {
    const values = {active: target.active ? 0 : 1};
    const fields = [facilityRef(facility)];
    if (unit) fields.push(["ユニット", `${unit.name}（ID ${unit.unit_id}）`]);
    const name = unit ? "ユニット" : "施設";
    fields.push(["変更後", target.active ? "利用終了" : "利用中"]);
    return actions.submit({op: unit ? "unit.update" : "facility.update", saved: `${name}の利用状況を変更しました。`,
      body: unit ? {id: unit.unit_id, expected: unit, values} : {id: facility.facility_id, expected_version: facility.version, values},
      review: {title: `${name}の利用状況を確認`, fields, accept: label,
        description: target.active ? "入居者がいる間は終了できません。終了すると、新しい入居先や巡回先から外れます。" : "新しい入居先や巡回先として使えるようになります。"}});
  };
  return actions.box;
}

function contactList(facility, reload) {
  const contactForm = contact => {
    const spec = contact ? CONTACT_FORM : CONTACT_FORM.filter(([key]) => key !== "active");
    const form = recordForm("facility-contact", spec, contact, reload, {idField: "contact_id", fixed: {facility_id: facility.facility_id},
      createLabel: "連絡先を登録", review: values => {
        const hiding = values.active === false;
        const fields = [facilityRef(facility)];
        if (contact) fields.push(["変更する連絡先", [contact.role, contact.name, contact.phone].filter(Boolean).join("　")]);
        fields.push(["役割・氏名", [values.role, values.name].filter(Boolean).join("　")], ["電話番号", values.phone],
          ["時間帯", values.time_band || "未指定"], ["メモ", values.note || "なし"]);
        return reviewAction({title: hiding ? "連絡先を一覧から外しますか" : "施設の連絡先を確認", fields,
          accept: hiding ? "連絡先を一覧から外す" : contact ? "連絡先を保存" : "連絡先を登録"});
      }});
    limitFacilityFields(form, {role: 40, name: 60, phone: 20, time_band: 60, note: 200});
    return form;
  };
  const panel = el("div", null, "facility-contacts");
  if (hc.scope === "all") {
    const add = adder("連絡先を登録", () => contactForm(null));
    panel.append(add.button, add.area);
  }
  const list = el("ul", null, "facility-rows");
  for (const contact of facility.contacts || []) {
    const info = el("div", null, "resident-info", el("strong", [contact.role, contact.name].filter(Boolean).join("　")),
      el("p", contact.phone, "facility-phone"), el("p", contact.time_band || "時間帯の指定なし", "hc-quiet"));
    if (contact.note) info.append(el("p", contact.note, "hc-note"));
    const row = el("li", null, "resident-entry", info);
    if (hc.scope === "all") {
      const edit = adder("連絡先を編集", () => contactForm(contact));
      row.append(edit.button, edit.area);
    }
    list.append(row);
  }
  panel.append(list.firstChild ? list : el("p", "連絡先は未登録です。", "hc-quiet"));
  return panel;
}

function unitForm(facility, unit, reload) {
  const form = el("form", null, "unit-form");
  const nameField = field(["name", "ユニット名（必須）"], unit?.name, "unit");
  const orderField = field(["sort_order", "表示順", "number"], unit?.sort_order, "unit");
  const name = nameField.querySelector("input"), order = orderField.querySelector("input");
  name.maxLength = 100; name.required = true; order.min = "1"; order.max = "9999";
  const label = unit ? "ユニットの変更を確認" : "ユニットの登録を確認";
  const save = recordActions(label, reload);
  save.controls.append(el("div", null, "hc-form", nameField, orderField), el("button", label, "button button-primary", {type: "submit"}));
  form.append(save.box);
  const clearDraft = guardForm(form, "ユニット");
  form.onsubmit = event => {
    event.preventDefault();
    const values = {name: name.value.trim(), sort_order: order.value ? Number(order.value) : null};
    const fields = [facilityRef(facility)];
    if (unit) fields.push(["変更前", `${unit.name}　表示順 ${unit.sort_order || "未指定"}`]);
    fields.push(["ユニット名", values.name], ["表示順", values.sort_order || "未指定"]);
    return save.submit({op: unit ? "unit.update" : "facility-unit.create", clearDraft,
      body: unit ? {id: unit.unit_id, expected: unit, values} : {values: {...values, facility_id: facility.facility_id}},
      saved: unit ? "ユニットを変更しました。" : "ユニットを登録しました。",
      review: {title: label, fields, accept: unit ? "ユニットを保存" : "ユニットを登録"}});
  };
  return form;
}

function unitList(facility, reload) {
  const add = adder("ユニットを登録", () => unitForm(facility, null, reload));
  const box = el("div", null, "facility-units", el("div", null, "facility-tools", el("h4", "ユニット・棟・フロア"), add.button), add.area);
  const list = el("ul", null, "facility-rows");
  for (const unit of facility.units) {
    const edit = adder("ユニットを編集", () => unitForm(facility, unit, reload));
    const info = el("div", null, "resident-info", el("strong", unit.name), el("p", `表示順 ${unit.sort_order || "未指定"}　ID ${unit.unit_id}`, "hc-quiet"));
    if (!unit.active) info.append(chip("利用終了"));
    list.append(el("li", null, "resident-entry", info, el("div", null, "resident-actions",
      edit.button, changeFacilityStatus(facility, unit, reload)), edit.area));
  }
  box.append(list.firstChild ? list : el("p", "ユニットは未登録です。", "hc-quiet"));
  return box;
}

function facilitySuggestions() {
  const list = el("div", null, "hc-card-list facility-suggestions");
  const read = async () => {
    list.replaceChildren(el("p", "同じ住所の患者を確認しています…", "hc-quiet", {role: "status"}));
    try {
      const groups = (await api("hc/facility-candidates")).items;
      if (!list.isConnected) return;
      list.replaceChildren();
      if (!groups.length) list.append(el("p", "同じ住所で入居記録のない患者の組み合わせはありません。", "hc-quiet"));
      for (const group of groups) {
        const fold = el("details", null, "card", el("summary", `${group.address}　${group.patients.length}人`));
        fold.ontoggle = () => {if (fold.open && !fold.querySelector("form")) fold.append(facilityCandidateCard(group));};
        list.append(fold);
      }
    } catch (error) {list.replaceChildren(readProblem("同じ住所の候補を読み込めませんでした。", error, read));}
  };
  read();
  return list;
}

function facilityCandidateCard(group) {
  const form = el("form", null, "candidate-form");
  const place = field(["name", "施設名（必須）"], group.residence_prefix || "", "candidate");
  const wing = field(["unit_name", "ユニット名"], "", "candidate");
  const start = field(["started_on", "入居開始日（必須）", "date"], siteToday(), "candidate");
  const name = place.querySelector("input"), unit = wing.querySelector("input"), first = start.querySelector("input");
  name.required = true; name.maxLength = 100; unit.maxLength = 100; first.required = true;
  const list = el("ul", null, "facility-rows");
  const count = el("p", "", "hc-quiet", {role: "status"});
  const picks = group.patients.map(patient => {
    const check = el("input", null, "", {type: "checkbox", checked: false});
    const who = patientRef(patient)[1];
    const label = el("label", null, "candidate-pick", check, el("span", who));
    const info = el("div", null, "resident-info", label, el("p", patient.residence || "建物・部屋の記入なし", "hc-quiet"));
    const roomField = field(["room_label", "居室"], patient.room_label || "", "candidate");
    const room = roomField.querySelector("input");
    room.disabled = true; room.maxLength = 30; room.setAttribute("aria-label", `${who}の居室`);
    check.onchange = () => {room.disabled = !check.checked; counted();};
    list.append(el("li", null, "resident-entry", info, roomField));
    return {patient, check, room};
  });
  const save = recordActions("同じ住所からの登録", () => showFacilities());
  const submit = el("button", "施設と入居者を確認", "button button-primary", {type: "submit"});
  function counted() {
    const n = picks.filter(item => item.check.checked).length;
    count.textContent = `${n} / ${picks.length}人を選択` + (n > 200 ? "　1回の登録は200人までです。" : "");
    submit.disabled = !n || n > 200;
  }
  save.controls.append(el("p", "同じ住所でも、同じ施設に入居しているとは限りません。入居する方だけにチェックを入れてください。", "visit-caution"),
    el("div", null, "hc-form", place, wing, start), list, count, submit);
  form.append(save.box);
  const clearDraft = guardForm(form, "施設と入居者の登録");
  counted();
  form.onsubmit = event => {
    event.preventDefault(); counted();
    if (submit.disabled) {picks[0]?.check.focus(); return;}
    const selected = picks.filter(item => item.check.checked);
    const residents = selected.map(({patient, room}) => ({patient_id: patient.patient_id, expected_version: patient.version, room_label: room.value.trim()}));
    const values = {facility: {name: name.value.trim(), address: group.address}, unit_name: unit.value.trim(), started_on: first.value, residents};
    const people = el("ol", null, "round-confirm");
    for (const {patient, room} of selected) people.append(el("li", `${patientRef(patient)[1]}　${room.value.trim() || "居室未登録"}`));
    return save.submit({op: "facility.import", body: {values}, clearDraft, review: {
      title: "施設と入居者を確認", fields: [["施設名", values.facility.name], ["住所", group.address], ["ユニット", values.unit_name || "なし"],
        ["入居開始日", longDay(first.value)], ["入居者", `${residents.length}人`]], controls: [people], accept: "施設と入居を登録"},
      failure: error => {
        const named = selected.find(({patient}) => (error.fields || []).includes(`residents.${patient.patient_id}`));
        return named ? `${patientRef(named.patient)[1]}　${error.message}` : error.message;
      },
      onResult: data => {
        clearDraft(); save.controls.disabled = true;
        showNotice("施設と入居を登録しました。", "done");
        return showFacilities(data.record.facility.facility_id);
      }});
  };
  return form;
}
