"use strict";
// Server episodes own progress. A step can be visited without asserting that an event took place.
async function pharmacyVisitRun(row, current, stop) {
  if (!row.kind.startsWith("pharmacy.")) return null;
  const params = {patient: row.patient_id, visit: row.visit_id};
  const read = () => api("hc/pharmacy/visit-run", params);
  const matches = (data, version, status) => pharmacyRunMatches(row, data, version, status);
  let run = await read();
  if (!matches(run) || typeof run.supported !== "boolean") throw new Error();
  if (!run.supported) return null;
  const phase = () => run.episode?.phase || "planned";
  if (["cancelled", "visit_finished"].includes(phase())) throw new Error();
  const opened = phase();
  const versions = () => ({visit: row.visit_id, expected_visit_version: row.version,
    expected_episode_version: run.episode?.version ?? null});
  const depart = () => ["planned", "blocked"].includes(phase());
  const options = () => el("div", null, "visit-run-options");
  const button = (label, onclick) => el("button", label, "button", {type: "button", onclick});
  const message = el("p", "", "record-result", {role: "status"});
  const accompany = options(), receipt = options(), arrival = options(), follow = options(), gaps = options();
  const ixNotice = el("section", null, "rx-visit-instruction-changes", {"aria-label": "追加指示の変更・確認事項", hidden: true});
  // Going along with a house call and receiving a prescription happen during the visit, in no fixed order.
  // Their headings show the latest answers next to the arrival action.
  const fold = title => {
    const state = chip("");
    const box = el("details", null, "hc-details visit-run-fold", el("summary", null, "", state, el("span", title)));
    return {box, state};
  };
  const joining = fold("往診への同行"), receiving = fold("処方箋の受け取り");
  joining.box.append(accompany);
  receiving.box.append(receipt);
  // The form for a receipt starts from the time and the doctor known when it is opened, not when the visit began.
  let receipts = null;
  const openReceipts = renew => {
    if (receipts && (!renew || hasEditors(receipts))) return;
    const next = visitReceipts(row, current, changed);
    receipts?.remove();
    receiving.box.append(next);
    receipts = next;
  };
  receiving.box.ontoggle = () => {if (receiving.box.open) openReceipts(false);};
  const mark = (part, text, done) => {
    part.state.textContent = text;
    part.state.className = done ? "chip chip-done" : "chip";
  };
  let busy = false, sending = null, refreshing = false, turn = 0, navigate, finishButton;
  const labels = {accompany: "往診に同行したか", accompany_who: "同行した医師か医療機関",
    absence: "同行しない理由", receipt: "処方箋を受け取ったか"};
  function missing(fields) {
    const keys = fields.filter(key => Object.hasOwn(labels, key));
    if (!keys.length) return false;
    if (finishButton) finishButton.disabled = true;
    gaps.replaceChildren(el("h4", "足りない記録"));
    for (const key of keys) gaps.append(button(labels[key], () => {
      navigate("onsite");
      (key === "receipt" ? receiving : joining).box.open = true;
      if (key === "receipt") openReceipts(false);
      const target = key === "receipt" ? receipt : accompany;
      const field = key === "absence" ? target.querySelector("select") : target.querySelector("input");
      (field || target.querySelector("button"))?.focus();
    }));
    return true;
  }
  function summary() {
    const names = {entry: "入力", dispensing: "調剤・監査", delivery: "配達", drug_history: "薬歴", report: "報告書"};
    const states = {none: ["なし", "muted"], open: ["まだ", ""], done: ["済み", "done"], blocked: ["中断", "warn"]};
    // A report ID can refer to either form. The visit record identifies the right visit in both cases.
    const history = run.followup.find(item => item.kind === "drug_history");
    const workTarget = {...params, date: row.visit_date, time: row.start_time, created: row.created_at, current: careRangeGuard()};
    const register = section => pharmacyOpenRegister(workTarget, section);
    const record = documents => {
      if (history?.ids?.length !== 1) return register("records");
      return openRegisterSearchHit({source: "records", patient_id: row.patient_id, record_id: history.ids[0]}, "records",
        {caption: "この訪問の記録", documentsForVisit: documents ? row.visit_id : null, workTarget});
    };
    const orders = run.followup.find(item => item.kind === "dispensing")?.ids;
    const open = {entry: () => register("prescriptions"),
      dispensing: () => setScreen("pharmacy.dispensing", {...params, workTarget,
        order: orders?.length === 1 ? orders[0] : null}),
      delivery: () => openVisitTasks(row),
      drug_history: () => record(false), report: () => {
        const kind = "pharmacy.visit_report";
        const existing = run.followup.some(item => item.kind === "report" && item.ids.length);
        if (documentOpener(kind) || (existing && hc.meta?.documents?.[kind])) return record(true);
        return register("reports");
      }};
    follow.replaceChildren();
    for (const item of run.followup) {
      const parts = [el("span", names[item.kind]), chip(...states[item.state])];
      follow.append(item.state === "none" ? el("div", null, "visit-run-work", ...parts) :
        el("button", null, "button visit-run-work", {type: "button",
          onclick: () => explainPatientScope(follow, row.patient_id) || open[item.kind]()}, ...parts));
    }
    gaps.replaceChildren();
    if (!missing(run.missing) && finishButton) finishButton.disabled = false;
    const sheet = run.instruction_changes?.visit_sheet || run.instruction_changes;
    const ixItems = Array.isArray(sheet?.items) ? sheet.items : [];
    const blocked = Array.isArray(run.blocked_reasons) ? run.blocked_reasons
      : Array.isArray(run.instruction_changes?.dispensing_board?.blocking_reasons)
      ? run.instruction_changes.dispensing_board.blocking_reasons : [];
    if (ixItems.length || blocked.length) {
      const list = el("ul", null, "rx-ix-changes-list",
        ...ixItems.map(item => el("li", null, "",
          chip(item.check_required || item.unconfirmed ? "要確認" : "変更あり", "warn"),
          el("span", item.summary || `${item.label || item.kind}`))),
        ...blocked.map(item => el("li", null, "hc-caution",
          chip("確認待ち", "warn"),
          el("span", typeof item === "string" ? item : (item.summary || `${item.label || item.kind || "追加指示"}：${item.reason || "要確認"}`)))));
      ixNotice.replaceChildren(
        el("h4", "追加指示の変更・確認事項"),
        list,
        button("処方で確認する", () => explainPatientScope(ixNotice, row.patient_id) || register("prescriptions")),
      );
      ixNotice.hidden = false;
    } else {
      ixNotice.replaceChildren();
      ixNotice.hidden = true;
    }
  }
  function draw() {
    arrival.replaceChildren();
    if (phase() !== "onsite") arrival.append(button("到着を記録", () => write("progress", {to: "onsite"})));
    else arrival.append(el("p", "到着を記録済み"));
    receipt.replaceChildren(el("p", {yes: "受け取り済み", no: "受け取りなしを記録済み", unknown: "受け取りは未記録"}[run.receipt.state]));
    if (run.receipt.waiting) receipt.append(el("p", "処方の入力待ち　" + run.receipt.waiting + "件"));
    if (run.receipt.state === "unknown") receipt.append(button("受け取りなし", () => write("save", {receipt: "no"})));
    if (run.receipt.state === "no") receipt.append(button("未記録に戻す", () => write("save", {receipt: "unknown"})));
    mark(receiving, {yes: "受け取り済み", no: "受け取りなし", unknown: "未記録"}[run.receipt.state], run.receipt.state !== "unknown");
    summary();
  }
  async function changed() {
    if (!current() || phase() === "visit_finished") return;
    const id = ++turn;
    refreshing = true;
    try {
      const latest = await read();
      if (!current() || id !== turn) return;
      if (!matches(latest) || !latest.supported || latest.episode?.version !== run.episode?.version) throw new Error();
      run = latest;
      draw();
    } catch {
      if (current() && id === turn) stop("訪問の進みを確認できませんでした。");
    } finally {if (id === turn) refreshing = false;}
  }
  // The answer was lost. The visit itself tells whether this input was stored; anything else stays unknown.
  async function readBack(values, body, lost) {
    message.textContent = "保存結果を確認しています…";
    const latest = await read().catch(() => {throw lost;});
    if (!matches(latest, body.expected_visit_version) || !latest.supported) throw lost;
    const version = latest.episode?.version ?? null;
    // A write that still arrives after this meets the same expected version, so trying again cannot store it twice.
    if (version === body.expected_episode_version) throw new Error("もう一度お試しください。");
    if (version > (body.expected_episode_version ?? 0) && (!values.to || latest.episode.phase === values.to) &&
        (!values.receipt || latest.receipt.state === values.receipt) &&
        (!values.accompany || Object.entries(values.accompany).every(([key, value]) => latest.accompany[key] === value))) return latest;
    throw lost;
  }
  // Like marking a handover, these taps are explicit writes, without a second confirmation dialog.
  async function write(op, values, after) {
    if (!current() || busy || refreshing || phase() === "visit_finished") return;
    if (!hc.actor) {message.textContent = "操作者を選んでください。"; return;}
    let settle;
    busy = true;
    sending = new Promise(resolve => {settle = resolve;});
    ++turn;
    const body = {...versions(), ...values};
    message.textContent = "保存しています…";
    const section = message.closest(".visit-run-stage");
    section.setAttribute("aria-busy", "true");
    section.inert = true;
    try {
      const saved = await hcPost("pharmacy/visit-run." + op, body, {quiet: true,
        verify: data => matches(data.run, body.expected_visit_version) && data.run.supported &&
          data.run.episode?.version > (body.expected_episode_version ?? 0) &&
          (!values.to || data.run.episode.phase === values.to) &&
          (!values.receipt || data.run.receipt.state === values.receipt) &&
          (!values.accompany || data.run.accompany.state === values.accompany.state)}).then(data => data.run, error => {
        if (error.code !== "outcome_unknown" || !current()) throw error;
        return readBack(values, body, error);
      });
      if (!current()) return;
      run = saved;
      draw();
      if (values.accompany) {
        // Who was joined decides the doctor a receipt starts from.
        if (receipts) openReceipts(true);
        drawAccompany();
        if (!accompany.querySelector("details")) {
          section.inert = false;
          (accompany.querySelector("select") || accompany.querySelector("input"))?.focus();
        }
      }
      message.textContent = "保存しました。";
      busy = false;
      after?.();
    } catch (error) {
      if (!current()) return;
      const text = "保存できていません。" + error.message;
      if (["version_conflict", "outcome_unknown", "not_found"].includes(error.code)) stop(text);
      else {
        message.textContent = text;
        // On a phone the button at the foot can be a full screen below this line.
        message.scrollIntoView?.({block: "center"});
      }
    } finally {
      busy = false;
      section.removeAttribute("aria-busy");
      if (current()) section.inert = false;
      sending = null;
      settle();
    }
  }

  function drawAccompany() {
    const a = run.accompany;
    const empty = {external_id: null, organization_id: null, doctor: "", organization: "", house_call_time: "",
      joined_time: "", left_time: "", absence: "", absence_note: ""};
    const choose = (label, values) => button(label, () => {
      if (hasEditors(accompany)) {message.textContent = "入力した同行の内容を先に保存してください。"; return;}
      if (values.state === a.state && (values.state === "yes" ?
        !values.external_id || values.external_id === a.external_id : !values.absence || values.absence === a.absence)) {
        const details = accompany.querySelector("details");
        if (details) details.open = true;
        (accompany.querySelector("select") || accompany.querySelector("input"))?.focus();
        return;
      }
      return write("save", {accompany: {...empty, ...values}});
    });
    accompany.replaceChildren();
    mark(joining, {yes: "同行", no: "同行しない", unknown: "未記録"}[a.state], a.state !== "unknown");
    for (const call of run.planned_calls) accompany.append(choose(
      [call.start_time, call.organization].filter(Boolean).join(" ") + "の往診に同行する",
      {state: "yes", external_id: call.external_id, organization_id: call.organization_id,
        organization: call.organization, house_call_time: call.start_time}));
    accompany.append(choose("往診に同行する", {state: "yes"}), choose("往診の予定なし", {state: "no", absence: "no_house_call"}),
      choose("同行しない", {state: "no"}));
    if (a.state === "unknown") return;
    const reasons = {no_house_call: "往診の予定なし", schedule: "日程が合わない", other: "その他"};
    const yes = a.state === "yes";
    accompany.append(el("p", "記録済み　" + (yes ? ["同行", a.organization, a.doctor, a.house_call_time].filter(Boolean).join(" ・ ") :
      reasons[a.absence] || "同行しない")));
    const form = el("form", null, "hc-form");
    const values = {};
    const add = (key, label, type = "text") => {
      const input = el("input", null, "", {name: key, type, value: a[key] || "", autocomplete: "off"});
      values[key] = input;
      form.append(el("label", label, "hc-field", input));
    };
    if (yes) {
      add("doctor", "医師"); add("organization", "医療機関");
      add("house_call_time", "往診時刻", "time"); add("joined_time", "合流時刻", "time"); add("left_time", "別れた時刻", "time");
    } else {
      values.absence = el("select", null, "", {name: "absence"}, el("option", "選んでください", "", {value: ""}),
        ...Object.entries(reasons).map(([value, label]) => el("option", label, "", {value})));
      values.absence.value = a.absence;
      form.append(el("label", "同行しない理由", "hc-field", values.absence));
      add("absence_note", "理由の補足（その他の場合は必須）");
    }
    form.append(el("button", "同行の内容を保存", "button", {type: "submit"}));
    const reset = guardForm(form, "同行の内容", dirty => {message.textContent = dirty ? "保存できていません。" : "";});
    bindEditorDraft(form, ["visitAccompany", row.patient_id, row.visit_id, row.version, row.visit_date, run.episode?.version ?? null,
      a.state, a.external_id ?? null, a.organization_id ?? null]);
    form.onsubmit = event => {
      event.preventDefault();
      const next = {...a};
      for (const [key, input] of Object.entries(values)) next[key] = input.value.trim();
      if (next.organization !== a.organization) next.organization_id = next.external_id = null;
      return write("save", {accompany: next}, reset);
    };
    if (run.missing.some(key => ["absence", "accompany_who"].includes(key))) accompany.append(form);
    else accompany.append(el("details", null, "hc-details", el("summary", "同行の内容・時刻を直す"), form));
  }
  drawAccompany();
  draw();
  return {
    steps: VISIT_RUN_STEPS,
    initial: ["onsite", "departed"].includes(phase()) ? "onsite" : "prepare",
    depart, departNow: after => write("progress", {to: "departed"}, after),
    next: slot => slot === "prepare" ? depart() ? "出発を記録して訪問中へ" : "訪問中へ" : null,
    className: "visit-run-pharmacy",
    panes: [["events", "到着・受取"], ["rx", "処方"], ["notes", "聞き取り"]],
    defaultPane: "rx",
    paneForTarget(target) {
      if (target?.closest(".visit-run-events")) return "events";
      if (target?.closest(".visit-run-extras")) return "notes";
      return "rx";
    },
    stage(slot, go) {
      navigate = go;
      if (slot === "onsite") return el("div", null, "visit-run-events", ixNotice, arrival, joining.box, receiving.box);
      if (slot === "followup") return el("div", null, "visit-run-follow", follow, gaps);
      return null;
    },
    after(slot) {
      if (slot !== "onsite") return null;
      return el("div", null, "visit-run-extras", pharmacyHomeObservations(row.patient_id, current, {visit: row}),
        visitProposals(row, current, changed));
    },
    // The arrival recorded on the day of the visit is when the visit began, in the time of the office.
    times() {
      const at = run.episode?.onsite_at;
      const local = at ? new Date((at + 9 * 3600) * 1000).toISOString() : "";
      return local.slice(0, 10) === row.visit_date ? {actual_start_time: local.slice(11, 16)} : {};
    },
    shown(slot, section) {
      message.remove();
      section.prepend(message);
      if (slot === "followup") summary();
    },
    missing,
    bindFinish(button) {
      finishButton = button;
      button.disabled = Boolean(gaps.children.length);
    },
    saving: () => busy || refreshing,
    // Settles once a write that is on its way has been answered, whether or not this editor is still open.
    sending: () => sending,
    progressed: () => phase() !== opened,
    incomplete: () => busy || refreshing || Boolean(gaps.children.length),
    focusMissing: () => gaps.querySelector("button")?.focus(),
    completed(saved) {
      run = saved;
      ++turn;
      summary();
      return follow;
    },
    finish({status, ...values}) {
      return {op: "pharmacy/visit-run.finish", body: {...versions(), values},
        verify: (saved, record) => matches(saved, record?.version, status) && saved.visit.staff_id === record?.staff_id &&
          saved.episode?.phase === "visit_finished",
        async recorded() {
          const latest = await read();
          return current() && latest.supported && matches(latest, latest.visit?.version, status) &&
            latest.visit.version > row.version && latest.visit.staff_id === values.staff_id &&
            latest.episode?.phase === "visit_finished";
        }};
    },
  };
}
