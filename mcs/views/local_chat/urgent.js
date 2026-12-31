"use strict";
// The open-slot search never assigns a staff member or contacts anyone.
// A visit plan is a separate decision, scoped to the patients shown for review.
function urgentStart(day) {
  const now = siteDateTime();
  return day === now.slice(0, 10) ? now.slice(11) : "09:00";
}

function showUrgentStaffing() {
  const current = hcScreen();
  closeDetail(); markPatient(null);
  shell.heading("急な訪問", "空き時間を調べて、訪問の順序と時刻を決める");
  const reload = () => leaveEditors(form, () => setScreen("office", {section: "urgent"}));
  const save = recordActions("急な訪問の予定", reload);
  const form = el("form", null, "urgent-form actor-restricted", save.box);
  const day = el("input", null, "", {type: "date", required: true, value: siteToday()});
  const time = el("input", null, "", {type: "time", required: true, value: urgentStart(day.value)});
  time.setAttribute("data-draft-clock", "");
  const minutes = el("input", null, "", {type: "number", min: 1, max: 600, step: 1, inputMode: "numeric", value: visitDefault().minutes, required: true});
  const kind = pickList([["", "指定しない"], ...Object.entries(plannedVisitKinds())]);
  const fields = el("div", null, "urgent-fields",
    el("label", "訪問日", "hc-field", day), el("label", "この時刻から", "hc-field", time),
    el("label", "必要な時間（分）", "hc-field", minutes), el("label", "訪問の種類", "hc-field", kind));
  const find = el("button", "空きを検索", "button button-primary", {type: "submit"});
  const next = el("button", "翌日", "button", {type: "button"});
  const today = el("button", "今から", "button", {type: "button"});
  const actions = el("div", null, "urgent-actions", find, today, next);
  const summary = el("p", null, "urgent-summary", {role: "status", tabIndex: -1});
  const results = el("div", null, "urgent-slots");
  const slotCard = card("職員の空き時間", [fields, actions, summary, results]);
  const planner = visitPlanner({day, time, kind, minutes, save, form, current, reload});
  save.controls.append(slotCard, planner.box);
  bindEditorDraft(form, ["urgentPlanCreate", siteToday()]);
  form.refreshActor = planner.refreshActor;
  const valid = () => [day, time, minutes].every(input => input.reportValidity());
  const reads = panelReads(current.signal);
  async function load() {
    if (!current()) return;
    const read = reads.begin(current);
    const follow = document.activeElement === find || results.contains(document.activeElement);
    results.replaceChildren();
    if (!valid()) {summary.textContent = "日付・時刻と1〜600分の所要時間を入力してください。"; return;}
    const params = {day: day.value, not_before: time.value, minutes: String(minutes.valueAsNumber), kind: kind.value};
    summary.textContent = "職員の予定を確認しています…";
    if (follow) summary.focus();
    find.disabled = true;
    try {
      const data = await api("hc/urgent-staffing", params, {signal: read.signal});
      if (!read.current()) return;
      if (data.day !== params.day || String(data.minutes) !== params.minutes || !Array.isArray(data.proposals)) throw new Error();
      const label = `${dayLabel(data.day)} ${params.not_before}以降・${data.minutes}分以上`;
      if (!data.proposals.length) {
        summary.textContent = `${label}の空きはありません。日時や必要な時間を変えてください。`;
        return;
      }
      summary.textContent = `${data.proposals.length}人の最初の空き`;
      const conditions = el("p", label + "。移動時間は含みません。", "hc-quiet");
      const people = el("ul", null, "urgent-people");
      for (const row of data.proposals) {
        const start = slotMinute(row?.free_from), end = slotMinute(row?.free_until);
        if (!row || (row.date != null && row.date !== params.day) || !Number.isSafeInteger(row.visits_that_day) ||
            row.visits_that_day < 0 || !(start >= slotMinute(params.not_before) && end - start >= data.minutes)) {
          throw new Error("検索条件と職員の予定を照合できませんでした。");
        }
        const person = hc.staff.find(s => s.staff_id === row.staff_id && s.active);
        // The staff ID is shown only to tell two people of the same name apart.
        const same = [...data.proposals, ...hc.staff].some(other => other.staff_id !== row.staff_id && other.name === row.name);
        const name = same ? `${row.name}（職員ID ${row.staff_id}）` : row.name;
        const use = el("button", "予定案に選ぶ", "button", {type: "button",
          "aria-label": `${name}を予定案に選ぶ、空き ${row.free_from}〜${row.free_until}`,
          onclick: () => {if (read.current() && use.isConnected) planner.select(row.staff_id);}});
        const who = el("div", null, "urgent-person", el("strong", name),
          el("span", `当日の訪問 ${row.visits_that_day}件`, "hc-quiet"));
        people.append(el("li", null, "urgent-window", el("strong", `${row.free_from}〜${row.free_until}`, "urgent-time"),
          who, person && person.name === row.name ? use : el("span", "職員情報の表示を更新してください。", "state-note")));
      }
      results.append(conditions, people, el("p", "登録済みの予定から算出しています。連絡と担当の決定は職員が行います。", "hc-quiet"));
    } catch (error) {
      if (read.current()) {
        summary.textContent = "空き時間は未取得です。";
        results.replaceChildren(readProblem("職員の空き時間を取得できませんでした。", error, load));
      }
    } finally {
      // A screen kept for its unsaved form ends its reads without a newer one that would release the button.
      if (read.current() || !current()) find.disabled = false;
    }
  }
  const reset = () => {
    reads.cancel(); find.disabled = false; results.replaceChildren(); summary.textContent = "条件を変更しました。空きを検索してください。";
    planner.reset();
  };
  fields.oninput = reset;
  fields.onchange = event => {
    if (event.target === day) time.value = urgentStart(day.value);
    reset();
    if ([day, time, minutes].every(input => input.validity.valid)) load();
  };
  next.onclick = () => {day.value = shiftDay(day.value || siteToday(), 1); time.value = urgentStart(day.value); reset(); load();};
  today.onclick = () => {day.value = siteToday(); time.value = urgentStart(day.value); reset(); load();};
  form.onsubmit = event => {event.preventDefault(); load();};
  hcMain(officePage("urgent", form));
  planner.restore();
  return load();
}

