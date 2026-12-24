"use strict";
// Stages are positions in this editor only. The visit stays planned until the reviewed write succeeds.
function visitRunButton(visit, reload, patient = null) {
  if (hc.readOnly || visit.status !== "planned" || visit.kind?.includes(".task.")) return null;
  const start = el("button", "訪問を始める", "button visit-run-start", {type: "button"});
  start.onclick = async () => {
    const previous = document.body.querySelector(".visit-run");
    if (previous) {
      await previous.closeRun();
      if (previous.isConnected || !start.isConnected) return;
    }
    const host = start.closest(".visit-wrap") || start.parentElement;
    const person = patient || ledgerPatient(visit.patient_id) || {};
    const actor = hc.actor, view = hc.view;
    const root = el("section", null, "visit-run", {"aria-label": "訪問の実施"});
    const current = () => root.isConnected && hc.view === view && actor === hc.actor;
    const close = () => leaveEditors(root, () => {
      root.remove(); voice.giveBack(); start.hidden = false; start.focus();
      if (row.version !== visit.version) return reload();
    }, {current: () => root.isConnected}).catch(fail);
    root.closeRun = close;
    const row = {...visit, patient_name: visit.patient_name || person.name};
    const place = row.manual_destination ? "訪問先は個別に確認" :
      row.current_residency?.label || [row.address || person.address, row.residence || person.residence].filter(Boolean).join(" ");
    const details = el("details", null, "hc-details", el("summary", "訪問先・連絡先・注意事項"));
    for (const text of [place, person.phone || row.phone, row.caution_note || person.caution_note])
      if (text) details.append(el("p", text));
    const head = el("header", null, "visit-run-head",
      el("strong", [row.patient_name, person.birth_date || row.birth_date, `患者ID ${row.patient_id}`].filter(Boolean).join(" ・ ")),
      el("div", `${visitWhen(row)} ・ ${kindLabel(row.kind)} ・ 予定`),
      el("button", "閉じる", "text-button", {type: "button", onclick: close}));
    if (details.children.length > 1) head.append(details);
    const body = el("div", null, "visit-run-body");
    const foot = el("div", null, "visit-run-foot");
    root.append(head, body, foot);
    // The recording and the statements stay at the top of every stage, before anything is written down.
    const voice = visitVoiceBorrow(host, row, {patient_id: row.patient_id, ...person});
    body.append(voice.node);
    start.hidden = true;
    host.prepend(root);
    const stages = ["準備", "現地", "後工程"].map((label, i) => {
      const heading = el("h3", `${i+1} / 3　${label}`, "", {tabIndex: -1});
      const section = el("div", null, "visit-run-stage", heading);
      body.append(section);
      return {section, heading, label};
    });
    const modules = hc.meta.modules.map(m => hc.modules[m.name]?.visitRun).filter(Boolean);
    const handovers = hc.meta.visit_purposes ? el("div") : null;
    const status = el("div", null, "record-result", {role: "status"});
    const show = index => {
      const {section, heading} = stages[index];
      stages.forEach(stage => {stage.section.hidden = stage.section !== section;});
      if (!section.dataset.ready) {
        section.dataset.ready = "true";
        if (!index) {
          if (handovers) section.append(el("h4", "訪問の目的"), el("p", visitPurposeText(row)), handovers);
          for (const text of [place, person.phone || row.phone, row.caution_note || person.caution_note, row.note])
            if (text) section.append(el("p", text));
          const allergy = allergyNotice(row.allergies || person.allergies, "visit-caution", "visit-line");
          if (allergy) section.append(allergy);
        }
        if (index === 1 && hc.meta.visit_purposes)
          section.append(el("h4", "今日確かめること"), visitRunCarryovers(row, current));
        const slot = ["prepare", "onsite", "followup"][index];
        for (const module of modules) {
          const part = module[slot]?.(row, current, reload);
          if (part) section.append(part);
        }
        if (index === 2) {
          const tasks = visitWork()?.control(row, () => leaveEditors(root, reload), saved => {
            if (!current() || saved.visit_id !== row.visit_id || !(saved.version > row.version)) return;
            // A verified task-only write advances the visit version without changing its clinical fields.
            row.version = saved.version;
            row.visit_tasks = saved.visit_tasks;
            const onsite = stages[1];
            if (!hasEditors(onsite.section)) {
              onsite.section.replaceChildren(onsite.heading);
              delete onsite.section.dataset.ready;
              if (!onsite.section.hidden) show(1);
            }
          });
          if (tasks) section.append(tasks);
          section.append(visitRunCompletion(row, root, reload));
        }
      }
      // Returning from the site may have closed a handover.
      if (!index && handovers) handovers.replaceChildren(visitRunCarryovers(row, current, true));
      section.revealField = () => show(index);
      foot.replaceChildren(status);
      status.textContent = "";
      if (index) foot.append(el("button", "戻る", "button", {type: "button", onclick: () => show(index-1)}));
      if (index < 2) foot.append(el("button", stages[index+1].label + "へ", "button button-primary", {
        type: "button", onclick: () => {
          if (hasEditors(section) || section.querySelector('[aria-busy="true"]')) {
            status.textContent = "保存できていません。入力した内容を先に保存してください。";
            return;
          }
          show(index+1);
        }}));
      body.scrollTop = 0;
      heading.focus();
    };
    show(0);
    root.scrollIntoView({block: "nearest"});
  };
  return start;
}

