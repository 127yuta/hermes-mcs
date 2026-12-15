"use strict";
// Meetings belong to a single patient. Adding a meeting never ends a hospital stay or schedules a visit.
function meetingForm(patientId, record, saved) {
  const groups = [
    ["会議の日程", [
      ["kind", "会議の種類（必須）", "select", {"": "選択してください", ...hc.meta.meeting_kinds}],
      ["meeting_date", "開催日（必須）", "date"], ["place", "開催場所"],
      ["start_time", "開始", "time"], ["end_time", "終了", "time"],
      ["staff_ids", "出席する職員（会議の時間は訪問の空き時間から除外）", "attendees"],
    ]],
    ["照会とケアプラン", [
      ["meeting_reason", "開催の理由", "select", {"": "未選択", ...hc.meta.meeting_reasons}],
      ["caremanager_organization_id", "主催の居宅介護支援事業所", "organization", {"": "未選択"}],
      ["attendance", "出欠", "select", {"": "未定", ...hc.meta.meeting_attendance}],
      ["conveyed_note", "伝えたことの要点", "textarea"], ["decided_note", "決まったことの要点", "textarea"],
      ["careplan_received_on", "ケアプラン受取日", "date"],
    ]],
    ["退院と初回訪問", [
      ["discharge_planned_on", "退院予定日", "date"], ["first_visit_pref_date", "初回訪問の希望日", "date"],
      ["discharge_rx_note", "退院時の処方"], ["medication_handover", "薬の管理の申し送り", "textarea"],
    ]],
    ["申し送り", [["next_steps", "次にすること", "textarea"], ["note", "メモ", "textarea"]]],
  ];
  const form = recordForm("meeting", groups.flatMap(([, fields]) => fields), record, saved,
    {groups, fixed: {patient: patientId}});
  form.classList.add("meeting-form");
  const fieldFor = name => form.querySelector(`[name="${name}"]`);
  const org = fieldFor("caremanager_organization_id");
  const held = record?.caremanager_organization_id;
  if (held) org.append(el("option", `事業所ID ${held}（登録済み）`, "", {value: String(held)}));
  org.value = held ? String(held) : "";
  org.disabled = true;
  const status = el("span", "事業所を読み込んでいます。", "hc-quiet", {role: "status"});
  org.parentNode.append(status);
  api("hc/organizations").then(({items}) => {
    for (const entry of items) {
      if (entry.organization_id === held) {
        org.querySelectorAll("option")[1].textContent = entry.name;
      } else org.append(el("option", entry.name, "", {value: String(entry.organization_id)}));
    }
    org.disabled = false;
    if (items.length || held) status.remove();
    else status.textContent = "選べる事業所はありません。";
  }).catch(() => {status.textContent = "事業所を読み込めませんでした。この欄は変更されません。";});
  const kind = fieldFor("kind");
  const more = el("button", "ほかの会議の項目も入力", "text-button", {type: "button"});
  let expanded = false;
  const sync = () => {
    // Keep every already-entered answer visible, even if the user changes the kind halfway through.
    let hidden = false;
    for (const [index, code] of [[1, "core.care_team_meeting"], [2, "core.discharge_conference"]]) {
      const fields = groups[index][1];
      const entered = fields.some(([key]) => fieldFor(key).value);
      const set = fieldFor(fields[0][0]).closest(".hc-group");
      set.hidden = kind.value !== code && !entered && !expanded;
      hidden ||= set.hidden;
    }
    more.hidden = !hidden || !kind.value;
  };
  more.onclick = () => {
    const next = form.querySelector(".hc-group[hidden] select, .hc-group[hidden] input");
    expanded = true; sync(); next?.focus();
  };
  fieldFor("next_steps").closest(".hc-group").append(more);
  kind.onchange = sync; sync();
  form.querySelector('[name="discharge_planned_on"]').closest(".hc-group").append(
    el("p", "入院期間や訪問予定への反映は、会議を保存した後で選べます。", "hc-quiet"));
  return form;
}

