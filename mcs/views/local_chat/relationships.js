"use strict";
// A change redraws its own section only. Other entries in the register can still have unsaved text.
function relationshipSection(title, data, current, render, {linked = false, updateRoom} = {}) {
  const box = el("div", null, "relationship");
  const patientId = data.patient.patient_id;
  let turn = 0;
  const draw = state => render(box, state, reload);
  const reload = async () => {
    if (!current()) return;
    if (hasEditors(box)) return leaveEditors(box, reload);
    const request = ++turn;
    updateRoom?.(null);
    let fresh;
    try {
      fresh = await api("hc/patient", {patient: patientId});
    } catch (error) {
      if (request === turn && current() && !preserveEditors(box, reload, title)) {
        box.replaceChildren(readProblem(`${title}を更新できませんでした。`, error, reload));
      }
      return;
    }
    if (!current() || request !== turn || preserveEditors(box, reload, title)) return;
    if (fresh.clinical_restricted || data.clinical_restricted) return showHcPatient(patientId, "edit");
    if (fresh.patient.version !== data.patient.version) {
      const read = () => showHcPatient(patientId, "edit");
      box.replaceChildren(readProblem("患者の基本情報が変わりました。患者情報の表示を更新してから操作してください。", null, read));
      return;
    }
    if (linked) {
      data.mcs = fresh.mcs;
      data.history = fresh.history;
      updateRoom?.(fresh);
      patientHeading(fresh.patient, "edit", data.mcs.project_id);
    }
    draw({...fresh, patient: data.patient});
    await loadHcPatients();
  };
  draw(data);
  return card(title, [box], {wide: true});
}

function roomNumber(text) {
  const digits = text.trim().replace(/[０-９]/g, digit => String.fromCharCode(digit.charCodeAt(0) - 0xfee0));
  const project = Number(digits);
  return /^[0-9]+$/.test(digits) && Number.isSafeInteger(project) && project > 0 ? project : null;
}

