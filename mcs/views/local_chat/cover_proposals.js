"use strict";
// 急な欠勤の振り直しの案（#701）の画面。読取りだけ——元の予定・連絡履歴は変わらない。
// 変更の確定は既存の訪問の編集で人が行う。実施済み・取消済みは対象外、同行だけの欠勤では主担当を維持。

function coverClassLabel(cls) {
  return {staff_only: "担当だけ変更できる", time_consult: "時刻の相談が必要", unassigned: "代わりが見つからない"}[cls] || cls;
}

async function showCoverOffice() {
  shell.heading("欠勤の振り直し");
  const current = hcTurn();
  const body = el("div");
  hcMain(officePage("cover", body));
  let day = siteToday();

  const picker = el("div", null, "output-period");
  const staffSelect = el("select", null, "", {style: "min-width: 12em"});
  const dayInput = el("input", null, "", {type: "date", value: day});
  const host = el("div");
  const controls = el("div", null, "hc-section-body",
    el("label", null, "", el("span", "欠勤する職員　"), staffSelect),
    el("label", null, "", el("span", "　日付　"), dayInput),
    el("p", "提案だけで元の予定・連絡履歴は変わりません。変更の確定は訪問の編集で人が行います。", "hc-quiet"));
  picker.append(controls);

  async function load() {
    host.replaceChildren();
    body.replaceChildren(picker, host, el("p", "読み込んでいます…", "hc-quiet is-loading", {role: "status"}));
    const staffId = Number(staffSelect.value);
    if (!staffId) return;
    const data = await api("hc/cover-proposals", {staff: staffId, day: dayInput.value}, {signal: current.signal}).catch(() => null);
    if (!hc.page?.contains(body)) return;
    if (!data) {
      body.replaceChildren(picker, host, readProblem("振り直しの案を読み込めませんでした。", null, load));
      return;
    }
    draw(data);
  }

  function draw(data) {
    const parts = [picker];
    if (!data.total) {
      parts.push(el("p", "この日に振り直しの必要な予定はありません。", "state-note"));
    } else {
      const counts = data.counts;
      parts.push(el("p", null, "",
        el("strong", `${data.total} 件の予定`),
        el("span", `（担当変更できる ${counts.staff_only}・時刻の相談 ${counts.time_consult}・代わりなし ${counts.unassigned}）`, "hc-quiet")));
      const list = el("ul", null, "staff-assignments-list");
      for (const item of data.items) {
        const line = el("li", null, "", el("span", `${item.start_time || "時刻未定"}　${item.patient_name || `患者${item.patient_id}`}${item.kind && item.kind !== "core.visit" ? `　${item.kind}` : ""}`),
          el("strong", `　${coverClassLabel(item.class)}`));
        if (item.candidates.length) {
          const names = item.candidates.map(id => {
            const member = (hc.staff || []).find(person => person.staff_id === id);
            return member ? member.name : `職員${id}`;
          }).join("・");
          line.append(el("span", `　候補: ${names}`, "hc-quiet"));
        }
        list.append(line);
      }
      parts.push(card("振り直しの案", [el("div", null, "hc-section-body", list)], {wide: true}));
    }
    if (data.companion_only?.length) {
      parts.push(el("p", `同行だけの予定が ${data.companion_only.length} 件あります。主担当は維持します。`, "hc-quiet"));
    }
    parts.push(el("p", data.note || "", "hc-quiet"));
    body.replaceChildren(...parts);
  }

  staffSelect.onchange = load;
  dayInput.onchange = load;
  const members = (hc.staff || []).filter(person => person.active);
  for (const person of members) {
    staffSelect.append(el("option", person.name, "", {value: String(person.staff_id)}));
  }
  if (!members.length) {
    body.replaceChildren(picker, el("p", "職員がまだいません。", "state-note"));
    return;
  }
  await load();
}

officeScreens.register("cover", {label: "欠勤の振り直し", order: 46, show: () => showCoverOffice(),
  available: () => hc.enabled});
