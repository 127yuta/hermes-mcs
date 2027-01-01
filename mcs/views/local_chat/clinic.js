"use strict";
// 訪問クリニックの要請・指示・連絡を「今日」と患者画面へ戻れるようにする（#2015）。
// Uses the core's el, api, hcPost and hc from homecare.js; routes live under api/hc/clinic/.
// 画面は増やさない: 今日の行と患者の診療タブに集約し、職種の選択画面や別ボードは作らない。

function clinicStaff() {
  return hc.staff.find(row => row.staff_id === hc.actor);
}
function clinicPhysician() {
  const staff = clinicStaff();
  return !!staff?.active && staff.qualifications?.includes("core.physician");
}
function clinicCanWrite() {
  // ループバックの手動起動でも職員を選べば記録できる。許否はサーバーの書込みが資格と版で決める。
  return hc.enabled && !hc.readOnly && !!hc.actor;
}
function clinicWriteLevel(level) {
  const order = {readonly: 0, nonclinical_write: 1, clinical_draft: 2, clinical_confirm: 3};
  return (order[hc.meta?.write_level] || 0) >= (order[level] || 0);
}
let clinicPatientCache = null;
async function clinicPatientChoices() {
  // 患者の再検索は要らない: 選択肢は事業所の台帳から1度だけ読む。
  if (!clinicPatientCache) {
    clinicPatientCache = api("hc/patients", {choices: 1}).then(data =>
      (data.items || data.rows || data.patients || []).filter(row => row && row.patient_id != null)).catch(() => []);
  }
  return clinicPatientCache;
}
function clinicFillPatients(select, fixedPatient = null) {
  return clinicPatientChoices().then(rows => {
    for (const patient of rows) {
      select.append(el("option", patient.name || `患者ID ${patient.patient_id}`, "", {value: String(patient.patient_id),
        selected: fixedPatient === patient.patient_id ? "selected" : null}));
    }
    return rows;
  });
}
function clinicPatients() {
  const rows = typeof ledgerPatients === "function" ? ledgerPatients() : hc.patients || [];
  return rows.filter(row => row && row.patient_id != null && row.active !== 0);
}
function clinicPatientName(patientId, row = null) {
  if (patientId == null) return "";
  if (row?.patient_name) return row.patient_name;
  const found = clinicPatients().find(item => item.patient_id === patientId);
  return found?.name || `患者ID ${patientId}`;
}
function clinicKey(tag) {
  return `${Date.now()}-${tag}-${newRequestKey()}`;
}
function clinicStampValue(input) {
  return input?.value || "";
}
function clinicLocalStamp(date = new Date()) {
  const pad = number => String(number).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}