function meetingStaff(id) {
  const person = hc.staff.find(staff => staff.staff_id === id);
  return person ? staffOptionLabel(person) : id ? `職員ID ${id}` : "担当未定";
}
function meetingFacts(meeting) {
  const date = value => value && dayLabel(value);
  return [
    ["場所", meeting.place], ["出席する職員", meeting.staff_ids.map(meetingStaff).join("、")],
    ["開催の理由", hc.meta.meeting_reasons?.[meeting.meeting_reason]],
    ["主催", meeting.organization_name || (meeting.caremanager_organization_id ? `事業所ID ${meeting.caremanager_organization_id}` : "")],
    ["伝えたこと", meeting.conveyed_note], ["決まったこと", meeting.decided_note],
    ["ケアプラン受取日", date(meeting.careplan_received_on)],
    ["退院予定日", date(meeting.discharge_planned_on)], ["初回訪問の希望日", date(meeting.first_visit_pref_date)],
    ["退院時の処方", meeting.discharge_rx_note], ["薬の管理の申し送り", meeting.medication_handover],
    ["次にすること", meeting.next_steps], ["メモ", meeting.note],
  ];
}

function firstVisitReview(fields, day, visits) {
  const spec = [["kind", "訪問の種類（必須）", "select", {"": "選択してください", ...hc.meta.visit_kinds}],
    ["staff_id", "担当職員", "staff"], ["start_time", "開始時刻", "time"]];
  const inputs = el("div", null, "meeting-visit", spec.map(item => field(item, null, "meeting-visit")));
  inputs.querySelector('[name="kind"]').required = true;
  const existing = visits.map(v => `${VISIT_STATUS[v.status] || "訪問"}　${v.start_time || "時刻未定"}　${kindLabel(v.kind)}　${meetingStaff(v.staff_id)}`);
  return {
    title: "初回訪問を予定しますか", fields: [...fields, ["訪問日", longDay(day)], ["同日の訪問", existing.join("\n") || "予定・実施の記録なし"]],
    description: existing.length ? "同日の訪問があります。別の訪問を追加するときだけ登録してください。" : "担当や時刻が未定でも、予定として登録できます。",
    accept: existing.length ? "別の訪問を追加" : "予定を登録", controls: [inputs], collect: () => formValues(inputs, spec),
  };
}