const URGENT_PLAN = "訪問の予定案";
let urgentDraft = null;
function holdUrgentDraft(draft) {
  if (urgentDraft) trackPageDraft(urgentDraft, false);
  urgentDraft = draft;
  if (draft) trackPageDraft(draft, true, URGENT_PLAN);
}
function visitPlanner({day, time, kind, minutes, save, form, current, reload}) {
  const box = el("details", null, "urgent-plan card");
  const summary = el("summary", "訪問の順序と時刻を決める");
  const info = el("p", null, "hc-quiet");
  const staff = pickList([["", "担当を選択"], ...hc.staff.filter(p => p.active).map(p => [p.staff_id, staffOptionLabel(p)])]);
  const person = el("label", "担当職員", "hc-field", staff);
  const sequence = [];
  const picker = scheduledPatientPicker("患者を追加", {activeOnly: false,
    exclude: row => sequence.some(held => held.patient_id === row.patient_id),
    changed: id => {
      if (!id) return;
      sequence.push(picker.selected()); picker.search.value = ""; showSelection(-1);
    }});
  const selected = el("ol", null, "urgent-chosen");
  // Picking a patient appends to the reviewed sequence. Never restore that action as a select value.
  picker.pick.setAttribute("data-no-draft", "");
  const explain = el("p", "患者は訪問したい順に追加してください。選んだ患者にはまだ予定が入りません。", "hc-quiet");
  const plan = el("button", "予定案を表示", "button button-primary", {type: "button"});
  const result = el("section", null, "urgent-result", {tabIndex: -1, "aria-label": "訪問の予定案"});
  const progress = el("p", null, "urgent-status", {role: "status"});
  // The read of a proposal and the plan on the screen are followed apart. Only the plan it was drawn from can be registered.
  const reads = sectionRuntime({turn: 0}, "turn");
  let edition = 0;
  // A natively disabled button would drop the keyboard focus to the page while the plan is being made.
  const waiting = on => {
    for (const name of ["aria-disabled", "aria-busy"]) if (on) plan.setAttribute(name, "true"); else plan.removeAttribute(name);
  };
  // The result grows with each outcome, and focusing what already has the focus does not scroll to it.
  const reveal = node => node.scrollIntoView({block: "nearest"});
  const withdraw = () => {edition++; reads.cancel(); result.replaceChildren();};
  // With an operator the selection is an ordinary unsaved form. Without one it is held as a page draft instead, so
  // choosing the operator, which rebuilds this screen, neither asks to discard the patients nor loses them.
  const keep = () => {
    const chosen = sequence.length > 0;
    trackEditor(form, chosen && Boolean(hc.actor), URGENT_PLAN);
    holdUrgentDraft(chosen && !hc.actor ? {scope: hc.scope, rows: [...sequence],
      values: [day, time, minutes, kind, staff].map(input => input.value)} : null);
  };
  const reset = () => {
    plan.disabled = !hc.actor; waiting(false);
    if (!hc.actor) progress.textContent = "予定案を作成するには画面上部で操作者を選んでください。";
    else if (result.firstChild || progress.textContent) progress.textContent = "条件を変更しました。最新の予定案を表示してください。";
    withdraw();
    info.textContent = `${day.value ? dayLabel(day.value) : "日付未選択"} ${time.value || "時刻未選択"}以降・${kind.value ? kindLabel(kind.value) : "訪問の種類を選択してください"}`;
    info.textContent += minutes.validity.valid ? `。予定案は1件${minutes.value}分で計算します。` : "。所要時間を確認してください。";
    if (sequence.length) keep();
  };
  const showSelection = focus => {
    reset(); picker.refresh();
    const button = (text, label, onclick) => el("button", text, "text-button", {type: "button", "aria-label": label, onclick});
    selected.replaceChildren(...sequence.map((row, index) => {
      const name = patientRef(row)[1];
      const shift = target => {
        sequence.splice(index, 1); sequence.splice(target, 0, row); showSelection(target);
      };
      const tools = el("div", null, "urgent-actions");
      if (index > 0) tools.append(button("上へ", `${name}を上へ`, () => shift(index - 1)));
      if (index < sequence.length - 1) tools.append(button("下へ", `${name}を下へ`, () => shift(index + 1)));
      tools.append(button("外す", `${name}を予定案から外す`, () => {sequence.splice(index, 1); showSelection(Math.min(index, sequence.length - 1));}));
      return el("li", null, "", {tabIndex: -1}, el("span", `${index + 1}. ${name}`), tools);
    }));
    if (!sequence.length) keep();
    if (focus >= 0) selected.children[focus].focus();
    else if (focus === -1) (picker.pick.disabled ? picker.search : picker.pick).focus();
  };
  // Called once this screen is in the page: an unsaved mark on a detached form is dropped.
  const restore = () => {
    const draft = urgentDraft;
    // Discarding the page's drafts drops this one from the register, even where the page itself is not reloaded.
    if (!pageDrafts.has(draft) || draft.scope !== hc.scope) return;
    [day, time, minutes, kind, staff].forEach((input, index) => {input.value = draft.values[index];});
    sequence.push(...draft.rows);
    box.open = true;
    showSelection();
  };
  staff.onchange = reset;
  staff.setAttribute("data-draft-change", "");
  box.ontoggle = () => {if (box.open) return picker.load();};
  const select = id => {
    staff.value = String(id); box.open = true; reset(); staff.focus();
    box.scrollIntoView({block: "start"});
  };
  const propose = async () => {
    if (plan.getAttribute("aria-disabled") === "true") return;
    if (!hc.actor) {reset(); focusOperator(); return;}
    withdraw();
    const who = hc.staff.find(row => row.staff_id === Number(staff.value) && row.active);
    const needed = [[day, "訪問日"], [time, "開始時刻"], [minutes, "所要時間"], [kind, "訪問の種類"], [staff, "担当職員"]]
      .find(([node]) => !node.value || !node.validity.valid);
    if (needed || !who || !sequence.length) {
      progress.textContent = needed ? `${needed[1]}を選んでください。` : "訪問する患者を追加してください。";
      (needed?.[0] || (picker.pick.disabled ? picker.search : picker.pick)).focus();
      // The picker is just above this line. A field at the top of the form is left where its focus put it.
      if (!needed) reveal(progress);
      return;
    }
    const actor = hc.actor, permitted = careScopeGuard();
    const values = {day: day.value, depart_time: time.value, kind: kind.value, staff: staff.value,
      minutes: Number(minutes.value), patient_ids: sequence.map(row => row.patient_id)};
    const shown = edition;
    const valid = () => shown === edition && current() && permitted();
    const read = reads.begin(valid);
    waiting(true);
    // The retry inside the result has just been cleared with it, so the focus is put here for either button.
    plan.focus({preventScroll: true});
    progress.textContent = "予定案を作成しています…";
    reveal(progress);
    try {
      const data = await hcPost("visit-proposal.preview", scopeParams(values), {quiet: true});
      if (!read.current()) return;
      const proposal = data.proposal;
      if (!proposal || !Array.isArray(proposal.items) || !Array.isArray(proposal.unplaceable)) throw new Error();
      const byId = new Map(sequence.map(row => [row.patient_id, row]));
      const ids = [...proposal.items, ...proposal.unplaceable].map(row => row.patient_id);
      const matches = proposal.staff_id === who.staff_id && proposal.day === values.day && proposal.kind === values.kind &&
        proposal.visit_minutes === values.minutes &&
        ids.length === sequence.length && new Set(ids).size === sequence.length && ids.every(id => byId.has(id) && scopeAllowsPatient(id));
      if (!matches || proposal.versions?.staff !== who.version ||
          sequence.some(row => proposal.versions?.patients?.[row.patient_id] !== row.version)) {
        progress.textContent = "";
        result.append(readProblem("患者または職員の情報が変わりました。画面を更新して選び直してください。", null, reload));
      } else {
        progress.textContent = `予定案 ${proposal.items.length}件・対象外 ${proposal.unplaceable.length}件`;
        const review = visitProposalReview(proposal, who, byId);
        result.append(review.body);
        if (proposal.items.length) {
          const confirm = el("button", "登録内容を確認", "button button-primary", {type: "button"});
          confirm.onclick = () => {
            if (!valid()) return;
            save.submit({op: "visit-proposal.confirm", body: scopeParams({proposal}), review: review.decision,
              verify: data => confirmedVisitPlan(data, proposal, actor),
              // The controls are off while this is sent, so the focus waits on the progress, which scrolls into view.
              hold: () => {save.message.focus(); return () => reveal(save.message);},
              onResult: data => {
                trackEditor(form, false);
                clearEditorDraft(form);
                save.controls.disabled = true;
                const done = el("strong", `${longDay(proposal.day)}の訪問を${data.visits.length}件登録しました。`);
                const [visit] = data.visits, one = data.visits.length === 1;
                const view = el("button", one ? "登録した訪問を見る" : "この日の訪問を見る", "button button-primary", {type: "button",
                  onclick: () => one ? openDayVisit(view, {patient: visit.patient_id, visit: visit.visit_id, date: proposal.day,
                    label: "登録した訪問"}) : setScreen("visits", {date: proposal.day})});
                const again = el("button", "続けて空きを探す", "button", {type: "button", onclick: reload});
                save.message.replaceChildren(done, el("div", null, "urgent-actions", view, again));
                save.message.focus(); reveal(save.message);
              }}, {guard: valid});
          };
          result.append(confirm);
        }
      }
    } catch (error) {
      if (!read.current()) return;
      progress.textContent = "";
      result.replaceChildren(readProblem("予定案を取得できませんでした。登録はしていません。", error, propose));
    } finally {
      if (read.current()) waiting(false);
    }
    if (read.current()) result.focus();
  };
  plan.onclick = propose;
  box.append(summary, info, person, explain, el("div", null, "urgent-roster", picker.fields), picker.note, selected, plan, progress, result);
  reset();
  return {box, select, reset, restore, refreshActor: () => {progress.textContent = ""; reset();}};
}