function clinicElapsed(minutes) {
  if (!Number.isSafeInteger(minutes)) return "";
  if (minutes < 60) return `${minutes}分経過`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}時間${minutes % 60 ? `${minutes % 60}分` : ""}経過`;
  return `${Math.floor(hours / 24)}日経過`;
}
function clinicDeadlineText(deadline) {
  if (!deadline) return "期限の記録なし";
  const day = deadline.slice(0, 10), time = deadline.slice(11);
  const today = siteToday();
  const label = day === today ? "今日" : dayLabel(day);
  return `${day < today ? "期限経過" : "期限"} ${label}${time ? " " + time : ""}`;
}
// 要請の未完了の理由と次の行動。状態はサーバーの実効状態をそのまま使い、緊急度はここで決めない。
function clinicRequestReason(row) {
  if (row.visit_cancelled) return "結んだ往診が中止になりました。再度の判断が要ります";
  return {matching: "患者の照合が済んでいません", triage: "医師の確認を待っています",
    callback: "折り返しの連絡を待っています", dispatch: "往診の実施を待っています"}[row.effective_state] || "";
}
function clinicRequestAction(row) {
  return row.next_action || {matching: "患者を照合する", triage: "医師が判断する",
    callback: "折り返しの結果を記録する", dispatch: "往診を実施する"}[row.effective_state] || "";
}
// The focus a row action hands to the clinic tab: read once by the next render, then dropped.
let clinicFocus = null;
function clinicOpenPatient(patientId, focus, back) {
  clinicFocus = focus;
  return openPatient(patientId, {back, tab: "clinic.care"});
}

function clinicRequestFacts(row) {
  const facts = el("div", null, "clinic-facts");
  const name = row.patient_id != null ? clinicPatientName(row.patient_id, row) : (row.patient_hint ? `患者未定（${row.patient_hint}）` : "患者未定");
  facts.append(el("div", null, "clinic-reason", el("strong", "往診の要請"), el("span", name),
    row.reason ? el("span", row.reason) : null));
  const meta = [clinicDeadlineText(row.deadline),
    row.assignee_name ? `担当　${row.assignee_name}` : "担当未割当",
    clinicElapsed(row.elapsed_minutes)].filter(Boolean);
  facts.append(el("div", null, "clinic-meta", ...meta.map(text => el("span", text))));
  const reason = clinicRequestReason(row);
  if (reason) facts.append(el("div", null, "clinic-meta", el("span", reason),
    el("span", `次: ${clinicRequestAction(row)}`)));
  return facts;
}
function clinicNoticeFacts(row) {
  const facts = el("div", null, "clinic-facts");
  facts.append(el("div", null, "clinic-reason", el("strong", "指示書の連絡"),
    el("span", clinicPatientName(row.patient_id, row)), el("span", row.matter || "")));
  const meta = [row.organization_name ? `宛先　${row.organization_name}` : "",
    row.told_on ? `伝達 ${longDay(row.told_on)}` : "未伝達",
    row.answer_needed && !row.answered_on ? "回答待ち" : !row.confirmed_on ? "受領確認待ち" : "",
    row.needs_reconfirm ? "指示書が改訂されました。再確認が要ります" : ""].filter(Boolean);
  facts.append(el("div", null, "clinic-meta", ...meta.map(text => el("span", text))));
  return facts;
}

// ---------- Shared write helpers ----------
function clinicWriteProblem(area, error, verb = "保存") {
  const note = area.querySelector(".record-result") || el("p", null, "record-result", {role: "status"});
  if (!note.isConnected) area.append(note);
  note.textContent = saveProblemText(error, verb);
  note.focus?.();
}
function clinicResultNote(area, text) {
  const note = area.querySelector(".record-result") || el("p", null, "record-result", {role: "status"});
  if (!note.isConnected) area.append(note);
  note.textContent = text;
}

// ---------- Request detail: inline operations on one row ----------
// Shows 患者・依頼元・発生/受電・原文（理由）・次回の対応 and the operations the actor can do now.
// 操作は1つずつ。医師以外に医師の確定は出さず、理由だけを示す。
function clinicRequestDetail(row, live, reload) {
  const box = el("div", null, "clinic-detail");
  const lines = [
    ["依頼元", row.requester],
    ["発生", row.occurred_at?.replace("T", " ")],
    ["受電", row.received_at?.replace("T", " ")],
    ["入力元", {phone: "電話", mcs: "MCS", other: "その他"}[row.source] || row.source],
    row.source_ref ? ["原文の参照", row.source_ref] : null,
    ["理由", row.reason],
    row.patient_hint ? ["患者の手がかり", row.patient_hint] : null,
    row.next_action ? ["次の対応", row.next_action] : null,
  ].filter(Boolean);
  box.append(el("dl", null, "clinic-request-lines",
    ...lines.flatMap(([term, text]) => [el("dt", term), el("dd", text || "—")])));
  const reason = clinicRequestReason(row);
  if (reason) box.append(el("p", reason, "clinic-incomplete"));
  const ops = el("div", null, "clinic-ops");
  box.append(ops);
  if (!clinicCanWrite()) return box;

  // 照合: 患者未定のままの要請へ人が患者を結ぶ。自動紐付けはしない。
  if (row.effective_state === "matching" && clinicWriteLevel("nonclinical_write")) {
    const form = el("form", null, "hc-form clinic-op-form");
    const select = el("select", null, "", {name: "patient"});
    select.append(el("option", "患者を選んでください", "", {value: ""}));
    void clinicFillPatients(select);
    const submit = el("button", "この患者と照合する", "button button-primary", {type: "submit"});
    form.append(el("label", null, "clinic-field", el("span", "患者"), select), submit);
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (!live()) return;
      const patient = Number.parseInt(select.value, 10);
      if (!patient) return clinicWriteProblem(box, {message: "患者を選んでください。", code: "invalid_fields"}, "照合");
      submit.disabled = true;
      try {
        await hcPost("clinic/request.match", {id: row.request_id, patient, expected_version: row.version});
        clinicResultNote(box, "照合しました。");
        await reload();
      } catch (error) {
        submit.disabled = false;
        clinicWriteProblem(box, error, "照合");
      }
    });
    ops.append(form);
  }

  // 引継ぎ: 担当・次の対応・期限の編集。どの職員でもでき、版を上げて残る。
  if (!["phone_done", "withdrawn", "visited"].includes(row.effective_state) && clinicWriteLevel("nonclinical_write")) {
    const toggle = el("button", "担当・引継ぎを編集", "text-button", {type: "button"});
    const holder = el("div", null, "clinic-op-holder", {hidden: true});
    toggle.onclick = () => {
      holder.hidden = !holder.hidden;
      if (!holder.hidden && !holder.firstChild) holder.append(clinicAssignForm(row, live, reload));
    };
    ops.append(toggle, holder);
  }

  // 医師の確定: 折返し・電話完結・取下げ。医師以外には理由だけを見せて操作は出さない。
  if (["triage", "callback"].includes(row.effective_state)) {
    if (clinicPhysician() && clinicWriteLevel("clinical_confirm")) {
      const group = el("div", null, "clinic-decide", {role: "group", "aria-label": "医師の判断"});
      for (const [decision, label] of [["callback", "折り返しへ"], ["phone_done", "電話で完結"], ["withdrawn", "取下げ"]]) {
        const button = el("button", label, decision === "phone_done" ? "button button-primary" : "button", {type: "button"});
        button.onclick = async () => {
          if (!live()) return;
          button.disabled = true;
          try {
            await hcPost(`clinic/request.decide`, {id: row.request_id, decision, expected_version: row.version});
            clinicResultNote(box, "記録しました。");
            await reload();
          } catch (error) {
            button.disabled = false;
            clinicWriteProblem(box, error, "記録");
          }
        };
        group.append(button);
      }
      ops.append(group);
    } else if (!clinicPhysician()) {
      ops.append(el("p", "医師の確認を待っています。医師が折り返し・完結・往診を判断します。", "hc-quiet"));
    }
  }

  // 往診への転換: 医師だけ。要請と訪問を同じ操作で結ぶ。
  if (["triage", "callback"].includes(row.effective_state) && row.patient_id != null &&
      clinicPhysician() && clinicWriteLevel("clinical_confirm")) {
    const toggle = el("button", "往診へ進める", "text-button", {type: "button"});
    const holder = el("div", null, "clinic-op-holder", {hidden: true});
    toggle.onclick = () => {
      holder.hidden = !holder.hidden;
      if (!holder.hidden && !holder.firstChild) holder.append(clinicDispatchForm(row, live, reload));
    };
    ops.append(toggle, holder);
  }
  return box;
}
function clinicAssignForm(row, live, reload) {
  const form = el("form", null, "hc-form clinic-op-form");
  const staff = el("select", null, "", {name: "assignee"});
  staff.append(el("option", "担当なし", "", {value: ""}));
  for (const person of hc.staff.filter(item => item.active)) {
    staff.append(el("option", person.name, "", {value: String(person.staff_id),
      selected: person.staff_id === row.assignee_id ? "selected" : null}));
  }
  const action = el("input", null, "", {name: "next_action", type: "text", value: row.next_action || "", maxLength: 200});
  const deadline = el("input", null, "", {name: "deadline", type: "datetime-local",
    value: row.deadline ? row.deadline.slice(0, 16) : ""});
  const submit = el("button", "引継ぎを保存", "button button-primary", {type: "submit"});
  form.append(
    el("label", null, "clinic-field", el("span", "担当"), staff),
    el("label", null, "clinic-field", el("span", "次の対応"), action),
    el("label", null, "clinic-field", el("span", "期限"), deadline),
    submit);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (!live()) return;
    submit.disabled = true;
    const values = {assignee_id: staff.value ? Number.parseInt(staff.value, 10) : null,
      next_action: action.value, deadline: deadline.value};
    try {
      await hcPost("clinic/request.assign", {id: row.request_id, values, expected_version: row.version});
      clinicResultNote(form, "引継ぎを保存しました。");
      await reload();
    } catch (error) {
      submit.disabled = false;
      clinicWriteProblem(form, error, "保存");
    }
  });
  return form;
}
function clinicDispatchForm(row, live, reload) {
  const form = el("form", null, "hc-form clinic-op-form");
  const today = siteToday();
  const date = el("input", null, "", {name: "visit_date", type: "date", value: today, required: "required"});
  const start = el("input", null, "", {name: "start_time", type: "time"});
  const staff = el("select", null, "", {name: "staff"});
  for (const person of hc.staff.filter(item => item.active && item.qualifications?.includes("core.physician"))) {
    staff.append(el("option", person.name, "", {value: String(person.staff_id),
      selected: person.staff_id === hc.actor ? "selected" : null}));
  }
  const memo = el("input", null, "", {name: "memo", type: "text", maxLength: 200, placeholder: "メモ（任意）"});
  const submit = el("button", "往診を登録して結ぶ", "button button-primary", {type: "submit"});
  form.append(
    el("label", null, "clinic-field", el("span", "往診の日付"), date),
    el("label", null, "clinic-field", el("span", "開始時刻"), start),
    el("label", null, "clinic-field", el("span", "往診の担当"), staff),
    el("label", null, "clinic-field", el("span", "メモ"), memo),
    submit);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (!live()) return;
    if (!date.value) return clinicWriteProblem(form, {message: "往診の日付を入れてください。", code: "invalid_fields"}, "登録");
    submit.disabled = true;
    if (!staff.value) return clinicWriteProblem(form, {message: "往診の担当を選んでください。", code: "invalid_fields"}, "登録");
    const values = {visit_date: date.value, staff_id: Number.parseInt(staff.value, 10), status: "planned", memo: memo.value || ""};
    if (start.value) values.start_time = start.value;
    try {
      await hcPost("clinic/request.dispatch", {id: row.request_id, values, expected_version: row.version,
        request_key: clinicKey("dispatch")});
      clinicResultNote(form, "往診へ進めました。");
      await reload();
    } catch (error) {
      submit.disabled = false;
      clinicWriteProblem(form, error, "登録");
    }
  });
  return form;
}

// ---------- Request creation ----------
// 受付の記録。患者が分かっていれば結び、分からなければ手がかりだけで照合待ちへ。
function clinicCreateForm(live, reload, fixedPatient = null) {
  const form = el("form", null, "hc-form clinic-op-form clinic-create");
  const now = clinicLocalStamp();
  const patientSelect = el("select", null, "", {name: "patient"});
  patientSelect.append(el("option", "患者は未定（照合待ち）", "", {value: ""}));
  void clinicFillPatients(patientSelect, fixedPatient);
  const hint = el("input", null, "", {name: "patient_hint", type: "text", maxLength: 100,
    placeholder: "患者の手がかり（氏名・施設・部屋など、任意）"});
  const requester = el("input", null, "", {name: "requester", type: "text", maxLength: 100, required: "required",
    placeholder: "依頼元（家族・施設など）"});
  const reason = el("textarea", null, "", {name: "reason", rows: 3, maxLength: 500, required: "required",
    placeholder: "用件・原文の要約"});
  const occurred = el("input", null, "", {name: "occurred_at", type: "datetime-local", value: now, required: "required"});
  const sourceRef = el("input", null, "", {name: "source_ref", type: "text", maxLength: 200,
    placeholder: "原文の参照（任意）"});
  const submit = el("button", "要請を受け付ける", "button button-primary", {type: "submit"});
  if (fixedPatient != null) patientSelect.hidden = true;
  form.append(
    ...(fixedPatient != null ? [] : [el("label", null, "clinic-field", el("span", "患者"), patientSelect)]),
    el("label", null, "clinic-field", el("span", "患者の手がかり"), hint),
    el("label", null, "clinic-field", el("span", "依頼元"), requester),
    el("label", null, "clinic-field", el("span", "発生・受電"), occurred),
    el("label", null, "clinic-field", el("span", "用件"), reason),
    el("label", null, "clinic-field", el("span", "原文の参照"), sourceRef),
    submit);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (!live()) return;
    if (!requester.value.trim() || !reason.value.trim() || !occurred.value) {
      return clinicWriteProblem(form, {message: "依頼元・用件・発生時刻は必須です。", code: "invalid_fields"}, "受付");
    }
    submit.disabled = true;
    const patientId = fixedPatient != null ? fixedPatient : Number.parseInt(patientSelect.value, 10) || null;
    const values = {source: "phone", source_ref: sourceRef.value || "",
      occurred_at: occurred.value, received_at: occurred.value,
      requester: requester.value, reason: reason.value, patient_hint: hint.value || ""};
    if (patientId) values.patient_id = patientId;
    try {
      await hcPost("clinic/request.create", {values, request_key: clinicKey("create")});
      clinicResultNote(form, "要請を受け付けました。");
      form.reset();
      await reload();
    } catch (error) {
      submit.disabled = false;
      clinicWriteProblem(form, error, "受付");
    }
  });
  return form;
}

// ---------- Today board rows ----------
// 今日の同じ行に担当・経過・期限・次の行動を集約する。主操作は1つ（開く）、補助は必要時だけ。
function clinicTodayWork(screenSignal, contacts, origin, boardPlace) {
  const box = el("section", null, "today-board-part", {hidden: true, "aria-label": "訪問クリニックの要請と連絡"});
  let page = null, requestGeneration = 0, date = null;
  const live = () => box.isConnected && clinicCanWrite();
  function clear() {
    box.replaceChildren();
    box.hidden = true;
    page = null;
  }
  async function reload() {
    if (date) await load(date);
  }
  function rowOpen(row, remember) {
    const label = row.kind === "notice" ? "連絡を開く" : "要請を開く";
    const button = el("button", label, "text-button", {type: "button",
      "aria-label": [label, clinicPatientName(row.patient_id, row), row.reason || row.matter || ""].filter(Boolean).join("　")});
    button.onclick = () => {
      if (!live()) return;
      if (row.patient_id != null) {
        clinicOpenPatient(row.patient_id, {kind: row.kind, id: row.kind === "notice" ? row.notice_id : row.request_id}, remember(row));
      } else {
        // 患者未定の要請は詳細を行内で開き、照合をその場で行う。
        const detail = button.closest(".today-board-row")?.querySelector(".clinic-inline-detail");
        if (detail) {
          detail.hidden = !detail.hidden;
          if (!detail.hidden) detail.querySelector("select,button")?.focus();
        }
      }
    };
    return button;
  }
  function draw() {
    box.replaceChildren();
    if (!page) {box.hidden = true; return;}
    const title = el("h3", "訪問クリニックの要請と連絡", "", {tabIndex: -1});
    const list = el("ol", null, "care-records clinic-list");
    const remember = row => ({screen: "today", row: `clinic:${row.kind}:${row.kind === "notice" ? row.notice_id : row.request_id}`,
      changeWork: true, owner: "all", day: date, offset: 0});
    for (const row of page) {
      const identity = [clinicPatientName(row.patient_id, row) || row.patient_hint || "患者未定", row.reason || row.matter || ""].join("　");
      const li = el("li", null, "today-board-row", {"aria-label": identity,
        "data-board-row": `clinic:${row.kind}:${row.kind === "notice" ? row.notice_id : row.request_id}`});
      const facts = row.kind === "notice" ? clinicNoticeFacts(row) : clinicRequestFacts(row);
      const action = el("div", null, "clinic-action", el("div", null, "clinic-task", facts, rowOpen(row, remember)));
      li.append(action);
      if (row.kind === "request" && row.patient_id == null) {
        const inline = el("div", null, "clinic-inline-detail", {hidden: true},
          clinicRequestDetail(row, live, reload));
        li.append(inline);
      }
      list.append(li);
    }
    const note = el("p", null, "hc-quiet", {role: "status"});
    if (!page.length) note.textContent = "未処理の要請と連絡はありません。";
    // 受付の入口: 画面を増やさず、この部分の中で受け付ける。
    const createToggle = clinicCanWrite() && clinicWriteLevel("nonclinical_write") ?
      el("button", "要請を受け付ける", "text-button", {type: "button"}) : null;
    const createHolder = el("div", null, "clinic-op-holder", {hidden: true});
    if (createToggle) {
      createToggle.onclick = () => {
        createHolder.hidden = !createHolder.hidden;
        if (!createHolder.hidden && !createHolder.firstChild) createHolder.append(clinicCreateForm(live, reload));
      };
    }
    box.append(title, note, list, ...(createToggle ? [createToggle, createHolder] : []));
    box.hidden = false;
  }
  async function load(nextDate) {
    date = nextDate;
    const generation = ++requestGeneration;
    try {
      const [requests, notices] = await Promise.all([
        api("hc/clinic/requests", {open: "1"}),
        api("hc/clinic/notices", {open: "1"}),
      ]);
      if (generation !== requestGeneration || !box.isConnected) return;
      const rows = [
        ...(requests.items || []).map(row => ({...row, kind: "request"})),
        ...(notices.items || []).map(row => ({...row, kind: "notice"})),
      ];
      // 医師の行では未完了と前回からの変更（再確認が要る連絡）を先に。受付では受電順のまま。
      rows.sort((a, b) => {
        if (clinicPhysician()) {
          const weight = row => row.kind === "notice" && row.needs_reconfirm ? 0 : row.kind === "request" ? 1 : 2;
          if (weight(a) !== weight(b)) return weight(a) - weight(b);
        }
        const stamp = row => row.received_at || row.created_at || "";
        return (stamp(a) < stamp(b) ? -1 : stamp(a) > stamp(b) ? 1 : 0);
      });
      page = rows;
      draw();
    } catch (error) {
      if (generation !== requestGeneration || !box.isConnected) return;
      box.replaceChildren(readProblem("要請と連絡を読み込めませんでした。", error, () => load(date)));
      box.hidden = false;
    }
  }
  return {box, load, clear};
}

// ---------- Orders section (patient tab) ----------
const CLINIC_ORDER_STATUS = {cancelled: "取消", unconfirmed: "未確認", before: "開始前", soon: "期限接近",
  expired: "期限切れ", valid: "有効"};
function clinicOrderFacts(series) {
  const facts = el("div", null, "clinic-facts");
  const current = series.current;
  const kind = series.kind_label || series.kind || "指示書";
  facts.append(el("div", null, "clinic-reason", el("strong", kind),
    current ? el("span", `版 ${current.version_no}`) : el("span", "確定版なし"),
    current?.issuer_name ? el("span", current.issuer_name) : null));
  const pendingCount = (series.pending || []).length;
  const meta = [current?.issued_on ? `発行 ${longDay(current.issued_on)}` : "",
    current?.valid_until ? `期限 ${longDay(current.valid_until)}` : (current ? "期限の記録なし" : ""),
    current ? CLINIC_ORDER_STATUS[current.status] || "" : "",
    pendingCount ? `確認待ちの版 ${pendingCount}件` : ""].filter(Boolean);
  facts.append(el("div", null, "clinic-meta", ...meta.map(text => el("span", text))));
  return facts;
}
function clinicOrderDetail(series, live, reload) {
  const box = el("div", null, "clinic-detail");
  const list = el("ol", null, "clinic-order-versions");
  for (const version of series.versions || []) {
    const line = el("li", null, "clinic-order-version");
    const status = CLINIC_ORDER_STATUS[version.status] || "";
    line.append(el("div", null, "clinic-meta",
      el("span", `版 ${version.version_no}`),
      el("span", status),
      version.issued_on ? el("span", `発行 ${longDay(version.issued_on)}`) : null,
      version.valid_until ? el("span", `期限 ${longDay(version.valid_until)}`) : el("span", "期限の記録なし")));
    const unconfirmed = version.status === "unconfirmed";
    if (unconfirmed) {
      line.append(el("p", "医師の確認が済んでいません。確認されるまで確定版としては扱いません。", "clinic-incomplete"));
      if (clinicCanWrite() && clinicPhysician() && clinicWriteLevel("clinical_confirm")) {
        const confirm = el("button", `版 ${version.version_no} を確認して確定`, "button button-primary", {type: "button"});
        confirm.onclick = async () => {
          if (!live()) return;
          confirm.disabled = true;
          try {
            await hcPost("clinic/order.confirm", {series: series.series_id, version_no: version.version_no});
            clinicResultNote(box, "確定しました。");
            await reload();
          } catch (error) {
            confirm.disabled = false;
            clinicWriteProblem(box, error, "確定");
          }
        };
        line.append(confirm);
      } else if (!clinicPhysician()) {
        line.append(el("p", "医師の確定を待っています。", "hc-quiet"));
      }
    }
    list.append(line);
  }
  box.append(list);
  return box;
}

// ---------- Patient clinic tab ----------
// 同じ要請・指示・連絡へ患者画面から戻る。鍵などの詳細はここに出さない（通知・印刷・検索にも出さない）。
async function clinicPatientTab(patientId, current) {
  const box = el("div", null, "clinic-care");
  const live = () => current() && hc.patient === patientId;
  const message = el("p", null, "record-result", {role: "status"});
  box.append(el("p", "読込中…", "empty is-loading", {role: "status"}));
  async function reload() {
    if (!live()) return;
    await render();
  }
  async function render() {
    let requests, orders, notices;
    try {
      [requests, orders, notices] = await Promise.all([
        api("hc/clinic/requests", {patient: String(patientId)}),
        api("hc/clinic/orders", {patient: String(patientId)}),
        api("hc/clinic/notices", {patient: String(patientId)}),
      ]);
    } catch (error) {
      if (!live()) return;
      box.replaceChildren(readProblem("診療の記録を読み込めませんでした。", error, () => live() && render()));
      return;
    }
    if (!live()) return;
    box.replaceChildren();
    const focus = clinicFocus;
    clinicFocus = null;
    const sections = [];
    // 要請
    const requestList = el("ol", null, "care-records");
    const requestRows = requests.items || [];
    if (!requestRows.length) requestList.append(el("li", "この患者の要請はありません。", "hc-quiet"));
    for (const row of requestRows) {
      const li = el("li", null, "clinic-row", {"data-clinic-item": `request:${row.request_id}`});
      const facts = clinicRequestFacts(row);
      const open = el("button", "詳細", "text-button", {type: "button"});
      const detail = el("div", null, "clinic-inline-detail", {hidden: true});
      open.onclick = () => {
        detail.hidden = !detail.hidden;
        if (!detail.hidden && !detail.firstChild) detail.append(clinicRequestDetail(row, live, reload));
        if (!detail.hidden) detail.querySelector("button,select")?.focus();
      };
      li.append(el("div", null, "clinic-action", el("div", null, "clinic-task", facts, open)), detail);
      requestList.append(li);
    }
    const requestTitle = el("h3", "往診の要請", "", {tabIndex: -1});
    const createToggle = clinicCanWrite() && clinicWriteLevel("nonclinical_write") ?
      el("button", "この患者の要請を受け付ける", "text-button", {type: "button"}) : null;
    const createHolder = el("div", null, "clinic-op-holder", {hidden: true});
    if (createToggle) {
      createToggle.onclick = () => {
        createHolder.hidden = !createHolder.hidden;
        if (!createHolder.hidden && !createHolder.firstChild) {
          createHolder.append(clinicCreateForm(live, reload, patientId));
        }
      };
    }
    sections.push(el("section", null, "clinic-section", {"aria-label": "往診の要請"},
      requestTitle, requestList, ...(createToggle ? [createToggle, createHolder] : [])));
    // 指示書
    const orderList = el("ol", null, "care-records");
    const orderRows = orders.items || [];
    if (!orderRows.length) orderList.append(el("li", "この患者の指示書はありません。", "hc-quiet"));
    for (const row of orderRows) {
      const li = el("li", null, "clinic-row", {"data-clinic-item": `order:${row.row_id}`});
      const facts = clinicOrderFacts(row);
      const open = el("button", "詳細", "text-button", {type: "button"});
      const detail = el("div", null, "clinic-inline-detail", {hidden: true});
      open.onclick = () => {
        detail.hidden = !detail.hidden;
        if (!detail.hidden && !detail.firstChild) detail.append(clinicOrderDetail(row, live, reload));
      };
      li.append(el("div", null, "clinic-action", el("div", null, "clinic-task", facts, open)), detail);
      orderList.append(li);
    }
    sections.push(el("section", null, "clinic-section", {"aria-label": "指示書"},
      el("h3", "指示書", "", {tabIndex: -1}), orderList));
    // 宛先への連絡
    const noticeList = el("ol", null, "care-records");
    const noticeRows = notices.items || [];
    if (!noticeRows.length) noticeList.append(el("li", "この患者の連絡はありません。", "hc-quiet"));
    for (const row of noticeRows) {
      const li = el("li", null, "clinic-row", {"data-clinic-item": `notice:${row.notice_id}`});
      li.append(el("div", null, "clinic-action", el("div", null, "clinic-task", clinicNoticeFacts(row))));
      noticeList.append(li);
    }
    sections.push(el("section", null, "clinic-section", {"aria-label": "指示書の連絡"},
      el("h3", "指示書の連絡", "", {tabIndex: -1}), noticeList));
    box.append(message, ...sections);
    // 詳細から戻った行へ焦点を戻す: 一覧の絞込み・スクロールは画面を再検索せず同じタブへ戻る。
    if (focus) {
      const row = box.querySelector(`[data-clinic-item="${focus.kind}:${focus.id}"]`);
      const target = row?.querySelector("button");
      if (target) {
        target.click();
        target.focus({preventScroll: true});
        row.scrollIntoView?.({block: "center"});
      }
    }
  }
  await render();
  return box;
}

hc.registerModule("clinic", {
  canReadChangeWork: () => clinicWriteLevel("nonclinical_write"),
  todayChangeWork: clinicTodayWork,
  datedOps: ["clinic/request.create", "clinic/request.dispatch", "clinic/order.register", "clinic/notice.create"],
  patientTab: {
    key: "clinic.care", label: "診療",
    render(patientId, current) {
      return clinicPatientTab(patientId, current);
    },
  },
});