function meetingEntry(patient, meeting, refresh) {
  const kind = hc.meta.meeting_kinds?.[meeting.kind] || "会議";
  const date = longDay(meeting.meeting_date);
  const time = [meeting.start_time, meeting.end_time].join("〜");
  const subtitle = meeting.start_time || meeting.end_time ? `${date}　${time}` : date;
  const title = el("h4", kind);
  const entry = el("article", null, "meeting-entry", title, el("p", subtitle, "meeting-date"));
  if (meeting.attendance) title.append(chip(hc.meta.meeting_attendance?.[meeting.attendance] || "出欠を確認"));
  const facts = kv(meetingFacts(meeting));
  if (facts.firstChild) entry.append(facts);
  const edit = adder("会議を編集", () => meetingForm(patient.patient_id, meeting, () => refresh("meeting")));
  const actions = recordActions("会議の記録の操作", () => refresh("all"));
  actions.controls.append(edit.button);
  const key = {id: meeting.meeting_id, expected_version: meeting.version};
  const fields = () => [
    patientRef(patient),
    ["会議", `${kind}　${subtitle}`],
  ];
  const action = (label, decide, check = false) => {
    const button = el("button", label, "button", {type: "button"});
    button.onclick = () => actions.submit(check ? async () => {
      const latest = await api("hc/meetings", {patient: patient.patient_id});
      if (!latest.items.some(item => item.meeting_id === key.id && item.version === key.expected_version)) {
        return {notice: "会議の内容が変わりました。最新の記録を読み直してください。", stale: true};
      }
      return decide(button, latest);
    } : decide(button));
    actions.controls.append(button);
  };
  if (meeting.discharge_planned_on) {
    const day = longDay(meeting.discharge_planned_on);
    action("退院予定日を入院の終了日に反映", (_, {hospital}) => {
      if (!hospital) return {notice: "終了日を反映できる入院記録はありません。"};
      return {
        op: "meeting.transfer-discharge", body: {...key, expected_hospital: hospital},
        review: {title: "入院の終了日を登録しますか", accept: "終了日を登録",
          fields: [...fields(), ["入院開始日", longDay(hospital.started_on)], ["登録する終了日", day]],
          description: "終了日当日も入院期間に含まれます。訪問予定は変更されません。"},
        failure: error => error.fields?.includes("ended_on") ? "退院予定日が入院開始日より前です。日付を確かめてください。" : error.message,
        onResult: () => refresh("hospital", `入院の終了日を${day}にしました。`),
      };
    }, true);
  }
  const first = meeting.first_visit_pref_date;
  if (first) {
    action("初回訪問を予定する", (_, context) => {
      const visits = context.day_visits?.[first];
      if (!Array.isArray(visits)) return {notice: "同日の訪問予定を確認できませんでした。画面を更新してください。", stale: true};
      return {
        op: "meeting.transfer-first-visit",
        body: values => ({...key, values, expected_visits: visits}),
        review: firstVisitReview(fields(), first, visits),
        onResult: data => refresh("visit", warningText(data.visit, data.warnings || []) || `${longDay(first)}に初回訪問を登録しました。`,
          data.warnings?.length ? "warn" : "done"),
      };
    }, true);
  }
  if (meeting.conveyed_note || meeting.attendance === "absent_with_reply") {
    action("照会回答書を作成", button => ({
      op: "meeting.answer-document", body: key,
      review: {title: "照会回答書を作成しますか", fields: [...fields(), ["伝えたこと", meeting.conveyed_note || "未記入"],
        ["決まったこと", meeting.decided_note || "未記入"]], accept: "作成して確認",
        description: "台帳に出力履歴が残ります。内容を確認してから印刷を選べます。外部への送信はありません。"},
      onResult: ({document}) => showPrintPreview(document.title, button, el("h1", document.title),
        el("div", null, "meeting-answer", kv(document.fields.map(([label, value]) => [label, value || "未記入"])))),
    }));
  }
  entry.append(actions.box, edit.area);
  return entry;
}

function meetingSection(patient, current, reloadAbsences, reloadVisits) {
  const patientId = patient.patient_id;
  let turn = 0;
  return registerSection("会議", async (box, reload) => {
    const request = ++turn;
    const live = () => request === turn && current();
    const data = await api("hc/meetings", {patient: patientId}).catch(error => {
      if (live() && !preserveEditors(box, reload, "会議")) box.replaceChildren(readProblem("会議の記録を読み込めませんでした。", error, reload));
      return null;
    });
    if (!live() || !data || preserveEditors(box, reload, "会議")) return;
    const refresh = async (section, message = "会議を保存しました。", tone = "done") => {
      if (!live()) return;
      await refreshAfterWrite(async () => {
        await Promise.all([reload(), ["all", "hospital"].includes(section) && reloadAbsences(),
          ["all", "visit"].includes(section) && reloadVisits()]);
        if (!current() || !box.isConnected || section === "all") return;
        const note = el("p", message, tone === "warn" ? "state-note" : "hc-note", {role: "status", tabIndex: -1});
        box.prepend(note); note.focus();
      });
    };
    const rows = data.items.map(meeting => meetingEntry(patient, meeting, refresh));
    box.replaceChildren(...(rows.length ? rows : [el("p", "会議の記録はまだありません。", "hc-quiet")]));
  }, {label: "＋ 会議を登録する", form: added => meetingForm(patientId, null, added)});
}