// A successful transport alone cannot identify the reviewed batch. A partial reply needs a read-back.
function confirmedVisitPlan(data, proposal, actor) {
  const {batch, visits} = data || {};
  return batch?.kind === "core.proposal" && batch.status === "confirmed" && batch.actor_staff_id === actor &&
    Number.isSafeInteger(batch.batch_id) && batch.batch_id > 0 &&
    Array.isArray(visits) && visits.length === proposal.items.length &&
    new Set(visits.map(row => row?.visit_id)).size === visits.length &&
    visits.every((row, index) => Number.isSafeInteger(row?.visit_id) && row.visit_id > 0 && row.status === "planned" &&
      row.patient_id === proposal.items[index].patient_id && row.start_time === proposal.items[index].start_time &&
      row.staff_id === proposal.staff_id && row.kind === proposal.kind && row.visit_date === proposal.day &&
      row.planned_minutes === proposal.visit_minutes);
}

function visitProposalReview(proposal, who, byId) {
  const body = el("div", null, "urgent-preview");
  const fields = [["訪問日", longDay(proposal.day)], staffRef(who), ["種類", kindLabel(proposal.kind)]];
  body.append(el("h4", `${who.name}・${kindLabel(proposal.kind)}`), el("p", proposal.ordering_note, "hc-quiet"));
  for (const item of proposal.items) {
    const patient = patientRef(byId.get(item.patient_id))[1];
    const span = `${item.start_time}〜${item.end_time}`;
    fields.push([span, patient]);
    body.append(el("div", null, "urgent-row", el("strong", span, "urgent-time"), el("span", patient)));
  }
  if (proposal.unplaceable.length) {
    const skipped = el("section", null, "urgent-skipped", el("h4", "今回登録しない患者"));
    for (const item of proposal.unplaceable) {
      const patient = patientRef(byId.get(item.patient_id))[1];
      const reasons = item.reasons.map(reason => reason.label).join("。");
      fields.push(["対象外", `${patient}　${reasons}`]);
      skipped.append(el("p", null, "", el("strong", patient), el("span", reasons)));
    }
    body.append(skipped);
  }
  return {body, decision: {title: "訪問先と時刻を確認", fields, accept: `${proposal.items.length}件を予定に登録`,
    description: (proposal.unplaceable.length ? "対象外の患者は登録しません。" : "") +
      `訪問は1件${proposal.visit_minutes}分、移動時間は直線距離からの目安です。職員への連絡は別途行ってください。`}};
}
officeScreens.register("urgent", {label: "急な訪問", order: 40, show: () => showUrgentStaffing()});
