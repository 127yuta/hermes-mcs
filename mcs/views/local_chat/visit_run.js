"use strict";
// A closed preparation panel costs no read. Only reuse a result for this visit and snapshot.
function visitPreparationPosts(patientId, patient, active) {
  const currentProject = () => (patient || ledgerPatient(patientId))?.project_id ||
    ledgerPatients().find(item => item.patient_id === patientId)?.project_id;
  const project = currentProject();
  if (!project || !scopeAllowsProject(project)) return null;
  const brief = el("div", null, "sheet-brief"), summary = el("summary", "対応・確認が要る投稿");
  const posts = el("details", null, "hc-details", summary, brief);
  let reading = false, unavailable = false, displayedGeneration = null;
  const sameRoom = () => currentProject() === project && scopeAllowsProject(project);
  const different = (id, expected) => Number.isSafeInteger(id) && id > 0 && id !== expected;
  const differentTarget = result => different(result?.patient_id, patientId) || different(result?.mcs?.project_id, project) ||
    (result?.patient_id === patientId && result.mcs?.project_id === project && result.data &&
      !sheetBriefMatches(result, patientId, result.mcs));
  const validBrief = result => {
    const link = result?.mcs, data = result?.data, generation = result?.snapshot?.generation_id;
    return result?.patient_id === patientId && link?.project_id === project && ["patient_room", "facility_group"].includes(link.kind) &&
      data && Object.hasOwn(link, "since") && link.since === data.since &&
      typeof generation === "string" && generation.trim() && data.snapshot?.generation_id === generation &&
      Array.isArray(data.sections) && data.sections.some(item => ["replies", "signals"].includes(item?.key)) &&
      data.sections.every(item => item?.key && validSheetBriefPanel(item));
  };
  const targetChanged = new Error("投稿の対象が変わりました。");
  const checkSnapshot = result => {
    if (!active() || !sameRoom() || differentTarget(result)) throw targetChanged;
    if (!validBrief(result)) throw new Error("投稿の対象と更新時点を確認できませんでした。");
  };
  const update = reason => brief.replaceChildren(readProblem(
    reason + "画面上部の「更新」（丸い矢印）を押し、訪問を開き直してください。"));
  const reopen = () => {
    unavailable = true;
    update("投稿の対象を確認できません。");
  };
  const problem = () => {
    const notice = readProblem("投稿を確認できませんでした。");
    // A retained busy button would block departure as an unsaved edit. Replace it synchronously.
    const retry = el("button", "投稿だけ読み直す", "text-button", {type: "button", onclick: () => {
      if (document.activeElement === retry) summary.focus({preventScroll: true});
      return load();
    }});
    notice.append(retry);
    return notice;
  };
  // A held Enter key can follow focus from the retry button to the disclosure.
  summary.onkeydown = event => {if (event.repeat && event.key === "Enter") event.preventDefault();};
  const load = async () => {
    if (!posts.open || !active() || reading || unavailable) return;
    if (!sameRoom()) return reopen();
    const requested = state.generation;
    if (requested && displayedGeneration === requested) return;
    displayedGeneration = null;
    reading = true;
    brief.replaceChildren(el("p", "投稿を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const result = await readSheetBrief(patientId, project, {checkSnapshot, onError: error => ({
        denied: error === targetChanged || patientScopeDenied(error),
        changed: error?.code === "cursor_scope_or_generation_changed" && error.status == null
      })});
      if (!active()) return;
      const link = result?.mcs, data = result?.data, generation = result?.snapshot?.generation_id;
      if (!sameRoom() || result?.denied || differentTarget(result)) return reopen();
      // A late reply from an older screen can be retried locally once the newer generation is in use.
      if (result?.changed && requested && requested === state.generation) {
        displayedGeneration = requested;
        return update("表示内容が変わりました。");
      }
      if (generation !== state.generation || !validBrief(result)) {
        brief.replaceChildren(problem()); return;
      }
      const sections = data.sections.filter(item => ["replies", "signals"].includes(item.key));
      const current = () => active() && sameRoom() && generation === state.generation;
      const shown = await sheetBrief(brief, link, current, patientId, {project, result: {...result, data: {...data, sections}}, problem});
      if (!active()) return;
      if (!sameRoom()) return reopen();
      if (!current()) {brief.replaceChildren(problem()); return;}
      if (!shown) return;
      displayedGeneration = generation;
      if (link.kind === "facility_group") brief.prepend(el("p", "施設で共有する部屋です。ほかの入居者の投稿も含まれます。", "state-note"));
    } catch {
      if (active()) brief.replaceChildren(problem());
    } finally {reading = false;}
  };
  posts.ontoggle = load;
  return posts;
}

