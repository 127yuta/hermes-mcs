"use strict";
// The open-slot search never assigns a staff member or contacts anyone.
// A visit plan is a separate decision, scoped to the patients shown for review.
function urgentStart(day) {
  if (day !== siteToday()) return "09:00";
  return new Date(Date.now() + 9 * 3600e3).toISOString().slice(11, 16);
}

function showUrgentStaffing() {
  const current = hcScreen();
  closeDetail(); markPatient(null);
  shell.heading("急な訪問", "空き時間を調べて、訪問の順序と時刻を決める");
  const reload = () => leaveEditors(form, () => setScreen("office", {section: "urgent"}));
  const save = recordActions("急な訪問の予定", reload);
  const form = el("form", null, "urgent-form", save.box);
  const day = el("input", null, "", {type: "date", required: true, value: siteToday()});
  const time = el("input", null, "", {type: "time", required: true, value: urgentStart(day.value)});
  const minutes = el("input", null, "", {type: "number", min: 15, max: 240, step: 1, inputMode: "numeric", value: 60, required: true});
  const kind = pickList([["", "指定しない"], ...Object.entries(hc.meta.visit_kinds || {})]);
  const fields = el("div", null, "urgent-fields",
    el("label", "訪問日", "hc-field", day), el("label", "この時刻から", "hc-field", time),
    el("label", "必要な時間（分）", "hc-field", minutes), el("label", "訪問の種類", "hc-field", kind));
  const find = el("button", "空きを検索", "button button-primary", {type: "submit"});
  const next = el("button", "翌日", "button", {type: "button"});
  const today = el("button", "今から", "button", {type: "button"});
  const actions = el("div", null, "urgent-actions", find, today, next);
  const summary = el("p", null, "urgent-summary", {role: "status"});
  const results = el("div", null, "urgent-slots");
  const slotCard = card("職員の空き時間", [fields, actions, summary, results]);
  const planner = visitPlanner({day, time, kind, minutes, save, form, current, reload});
  save.controls.append(slotCard, planner.box);
  const valid = () => [day, time, minutes].every(input => input.reportValidity());
  let read = 0;
  async function load() {
    const turn = ++read;
    results.replaceChildren();
    if (!current() || !valid()) {summary.textContent = "日付・時刻と15〜240分の所要時間を入力してください。"; return;}
    const params = {day: day.value, not_before: time.value, minutes: String(minutes.valueAsNumber), kind: kind.value};
    find.disabled = true;
    summary.textContent = "職員の予定を確認しています…";
    try {
      const data = await api("hc/urgent-staffing", params);
      if (!current() || turn !== read) return;
      if (data.day !== params.day || String(data.minutes) !== params.minutes || !Array.isArray(data.proposals)) throw new Error();
      const label = `${dayLabel(data.day)} ${params.not_before}以降・${data.minutes}分以上`;
      summary.textContent = data.proposals.length ?
        `${label}　${data.proposals.length}人の最初の空き` : `${label}の空きはありません。日時や必要な時間を変えてください。`;
      const people = el("ul", null, "urgent-people");
      for (const row of data.proposals) {
        const person = hc.staff.find(s => s.staff_id === row.staff_id && s.active);
        // The staff ID is shown only to tell two people of the same name apart.
        const same = [...data.proposals, ...hc.staff].some(other => other.staff_id !== row.staff_id && other.name === row.name);
        const name = same ? `${row.name}（職員ID ${row.staff_id}）` : row.name;
        const use = el("button", "予定案を作る", "button", {type: "button",
          "aria-label": `${name}で予定案を作る`,
          onclick: () => planner.select(row.staff_id)});
        const who = el("div", null, "urgent-person", el("strong", name),
          el("span", `当日の訪問 ${row.visits_that_day}件`, "hc-quiet"));
        people.append(el("li", null, "urgent-window", el("strong", `${row.free_from}〜${row.free_until}`, "urgent-time"),
          who, person && person.name === row.name ? use : el("span", "職員情報を読み直してください。", "state-note")));
      }
      results.append(people, el("p", "登録済みの予定から算出しています。移動時間は含みません。連絡と担当の決定は職員が行います。", "hc-quiet"));
    } catch (error) {
      if (current() && turn === read) {
        summary.textContent = "";
        results.replaceChildren(readProblem("職員の空き時間を取得できませんでした。", error, load));
      }
    } finally {
      if (turn === read) find.disabled = false;
    }
  }
  const reset = () => {
    read++; find.disabled = false; results.replaceChildren(); summary.textContent = "条件を変更しました。空きを検索してください。";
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
  return load();
}

function visitPlanner({day, time, kind, minutes, save, form, current, reload}) {
  const box = el("details", null, "urgent-plan card");
  const summary = el("summary", "訪問の順序と時刻を決める");
  const info = el("p", null, "hc-quiet");
  const staff = pickList([["", "担当を選択"], ...hc.staff.filter(p => p.active).map(p => [p.staff_id, staffOptionLabel(p)])]);
  const person = el("label", "担当職員", "hc-field", staff);
  const search = el("input", null, "", {type: "search", autocomplete: "off", placeholder: "氏名・フリガナ・患者ID"});
  const add = pickList([["", "患者を読み込んでいます…"]]); add.disabled = true;
  const picker = el("div", null, "urgent-roster", el("label", "患者を探す", "hc-field", search),
    el("label", "患者を追加", "hc-field", add));
  const loading = el("div", null, "urgent-loading", {role: "status"});
  const selected = el("ol", null, "urgent-chosen");
  const explain = el("p", "患者は訪問したい順に追加してください。選んだ患者にはまだ予定が入りません。", "hc-quiet");
  const plan = el("button", "予定案を表示", "button button-primary", {type: "button"});
  const result = el("section", null, "urgent-result", {tabIndex: -1, "aria-label": "訪問の予定案"});
  const progress = el("p", null, "urgent-status", {role: "status"});
  const sequence = [];
  let patients = null, busy = false, turn = 0, officeOrigin = null;
  const reset = () => {
    turn++; plan.disabled = false;
    if (result.firstChild || progress.textContent) progress.textContent = "条件を変更しました。最新の予定案を表示してください。";
    result.replaceChildren();
    info.textContent = `${day.value ? dayLabel(day.value) : "日付未選択"} ${time.value || "時刻未選択"}以降・${kind.value ? kindLabel(kind.value) : "訪問の種類を選択してください"}`;
    if (Number(minutes.value) !== 60) info.textContent += "。予定案は検索条件にかかわらず、1件60分で計算します。";
    else info.textContent += "。予定案は1件60分で計算します。";
  };
  const filter = () => {
    const key = directoryKey(search.value);
    const rows = (patients || []).filter(p => p.in_launch_scope !== false && !sequence.includes(p) &&
      directoryKey(`${p.name} ${p.kana || ""} ${p.patient_id}`).includes(key));
    const placeholder = rows.length ? `患者を選択（${rows.length}人）` : key ? "該当する患者はいません" : "追加できる患者はいません";
    add.replaceChildren(el("option", placeholder, "", {value: ""}));
    for (const row of rows) add.append(el("option", patientRef(row)[1], "", {value: String(row.patient_id)}));
    add.disabled = !rows.length;
  };
  const load = async () => {
    if (busy || patients || !current()) return;
    busy = true;
    loading.textContent = "患者情報を読み込んでいます…";
    try {
      const [rows, settingsData] = await Promise.all([
        readPatientRows(),
        api("hc/settings", {module: "core"}).catch(() => null),
      ]);
      if (!current()) return;
      const lat = settingsData?.settings?.["core.office.lat"]?.value;
      const lon = settingsData?.settings?.["core.office.lon"]?.value;
      officeOrigin = typeof lat === "number" && Number.isFinite(lat) && typeof lon === "number" && Number.isFinite(lon) ?
        {lat, lon} : null;
      patients = rows;
      loading.textContent = patients.length ? "" : "選択した範囲に患者がいません。";
      filter();
    } catch (error) {
      if (current()) {
        add.replaceChildren(el("option", "患者を取得できませんでした", "", {value: ""}));
        loading.replaceChildren(readProblem("患者情報を読み込めませんでした。", error, load));
      }
    } finally {busy = false;}
  };
  const showSelection = focus => {
    reset(); filter();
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
    trackEditor(form, Boolean(sequence.length && hc.actor), "訪問の予定案");
    if (focus >= 0) selected.children[focus].focus();
    else if (!add.disabled) add.focus();
  };
  add.onchange = () => {
    const row = patients?.find(p => p.patient_id === Number(add.value));
    if (!row || sequence.includes(row)) return;
    sequence.push(row); search.value = ""; showSelection(-1);
  };
  search.oninput = () => {if (patients) filter();};
  search.onkeydown = event => {if (event.key === "Enter" && !event.isComposing) {event.preventDefault(); add.focus();}};
  staff.onchange = reset;
  box.ontoggle = () => {if (box.open) load();};
  const select = id => {
    staff.value = String(id); box.open = true; reset(); staff.focus();
    box.scrollIntoView({block: "start"});
  };
  const propose = async () => {
    const serial = ++turn;
    result.replaceChildren();
    const who = hc.staff.find(row => row.staff_id === Number(staff.value) && row.active);
    const needed = [[day, "訪問日"], [time, "開始時刻"], [kind, "訪問の種類"], [staff, "担当職員"]]
      .find(([node]) => !node.value || !node.validity.valid);
    if (needed || !who || !sequence.length) {
      progress.textContent = needed ? `${needed[1]}を選んでください。` : "訪問する患者を追加してください。";
      (needed?.[0] || (add.disabled ? search : add)).focus();
      return;
    }
    const scope = hc.scope, actor = hc.actor;
    const values = {day: day.value, depart_time: time.value, kind: kind.value, staff: staff.value,
      patients: sequence.map(row => row.patient_id).join(",")};
    if (officeOrigin) {
      values.origin_lat = String(officeOrigin.lat);
      values.origin_lon = String(officeOrigin.lon);
    }
    const valid = () => serial === turn && current() && hc.scope === scope && hc.actor === actor;
    plan.disabled = true;
    progress.textContent = "予定案を作成しています…";
    try {
      const data = await api("hc/visit-proposal", scopeParams(values));
      if (!valid()) return;
      const proposal = data.proposal;
      if (!proposal || !Array.isArray(proposal.items) || !Array.isArray(proposal.unplaceable)) throw new Error();
      const byId = new Map(sequence.map(row => [row.patient_id, row]));
      const ids = [...proposal.items, ...proposal.unplaceable].map(row => row.patient_id);
      const matches = proposal.staff_id === who.staff_id && proposal.day === values.day && proposal.kind === values.kind &&
        ids.length === sequence.length && new Set(ids).size === sequence.length && ids.every(id => byId.has(id) && scopeAllowsPatient(id));
      if (!matches || proposal.versions?.staff !== who.version ||
          sequence.some(row => proposal.versions?.patients?.[row.patient_id] !== row.version)) {
        progress.textContent = "";
        result.append(readProblem("患者または職員の情報が変わりました。画面を読み直して選び直してください。", null, reload));
      } else {
        progress.textContent = `予定案 ${proposal.items.length}件・対象外 ${proposal.unplaceable.length}件`;
        const review = visitProposalReview(proposal, who, byId);
        result.append(review.body);
        if (proposal.items.length) {
          const confirm = el("button", "登録内容を確認", "button button-primary", {type: "button"});
          confirm.onclick = () => {
            if (!valid()) return;
            save.submit({op: "visit-proposal.confirm", body: scopeParams({proposal}), review: review.decision,
              onResult: data => {
                trackEditor(form, false);
                save.controls.disabled = true;
                const done = el("strong", `${longDay(proposal.day)}の訪問を${data.visits.length}件登録しました。`);
                const view = el("button", "この日の訪問を見る", "button button-primary", {type: "button",
                  onclick: () => setScreen("visits", {date: proposal.day})});
                const again = el("button", "続けて空きを探す", "button", {type: "button", onclick: reload});
                save.message.replaceChildren(done, el("div", null, "urgent-actions", view, again));
                save.message.focus();
              }});
          };
          if (!actor) {
            confirm.disabled = true;
            result.append(el("p", "登録には操作者が必要です。画面上部で操作者を選び、もう一度予定案を作成してください。", "state-note"));
          }
          result.append(confirm);
        }
      }
    } catch (error) {
      if (!valid()) return;
      progress.textContent = "";
      result.replaceChildren(readProblem("予定案を取得できませんでした。登録はしていません。", error, propose));
    } finally {
      if (valid()) plan.disabled = false;
    }
    if (valid()) result.focus();
  };
  plan.onclick = propose;
  box.append(summary, info, person, explain, picker, loading, selected, plan, progress, result);
  reset();
  return {box, select, reset};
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
      "訪問は1件60分、移動時間は直線距離からの目安です。職員への連絡は別途行ってください。"}};
}
