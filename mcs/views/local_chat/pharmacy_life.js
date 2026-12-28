"use strict";
const LIFE_SCENES = {waking: "起床", breakfast: "朝食", lunch: "昼食", daycare: "通所", dinner: "夕食", bedtime: "就寝", other: "その他"};
const LIFE_ROLES = {prepare: "準備", carry: "持参", remind: "声かけ", assist: "介助", check: "確認", unknown: "役割不明", none: "支援なし"};
const LIFE_BANDS = {unknown: "時刻不明", irregular: "不定", morning: "朝", noon: "昼", evening: "夕", night: "夜", clock: "時刻を指定"};
const lifeRange = rule => rule.starts_on === rule.ends_on ? rule.starts_on : rule.starts_on + " 〜 " + (rule.ends_on || "終了日なし");
function lifeDuty(row) {
  const who = row.supporter || (row.role === "none" ? "" : "担当未確認");
  const role = row.stale && row.role === "none" && row.supporter_kind === "unknown" ? "支援の有無を確認" : LIFE_ROLES[row.role];
  return [role, who];
}
function lifeTitle(row) {
  return [LIFE_SCENES[row.scene], row.at_time || LIFE_BANDS[row.time_band], row.place, ...lifeDuty(row)].filter(Boolean).join(" ・ ");
}
function lifeBasis(row, label = "分担の根拠 ・ 第" + row.version + "版") {
  const days = row.weekdays.map(d => WEEKDAY_LABELS[d]).join("・");
  const basis = el("details", null, "hc-details life-basis", el("summary", label, "", {"aria-label": label + "　" + lifeTitle(row)}),
    kv([["分担", row.rule_id + " ・ 第" + row.version + "版"], ["期間", lifeRange(row)], ["曜日", days], ["出所", row.source],
      ["聞き取り", row.fact?.quote], ["外部予定", row.external_id ? "予定 " + row.external_id + " ・ 第" + row.external_version + "版" : ""],
      ["記録者", row.actor_name]].filter(([, value]) => value)));
  if (!row.stale) return basis;
  const message = row.external_id && (!row.fact_id || row.fact) ? "外部予定が変わりました。" : "元の記録が変わりました。";
  return el("div", null, "previsit-lines", el("p", message + "今の分担を確認してください。", "state-note"), basis);
}
function lifeAssignments(rows, render) {
  const groups = new Map(), roles = Object.keys(LIFE_ROLES);
  for (const row of rows) {
    const time = row.at_time || (row.time_band === "irregular" ? "時刻不定" : LIFE_BANDS[row.time_band]);
    const key = [time, row.place].filter(Boolean).join("　");
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(row);
  }
  return Array.from(groups, ([title, duties]) => el("div", null, "life-duties",
    el("p", title, "life-place"), duties.sort((a, b) => roles.indexOf(a.role) - roles.indexOf(b.role)).map(row => {
      const [role, name] = lifeDuty(row);
      const line = el("div", null, "life-duty",
        el("strong", [role, name].filter(Boolean).join("　"), row.unconfirmed ? "life-owner life-pending" : "life-owner"),
        lifeBasis(row, "根拠"));
      if (row.unconfirmed && name !== "担当未確認" && !row.stale)
        line.append(el("p", "時刻・担当を確認してください。", "state-note"));
      if (row.conflict) line.append(el("p", "同じ決定状況の変更が複数あります。両方の根拠を確認してください。", "state-note"));
      render?.(line, row);
      return line;
    })));
}
function lifeFactField(data) {
  const facts = {"": "紐付けなし"};
  for (const f of data.facts) facts[f.fact_id + ":" + f.version] = [f.observed_on, f.quote].filter(Boolean).join(" ・ ");
  return ["fact", "聞き取った言葉", "select", facts];
}
function lifeReference(value, name) {
  const [id, version] = value ? value.split(":").map(Number) : [null, null];
  return {[name + "_id"]: id, [name + "_version"]: version};
}
function lifeEditor(read, valid, reload, row = null, close = false) {
  const label = close ? "期間を閉じる" : row ? "分担を訂正" : "分担を追加";
  return rxPaperAction(label, async () => {
    const data = await read(), patient = data.patient_id;
    const people = {unknown: "担当未確認", none: "支援なし"}, external = {"": "予定と連動しない"};
    const personKey = r => r.supporter_kind + (r.supporter_id ? ":" + r.supporter_id : "");
    for (const person of data.supporters) people[personKey(person)] = person.supporter;
    for (const r of data.external) external[r.external_id + ":" + r.version] = [
      ({daycare: "通所", helper: "ヘルパー", nursing: "訪問看護", house_call: "往診"})[r.kind] || "外部予定",
      r.start_date, r.start_time, r.weekday == null ? "" : WEEKDAY_LABELS[r.weekday] + "曜", "予定 " + r.external_id].filter(Boolean).join(" ・ ");
    const end = ["ends_on", close ? "終了日（必須）" : "終了日（当日まで）", "date"];
    const spec = close ? [end] : [["starts_on", "開始日（必須）", "date"], end,
      ["weekdays", "曜日（1日だけなら開始日と終了日を同じ日に）", "weekdays"],
      ["external", "外部予定がある日だけ", "select", external], ["scene", "生活場面（必須）", "select", {"": "選択", ...LIFE_SCENES}],
      ["time_band", "時間帯", "select", LIFE_BANDS], ["at_time", "指定した時刻", "time"], ["place", "場所（必須）"],
      ["person", "担当", "select", people], ["role", "役割", "select", LIFE_ROLES],
      lifeFactField(data), ["source", "出所（聞き取り・予定を選ばない場合は必須）"]];
    const initial = row ? {...row, weekdays: row.weekdays.join(","), person: personKey(row),
      external: row.external_id ? row.external_id + ":" + row.external_version : "",
      fact: row.fact_id ? row.fact_id + ":" + row.fact_version : ""} :
      {starts_on: data.day, time_band: "unknown", role: "unknown", person: "unknown"};
    const describe = rule => [lifeTitle(rule), lifeRange(rule), rule.weekdays.map(d => WEEKDAY_LABELS[d]).join("・"),
      rule.external_id && "外部予定 " + rule.external_id, rule.stale && "要再確認"].filter(Boolean).join("　");
    function preview({values}) {
      const draft = close ? {...row, ends_on: values.ends_on} : values;
      const fields = [];
      for (const other of data.rules) {
        if (!other.current || other.rule_id === row?.rule_id || other.scene !== draft.scene) continue;
        const start = draft.starts_on > other.starts_on ? draft.starts_on : other.starts_on;
        const end = [draft.ends_on, other.ends_on].filter(Boolean).sort()[0];
        // A shared weekday must actually occur in the inclusive intersection.
        const first = (dayOf(start).getUTCDay() + 6) % 7;
        const days = end ? (dayOf(end) - dayOf(start)) / 86400000 : Infinity;
        const matches = WEEKDAY_LABELS.some((_, day) => (day - first + 7) % 7 <= days &&
          (!draft.weekdays.length || draft.weekdays.includes(day)) && (!other.weekdays.length || other.weekdays.includes(day)));
        if (!matches) continue;
        const label = draft.external_id || other.external_id ? "期間が重なる分担（外部予定を確認）" : "期間が重なる分担";
        fields.push([label, describe(other)]);
      }
      return fields;
    }
    const guard = patientWriteGuard(patient);
    return rxPaperForm(label, "life-rule.save", spec, initial, reload, fields => {
      const {person, weekdays, external, fact, ...rest} = fields;
      const values = {patient_id: patient, ...rest};
      if (values.ends_on && values.ends_on < (values.starts_on || row?.starts_on)) return "終了日は開始日以降にしてください。";
      if (!close) {
        if (!weekdays && !external && values.starts_on !== values.ends_on) return "曜日か外部予定を選んでください。";
        if (!values.source.trim() && !fact && !external) return "出所を入力するか、聞き取りか外部予定を選んでください。";
        if (!person || (person === "none") !== (values.role === "none")) return "担当と役割の両方で支援の有無を確かめてください。";
        if ((values.time_band === "clock") !== Boolean(values.at_time)) return "時刻を入力する場合は時間帯で「時刻を指定」を選んでください。";
        Object.assign(values, lifeReference(fact, "fact"), lifeReference(external, "external"),
          data.supporters.find(r => personKey(r) === person) || {supporter_kind: person},
          {weekdays: weekdays ? weekdays.split(",").map(Number) : []});
      }
      const key = newRequestKey();
      if (!key) return "受付番号を作れません。画面を更新してからお試しください。";
      return {values, request_key: Date.now() + "-" + key, revision: data.revision,
        supersedes: row?.rule_id || null, expected_version: row?.version || 0};
    }, [rxPatient(patient), ...(row ? [["変更前", describe(row)]] : [])], {
      preview, draft: [patient, data.revision, data.day, row?.rule_id || 0, row?.version || 0, close],
      inline: {current: () => valid() && guard() && canWriteNonclinical(), once: true,
        verify: record => record.rule_id > 0 && record.patient_id === patient, saved: reload}});
  });
}
function lifeDayControl(day, change, blocked, options = {}) {
  const dayField = field(["selected_day", "表示日（" + WEEKDAYS[dayOf(day).getUTCDay()] + "）", "date"], day, "life");
  const input = dayField.querySelector("input"), note = el("p", "", "state-note", {role: "status"});
  input.dataset.lifeControl = "day";
  function move(value, source) {
    if (!value || value === day) {input.value = day; return;}
    if (blocked()) {
      input.value = day;
      const message = "入力中の内容を保存するか、入力欄を閉じてから日付を変えてください。";
      if (options.onBlocked) {
        note.textContent = "";
        options.onBlocked(message);
      } else note.textContent = message;
      return;
    }
    note.textContent = "";
    change(value, source);
  }
  input.onchange = () => move(input.value, "day");
  const step = (label, by, name) => {
    const btn = el("button", label, "button", {type: "button", onclick: () => move(shiftDay(day, by), name)});
    btn.dataset.lifeControl = name;
    return btn;
  };
  return el("div", null, "life-date", dayField, step("前日", -1, "prev"), step("翌日", 1, "next"), note);
}
const LIFE_CHANGES = {closed: "通所休業", away: "外泊", absent: "担当者の不在", discharge: "退院", move: "転居", change: "支援の変更", other: "その他"};
const LIFE_STATES = {planned: "予定", confirmed: "確定", cancelled: "取消"};
function lifeChangeLabel(row) {
  return row.day + " ・ " + LIFE_CHANGES[row.kind] + "（" + LIFE_STATES[row.status] + "）" +
    (row.stale ? " ・ 元の分担か根拠が変更済み" : "");
}
function lifeChangeBasis(row) {
  return el("details", null, "hc-details", el("summary", lifeChangeLabel(row)), kv([
    ["場面", LIFE_SCENES[row.scene] + " ・ " + LIFE_ROLES[row.role] + " ・ " + row.place],
    ["実際の時間", row.starts_at && row.ends_at ? row.starts_at.replace("T", " ") + " 〜 " + row.ends_at.replace("T", " ") : "時刻不明"],
    ["理由", row.reason], ["聞き取り", row.fact?.quote], ["記録者", row.actor_name],
    ["元の分担", "分担 " + row.rule_id + " ・ 第" + row.rule_version + "版"],
    ["変更の記録", "変更 " + row.exception_id + " ・ 第" + row.version + "版"]].filter(([, v]) => v)));
}
function lifeExceptionEditor(data, valid, refresh, rule, previous = null, cancel = false) {
  const patient = data.patient_id, day = previous?.day || data.day;
  const label = cancel ? "この変更を取り消す" : previous ? "変更内容を更新" : "この日だけ変更";
  return rxPaperAction(label, () => {
    const spec = cancel ? [] : [["kind", "変更の内容（必須）", "select", {"": "選択", ...LIFE_CHANGES}],
      ["status", "決定状況", "select", {planned: "予定", confirmed: "確定"}],
      ["starts_at", "実際の開始（時刻不明なら空欄）", "datetime-local"], ["ends_at", "終了", "datetime-local"], lifeFactField(data)];
    spec.push(["reason", cancel ? "取消理由（必須）" : "理由・出所（必須）"]);
    const defaults = cancel ? {} : {...previous, fact: previous?.fact_id ? previous.fact_id + ":" + previous.fact_version : ""};
    const guard = patientWriteGuard(patient);
    return rxPaperForm(label, "life-exception.save", spec, defaults, refresh, fields => {
      const {fact, ...values} = fields;
      if (!cancel && (values.starts_at || values.ends_at) &&
        (values.starts_at.slice(0, 10) !== day || values.starts_at >= values.ends_at || values.ends_at.slice(0, 10) > shiftDay(day, 1)))
        return "開始は対象日、終了は開始後から翌日までの範囲で指定してください。";
      if (cancel) Object.assign(values, {status: "cancelled", kind: previous.kind});
      const key = newRequestKey();
      if (!key) return "受付番号を作れません。画面を更新してからお試しください。";
      return {values: {...values, patient_id: patient, day, rule_id: rule.rule_id, rule_version: rule.version,
        ...lifeReference(fact, "fact")}, revision: data.revision, supersedes: previous?.exception_id || null,
        expected_version: previous?.version || 0, request_key: Date.now() + "-" + key};
    }, [rxPatient(patient), ["対象日", day], ["通常の分担", lifeTitle(rule)],
      ...(previous ? [["対象の変更", lifeChangeLabel(previous)]] : [])], {
      draft: [patient, data.revision, day, rule.rule_id, rule.version, previous?.exception_id || 0, previous?.version || 0, cancel],
      inline: {once: true, current: () => valid() && guard() && canWriteNonclinical(),
        verify: record => record.exception_id > 0 && record.patient_id === patient, saved: refresh}});
  });
}
function lifeChangeActions(data, valid, refresh, rule, change, editable) {
  const area = lifeChangeBasis(change);
  area.classList.add("life-change");
  if (editable && rule && change.current && change.status !== "cancelled") {
    if (!change.stale && rule.current && change.day === data.day) area.append(lifeExceptionEditor(data, valid, refresh, rule, change));
    area.append(lifeExceptionEditor(data, valid, refresh, rule, change, true));
  }
  return area;
}
function lifeHistory(data, valid, refresh, editable) {
  const body = el("div"), byId = new Map(), read = () => data;
  for (const r of data.rules) {
    byId.set(r.rule_id, r);
    const section = el("div", null, "hc-section-body", el("p", (r.current ? "" : "訂正前 ・ ") + lifeRange(r)),
      el("strong", (r.stale ? "登録時の分担　" : "") + lifeTitle(r)), lifeBasis(r));
    if (editable && r.current) section.append(lifeEditor(read, valid, refresh, r), lifeEditor(read, valid, refresh, r, true));
    body.append(section);
  }
  for (const change of data.changes || []) {
    body.append(lifeChangeActions(data, valid, refresh, byId.get(change.rule_id), change, editable && change.stale));
  }
  return body;
}
function pharmacyLife(patient, current) {
  let day, saved = false, resume = null;
  const panel = pharmacyReadPanel(patient, "曜日別の分担", async (reload, valid, summary, original) => {
    const savedFlag = saved, targetResume = resume;
    saved = false; resume = null;
    const route = "hc/pharmacy/life-support";
    const matches = value => value.patient_id === patient && (!day || day === value.day) &&
      value.rules.every(r => r.patient_id === patient) && value.items.every(r => r.patient_id === patient);
    const data = await original(route, {day, view: "day"});
    if (!matches(data)) throw new Error();
    day = data.day;
    // Period comparisons need all assignments, including future ones. A changed source
    // can invalidate this day's display without changing the revision of the assignments.
    const readAll = async () => {
      if (!data.day_only) return data;
      const all = await original(route, {day});
      if (!matches(all) || all.day_only || all.revision !== data.revision ||
          !rxEqual(all.items, data.items) || !rxEqual(all.exceptions, data.exceptions) || !rxEqual(all.facts, data.facts)) {
        reload.hold("分担や根拠が変わりました。最新の記録を読み込んでください。");
        throw new Error(WRITE_GUARD_MOVED);
      }
      return all;
    };
    const list = el("div", null, "life-panel");
    const move = (value, source) => {
      if (!valid()) return;
      if (panel.contains(document.activeElement)) summary.focus({preventScroll: true});
      day = value;
      resume = source ? {kind: "control", name: source} : null;
      reload();
    };
    const refresh = () => {
      if (!valid()) return;
      if (hasEditors(panel)) {
        preserveEditors(panel.querySelector(".pharmacy-evidence"), reload, "曜日別の分担", false,
          "分担を保存しました。ほかの未保存入力が残っているため、表示の更新を保留しています。入力を保存するか、破棄して表示を更新してください。");
        return;
      }
      if (panel.contains(document.activeElement)) summary.focus({preventScroll: true});
      saved = true;
      return reload();
    };
    const controls = el("div", null, "life-controls", lifeDayControl(day, move, () => hasEditors(list)));
    list.append(controls);
    if (savedFlag) list.prepend(el("p", "分担を保存しました。", "state-note", {role: "status"}));
    if (data.exceptions?.length) {
      const notices = data.exceptions.map(c => {
        const scope = LIFE_SCENES[c.scene] + "の" + LIFE_ROLES[c.role];
        const status = LIFE_STATES[c.status] + (c.stale ? "・要再確認" : "");
        const time = c.starts_at && c.ends_at ? "　" + c.starts_at.slice(11, 16) + "〜" +
          (c.starts_at.slice(0, 10) !== c.ends_at.slice(0, 10) ? "翌" : "") + c.ends_at.slice(11, 16) : "";
        return el("p", (c.day === day ? "この日の変更" : "前日から継続") + "　" + scope + "　" +
          LIFE_CHANGES[c.kind] + "（" + status + "）" + time);
      });
      controls.append(el("div", null, "life-alert", notices));
    }
    if (!data.items.length) list.append(el("p", "この日の分担は登録されていません。", "hc-quiet"));
    const editable = hc.actor && canWriteNonclinical();
    const rulesById = new Map(data.rules.map(r => [r.rule_id, r]));
    const shown = new Set();
    const scenes = el("div", null, "life-scenes");
    for (const [scene, name] of Object.entries(LIFE_SCENES)) {
      const rows = data.items.filter(r => r.scene === scene);
      if (!rows.length) continue;
      const group = el("section", null, "life-scene", el("h4", name));
      group.append(...lifeAssignments(rows, (line, r) => {
        const base = rulesById.get(r.rule_id);
        if (r.changed && base && !r.stale) line.append(el("p", "通常の分担　" + lifeTitle(base), "hc-quiet"));
        for (const change of r.exceptions || []) {
          line.append(lifeChangeActions(data, valid, refresh, rulesById.get(change.rule_id), change, editable));
          shown.add(change.exception_id);
        }
        if (editable && base && !base.stale) {
          const edit = lifeExceptionEditor(data, valid, refresh, base);
          edit.classList.add("life-adjust");
          edit.firstChild.className = "text-button";
          edit.firstChild.setAttribute("aria-label", "この日だけ変更　" + lifeTitle(r));
          line.append(edit);
        }
      }));
      scenes.append(group);
    }
    if (scenes.children.length) list.append(scenes);
    for (const change of data.exceptions || []) {
      if (shown.has(change.exception_id)) continue;
      list.append(el("p", change.day !== day ? "前日から続く変更" : "元の分担を確認してください。", "state-note"),
        lifeChangeActions(data, valid, refresh, rulesById.get(change.rule_id), change, editable));
    }
    if (editable) list.append(lifeEditor(readAll, valid, refresh));
    const label = "すべての期間と訂正履歴";
    if (data.day_only && data.revision) {
      const history = pharmacyEvidence(label, async () => lifeHistory(await readAll(), valid, refresh, editable), reload);
      history.className = "hc-details";
      list.append(history);
    } else if (data.rules.length) {
      list.append(el("details", null, "hc-details", el("summary", label), lifeHistory(data, valid, refresh, editable)));
    }
    list.append(el("button", "生活・訪問に戻る", "text-button", {type: "button", onclick: () => {
      summary.parentNode.open = false;
    }}));
    list.afterMount = () => {
      if (!valid() || !list.isConnected || !targetResume) return;
      const follow = panel.contains(document.activeElement) || document.activeElement === document.body;
      if (!follow) return;
      if (targetResume.kind === "control") {
        const target = list.querySelector('[data-life-control="' + targetResume.name + '"]');
        (target || summary).focus?.({preventScroll: true});
      }
    };
    return list;
  }, {current, className: "hc-details", cancelReads: true});
  const resetActor = panel.refreshActorRead;
  panel.refreshActorRead = panel.refreshActor = () => {
    saved = false; resume = null;
    resetActor();
  };
  return panel;
}