function mcsLink(box, data, reload) {
  const {patient, mcs, candidates} = data;
  const actions = recordActions("MCS の対応付け", reload);
  const pins = () => ({patient: patient.patient_id, expected_history: data.history[0]?.link_id || 0,
    expected_patient_version: patient.version});
  const shared = mcs.kind === "facility_group";
  box.replaceChildren();
  if (mcs.out_of_scope) {
    box.append(el("p", "対応付けたMCSの部屋は閲覧範囲外です。", "hc-quiet"));
    return;
  }
  if (mcs.project_id || mcs.on_hold) {
    const label = roomName(mcs);
    const ids = mcs.decision_projects || channelIds(mcs);
    if (mcs.project_id) box.append(el("p", `${label}（${mcsIds(mcs)}）${shared ? `を${groupLabel(mcs.residents)}として` : "と"}対応付けています。`));
    if (mcs.on_hold) {
      box.append(el("p", mcs.project_id ? "もう一方の部屋は患者を確認できないため、連携を保留しています。" :
        "MCSでこの患者の部屋を確認できないため、連携を保留しています。", "hc-quiet"));
    } else if (ids.length === 2) box.append(el("p", `医療者側（${ids[0]}）と患者側（${ids[1]}）の投稿をまとめて表示します。`, "hc-quiet"));
    if (shared) box.append(el("p", "ほかの入居者の投稿も、この患者のタイムラインに含まれます。", "hc-quiet"));
    if (mcs.patient_name) actions.controls.append(el("button", "MCS のタイムラインを開く", "button",
      {type: "button", onclick: () => openPatientRoom(patient.patient_id, mcs).catch(fail)}));
    if (mcs.restricted) {
      box.append(el("p", "この閲覧範囲では対応付けを変更できません。", "hc-quiet"), actions.box);
      return;
    }
    if (mcs.confirm_revision && !mcs.on_hold && !shared) {
      box.append(el("p", "在宅協力の案件に投稿を反映するには、患者名とMCS IDを確認してください。", "hc-quiet"));
      const verify = el("button", "対応付けを確認", "button", {type: "button"});
      verify.onclick = () => actions.submit({
        op: "link", body: {...pins(), project: mcs.project_id, confirm_current: true, expected_room: mcs.confirm_revision},
        review: {title: "在宅協力に使うMCSの部屋を確認", fields: [patientRef(patient), ["MCS ID", ids.join(" / ")],
          ["部屋名", label], ["対象", ids.length === 2 ? "医療者側と患者側の両方" : "個人の部屋"]],
          description: "次の定期処理から、確認した部屋の定型投稿をこの患者の在宅協力の記録や案件に反映します。患者未確定の投稿も対象です。",
          accept: "この患者の部屋と確認"},
        saved: "在宅協力に使うMCSの部屋を確認しました。",
      });
      actions.controls.append(verify);
    }
    const undo = el("button", "対応付けを解除", "text-button", {type: "button"});
    undo.onclick = () => actions.submit({
      op: "unlink", body: {...pins(), project: mcs.project_id || ids[0], expected_projects: ids},
      review: {title: "MCS の対応付けを解除", fields: [patientRef(patient), ["MCS ID", ids.join(" / ")],
        ["部屋名", label], ["種類", shared ? groupLabel(mcs.residents) : "個人の部屋"]],
        description: (shared ? "ほかの入居者の対応付けは残ります。" :
          ids.length === 2 ? "医療者側と患者側の両方の対応付けを解除します。" : "") + "患者情報や投稿は消えません。",
        accept: "対応付けを解除"},
      saved: "MCS の対応付けを解除しました。",
    });
    actions.controls.append(undo);
    box.append(actions.box);
    return;
  }
  box.append(el("p", "まだ対応付けていません。名前とIDを確認して、MCS の部屋を選んでください。", "hc-quiet"));
  const manual = el("form", null, "relationship-form");
  const fieldBox = field(["project", "MCS の部屋ID", "text"], "", "link");
  const input = fieldBox.querySelector("input");
  input.inputMode = "numeric"; input.maxLength = 20;
  const submit = el("button", "部屋を確認", "button", {type: "submit"});
  const problems = formProblems(manual);
  manual.append(problems.summary, fieldBox, submit);
  const clear = guardForm(manual, "MCS の部屋ID");
  bindEditorDraft(manual, ["patientRoom", patient.patient_id, patient.version, data.history[0]?.link_id || 0]);
  const propose = project => actions.submit(async () => {
    let room;
    try {
      room = await api("hc/linked", {project, preview: 1});
    } catch (error) {
      if (error.code === "project_not_allowed") return {notice: "閲覧できる部屋にこのIDが見つかりません。MCS の部屋IDと閲覧範囲を確認してください。"};
      throw error;
    }
    const group = room.kind === "facility_group";
    if (!group && room.in_use) return {notice: "この個人の部屋は、すでに別の患者と対応付けられています。別のIDを確認してください。"};
    if (!room.revision || !room.kind) return {notice: "部屋の最新情報を確認できません。画面を更新してください。", stale: true};
    const matched = candidates.some(row => channelIds(row).includes(project) && row.patient_name === room.patient_name);
    const ids = room.project_ids || [project];
    return {
      op: "link", body: {...pins(), project, expected_room: room.revision},
      review: {title: group ? "施設グループと対応付ける" : "MCS の部屋を確認",
        fields: [patientRef(patient), ["MCS ID", ids.join(" / ")], ["部屋名", room.patient_name || "名称未登録"],
          ["種類", group ? "施設グループ" : ids.length === 2 ? "医療者側と患者側の両方" : "個人の部屋"]],
        description: group ? "この MCS の部屋は施設グループです。複数の入居者で同じ部屋を共有し、ほかの入居者の投稿もこの患者の画面に表示されます。" :
          (matched ? "同姓同名に注意して、" : "名前からは一致を確認できません。") + "この患者の部屋であることを確認してください。",
        accept: group ? "グループと対応付ける" : "対応付ける"},
      saved: "MCS の部屋と対応付けました。", clearDraft: clear,
    };
  });
  for (const candidate of candidates) {
    const pick = el("button", `${roomName(candidate)}（${mcsIds(candidate)}）を確認`, "button room-candidate", {type: "button"});
    pick.onclick = () => propose(candidate.project_id);
    actions.controls.append(pick);
  }
  manual.onsubmit = event => {
    event.preventDefault();
    const project = roomNumber(input.value);
    if (project) {problems.clear(); return propose(project);}
    problems.show([{input, text: "MCS の部屋IDを数字で入力してください。"}]);
  };
  input.oninput = () => {actions.message.textContent = "";};
  actions.controls.append(manual); box.append(actions.box);
}

function teamMemberLabel(member) {
  const person = hc.staff.find(row => row.staff_id === member.staff_id);
  if (person && person.name === member.staff_name) return staffOptionLabel(person);
  return member.staff_id ? `${member.staff_name}（職員ID ${member.staff_id}）` : member.staff_name;
}

