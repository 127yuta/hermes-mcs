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
    const retry = el("button", "投稿だけ更新する", "text-button", {type: "button", onclick: () => {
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

function visitAccessLost(error) {
  return patientScopeDenied(error) || ["actor_mismatch", "auth_required", "session_expired"].includes(error?.code);
}

// A visit has three parts for every profession: before leaving, at the patient's, and after.
const VISIT_RUN_STEPS = [["prepare", "行く前"], ["onsite", "訪問中"], ["followup", "終えたら"]];

// Only adjacent steps are reachable. Switching tabs is navigation, never a recorded departure.
// Use the foot's handlers so pending saves and unsaved fields block the same transitions.
function visitRunSteps(steps, stages, body, foot) {
  let index, actions;
  const strip = tabs(steps, steps[0][0], slot => {
    if (!strip.isConnected) return;
    const target = stages.findIndex(stage => stage.slot === slot);
    return actions[target - index]?.();
  }, {label: "訪問の工程"});
  strip.classList.add("visit-run-steps");
  stages.forEach(({section, heading, slot}, i) => {
    const tab = strip.children[i];
    section.id = "visit-run-" + slot;
    tab.id = section.id + "-tab";
    tab.setAttribute("aria-controls", section.id);
    section.setAttribute("role", "tabpanel");
    section.setAttribute("aria-labelledby", tab.id);
    heading.classList.add("sr-only");
  });
  body.prepend(strip);
  const lock = pending => {
    [...strip.children].forEach((tab, i) => {
      tab.setAttribute("aria-disabled", String(i !== index && (pending || !actions[i - index])));
    });
    for (const button of foot.querySelectorAll("button")) button.disabled = pending;
  };
  return {
    strip, lock,
    show(selected, back, next, skipping) {
      index = selected;
      actions = {"-1": back, 1: next};
      lock(false);
      [...strip.children].forEach((tab, i) => {
        tab.tabIndex = i === index ? 0 : -1;
        tab.setAttribute("aria-selected", String(i === index));
        if (skipping && i === index + 1) tab.setAttribute("aria-label", stages[i].label + "（出発を記録せずに移動）");
        else tab.removeAttribute("aria-label");
      });
      return strip.contains(document.activeElement) ? strip.children[index] : stages[index].heading;
    },
    finish({section, heading}) {
      strip.remove();
      section.removeAttribute("role");
      section.removeAttribute("aria-labelledby");
      heading.classList.remove("sr-only");
    },
  };
}
// Multiple views of a single mounted visit. The full layout needs no additional navigation.
function visitRunPane(target, spec = null) {
  if (spec?.paneForTarget) return spec.paneForTarget(target);
  if (target?.closest(".visit-run-side")) return "events";
  return undefined;
}
function visitRunViews(section, resetPosition, proceed, spec) {
  const views = spec?.panes || [];
  if (!views.length) return null;
  const group = el("div", null, "visit-run-views", {role: "group", "aria-label": "訪問中の表示"});
  const select = key => {
    section.dataset.visitPane = key;
    [...group.children].forEach((button, index) => button.setAttribute("aria-pressed", String(views[index][0] === key)));
  };
  for (const [key, label] of views) group.append(el("button", label, "tab", {
    type: "button", "aria-controls": section.id, onclick: () => key !== section.dataset.visitPane && proceed(() => {
      if (!group.isConnected) return;
      select(key);
      resetPosition();
    }),
  }));
  // Shrinking the desktop layout keeps the panel containing the field in focus.
  if (!section.selectPane) section.addEventListener("focusin", event => {
    const key = visitRunPane(event.target, spec);
    if (key && section.dataset.visitPane !== key) section.selectPane(key);
  });
  section.selectPane = select;
  // A link into another view follows the same guard as its button. The full layout shows every view, so nothing is left.
  section.showPaneOf = (target, move) => {
    const key = visitRunPane(target, spec);
    if (!key || key === section.dataset.visitPane || group.offsetParent === null) return move();
    return proceed(() => {
      if (!group.isConnected) return;
      select(key);
      return move();
    });
  };
  select(section.dataset.visitPane || spec.defaultPane || views[0][0]);
  return group;
}
// No editor or DOM node survives the trip to the post. The day board will verify the visit again.
function visitRunReturn(place, current) {
  const {date, next} = place.run;
  return restrictToActor(el("button", "訪問の実施へ戻る", "button", {type: "button",
    onclick: () => current() && setScreen("visits", {date, chatVisitTarget: {
      source: "run", date, next, current: place.valid, place,
    }})}), current);
}
// Stages are positions in this editor only. The visit stays planned until the reviewed write succeeds.
// ``recorded(record)`` redraws the row behind the editor once the visit is saved as done; the rows are read when it closes.
function visitRunButton(visit, reload, patient = null, recorded = null) {
  if (!canWriteNonclinical() || visit.status !== "planned" || visit.kind?.includes(".task.")) return null;
  const reviewCurrent = visit.member_review ? careScopeGuard() : null;
  const start = el("button", "訪問を始める", "button visit-run-start", {type: "button"});
  const open = async back => {
    const previous = document.body.querySelector(".visit-run");
    if (back && (previous || !start.isConnected || !back.valid() || back.patient !== visit.patient_id ||
        back.run.staff !== visit.staff_id || !matchDayVisit([visit], back.run.date, back.run.next))) return;
    let outdated = false;
    if (previous) {
      await previous.closeRun();
      if (previous.isConnected || !start.isConnected) return;
      outdated = previous.outdated;
    }
    const host = start.closest(".visit-wrap") || start.parentElement;
    const person = patient || ledgerPatient(visit.patient_id) || {};
    const valid = careScopeGuard(), view = hc.view, patientId = hc.patient;
    const row = {...visit, patient_name: visit.patient_name || person.name}, startVersion = row.version;
    // Chart visits take their version from the displayed patient. A schedule row carries its own snapshot.
    if (patient && patient.patient_id === row.patient_id) row.patient_version ??= patient.version;
    const root = el("section", null, "visit-run", {"aria-label": "訪問の実施"});
    root.dataset.keepSnapshot = "1";
    const sameVisit = () => hc.view === view && valid() && patientId === hc.patient &&
      visit.visit_id === row.visit_id && visit.patient_id === row.patient_id;
    const current = () => root.isConnected && sameVisit();
    let completing = false, needsReadBack = false, unchanged = false, completed = false, settling = null;
    root.outdated = outdated;
    const readBack = async (asked = false) => {
      if (!start.isConnected) return;
      start.disabled = true;
      // Reading now would remove a visit opened in the meantime. It reads the rows when it closes.
      const opened = document.body.querySelector(".visit-run");
      // A late reply is no reason to ask about discarding what is being typed elsewhere. The row's button reads then.
      const occupied = !asked && (hasEditors(document.body) || document.body.querySelector('dialog[open], [aria-modal="true"]'));
      if (opened) opened.outdated = true;
      else if (!occupied && sameVisit()) await refreshAfterWrite(() => reload(unchanged), false);
      if (!start.isConnected) return;
      start.disabled = !sameVisit();
      start.textContent = start.disabled ? "訪問予定を更新してください" :
        opened ? "開いている訪問を閉じてから更新する" : "訪問予定を更新する";
    };
    const setCompleting = (pending, locked = false) => {
      completing = pending;
      needsReadBack = locked;
      // A confirmed early close detached the normal receipt. Read only after the write has settled.
      if (!pending && root.hidden) return readBack();
      if (active() && !completed) navigation.lock(pending || locked);
    };
    const close = switching => leaveEditors(root, () => {
      // Stop before returning controls to a row that may still be open.
      root.hidden = true;
      settling?.disconnect();
      if (typeof audioRecheck === "function") audioRecheck();
      root.remove();
      if (retired) {
        start.hidden = false;
        start.textContent = "訪問予定を更新してください";
        return;
      }
      voice.giveBack();
      start.hidden = false;
      // Setting out or arriving changes the row's progress without a new version of the visit itself.
      root.outdated ||= Boolean(flow?.progressed());
      const sending = flow?.sending();
      if (sending) {
        completing = true;
        unchanged = row.version === startVersion;
        void sending.then(() => setCompleting(false));
      }
      if (completing || needsReadBack) {
        start.disabled = true;
        start.textContent = "保存結果を確認中…";
        start.onclick = () => !start.disabled && readBack(true);
        return completing ? undefined : readBack();
      }
      // Input kept elsewhere can hold the reading back. A visit that is done is then read again from here, not started again.
      if (completed) {
        start.textContent = "訪問予定を更新する";
        start.onclick = () => !start.disabled && readBack(true);
      }
      start.focus();
      if (row.version !== startVersion) return reload();
      // Reading again now would remove the visit that is being opened. It reads the rows when it closes.
      if (root.outdated && !switching) return reload(true);
    }, {current: () => root.isConnected}).catch(fail);
    root.closeRun = () => close(true);
    const place = row.manual_destination ? "訪問先は個別に確認" :
      row.current_residency?.label || [row.address || person.address, row.residence || person.residence].filter(Boolean).join(" ");
    const details = el("details", null, "hc-details", el("summary", "訪問先・連絡先・注意事項"));
    const contacts = [["訪問先", place], ["電話", person.phone || row.phone], ["注意事項", row.caution_note || person.caution_note]];
    if (contacts.some(([, value]) => value)) details.append(kv(contacts));
    const headingText = `${visitWhen(row)} ・ ${kindLabel(row.kind)} ・ `;
    const state = el("div", headingText + VISIT_STATUS[row.status]);
    const head = el("header", null, "visit-run-head",
      el("strong", [row.patient_name, person.birth_date || row.birth_date, `患者ID ${row.patient_id}`].filter(Boolean).join(" ・ ")),
      state,
      el("button", "閉じる", "text-button", {type: "button", onclick: () => close(false)}));
    if (details.children.length > 1) head.append(details);
    // Allergies and the caution stay in sight at every stage, not only while preparing.
    const allergy = allergyNotice(row.allergies || person.allergies, "visit-caution", "visit-line");
    const caution = row.caution_note || person.caution_note;
    if (allergy || caution) head.append(el("div", null, "visit-run-safety", {role: "note", "aria-label": "アレルギーと注意事項"},
      allergy, caution && el("p", "注意事項　" + caution, "visit-caution")));
    if (!row.manual_destination) head.append(visitTagLine(row, current));
    const body = el("div", null, "visit-run-body");
    const foot = el("div", null, "visit-run-foot");
    root.append(head, body, foot);
    // The recording and the statements stay at the top of every stage, before anything is written down.
    const voice = visitVoiceBorrow(host, row, {patient_id: row.patient_id, ...person});
    body.append(voice.node);
    start.hidden = true;
    host.prepend(root);
    const kindModule = hc.moduleForKind(row.kind);
    const owners = hc.visitModules(row.kind);
    const modules = owners.map(m => m.visitRun).filter(Boolean);
    const status = el("div", "訪問を読み込んでいます…", "record-result", {role: "status"});
    foot.append(status);
    let expired = false, retired = false;
    const stop = text => {
      expired = true;
      settling?.disconnect();
      body.querySelector(".visit-run-steps")?.remove();
      for (const part of body.querySelectorAll(".visit-run-stage")) part.inert = true;
      foot.replaceChildren(status);
      status.textContent = text + " 訪問予定を更新して開き直してください。";
    };
    root.classList.add("actor-restricted");
    root.expireVisit = () => {
      if (retired) return;
      retired = true;
      stop("操作者か表示範囲が変わりました。");
      for (const control of editingControls(root)) trackEditor(control, false);
      head.replaceChildren(head.querySelector("button"));
      body.replaceChildren();
      start.disabled = true;
    };
    root.refreshActor = root.refreshActorRead = () => {if (!current()) root.expireVisit();};
    const active = () => !expired && current();
    let flow;
    try {
      for (const module of modules) {
        if (module.open) flow = await module.open(row, active, text => {
          // The record no longer matches what this editor last read, so the row may not either.
          root.outdated = true;
          stop(text);
        });
        if (!active()) return;
        if (flow) break;
      }
    } catch (error) {
      if (active() && visitAccessLost(error)) root.expireVisit();
      else if (active()) stop("訪問の進みを確認できませんでした。");
      return;
    }
    const kindRun = flow?.panes || flow?.className ? flow : (kindModule?.visitRun || null);
    if (flow && kindRun?.className) root.classList.add(kindRun.className);
    const steps = flow?.steps || VISIT_RUN_STEPS;
    const stages = steps.map(([slot, label], i) => {
      const heading = el("h3", `${i+1} / ${steps.length}　${label}`, "", {tabIndex: -1});
      // At the patient's, what is looked at and what is written are separate groups: a wide screen puts them side by side.
      const section = el("div", null, slot === "onsite" ? "visit-run-stage visit-run-split" : "visit-run-stage", heading);
      body.append(section);
      return {section, heading, label, slot};
    });
    // Large text can move the scroll area from the fields to the whole visit.
    const resetPosition = () => {
      body.scrollTop = 0;
      if (root.scrollTop) {
        root.scrollTop = 0;
        root.scrollIntoView({block: "nearest"});
      }
    };
    const navigation = visitRunSteps(steps, stages, body, foot);
    const go = (slot, pane) => show(stages.findIndex(stage => stage.slot === slot), pane);
    let completion = null;
    const handovers = hc.meta.visit_purposes ? el("div") : null;
    const unsaved = "保存できていません。入力した内容を先に保存してください。";
    const held = section => hasEditors(section) || section.querySelector('[aria-busy="true"]');
    // The refusal to move on ends with the save it asked for.
    const clearWhenSaved = section => {
      settling?.disconnect();
      if (typeof MutationObserver === "undefined") return;
      const observer = settling = new MutationObserver(() => {
        if (held(section)) return;
        observer.disconnect();
        if (status.textContent === unsaved) status.textContent = "";
      });
      observer.observe(section, {childList: true, subtree: true, attributes: true, attributeFilter: ["aria-busy", "data-unsaved"]});
    };

    const canMove = () => active() && !completing && !needsReadBack && !completed &&
      !flow?.saving() && !body.querySelector('form[aria-busy="true"]');
    let onsitePanel = null;
    const show = (index, pane) => {
      if (!canMove()) return;
      // An interrupted visit has nothing to arrive at or finish until it sets out again.
      const interrupted = Boolean(flow?.interrupted?.());
      if (interrupted) index = 0;
      const {section, heading, slot} = stages[index];
      if (slot === "onsite" && pane) section.dataset.visitPane = pane;
      if (slot !== "followup") completion?.leave?.();
      stages.forEach(stage => {stage.section.hidden = stage.section !== section;});
      if (!section.dataset.ready) {
        section.dataset.ready = "true";
        if (!index) {
          if (handovers) section.append(el("h4", "訪問の目的"), el("p", visitPurposeText(row)), handovers);
          section.append(kv([...contacts, ["予定のメモ", row.note]]));
          const review = reviewCurrent?.() && memberReviewLink(row.patient_id, row.member_review, active);
          if (review) section.append(review);
          const posts = visitPreparationPosts(row.patient_id, patient, active);
          if (posts) section.append(posts);
          for (const mod of owners) {
            const handoff = (mod.visitRun?.handoff || mod.handoff)?.(person, row, active);
            if (handoff) section.append(handoff);
          }
          const project = person.project_id || ledgerPatients().find(item => item.patient_id === row.patient_id)?.project_id;
          const resumable = hc.mode === "visits" && Number.isSafeInteger(row.version) && row.version > 0 &&
            Number.isFinite(row.created_at);
          const run = resumable ? {back, target: () => ({
            date: row.visit_date, next: dayVisitRef(row), staff: row.staff_id, slot, button: visitRunReturn,
          })} : null;
          section.append(previsitCheck({patient_id: row.patient_id, name: row.patient_name}, row, project || undefined, active,
            "訪問前の確認", run));
        }
        const onsite = slot === "onsite";
        const side = onsite ? el("div", null, "visit-run-side") : section;
        const main = onsite ? el("div", null, "visit-run-main") : section;
        // Missing arrival or receipt details lead to their own field, even on the first visit to this stage.
        const part = flow?.stage(slot, target => go(target, "events"), move => proceed(move));
        if (part) side.append(part);
        if (onsite && hc.meta.visit_purposes) {
          onsitePanel = null;
          const previous = visitRunCarryovers(row, active);
          let hasChecks = false;
          for (const mod of owners) {
            const checks = (mod.visitRun?.onsiteChecks || mod.onsiteChecks)?.(
              {patient_id: row.patient_id, name: row.patient_name}, row, active, {handoff: true, fallback: previous});
            if (checks) {
              hasChecks = true;
              onsitePanel = onsitePanel || checks;
              side.append(checks);
            }
          }
          // The assigned clinician's panel reconciles this list itself.
          section.resumeCarryovers = hasChecks ? null : previous.resumeCarryovers;
          side.append(el("h4", "今日確かめること"), previous);
        }
        for (const module of modules) {
          const part = module[slot]?.(row, active, reload, voice.node);
          if (part) main.append(part);
        }
        const last = flow?.after(slot);
        if (onsite) {
          section.append(...[side, main, last && el("div", null, "visit-run-side", last)].filter(part => part?.children.length));
        } else if (last) section.append(last);
        if (slot === "followup") {
          const tasks = visitWork(row.kind)?.control?.(row, () => leaveEditors(root, reload), saved => {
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
            completed = true;
            navigation.finish(stages[index]);
            for (const other of stages) if (other.section !== section) other.section.remove();
            section.hidden = false;
            state.textContent = headingText + "実施済み";
            section.replaceChildren(heading, flow.completed(run), ...[visitRunNext(record, active)].filter(Boolean));
            status.textContent = "訪問を実施として記録しました。";
            foot.replaceChildren(status);
            recorded?.(record);
            heading.focus();
          };
          completion = visitRunCompletion(row, root, reload, flow, active, finished, setCompleting);
          section.append(completion);
        }
      } else if (slot === "onsite") {
        if (section.resumeCarryovers) section.resumeCarryovers();
        else section.querySelector(".onsite-checks")?.resumeChecks?.();
      }
      if (slot === "followup") completion?.arrived?.();
      // Returning from the site may have closed a handover.
      if (!index && handovers) handovers.replaceChildren(visitRunCarryovers(row, active, true));
      section.revealField = () => show(index, visitRunPane(editingControls(section)[0], kindRun));
      foot.replaceChildren(status);
      settling?.disconnect();
      status.textContent = "";
      flow?.shown(slot, section);
      const backStep = index ? () => show(index-1) : null;
      if (backStep) foot.append(el("button", "戻る", "button", {type: "button", onclick: backStep}));
      const proceed = move => settleDrafts(section, () => {
        if (!active() || section.hidden) return;
        if (held(section)) {
          // Showing the stage again also redraws the foot, so explain the reason after locating the field.
          focusChangedEditor(editingControls(section));
          status.textContent = unsaved;
          clearWhenSaved(section);
          return;
        }
        if (canMove()) return move();
      });
      if (slot === "onsite" && flow && kindRun?.panes?.length) {
        const views = visitRunViews(section, resetPosition, proceed, kindRun);
        if (views) foot.append(views);
      }
      const advance = recordDeparture => proceed(() => {
        if (recordDeparture && !index && flow?.depart()) return flow.departNow(() => show(index+1));
        show(index+1);
      });
      const skip = index === 0 && !interrupted && flow?.depart() ? () => advance(false) : null;
      if (skip) foot.append(el("button", "記録せずに次へ", "text-button", {type: "button", onclick: skip}));
      const onward = stages[index+1]?.slot === "followup" ? "訪問を終える" : stages[index+1]?.label + "へ";
      const forward = () => advance(true);
      if (index < stages.length-1) {
        // #1979 その場でしか確かめられない未解決の用件があれば、終了の手前に1行だけ知らせる。終了は止めない。
        if (slot === "onsite" && stages[index+1]?.slot === "followup" && onsitePanel?.onsitePending) {
          const reminder = el("button", "", "text-button visit-onsite-reminder", {type: "button", hidden: true});
          // With several questions left, name them instead of choosing the first one for the reader.
          const choices = el("div", null, "visit-onsite-choices", {role: "group", "aria-label": "現地で確かめる用件", hidden: true});
          choices.id = "visit-onsite-choices-" + visit.visit_id;
          const title = item => item.title || item.text || "用件";
          const open = key => {
            const move = () => onsitePanel.focusPending?.(key);
            return section.showPaneOf ? section.showPaneOf(onsitePanel, move) : move();
          };
          const expand = shown => {
            choices.hidden = !shown;
            reminder.setAttribute("aria-expanded", String(shown));
            reminder.setAttribute("aria-controls", choices.id);
          };
          let listed = "";
          const updateReminder = () => {
            if (!reminder.isConnected) {
              if (onsitePanel.notifyPending === updateReminder) onsitePanel.notifyPending = null;
              return;
            }
            const pending = onsitePanel.onsitePending() || [];
            const several = pending.length > 1;
            reminder.hidden = !pending.length;
            reminder.textContent = several ? `現地でしか確かめられない用件　${pending.length}件` :
              pending.length ? `現地で確かめる：${title(pending[0])}　1件` : "";
            reminder.onclick = several ? () => expand(choices.hidden) : () => open(pending[0]?.key);
            // An unchanged answer keeps the list, and the keyboard's place in it.
            const next = several ? JSON.stringify(pending.map(item => [item.key, title(item)])) : "";
            if (next === listed) return;
            listed = next;
            const focused = choices.contains(document.activeElement);
            choices.replaceChildren(...several ? pending.map(item => el("button", title(item), "text-button",
              {type: "button", onclick: () => open(item.key)})) : []);
            if (several) expand(!choices.hidden);
            else {
              choices.hidden = true;
              reminder.removeAttribute("aria-expanded");
              reminder.removeAttribute("aria-controls");
            }
            if (focused && !reminder.hidden) reminder.focus({preventScroll: true});
          };
          onsitePanel.notifyPending = updateReminder;
          foot.append(reminder, choices);
          updateReminder();
        }
        foot.append(el("button", flow?.next(slot) || onward, "button button-primary", {
          type: "button", onclick: forward}));
      }
      resetPosition();
      navigation.show(index, backStep, interrupted ? null : skip || forward, !!skip).focus({preventScroll: true});
    };
    go(back && steps.some(([slot]) => slot === back.run.slot) ? back.run.slot : flow?.initial || "prepare");
    root.scrollIntoView({block: "nearest"});
    // A narrow screen scrolls the document. A wide screen scrolls the visit list instead.
    if (globalThis.ResizeObserver && flow && kindRun?.className) {
      const strip = navigation.strip;
      const size = new ResizeObserver(() => {
        if (!root.isConnected || !strip.isConnected) {size.disconnect(); return;}
        body.style.setProperty("--visit-step-height", strip.offsetHeight + "px");
        if (active() && root.contains(document.activeElement)) root.scrollIntoView({block: "nearest"});
      });
      size.observe(root);
      size.observe(strip);
    }
  };
  start.onclick = () => open(null);
  start.resumeRun = open;
  return start;
}

// The same staff member's next visit of today, read again after the save. It leads to the row, never into that visit.
function visitRunNext(done, current) {
  const date = siteToday();
  if (done.visit_date !== date || !done.staff_id) return null;
  const box = el("div", null, "visit-run-options");
  const load = async () => {
    const inScope = careScopeGuard();
    box.replaceChildren(el("p", "次の訪問を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const data = await api("hc/schedule", scopeParams({date, view: "overview"}));
      if (!current() || !box.isConnected) return;
      const rows = scheduleDayRows(data?.visits, "visit", date);
      if (!rows) throw new Error();
      // The server lists the day by start time, with the untimed visits last.
      const left = scopedRows(rows, "patient").filter(visit => visit.status === "planned" &&
        visit.staff_id === done.staff_id && visit.visit_id !== done.visit_id);
      const next = left.find(visit => visit.start_time && visit.start_time >= (done.start_time || "")) ||
        left.find(visit => !visit.start_time) || left[0];
      if (!next) {
        box.replaceChildren(el("p", "表示中の範囲に、同じ担当の今日の訪問は残っていません。", "hc-quiet"));
        return;
      }
      const label = [next.start_time || "時刻未定", visitIdentity(next)].join("　");
      box.replaceChildren(el("h4", "次の訪問"), el("button", label, "button", {type: "button",
        "aria-label": "次の訪問　" + label + "　訪問予定で開く",
        onclick: () => setScreen("visits", {date, todayTarget: {source: "next", date, next: dayVisitRef(next), current: inScope}})}));
    } catch (error) {
      if (current() && box.isConnected) box.replaceChildren(readProblem("次の訪問を読み込めませんでした。", error, load));
    }
  };
  load();
  return box;
}

// Before completing: a contact that is not settled is recorded now, or the reason for going on is kept. Neither is a stop.
function visitRunContact(row, active) {
  const reasons = hc.meta.contact_skip_reasons;
  if (!row.contact?.ask_before_done || !reasons) return null;
  const reason = field(["contact_skip", "このまま実施する理由（必須）", "select", {"": "選択してください", ...reasons}], null, "run");
  reason.setAttribute("data-no-draft", "");
  const note = el("p", "訪問前の連絡の確定が記録されていません。", "state-note", {role: "status"});
  const box = el("div", null, "visit-run-contact", note);
  const add = visitContactAdder({visit: row}, {fixed: true, current: active, onSaved: saved => {
    Object.assign(row, {version: saved.version, time_confirmed: saved.time_confirmed, contact: saved.contact});
    if (saved.contact.ask_before_done) {
      note.textContent = "連絡を記録しました。訪問前の連絡の確定は記録されていません。";
      add.close(); add.button.focus();
      return;
    }
    reason.remove();
    box.replaceChildren(el("p", "訪問前の連絡を記録しました。", "hc-quiet", {role: "status", tabIndex: -1}));
    box.firstElementChild.focus();
  }});
  if (add) box.append(add.button, add.area);
  return {box, reason};
}

function visitRunCompletion(row, root, reload, flow, active, finished, setCompleting) {
  if (!canChange("core.visit", row.status, "done")) return el("p", "現在の訪問の状態からは、実施として記録できません。", "state-note");
  const title = "実施として記録";
  const form = el("form", null, "hc-form", {noValidate: true});
  const actions = recordActions(title, () => leaveEditors(root, reload));
  const issues = formProblems(form);
  const input = key => form.querySelector(`[name="${key}"]`);
  const staffSpec = ["staff_id", "実施した職員（必須）", "staff"];
  const staff = field(staffSpec, row.staff_id, "run");
  const times = visitActualGroup(VISIT_ACTUAL_SPEC.map(item => field(item, null, "run")));
  const fromArrival = el("p", "", "hc-quiet", {role: "status"});
  times.append(fromArrival);
  const submit = el("button", title, "button button-primary", {type: "submit"});
  const contact = visitRunContact(row, active);
  actions.controls.append(staff, times, ...(contact ? [contact.reason] : []), submit);
  flow?.bindFinish(submit);
  form.append(issues.summary, actions.box);
  const allowed = () => canChangeDoneVisit(row.kind);
  const unavailable = canConfirmClinical() ? "実施の記録には、この訪問の種類に必要な資格が要ります。" :
    "この訪問を実施として記録するには、必要な資格を持つ職員が常駐モードでログインしてください。";
  const area = el("div", null, "", contact?.box, restrictToActor(form, allowed),
    restrictToActor(el("p", unavailable, "state-note"), () => !allowed()));
  const reset = guardForm(form, title, dirty => {
    actions.message.textContent = dirty ? "保存できていません。" : "";
  });
  bindEditorDraft(form, ["visitComplete", row.patient_id, row.visit_id, row.version]);
  // A resumed visit has a new arrival. Replace only our suggestion, never a staff entry or a restored draft.
  const start = input("actual_start_time");
  let offered = "";
  start.addEventListener("input", () => {offered = null; fromArrival.textContent = "";});
  area.arrived = () => {
    const time = flow?.times?.().actual_start_time || "";
    if (time === offered || start.value !== offered || start.validity?.badInput || actions.controls.disabled ||
        !offered && form.dataset.unsaved === "true") return;
    start.value = offered = time;
    fromArrival.textContent = time ? "実際の開始は、到着の記録から入れました。違うときは直してください。" : "";
    reset.captureSubmitted()(start);
  };
  // Leaving the final step cancels an unanswered review, even if the operator returns before the read finishes.
  let step = 0;
  area.leave = () => {step++;};
  const read = () => ({...visitActualRead(form), staff_id: Number(input("staff_id").value),
    contact_skip: contact?.reason.isConnected ? input("contact_skip").value : ""});
  const record = started => {
    if (started !== step || !active() || !allowed() || actions.controls.disabled) return;
    if (flow?.incomplete()) {
      actions.message.textContent = "足りない記録を確かめてください。";
      flow.focusMissing();
      return;
    }
    const before = read(), {staff_id: staffId, contact_skip: skip, ...actual} = before;
    const person = hc.staff.find(item => item.staff_id === staffId);
    const problems = [];
    if (!person || !canChangeDoneVisit(row.kind, person))
      problems.push({input: input("staff_id"), text: person ? "この訪問に必要な資格を持つ職員を選んでください。" : "実施した職員を選んでください。"});
    else if (companionIds(row).includes(staffId)) problems.push({input: input("staff_id"), text: COMPANION_BUSY});
    if (contact?.reason.isConnected && !skip) problems.push({input: input("contact_skip"), text: "連絡を記録するか、このまま実施する理由を選んでください。"});
    for (const key of visitActualProblems(actual, form))
      problems.push({input: input(key), text: visitActualIssue(key, actual, input(key))});
    if (issues.show(problems)) return;
    const blocked = () => {
      if (started !== step) return "工程を移動したため、実施の記録を中止しました。もう一度内容を確認してください。";
      // A reopened run has new controls while the previous ones may still be sending the last piece.
      const recording = audioRecordingState(row.visit_id);
      if (recording === "starting") return "録音の準備が終わるまでお待ちください。";
      if (recording === "stopping") return "Macに録音を保存できたか確認しています。確認が終わったら、もう一度「実施として記録」を押してください。";
      if (recording) return "画面の下の帯で録音を止めてから、実施として記録してください。";
      if (root.querySelector('[aria-busy="true"]') || editingControls(root).some(editor => editor !== form))
        return "ほかの入力を先に保存してください。";
      const now = read();
      if (Object.keys(before).some(key => before[key] !== now[key]) || visitActualProblems(actual, form).length)
        return "実施内容が変わりました。もう一度内容を確認してください。";
    };
    const reason = blocked();
    if (reason) {
      actions.message.textContent = reason;
      actions.message.scrollIntoView({block: "nearest"});
      return;
    }
    const values = {status: "done", staff_id: staffId, ...actual};
    const changedRound = row.round_id && staffId !== row.staff_id;
    const version = row.version;
    let sent = false, checkResult;
    return actions.submit(async () => {
      const notice = await visitWork(row.kind)?.review?.(row.patient_id, {...row, ...values}, row.visit_tasks);
      const changed = blocked();
      if (changed) return {notice: changed};
      const finish = flow?.finish(values);
      const clearDraft = reset.captureSubmitted();
      return {op: finish?.op || "visit.update", blocked,
        body: () => {
          // recordActions calls this only after approval, with aria-busy already set.
          sent = true;
          trackEditor(form, true, title);
          setCompleting(true);
          return {...(finish?.body || {id: row.visit_id, expected_version: version, values}), ...(skip ? {contact_skip: skip} : {})};
        },
        review: {title: "訪問を実施として記録しますか？", accept: title, controls: notice ? [notice] : [],
          fields: [["患者", `${row.patient_name || ""}（患者ID ${row.patient_id}）`], ["訪問", visitWhen(row)],
            ["種類", kindLabel(row.kind)], ["実施した職員", staffLabel(staffId)], ["実際の時刻", visitActualText(actual) || "未入力"]],
          description: changedRound ? "担当が変わるため、施設の巡回から外れます。" : "訪問記録の下書きは確定しません。"},
        failure: error => {
          if (error.code === "outcome_unknown") {
            checkResult = finish?.recorded;
            return checkResult ? "保存結果を確認しています…" : "保存結果を確認できません。画面を更新して訪問予定を確かめてください。";
          }
          if (error.code === "invalid_fields" && !flow?.missing(error.fields)) issues.show(recordProblems(form, [staffSpec, ...VISIT_ACTUAL_SPEC], error));
          return `保存できていません。${error.message}`;
        },
        verify: ({record, run}) => (!finish || finish.verify(run, record)) && record?.visit_id === row.visit_id && record.patient_id === row.patient_id &&
          record.version > version && Object.keys(values).every(key => record[key] === values[key]),
        onResult: finish ? data => {clearDraft(); finished(data);} : null,
        clearDraft, saved: "訪問を実施として記録しました。"};
    }, {guard: () => active() && allowed() && version === row.version && !flow?.incomplete()}).finally(async () => {
      if (!sent) return;
      if (checkResult && active()) {
        // A different terminal may have finished the visit. Report the ledger state, never claim our write succeeded.
        const retry = actions.message.querySelector("button");
        if (retry) retry.disabled = true;
        const done = await checkResult().catch(error => {
          if (active() && visitAccessLost(error)) root.expireVisit();
          return false;
        });
        if (active() && form.isConnected) {
          if (retry) retry.disabled = false;
          const text = done ? "台帳ではこの訪問は実施済みです。画面を更新して記録を確認してください。" :
            "保存結果を確認できません。画面を更新して訪問予定を確かめてください。";
          actions.message.replaceChildren(el("p", text), ...[retry].filter(Boolean));
          // A longer answer can push the refresh button below the foot on a narrow screen.
          if (document.activeElement === actions.message) actions.message.scrollIntoView({block: "nearest"});
        }
      }
      if (form.dataset.unsaved !== "true") trackEditor(form, false);
      // The shared action keeps the controls locked on an unknown outcome or a stale version.
      return setCompleting(false, actions.controls.disabled);
    });
  };
  // A draft that saves by itself is in the ledger before this asks whether other input is unsaved.
  form.onsubmit = event => {
    event.preventDefault();
    if (form.closest(".visit-run-stage")?.hidden || actions.controls.disabled) return;
    const started = step;
    return settleDrafts(root, () => record(started));
  };
  return area;
}

// A checked handover is its own write. It must never ride a draft save or dirty the clinical form.
function visitRunCarryovers(visit, current, preview = false) {
  const box = el("div", null, "visit-carryovers");
  const allowed = careScopeGuard(), selected = hc.patient, version = visit.version, level = hc.meta?.write_level;
  const valid = () => current() && box.isConnected && allowed() && selected === hc.patient &&
    version === visit.version && level === hc.meta?.write_level;
  const status = el("p", "", "hc-quiet", {role: "status", tabIndex: -1});
  const failures = new Map();
  let turn = 0, refreshPending = false;
  const load = async () => {
    if (turn && !valid()) {
      turn++;
      box.replaceChildren();
      return;
    }
    if (box.querySelector("label[aria-busy]")) {
      refreshPending = true;
      return;
    }
    const reviewed = [...failures.values()].find(failure => failure.reviewRequested);
    const focused = (refreshPending || reviewed) && box.contains(document.activeElement);
    const key = reviewed?.id || focused && document.activeElement.closest("label")?.dataset.onsiteCarryover;
    refreshPending = false;
    const request = ++turn;
    const latest = () => request === turn && valid();
    box.replaceChildren(status);
    status.textContent = "申し送りを読み込んでいます…";
    if (focused) status.focus();
    try {
      const {earlier: open, unknown} = await openCarryovers(visit.patient_id, visit);
      if (!latest()) return;
      const unresolved = unknown.length ? el("div", null, "hc-quiet",
        el("h4", carryoverOrderHeading(unknown, visit)),
        ...unknown.map(item => el("div", null, "", {"data-onsite-carryover": String(item.carryover_id)},
          el("p", item.body), carryoverReview(item), carryoverReason(item), carryoverSource(visit.patient_id, item, valid)))) : null;
      if (preview || hc.readOnly) {
        box.replaceChildren();
        if (open.length) box.append(el("h4", "前回からの申し送り"),
          ...open.map(item => el("p", item.from_visit_date + "　" + item.body, "", carryoverReview(item))));
        if (unresolved) box.append(unresolved);
        return;
      }
      const editable = new Set(open.filter(item => !item.separate_checks).map(item => item.carryover_id));
      for (const [id, failure] of failures) {
        if (failure.reviewRequested && editable.has(id)) failures.delete(id);
      }
      status.textContent = [...editable].some(id => !failures.get(id)?.locked) ?
        "申し送りに印を付けると、その場で「確かめた」と記録します。" : open.length ? "" :
        unresolved ? "元の訪問で時刻を確かめてください。" : "前回までの未確認の申し送りはありません。";
      // A refreshed list tells us what is open, not whose write succeeded.
      for (const [id, failure] of failures) {
        if (editable.has(id)) continue;
        const outcome = failure.locked ? "保存結果を確認できません。" : "申し送りを保存できていません。";
        status.append(el("span", " " + outcome + "該当の項目は現在、ここでは確認できません。"));
        failures.delete(id);
      }
      for (const item of open) {
        if (item.separate_checks) {
          box.append(el("div", null, "", {"data-onsite-carryover": String(item.carryover_id)},
            el("p", item.from_visit_date + "　" + item.body), carryoverReview(item),
            el("p", "「訪問で確かめること」で範囲ごとに確認してください。", "hc-quiet")));
          continue;
        }
        const input = el("input", null, "", {type: "checkbox", checked: false});
        const label = el("label", null, "hc-check", {"data-onsite-carryover": String(item.carryover_id)},
          input, el("span", item.from_visit_date + "　" + item.body), carryoverReview(item));
        const id = item.carryover_id;
        const showFailure = failure => {
          input.disabled = failure.locked;
          const note = el("p", failure.message, "hc-quiet", {role: "alert"});
          if (failure.locked) note.append(el("button", "申し送りの表示を更新する", "text-button", {
            type: "button", onclick: () => {
              if (!latest() || !label.isConnected || failures.get(id) !== failure) return;
              // Review belongs to this failed write, not to a read that may be deferred or superseded.
              failure.reviewRequested = true;
              return load();
            }
          }));
          label.after(note);
          return note;
        };
        let notice;
        input.onchange = async () => {
          if (!input.checked || input.disabled || !latest() || !label.isConnected || hc.readOnly) return;
          failures.delete(id);
          notice?.remove();
          input.disabled = true;
          label.setAttribute("aria-busy", "true");
          try {
            await markCarryover(item, visit, "checked", true);
            if (!latest() || !label.isConnected) return;
            const checks = [...box.querySelectorAll("input")];
            const next = checks.slice(checks.indexOf(input) + 1).find(check => !check.disabled);
            label.remove();
            status.textContent = "申し送りを「確かめた」と記録しました。";
            if (!refreshPending || !document.activeElement || document.activeElement === document.body ||
                label.contains(document.activeElement)) (next || status).focus();
          } catch (error) {
            if (!latest() || !label.isConnected) return;
            input.checked = false;
            const locked = ["outcome_unknown", "version_conflict"].includes(error.code);
            const message = error.code === "version_conflict" ? "記録が更新されました。内容を確認してください。" :
              locked ? "保存結果を確認できません。表示を更新して確かめてください。" :
              "申し送りを保存できていません。" + error.message;
            const failure = {id, message, locked};
            failures.set(id, failure);
            notice = showFailure(failure);
          } finally {
            label.removeAttribute("aria-busy");
            if (refreshPending && latest() && !document.hidden && !box.hidden && !box.closest("[hidden]") &&
                !box.closest(".visit-run-stage")?.hidden) await load();
          }
        };
        box.append(label);
        if (failures.has(id)) notice = showFailure(failures.get(id));
      }
      if (unresolved) box.append(unresolved);
      if (document.activeElement === status) {
        const next = key && box.querySelector('[data-onsite-carryover="' + key + '"]')?.querySelector("input");
        if (next && !next.disabled) next.focus();
        else if (!status.textContent) box.querySelector("button")?.focus();
      }
    } catch (error) {
      if (!latest()) return;
      const result = failures.size && !visitAccessLost(error) ? "保存できたか確認が必要な申し送りがあります。" : "";
      box.replaceChildren(readProblem(result + "申し送りを読み込めませんでした。", error, load, latest));
    }
  };
  box.resumeCarryovers = load;
  load();
  return box;
}

function resumeVisitCarryovers() {
  if (document.hidden) return;
  for (const stage of document.querySelectorAll(".visit-run-stage")) {
    if (stage.resumeCarryovers && !stage.hidden && !stage.closest("[hidden]")) stage.resumeCarryovers();
  }
}
document.addEventListener?.("visibilitychange", resumeVisitCarryovers);
globalThis.addEventListener?.("online", resumeVisitCarryovers);
