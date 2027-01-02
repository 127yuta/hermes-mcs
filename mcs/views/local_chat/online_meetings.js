"use strict";
// オンラインの面談（#675）の患者画面の1枚。訪問ではないので訪問の件数・ルート・位置検索には入らない。
// 取消は行を残したままの印。実施の記録は訪問の記録と混ぜない。リンクや相手先は地図へ渡さない。

function onlineMeetingText(row) {
  const span = [row.start_time, row.end_time].filter(Boolean).join(" 〜 ");
  return `${row.day}${span ? " " + span : ""}${row.note ? `　${row.note}` : ""}`;
}

function patientOnlineMeetingsCard(patient, current) {
  const body = el("div", null, "hc-section-body", el("p", "読み込んでいます…", "hc-quiet is-loading", {role: "status"}));
  const box = card("オンラインの面談", [body]);
  box.classList.add("online-meetings-card");

  async function load() {
    if (!current()) return;
    // 接続の確認は await の後だけにする。カードが画面に入る前の最初の読込みを逃さないため。
    const data = await api("hc/online-meetings", scopeParams({patient: patient.patient_id}), {}).catch(() => null);
    if (!current() || !box.isConnected) return;
    if (!data || !Array.isArray(data.items)) {
      body.replaceChildren(readProblem("オンラインの面談を読み込めませんでした。", null, load));
      return;
    }
    draw(data.items);
  }

  function draw(items) {
    const parts = [];
    if (!items.length) {
      parts.push(el("p", "これからの面談はありません。", "state-note"));
    } else {
      const list = el("ul", null, "staff-assignments-list");
      for (const row of items) {
        const item = el("li", null, "", el("span", onlineMeetingText(row)));
        if (row.link) {
          item.append(el("a", "リンクを開く", "text-button", {href: row.link, target: "_blank", rel: "noopener noreferrer"}));
        }
        if (canWriteNonclinical()) {
          const actions = recordActions(`${onlineMeetingText(row)}の操作`, load);
          const drop = el("button", "取消", "text-button", {type: "button",
            "aria-label": `取消　${onlineMeetingText(row)}`});
          drop.onclick = () => actions.submit({
            op: "online-meeting.cancel", body: {meeting_id: row.meeting_id},
            review: {title: "この面談を取り消しますか", fields: [["面談", onlineMeetingText(row)]],
              description: "行は記録に残り、取消の印が付きます。", accept: "取消"},
            saved: "取り消しました。",
          });
          actions.controls.append(drop);
          item.append(actions.box);
        }
        list.append(item);
      }
      parts.push(list);
    }
    if (canWriteNonclinical()) {
      const adder = sectionAdder("＋ 面談を記録", saved => recordForm("online-meeting", [
        ["day", "日付（必須）", "date"],
        ["start_time", "開始", "time"],
        ["end_time", "終了", "time"],
        ["link", "会議のリンク", "text"],
        ["note", "メモ", "text"],
      ], null, saved, {
        createLabel: "記録",
        request: (_record, values) => {
          const invalid = [];
          if (!values.day) invalid.push("day");
          if (invalid.length) throw Object.assign(new Error(HC_ERRORS.invalid_fields), {code: "invalid_fields", fields: invalid});
          return {op: "online-meeting.record", body: {
            patient_id: patient.patient_id, day: values.day, start_time: values.start_time || null,
            end_time: values.end_time || null, link: values.link || null, note: values.note || null}};
        },
      }));
      parts.push(el("div", null, "", adder.button, adder.area));
      parts.push(el("p", "訪問ではないため、訪問の件数・ルート・地図には入りません。同じ時間の対面の訪問との重なりは自動では止めません。", "hc-quiet"));
    }
    body.replaceChildren(...parts);
  }

  load();
  return box;
}