function visitRunCompletion(row, root, reload) {
  const title = "実施として記録";
  const form = el("form", null, "hc-form", {noValidate: true});
  const actions = recordActions(title, () => leaveEditors(root, reload));
  const issues = formProblems(form);
  const input = key => form.querySelector(`[name="${key}"]`);
  const staffSpec = ["staff_id", "実施した職員（必須）", "staff"];
  const staff = field(staffSpec, row.staff_id, "run");
  const times = visitActualGroup(VISIT_ACTUAL_SPEC.map(item => field(item, null, "run")));
  const submit = el("button", title, "button button-primary", {type: "submit"});
  actions.controls.append(staff, times, submit);
  form.append(issues.summary, actions.box);
  const allowed = () => canChangeDoneVisit(row.kind);
  const area = el("div", null, "", restrictToActor(form, allowed),
    restrictToActor(el("p", "実施の記録には、この訪問の種類に必要な資格が要ります。", "state-note"), () => !allowed()));
  const reset = guardForm(form, title, dirty => {
    actions.message.textContent = dirty ? "保存できていません。" : "";
  });
  form.onsubmit = event => {
    event.preventDefault();
    if (!allowed() || actions.controls.disabled) return;
    const actual = visitActualRead(form), staffId = Number(input("staff_id").value);
    const needed = hc.meta.done_requires?.[row.kind];
    const person = hc.staff.find(item => item.staff_id === staffId);
    const problems = [];
    if (!person || needed?.length && !person.qualifications?.some(code => needed.includes(code)))
      problems.push({input: input("staff_id"), text: person ? "この訪問に必要な資格を持つ職員を選んでください。" : "実施した職員を選んでください。"});
    for (const key of visitActualProblems(actual, form))
      problems.push({input: input(key), text: visitActualIssue(key, actual, input(key))});
    if (issues.show(problems)) return;
    if (editingControls(root).some(editor => editor !== form)) {
      actions.message.textContent = "ほかの入力を先に保存してください。"; return;
    }
    const values = {status: "done", staff_id: staffId, ...actual};
    const changedRound = row.round_id && staffId !== row.staff_id;
    const version = row.version;
    return actions.submit(async () => {
      const notice = await visitWork()?.review(row.patient_id, {...row, ...values}, row.visit_tasks);
      return {op: "visit.update", body: {id: row.visit_id, expected_version: version, values},
        review: {title: "訪問を実施として記録しますか？", accept: title, controls: notice ? [notice] : [],
          fields: [["患者", `${row.patient_name || ""}（患者ID ${row.patient_id}）`], ["訪問", visitWhen(row)],
            ["種類", kindLabel(row.kind)], ["実施した職員", staffLabel(staffId)], ["実際の時刻", visitActualText(actual) || "未入力"]],
          description: changedRound ? "担当が変わるため、施設の巡回から外れます。" : "訪問記録の下書きは確定しません。"},
        failure: error => {
          if (error.code === "invalid_fields") issues.show(recordProblems(form, [staffSpec, ...VISIT_ACTUAL_SPEC], error));
          return `保存できていません。${error.message}`;
        },
        verify: ({record}) => record?.visit_id === row.visit_id && record.patient_id === row.patient_id &&
          record.version > version && Object.keys(values).every(key => record[key] === values[key]),
        clearDraft: reset.captureSubmitted(), saved: "訪問を実施として記録しました。"};
    });
  };
  return area;
}

// A checked handover is its own write. It must never ride a draft save or dirty the clinical form.
function visitRunCarryovers(visit, current, preview = false) {
  const box = el("div", null, "visit-carryovers");
  const status = el("p", "", "hc-quiet", {role: "status", tabIndex: -1});
  const load = async () => {
    box.replaceChildren(status);
    status.textContent = "申し送りを読み込んでいます…";
    try {
      const {items} = await api("hc/visit-carryovers", {patient: visit.patient_id});
      if (!current() || !box.isConnected) return;
      if (items.some(item => item.patient_id !== visit.patient_id)) throw new Error();
      const open = items.filter(item => item.state === "open" && item.from_visit_id !== visit.visit_id &&
        item.from_visit_date < visit.visit_date);
      if (preview) {
        box.replaceChildren();
        if (open.length) box.append(el("h4", "前回からの申し送り"),
          ...open.map(item => el("p", item.from_visit_date + "　" + item.body)));
        return;
      }
      status.textContent = open.length ? "申し送りに印を付けると、その場で「確かめた」と記録します。" : "前回までの未確認の申し送りはありません。";
      for (const item of open) {
        const input = el("input", null, "", {type: "checkbox", checked: false});
        const label = el("label", null, "hc-check", input, el("span", item.from_visit_date + "　" + item.body));
        input.onchange = async () => {
          if (!input.checked || input.disabled || !current() || !label.isConnected) return;
          input.disabled = true;
          label.setAttribute("aria-busy", "true");
          try {
            await hcPost("visit_carryover.mark", {carryover: item.carryover_id, action: "checked",
              expected_version: item.carried + 1, visit: visit.visit_id, expected_visit_version: visit.version},
              {quiet: true, verify: data => data.mark?.carryover_id === item.carryover_id &&
                data.mark.visit_id === visit.visit_id && data.mark.action === "checked"});
            if (!current() || !label.isConnected) return;
            label.remove();
            status.textContent = "申し送りを「確かめた」と記録しました。";
            status.focus();
          } catch (error) {
            if (!current() || !label.isConnected) return;
            input.checked = false;
            if (["outcome_unknown", "version_conflict"].includes(error.code)) {
              status.textContent = "保存結果を確認できません。申し送りを読み直してください。";
              status.append(el("button", "申し送りを読み直す", "text-button", {type: "button", onclick: load}));
            } else {
              input.disabled = false;
              status.textContent = "申し送りを保存できていません。" + error.message;
            }
          } finally {label.removeAttribute("aria-busy");}
        };
        box.append(label);
      }
    } catch (error) {
      if (current() && box.isConnected) box.replaceChildren(readProblem("申し送りを読み込めませんでした。", error, load));
    }
  };
  load();
  return box;
}