function careTeam(box, {patient, team}, reload) {
  const actions = recordActions("ケアチームの担当変更", reload, refreshAssignments);
  const list = el("div", null, "hc-team");
  for (const member of team) {
    const name = teamMemberLabel(member);
    const row = el("div", null, "hc-team-row", el("div", null, "", el("span", roleLabel(member.role), "hc-quiet"), el("b", name)));
    if (Object.hasOwn(hc.meta.roles, member.role)) {
      const end = el("button", "担当を外す", "text-button", {type: "button", "aria-label": `${name}の担当を外す`});
      end.onclick = () => actions.submit({
        op: "team.end", body: {assignment: member.assignment_id},
        review: {title: "ケアチームの担当を外す", fields: [patientRef(patient), ["役割", roleLabel(member.role)], ["担当を外す職員", name]],
          description: "この患者の担当から外します。過去の担当履歴と登録済みの訪問予定は残ります。", accept: "担当を外す"},
        saved: "この患者の担当を外しました。",
      });
      row.append(end);
    } else row.append(el("span", "現在はこの役割を変更できません。", "hc-quiet"));
    list.append(row);
  }
  if (!team.length) list.append(el("p", "担当者はまだ登録されていません。", "hc-quiet"));
  box.replaceChildren(actions.box); actions.controls.append(list);
  const roles = Object.entries(hc.meta.roles);
  if (!roles.length) return;
  const form = el("form", null, "relationship-form");
  const roleChoices = Object.fromEntries(roles.map(([code, spec]) => [code, spec.label]));
  const roleBox = field(["role", "担当の役割", "select", roleChoices], roles[0][0], "team");
  const personBox = field(["staff", "担当にする職員（必須）", "select", {}], "", "team");
  const role = roleBox.querySelector("select"), person = personBox.querySelector("select");
  const send = el("button", "担当を確認", "button", {type: "submit"});
  const note = el("p", null, "hc-quiet", {role: "status"});
  const holders = () => team.filter(member => member.role === role.value);
  const handover = () => hc.meta.roles[role.value].single && holders().length > 0;
  const sync = () => {
    const needs = hc.meta.roles[role.value].requires;
    const qualified = hc.staff.filter(row => row.active && row.qualifications.some(code => needs.includes(code)));
    const available = qualified.filter(row => !holders().some(member => member.staff_id === row.staff_id));
    person.replaceChildren(el("option", "職員を選択", "", {value: ""}), ...available.map(row =>
      el("option", staffOptionLabel(row), "", {value: String(row.staff_id)})));
    person.value = "";
    person.disabled = !available.length;
    send.disabled = !available.length;
    send.textContent = handover() ? "交代内容を確認" : "担当を確認";
    const change = handover() ? "交代すると現在の担当を外します。" : "";
    note.textContent = available.length ? change : qualified.length ? "この役割を担当できる職員は全員登録済みです。" :
      "必要な資格を持つ在籍中の職員がいません。";
    note.hidden = !note.textContent;
  };
  role.setAttribute("data-draft-change", "");
  role.addEventListener("change", sync); sync(); person.required = true;
  form.append(roleBox, personBox, send, note); actions.controls.append(form);
  const clear = guardForm(form, "ケアチーム");
  bindEditorDraft(form, ["careTeam", patient.patient_id, patient.version, team.map(row => row.assignment_id)]);
  form.onsubmit = event => {
    event.preventDefault();
    if (!person.value || send.disabled) return;
    const next = Number(person.value), replace = handover();
    return actions.submit({
      op: "team.assign", body: {patient: patient.patient_id, role: role.value, staff: next,
        assignments: holders().map(member => member.assignment_id)},
      review: {title: replace ? "担当職員を交代" : "担当職員を追加",
        fields: [patientRef(patient), ["役割", roleLabel(role.value)], ["現在の担当", holders().map(teamMemberLabel).join("、") || "なし"],
          ["新しい担当", staffLabel(next)]],
        description: replace ? "現在の担当を外して引き継ぎます。登録済みの訪問予定の担当は変わりません。" : "この患者のケアチームに担当を追加します。",
        accept: replace ? "担当を交代" : "担当にする"},
      saved: replace ? "ケアチームの担当を交代しました。" : "ケアチームに担当を追加しました。", clearDraft: clear,
    });
  };
}
hcNav.mcsLink = (...args) => mcsLink(...args);
hcNav.relationshipSection = (...args) => relationshipSection(...args);
