"use strict";
// 会議に欠席する人への照会と回答（#797）の、会議の記録に添える panel。
// 問いは会議に結び版を持つ。改訂すると版が上がり、古い版への回答は閉じない。
// 同じ照会を二度送らず、回答内容と計画の見直しは独立の記録。会議の開催を訪問実施に変換しない。

function meetingInquiriesBlock(patient, meeting, refresh) {
  const body = el("div", null, "hc-section-body");
  const box = el("details", null, "hc-details meeting-inquiries",
    el("summary", "欠席者への照会"), body);
  let loaded = false;
  box.addEventListener("toggle", () => {
    if (box.open && !loaded) {
      loaded = true;
      load();
    }
  });

  async function load() {
    body.replaceChildren(el("p", "読み込んでいます…", "hc-quiet is-loading", {role: "status"}));
    const data = await api("hc/meeting-inquiries", {meeting_id: meeting.meeting_id}).catch(() => null);
    if (!box.isConnected) return;
    if (!data || !Array.isArray(data.items)) {
      body.replaceChildren(readProblem("照会を読み込めませんでした。", null, load));
      return;
    }
    draw(data);
  }

  function draw(data) {
    const parts = [];
    if (!data.items.length) {
      parts.push(el("p", "照会はまだありません。", "state-note"));
    } else {
      const list = el("ul", null, "staff-assignments-list");
      for (const item of data.items) {
        const head = `${item.question}${item.target ? `（宛: ${item.target}）` : ""}${item.due_on ? `　期限 ${item.due_on}` : ""}`;
        const state = item.answered ? "回答済み" : "未回答";
        const row = el("li", null, "",
          el("span", head),
          el("strong", `　${state}`, item.answered ? "" : "outbox-state-unknown"));
        if (item.version > 1) row.append(el("span", `　第${item.version}版`, "hc-quiet"));
        if (item.answered) {
          row.append(el("p", `回答: ${item.answer}`, "hc-quiet"));
        }
        if (item.stale_answers?.length) {
          row.append(el("p", "改訂前の版への回答があります。古い版の回答で閉じないため、今の版は未回答のままです。", "state-note"));
        }
        if (canWriteNonclinical()) {
          const actions = recordActions(`${head}の操作`, load);
          if (!item.answered) {
            const answerBtn = el("button", "回答を記録", "text-button", {type: "button",
              "aria-label": `回答を記録　${head}`});
            answerBtn.onclick = () => showAnswerForm(item, row, load);
            actions.controls.append(answerBtn);
          }
          const reviseBtn = el("button", "改訂", "text-button", {type: "button",
            "aria-label": `改訂　${head}`});
          reviseBtn.onclick = () => showReviseForm(item, row, load);
          actions.controls.append(reviseBtn);
          row.append(actions.box);
        }
        list.append(row);
      }
      parts.push(list);
    }
    if (canWriteNonclinical()) {
      const adder = sectionAdder("＋ 照会を結ぶ", saved => recordForm("meeting-inquiry", [
        ["question", "問い（必須・500字まで）", "text"],
        ["target", "宛（任意）", "text"],
        ["due_on", "期限（任意）", "date"],
      ], null, saved, {
        createLabel: "結ぶ",
        request: (_record, values) => {
          if (!values.question?.trim()) throw Object.assign(new Error(HC_ERRORS.invalid_fields), {code: "invalid_fields", fields: ["question"]});
          return {op: "meeting-inquiry.ask", body: {id: meeting.meeting_id, values: {
            question: values.question.trim(), target: values.target || "", due_on: values.due_on || ""}}};
        },
      }));
      parts.push(el("div", null, "", adder.button, adder.area));
    }
    parts.push(el("p", "問いは版を持ち、改訂すると版が上がります。古い版への回答は歴史に残りますが、新しい版を閉じません。", "hc-quiet"));
    body.replaceChildren(...parts);
  }

  function showAnswerForm(item, row, reload) {
    const existing = row.querySelector(".inquiry-inline-form");
    if (existing) {existing.remove(); return;}
    const form = recordForm("meeting-inquiry-answer", [
      ["answer", "回答（必須・500字まで）", "textarea"],
    ], null, reload, {
      createLabel: "回答を記録",
      request: (_record, values) => {
        if (!values.answer?.trim()) throw Object.assign(new Error(HC_ERRORS.invalid_fields), {code: "invalid_fields", fields: ["answer"]});
        return {op: "meeting-inquiry.answer", body: {
          id: item.inquiry_id, values: {answer: values.answer.trim()}, expected_version: item.version}};
      },
    });
    form.classList.add("inquiry-inline-form");
    row.append(form);
    form.querySelector('[name="answer"]')?.focus();
  }

  function showReviseForm(item, row, reload) {
    const existing = row.querySelector(".inquiry-inline-form");
    if (existing) {existing.remove(); return;}
    const form = recordForm("meeting-inquiry-revise", [
      ["question", "改訂後の問い（必須・500字まで）", "textarea"],
    ], null, reload, {
      createLabel: "改訂して版を上げる",
      defaults: {question: item.question},
      request: (_record, values) => {
        if (!values.question?.trim()) throw Object.assign(new Error(HC_ERRORS.invalid_fields), {code: "invalid_fields", fields: ["question"]});
        return {op: "meeting-inquiry.revise", body: {
          id: item.inquiry_id, values: {question: values.question.trim()}, expected_version: item.version}};
      },
    });
    form.classList.add("inquiry-inline-form");
    row.append(form);
    form.querySelector('[name="question"]')?.focus();
  }

  return box;
}
