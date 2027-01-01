"use strict";
// A focused field must stay in its own pane when the visit switches to a narrow layout.
const PHARMACY_VISIT_LAYOUT = {
  className: "visit-run-pharmacy",
  panes: [["events", "到着・受取"], ["rx", "処方"], ["notes", "聞き取り"]],
  defaultPane: "rx",
  paneForTarget(target) {
    if (target?.closest(".visit-run-side")) return "events";
    // The save result and its retry button are shared by prescriptions and notes.
    if (!target?.closest(".visit-run-main") || target.closest(".record-check-status")) return undefined;
    return target.closest(".visit-run-rx") ? "rx" : "notes";
  },
};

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
  const place = () => [phase(), run.episode?.departed_at, run.episode?.onsite_at].join();
  const opened = place();
  const versions = () => pharmacyRunVersions(row, run.episode);
  const interrupted = () => phase() === "blocked";
  const depart = () => phase() === "planned" || interrupted();
  const options = () => el("div", null, "visit-run-options");
  const button = (label, onclick) => el("button", label, "button", {type: "button", onclick});
  const message = el("p", "", "record-result", {role: "status"});
  const accompany = options(), receipt = options(), arrival = options(), follow = options(), gaps = options();
  const ixNotice = el("section", null, "rx-visit-instruction-changes record-result",
    {"aria-label": "追加指示の変更・確認事項", hidden: true});
  // Why the visit stopped, on the one step an interrupted visit can show.
  const pause = el("div", null, "visit-run-interrupted", {role: "note", "aria-label": "訪問の中断"});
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
  let busy = false, sending = null, refreshing = false, turn = 0, navigate, whenSaved, finishButton, blockReason = "";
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
    // #2042 件数だけでは完了や未関連を断定できない。受取未確認・なし明記・指図の記録なし・対象なしを理由で示す。
    const reasons = {receipt_unconfirmed: "受取の確認がまだ", order_partial: "一部の指図がまだ", no_receipt_declared: "受取なしと明記",
      receipt_without_entry: "受取済み・入力はまだ", entry_partial: "一部の入力がまだ", entered: "",
      order_not_linked: "原本は受取済み・対応する指図の記録なし", no_dispensing_target: "調剤の対象なし",
      delivery_partial: "一部の配達がまだ", no_delivery_work: "配達の仕事なし"};
    // Report numbers can overlap. Open the visit, never an untyped report number.
    const history = run.followup.find(item => item.kind === "drug_history");
    const workTarget = {...params, date: row.visit_date, time: row.start_time, created: row.created_at, current: careRangeGuard()};
    const register = section => pharmacyOpenRegister(workTarget, section);
    const record = () => {
      if (history?.ids?.length !== 1) return register("records");
      return openRegisterSearchHit({source: "records", patient_id: row.patient_id, record_id: history.ids[0]}, "records",
        {caption: "この訪問の記録", workTarget});
    };
    const orders = run.followup.find(item => item.kind === "dispensing")?.ids;
    const open = {entry: () => register("prescriptions"),
      dispensing: () => setScreen("pharmacy.dispensing", {...params, workTarget,
        order: orders?.length === 1 ? orders[0] : null}),
      delivery: () => openVisitTasks(row),
      drug_history: record, report: () => register("reports")};
    follow.replaceChildren();
    for (const item of run.followup) {
      const reason = reasons[item.reason];
      const parts = [el("span", names[item.kind]), chip(...states[item.state]),
        ...(reason ? [el("span", reason, "hc-quiet")] : [])];
      follow.append(item.state === "none" ? el("div", null, "visit-run-work", ...parts) :
        el("button", null, "button visit-run-work", {type: "button",
          onclick: () => explainPatientScope(follow, row.patient_id) || open[item.kind]()}, ...parts));
    }
    gaps.replaceChildren();
    if (!missing(run.missing) && finishButton) finishButton.disabled = false;
    const ix = rxWorkInstructionNotice(run, "visit_sheet");
    ixNotice.hidden = !ix.items.length;
    ixNotice.replaceChildren();
    if (ix.items.length) {
      ixNotice.append(el("h4", "追加指示の変更・確認事項"), rxWorkInstructionList(ix, workTarget),
        rxWorkInstructionSource(ix, workTarget) ||
        button("処方で確認する", () => explainPatientScope(ixNotice, row.patient_id) || register("prescriptions")));
    }
  }
  function draw() {
    arrival.replaceChildren();
    if (phase() === "onsite") arrival.append(el("p", "到着を記録済み"));
    else if (!interrupted()) arrival.append(button("到着を記録", () => write("progress", {to: "onsite"})));
    if (["departed", "onsite"].includes(phase()))
      arrival.append(el("button", "訪問を中断", "text-button", {type: "button", onclick: () => whenSaved(interrupt)}));
    pause.hidden = !interrupted();
    pause.replaceChildren(...interrupted() ? [
      el("p", "この訪問は中断しています。続けるには再出発を記録してください。", "state-note"),
      el("p", "中断の理由　" + (run.episode.blocked_reason || "記録なし"))] : []);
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
  // Interrupting is neither cancelling the visit nor stopping a recording. Each keeps its own control.
  async function interrupt() {
    if (!hc.actor) {message.textContent = "操作者を選んでください。"; return;}
    const version = run.episode.version;
    const reason = await reviewAction({title: "訪問を中断しますか？", accept: "中断を記録", owner: arrival,
      fields: [["患者", `${row.patient_name || ""}（患者ID ${row.patient_id}）`], ["訪問", visitWhen(row)], ["種類", kindLabel(row.kind)]],
      description: "訪問の予定は残ります。続けるときは再出発を記録します。" +
        (audioRecordingState(row.visit_id) ? "録音は続きます。止めるときは画面の下の帯で操作してください。" : ""),
      reason: {label: "中断の理由（必須）", limit: 500, value: blockReason}});
    if (!reason || version !== run.episode.version) return;
    blockReason = reason;
    return write("block", {reason}, () => {blockReason = ""; navigate("prepare");});
  }
  const reached = (op, values, episode) => op === "block" ?
    episode?.phase === "blocked" && episode.blocked_reason === values.reason : !values.to || episode?.phase === values.to;
  // A read can confirm the latest state, but another operator may have recorded the same change.
  async function readBack(op, values, body, lost) {
    message.textContent = "保存結果を確認しています…";
    const latest = await read().catch(() => {throw lost;});
    if (!matches(latest, body.expected_visit_version) || !latest.supported) throw lost;
    const version = latest.episode?.version ?? null;
    // A write that still arrives after this meets the same expected version, so trying again cannot store it twice.
    if (version === body.expected_episode_version) throw new Error("もう一度お試しください。");
    if (version > (body.expected_episode_version ?? 0) && reached(op, values, latest.episode) &&
        (!values.receipt || latest.receipt.state === values.receipt) &&
        (!values.accompany || Object.entries(values.accompany).every(([key, value]) => latest.accompany[key] === value))) return latest;
    throw lost;
  }
  // Like marking a handover, these taps are explicit writes, without a second confirmation dialog.
  async function write(op, values, after) {
    if (!current() || busy || refreshing || phase() === "visit_finished") return;
    if (!hc.actor) {message.textContent = "操作者を選んでください。"; return;}
    let answered;
    busy = true;
    sending = new Promise(resolve => {answered = resolve;});
    ++turn;
    message.textContent = "保存しています…";
    const section = message.closest(".visit-run-stage");
    section.setAttribute("aria-busy", "true");
    section.inert = true;
    try {
      const body = {...versions(), ...values};
      const {saved, reread} = await hcPost("pharmacy/visit-run." + op, body, {quiet: true,
        verify: data => matches(data.run, body.expected_visit_version) && data.run.supported &&
          data.run.episode?.version > (body.expected_episode_version ?? 0) &&
          reached(op, values, data.run.episode) &&
          (!values.receipt || data.run.receipt.state === values.receipt) &&
          (!values.accompany || data.run.accompany.state === values.accompany.state)}).then(data => ({saved: data.run}), async error => {
        if (error.code !== "outcome_unknown" || !current()) throw error;
        return {saved: await readBack(op, values, body, error), reread: true};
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
      message.textContent = reread ? "今回の保存結果は不明です。最新の記録を表示しています。" : "保存しました。";
      busy = false;
      after?.();
    } catch (error) {
      if (!current()) return;
      const text = error.code === "outcome_unknown" ? error.message : "保存できていません。" + error.message;
      if (["version_conflict", "outcome_unknown", "not_found"].includes(error.code)) {
        message.textContent = "";
        stop(text);
      } else {
        message.textContent = text;
        // On a phone the button at the foot can be a full screen below this line.
        message.scrollIntoView?.({block: "center"});
      }
    } finally {
      busy = false;
      section.removeAttribute("aria-busy");
      if (current()) section.inert = false;
      sending = null;
      answered();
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
    depart, interrupted, departNow: after => write("progress", {to: "departed"}, after),
    next: slot => slot === "prepare" ? interrupted() ? "再出発を記録して訪問中へ" :
      depart() ? "出発を記録して訪問中へ" : "訪問中へ" : null,
    ...PHARMACY_VISIT_LAYOUT,
    stage(slot, go, proceed) {
      navigate = go;
      if (slot === "onsite") whenSaved = proceed;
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
      // The narrow layout hides the arrival pane when the prescription or notes are selected.
      if (slot === "onsite") section.prepend(ixNotice);
      if (slot === "prepare") section.prepend(pause);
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
    progressed: () => place() !== opened,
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