// Stages are positions in this editor only. The visit stays planned until the reviewed write succeeds.
function visitRunButton(visit, reload, patient = null) {
  if (!canWriteNonclinical() || visit.status !== "planned" || visit.kind?.includes(".task.")) return null;
  const reviewCurrent = visit.member_review ? careScopeGuard() : null;
  const start = el("button", "訪問を始める", "button visit-run-start", {type: "button"});
  start.onclick = async () => {
    const previous = document.body.querySelector(".visit-run");
    if (previous) {
      await previous.closeRun();
      if (previous.isConnected || !start.isConnected) return;
    }
    const host = start.closest(".visit-wrap") || start.parentElement;
    const person = patient || ledgerPatient(visit.patient_id) || {};
    const valid = careScopeGuard(), view = hc.view, patientId = hc.patient;
    const row = {...visit, patient_name: visit.patient_name || person.name};
    const root = el("section", null, "visit-run", {"aria-label": "訪問の実施"});
    root.dataset.keepSnapshot = "1";
    const sameVisit = () => hc.view === view && valid() && patientId === hc.patient &&
      visit.visit_id === row.visit_id && visit.patient_id === row.patient_id;
    const current = () => root.isConnected && sameVisit();
    let completing = false, needsReadBack = false;
    const readBack = async () => {
      if (!start.isConnected) return;
      start.disabled = true;
      if (sameVisit()) await refreshAfterWrite(reload, false);
      if (!start.isConnected) return;
      start.disabled = !sameVisit();
      start.textContent = start.disabled ? "訪問予定を更新してください" : "訪問予定を読み直す";
    };
    const setCompleting = (pending, locked = false) => {
      completing = pending;
      needsReadBack = locked;
      // A confirmed early close detached the normal receipt. Read only after the write has settled.
      if (!pending && root.hidden) return readBack();
    };
    const close = () => leaveEditors(root, () => {
      // Stop before returning controls to a row that may still be open.
      root.hidden = true;
      if (typeof audioRecheck === "function") audioRecheck();
      root.remove(); voice.giveBack(); start.hidden = false;
      if (completing || needsReadBack) {
        start.disabled = true;
        start.textContent = "保存結果を確認中…";
        start.onclick = () => !start.disabled && readBack();
        return completing ? undefined : readBack();
      }
      start.focus();
      if (row.version !== visit.version) return reload();
    }, {current: () => root.isConnected}).catch(fail);
    root.closeRun = close;
    const place = row.manual_destination ? "訪問先は個別に確認" :
      row.current_residency?.label || [row.address || person.address, row.residence || person.residence].filter(Boolean).join(" ");
    const details = el("details", null, "hc-details", el("summary", "訪問先・連絡先・注意事項"));
    const contacts = [["訪問先", place], ["電話", person.phone || row.phone], ["注意事項", row.caution_note || person.caution_note]];
    if (contacts.some(([, value]) => value)) details.append(kv(contacts));
    const headingText = `${visitWhen(row)} ・ ${kindLabel(row.kind)} ・ `;
    const state = el("div", headingText + "予定");
    const head = el("header", null, "visit-run-head",
      el("strong", [row.patient_name, person.birth_date || row.birth_date, `患者ID ${row.patient_id}`].filter(Boolean).join(" ・ ")),
      state,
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
    const modules = hc.meta.modules.map(m => hc.modules[m.name]?.visitRun).filter(Boolean);
    const status = el("div", "訪問を読み込んでいます…", "record-result", {role: "status"});
    foot.append(status);
    let expired = false;
    const stop = text => {
      expired = true;
      for (const part of body.querySelectorAll(".visit-run-stage")) part.inert = true;
      foot.replaceChildren(status);
      status.textContent = text + " 訪問予定を読み直して開き直してください。";
    };
    root.classList.add("actor-restricted");
    root.refreshActor = () => {if (!current()) stop("操作者か表示範囲が変わりました。");};
    const active = () => !expired && current();
    let flow;
    try {
      for (const module of modules) {
        if (module.open) flow = await module.open(row, active, stop);
        if (!active()) return;
        if (flow) break;
      }
    } catch {
      if (active()) stop("訪問の進みを確認できませんでした。");
      return;
    }
    const steps = flow?.steps || [["prepare", "準備"], ["onsite", "現地"], ["followup", "後工程"]];
    const stages = steps.map(([slot, label], i) => {
      const heading = el("h3", `${i+1} / ${steps.length}　${label}`, "", {tabIndex: -1});
      const section = el("div", null, "visit-run-stage", heading);
      body.append(section);
      return {section, heading, label, slot};
    });
    const go = slot => show(stages.findIndex(stage => stage.slot === slot));
    const handovers = hc.meta.visit_purposes ? el("div") : null;

    const show = index => {
      if (!active() || flow?.saving() || body.querySelector('form[aria-busy="true"]')) return;
      const {section, heading, slot} = stages[index];
      stages.forEach(stage => {stage.section.hidden = stage.section !== section;});
      if (!section.dataset.ready) {
        section.dataset.ready = "true";
        if (!index) {
          if (handovers) section.append(el("h4", "訪問の目的"), el("p", visitPurposeText(row)), handovers);
          section.append(kv([...contacts, ["予定のメモ", row.note]]));
          const allergy = allergyNotice(row.allergies || person.allergies, "visit-caution", "visit-line");
          if (allergy) section.append(allergy);
          const review = reviewCurrent?.() && memberReviewLink(row.patient_id, row.member_review, active);
          if (review) section.append(review);
          const posts = visitPreparationPosts(row.patient_id, patient, active);
          if (posts) section.append(posts);
        }
        const part = flow?.stage(slot, go);
        if (part) section.append(part);
        if (slot === "onsite" && hc.meta.visit_purposes)
          section.append(el("h4", "今日確かめること"), visitRunCarryovers(row, active));
        for (const module of modules) {
          const part = module[slot]?.(row, active, reload, voice.node);
          if (part) section.append(part);
        }
        const last = flow?.after(slot);
        if (last) section.append(last);
        if (slot === "followup") {
          const tasks = visitWork()?.control(row, () => leaveEditors(root, reload), saved => {
            if (!active() || saved.visit_id !== row.visit_id || !(saved.version > row.version)) return;
            // A verified task-only write advances the visit version without changing its clinical fields.
            row.version = saved.version;
            row.visit_tasks = saved.visit_tasks;
            const onsite = stages.find(stage => stage.slot === "onsite");
            if (!hasEditors(onsite.section)) {
              onsite.section.replaceChildren(onsite.heading);
              delete onsite.section.dataset.ready;
              if (!onsite.section.hidden) go("onsite");
            }
          });
          if (tasks) section.append(tasks);
          const finished = ({record, run}) => {
            row.version = record.version;
            for (const other of stages) if (other.section !== section) other.section.remove();
            section.hidden = false;
            state.textContent = headingText + "実施済み";
            section.replaceChildren(heading, flow.completed(run));
            status.textContent = "訪問を実施として記録しました。";
            foot.replaceChildren(status);
            heading.focus();
          };
          section.append(visitRunCompletion(row, root, reload, flow, active, finished, setCompleting));
        }
      }
      // Returning from the site may have closed a handover.
      if (!index && handovers) handovers.replaceChildren(visitRunCarryovers(row, active, true));
      section.revealField = () => show(index);
      foot.replaceChildren(status);
      status.textContent = "";
      flow?.shown(slot, section);
      if (index) foot.append(el("button", "戻る", "button", {type: "button", onclick: () => show(index-1)}));
      if (index === 0 && flow?.depart()) {
        foot.append(el("button", "記録せずに次へ", "text-button", {type: "button", onclick: () => show(1)}));
      }
      if (index < stages.length-1) foot.append(el("button", flow?.next(slot) || stages[index+1].label + "へ", "button button-primary", {
        type: "button", onclick: () => {
          if (hasEditors(section) || section.querySelector('[aria-busy="true"]')) {
            status.textContent = "保存できていません。入力した内容を先に保存してください。";
            return;
          }
          if (!active()) return;
          if (!index && flow?.depart()) return flow.departNow(() => show(index+1));
          show(index+1);
        }}));
      body.scrollTop = 0;
      heading.focus();
    };
    go(flow?.initial || "prepare");
    root.scrollIntoView({block: "nearest"});
  };
  return start;
}

function visitRunCompletion(row, root, reload, flow, active, finished, setCompleting) {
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
  flow?.bindFinish(submit);
  form.append(issues.summary, actions.box);
  const allowed = () => canChangeDoneVisit(row.kind);
  const unavailable = canConfirmClinical() ? "実施の記録には、この訪問の種類に必要な資格が要ります。" :
    "この訪問を実施として記録するには、必要な資格を持つ職員が常駐モードでログインしてください。";
  const area = el("div", null, "", restrictToActor(form, allowed),
    restrictToActor(el("p", unavailable, "state-note"), () => !allowed()));
  const reset = guardForm(form, title, dirty => {
    actions.message.textContent = dirty ? "保存できていません。" : "";
  });
  form.onsubmit = event => {
    event.preventDefault();
    if (!active() || !allowed() || actions.controls.disabled) return;
    if (flow?.incomplete()) {
      actions.message.textContent = "足りない記録を確かめてください。";
      flow.focusMissing();
      return;
    }
    const actual = visitActualRead(form), staffId = Number(input("staff_id").value);
    const needed = hc.meta.done_requires?.[row.kind];
    const person = hc.staff.find(item => item.staff_id === staffId);
    const problems = [];
    if (!person || needed?.length && !person.qualifications?.some(code => needed.includes(code)))
      problems.push({input: input("staff_id"), text: person ? "この訪問に必要な資格を持つ職員を選んでください。" : "実施した職員を選んでください。"});
    for (const key of visitActualProblems(actual, form))
      problems.push({input: input(key), text: visitActualIssue(key, actual, input(key))});
    if (issues.show(problems)) return;
    if (root.querySelector('[aria-busy="true"]') || editingControls(root).some(editor => editor !== form)) {
      actions.message.textContent = "ほかの入力を先に保存してください。"; return;
    }
    const values = {status: "done", staff_id: staffId, ...actual};
    const changedRound = row.round_id && staffId !== row.staff_id;
    const version = row.version;
    let sent = false;
    return actions.submit(async () => {
      const notice = await visitWork()?.review(row.patient_id, {...row, ...values}, row.visit_tasks);
      const finish = flow?.finish(values);
      const clearDraft = reset.captureSubmitted();
      return {op: finish?.op || "visit.update",
        body: () => {
          // recordActions calls this only after approval, with aria-busy already set.
          sent = true;
          trackEditor(form, true, title);
          setCompleting(true);
          return finish?.body || {id: row.visit_id, expected_version: version, values};
        },
        review: {title: "訪問を実施として記録しますか？", accept: title, controls: notice ? [notice] : [],
          fields: [["患者", `${row.patient_name || ""}（患者ID ${row.patient_id}）`], ["訪問", visitWhen(row)],
            ["種類", kindLabel(row.kind)], ["実施した職員", staffLabel(staffId)], ["実際の時刻", visitActualText(actual) || "未入力"]],
          description: changedRound ? "担当が変わるため、施設の巡回から外れます。" : "訪問記録の下書きは確定しません。"},
        failure: error => {
          if (error.code === "invalid_fields" && !flow?.missing(error.fields)) issues.show(recordProblems(form, [staffSpec, ...VISIT_ACTUAL_SPEC], error));
          return `保存できていません。${error.message}`;
        },
        verify: ({record, run}) => (!finish || finish.verify(run, record)) && record?.visit_id === row.visit_id && record.patient_id === row.patient_id &&
          record.version > version && Object.keys(values).every(key => record[key] === values[key]),
        onResult: finish ? data => {clearDraft(); finished(data);} : null,
        clearDraft, saved: "訪問を実施として記録しました。"};
    }, {guard: () => active() && allowed() && version === row.version && !flow?.incomplete()}).finally(() => {
      if (!sent) return;
      if (form.dataset.unsaved !== "true") trackEditor(form, false);
      // The shared action keeps the controls locked on an unknown outcome or a stale version.
      return setCompleting(false, actions.controls.disabled);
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
