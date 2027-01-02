"use strict";
// A posted time, an observation and a human check are independent. Only the last one is written here.
const stateMethods = {direct: "現認", self: "本人申告", family: "家族申告", staff: "職員申告", record: "記録照合"};
const stateResolutions = {different_time: "別の時点", different_scope: "範囲が違う", corrected: "訂正を確認", unresolved: "未解決"};
const stateScenes = {breakfast: "朝食", lunch: "昼食", dinner: "夕食", bedtime: "就寝時", waking: "起床時",
  daytime: "日中", daycare: "通所", other: "その他", unknown: "不明"};
const stateRoles = {prepare: "準備", carry: "持参", remind: "声かけ", assist: "介助", check: "確認", none: "該当なし", unknown: "不明"};
const stateButton = (label, run) => el("button", label, "text-button", {type: "button", onclick: run});
const stateTime = stamp => Number.isFinite(stamp) ? fmt(stamp) : "不明";
function stateWhen(row) {
  const end = (row.confirmation || row.witness)?.observed_at?.replace("T", " ") || row.observed_day;
  if (!end) return row.observed_text ? row.observed_text + "（日付不明）" : "観察日不明";
  return row.observed_from && row.observed_from !== end.slice(0, 10) ? row.observed_from + " 〜 " + end : end;
}
function stateAttention(row) {
  if (row.counterpart_missing) return "比較先を再確認";
  if (row.counterpart_cancelled) return "比較先の取消を再確認";
  if (row.needs_review) return "原資料が変わりました。再確認が必要です。";
  return row.recheck ? "支援の変更を要確認" : "";
}

function stateSpeaker(row) {
  const method = row.confirmation?.method_label || row.source_label;
  const who = row.confirmation?.informant || row.witness?.informant;
  return [who && !method?.startsWith(who) && who, method].filter(Boolean).join("・");
}

function stateEdition(source) {
  return source.kind === "attachment_ocr" ? "添付 " + source.attachment_id + "・" + source.page + "ページ"
    : "第" + source.revision + "版";
}

function stateOverviewTimes({generated, published, publication}) {
  const valid = value => Number.isFinite(value) && value > 0 && value < 253402300800;
  const saved = ["概要作成", valid(generated) ? stateTime(generated) : "不明"];
  if (publication === "unpublished") return [saved, ["公開", "未公開"]];
  if (publication !== "published") return [saved, ["公開", "確認できません"]];
  if (!valid(published)) return [saved, ["公開", "公開済み（時刻不明）"]];
  // Both times are created_at. Distinct values identify separate rows even after a clock correction.
  if (valid(generated) && generated !== published) {
    return [["最新の概要作成", stateTime(generated) + "（未公開）"], ["公開中の版の作成", stateTime(published)]];
  }
  return [saved, ["公開", stateTime(published)]];
}

function stateDetails(row, rooms) {
  const checked = row.confirmation, fresh = rooms[row.source.project_id];
  const when = [["対象", row.subject_label], ["情報源", [row.profession, row.source_label].filter(Boolean).join("・")],
    ["観察", stateWhen(row)], ["記録", stateTime(row.recorded_at)], ["取得", stateTime(row.acquired_at)]];
  if (fresh) {
    const source = row.source;
    when.push([source.kind === "attachment_ocr" ? "添付資料" : "元の投稿",
      "投稿 " + source.message_id + "・" + stateEdition(source)]);
    when.push(["解析で見つけた時点", stateTime(row.found_at)], ["部屋の解析状況", fresh.analysis_label || "不明"],
      ...stateOverviewTimes(fresh));
  }
  if (checked) when.push(["確認", [stateTime(checked.at), checked.actor_name, checked.method_label].join("・")],
    ["確認範囲", [checked.target, checked.place, stateScenes[checked.scene], checked.informant,
      checked.starts_on && checked.starts_on + " 〜 " + checked.ends_on].filter(Boolean).join("・")]);
  return kv(when);
}

function stateConfirmation(row) {
  const prior = row.confirmation;
  const spec = [
    ["decision", "確認方法（必須）", "select", {"": "選択してください", ...stateMethods}],
    ["target", "対象の薬・部位・項目（必須）"], ["informant", "話者・観察者（必須）"],
    ["place", "場所（必須）"], ["scene", "場面（必須）", "select", {"": "選択してください", ...stateScenes}],
    ["role", "支援の役割（必須）", "select", {"": "選択してください", ...stateRoles}],
    ["day", "観察日（不明なら空欄）", "date"], ["clock", "観察時刻（不明なら空欄）", "time"],
    ["starts_on", "対象期間の開始日", "date"], ["ends_on", "終了日", "date"],
    ["value", "確認した値・本人の言葉"], ["unit", "単位"], ["scale", "尺度"],
    ["denominator", "分母・提供量"], ["condition", "観察条件"],
  ];
  const [day, clock] = (prior?.observed_at || row.observed_day || "").split("T");
  return {kind: "confirm", label: "確認を記録", spec, defaults: {...prior, day, clock},
    prepare: ({day, clock, ...values}) => {
      if (clock && !day) return "観察日に時刻だけを指定できません。";
      if (row.observed_day && day !== row.observed_day) return "元の記録と同じ観察日を指定してください。";
      if (Boolean(values.starts_on) !== Boolean(values.ends_on) || values.starts_on > values.ends_on)
        return "対象期間の開始日と終了日を順に入力してください。";
      return {...values, observed_at: clock ? day + "T" + clock : day};
    }};
}

function stateBasisText(scope) {
  const {text, low, high, unit} = scope.basis;
  return text || (low === high ? low : low + "〜" + high) + unit;
}

function stateBaseline(group, rows) {
  const options = {"": "選択してください", selected: "複数の記録から選択", reported: "本人が述べた普段"};
  if (group.active) options.withdrawn = "基準を撤回";
  const spec = [["decision", "基準の扱い（必須）", "select", options],
    ["starts_on", "療養期間の開始日", "date"], ["ends_on", "終了日（継続中は空欄）", "date"]];
  const candidates = group.candidates.map(key => rows.get(key));
  candidates.forEach((row, index) => {
    const c = row.confirmation;
    spec.push(["sample" + index, [stateWhen(row), c.value + c.unit, c.denominator, c.place, stateScenes[c.scene],
      c.condition, c.informant, c.method_label].filter(Boolean).join("・"), "checkbox"]);
  });
  spec.push(["reason", "選択・変更の理由（必須）", "textarea"]);
  return {kind: "baseline", label: "普段を選ぶ", spec, identity: candidates.map(row => [row.key, row.version]),
    prepare: (values, decision) => {
      if (decision === "withdrawn") return {};
      const observations = candidates.flatMap((row, index) =>
        values["sample" + index] ? [{key: row.key, version: row.version}] : []);
      if (!values.starts_on || values.ends_on && values.ends_on < values.starts_on) return "療養期間を確認してください。";
      if (decision === "reported" ? observations.length !== 1 : observations.length < 2)
        return decision === "reported" ? "本人が普段について話した記録を1つ選んでください。" : "同じ条件の記録を2つ以上選んでください。";
      return {starts_on: values.starts_on, ends_on: values.ends_on, observations};
    }};
}

function stateReferenceInvalid(error) {
  return pharmacyReferenceDenied(error) || ["version_conflict", "cursor_scope_or_generation_changed", "not_found"].includes(error?.code);
}

function pharmacyStateBrief(patientId, data, current) {
  if (data?.patient_id !== patientId || !Array.isArray(data.items))
    return el("p", "普段との比較は未確認です。", "state-note");
  return pharmacyStateReview(patientId, current, data);
}

function pharmacyStateReview(patientId, current, brief = null) {
  const body = el("div", null, "hc-section-body");
  const section = card("普段と今回", [body], {wide: true});
  section.classList.add("pharmacy-state", "actor-restricted");
  section.dataset.registerSection = "state-review";
  let generation = 0, viewKey;
  const permitted = brief ? careScopeGuard() : patientWriteGuard(patientId);
  const active = () => section.isConnected && current() && permitted();
  const edit = () => !brief && hc.resident && !hc.readOnly && hc.meta?.write_level === "clinical_confirm" && rxProfession();
  const canUse = turn => turn === generation && active();
  const clear = text => {
    generation++;
    body.replaceChildren(el("p", text, "state-note", {role: "status"}));
  };
  const invalidate = (error, text = "元の記録または閲覧範囲が変わりました。画面を更新してください。") => {
    clear(text);
    section.onReferenceInvalid?.(error, pharmacyReferenceDenied(error));
  };
  section.refreshActor = section.refreshActorRead = () => {
    if (permitted()) return;
    clear("操作者または閲覧範囲が変わりました。画面を更新してください。");
  };
  const lostScope = error => patientScopeDenied(error) || [401, 403].includes(error.status) ||
    ["actor_required", "auth_required", "forbidden"].includes(error.code);
  async function load(params, target, render) {
    const turn = generation;
    if (!canUse(turn)) return;
    target.replaceChildren(el("p", "記録を確認しています…", "state-note", {role: "status"}));
    try {
      const data = await patientApi("hc/pharmacy/state-review", scopeParams({patient: patientId, ...params}), null, answer => {
        if (!canUse(turn) || !target.isConnected) throw new Error(WRITE_GUARD_MOVED);
        if (answer.patient_id !== patientId)
          throw Object.assign(new Error(), {code: "version_conflict"});
      });
      if (!canUse(turn) || !target.isConnected) return;
      if (data?.patient_id !== patientId || params.detail && data.key !== params.detail ||
          params.history && data.item !== params.history) return invalidate(null, "対象を確認できません。画面を更新してください。");
      if ((params.detail || params.history) && viewKey !== data.view_key)
        return invalidate(null);
      render(data);
    } catch (error) {
      if (turn !== generation || !permitted()) return;
      if (stateReferenceInvalid(error)) {
        // A collapsed brief can still own a rejection. Its parent checks the visit and snapshot.
        if (!active() || !target.isConnected) return brief && section.onReferenceInvalid?.(error, pharmacyReferenceDenied(error));
        return invalidate(error);
      }
      if (!active() || !target.isConnected) return;
      target.replaceChildren(readProblem("記録を取得できませんでした。", error, () => load(params, target, render)));
    }
  }
  function original(row, label = "原文を開く") {
    const place = el("div"), trigger = stateButton(label, () => {
      const output = el("div", null, "observation-source");
      const position = trigger.getBoundingClientRect?.().top;
      const focused = document.activeElement === trigger;
      place.querySelector('.observation-source')?.remove();
      place.append(output);
      return load({detail: row.key}, output, data => {
        const reveal = focused && document.activeElement === trigger;
        trigger.hidden = true;
        const close = stateButton("原文を閉じる", () => {
          trigger.hidden = false;
          output.remove();
          if (!active()) return;
          trigger.focus({preventScroll: true});
          if (Number.isFinite(position)) {
            const delta = trigger.getBoundingClientRect().top - position;
            const panel = trigger.closest(".patient-main, .timeline-panel");
            if (panel && panel.scrollHeight > panel.clientHeight) panel.scrollTop += delta;
            else if (delta) window.scrollBy(0, delta);
          }
        });
        output.replaceChildren(close, el("p", data.original.body_text));
        output.onkeydown = event => {
          if (event.key !== "Escape") return;
          event.stopPropagation();
          close.click();
        };
        if (reveal) {
          close.focus({preventScroll: true});
          close.scrollIntoView?.({block: "center"});
        }
      });
    });
    place.append(trigger);
    return place;
  }
  function form(row, config, target) {
    const {kind, label, spec, defaults = {}, prepare = values => values} = config;
    const turn = generation, guard = () => canUse(turn) && edit() && editor.isConnected;
    const actions = recordActions(label, refresh);
    const editor = el("form", null, "", {autocomplete: "off"}, actions.box);
    const fields = el("div", null, "hc-form");
    const headings = kind === "confirm" ? {decision: "誰が何を確認したか", day: "観察日時と対象期間", value: "値と観察条件"} : {};
    for (const entry of spec) {
      if (headings[entry[0]]) fields.append(el("h4", headings[entry[0]]));
      fields.append(field(entry, defaults[entry[0]], "state-review"));
    }
    const close = stateButton("入力を閉じる", () => leaveEditors(editor, () => {
      editor.remove(); target.hidden = false; target.focus();
    }, {current: guard}));
    actions.controls.append(fields, el("div", null, "card-actions",
      el("button", label, "button button-primary", {type: "submit"}), close));
    for (const node of editor.querySelectorAll('[aria-required="true"]')) node.required = true;
    const reset = guardForm(editor, label);
    bindEditorDraft(editor, ["pharmacyState", patientId, kind, row.key, row.version, config.identity], guard);
    editor.onsubmit = event => {
      event.preventDefault();
      if (!guard()) return;
      const inputs = formValues(editor, spec), {decision, reason = "", ...rest} = inputs;
      const values = prepare(rest, decision);
      if (typeof values === "string") {actions.message.textContent = values; actions.message.focus(); return;}
      const review = [rxPatient(patientId), ["項目", row.label], ["根拠", row.text || row.reason],
        ...spec.filter(([key, , type]) => type !== "checkbox" || inputs[key]).map(([key, name, type, options]) =>
          [name, type === "select" ? options[inputs[key]] : type === "checkbox" ? "採用" : inputs[key]])];
      return actions.submit({op: "pharmacy/state." + kind,
        body: {patient: patientId, scope: hc.scope, key: row.key, expected_version: row.version,
          decision: config.decision || decision, values, reason},
        failure: error => {
          if (lostScope(error)) clear("操作者または閲覧範囲が変わりました。画面を更新してください。");
          return error.message;
        },
        review: {title: label, fields: review, accept: label},
        verify: receipt => receipt.patient_id === patientId && receipt.key === row.key && receipt.version === row.version &&
          Number.isSafeInteger(receipt.review_id),
        onResult: () => {reset(); return refresh("保存しました。");}}, {guard});
    };
    target.hidden = true;
    target.after(editor);
    const first = editor.querySelector("select") || editor.querySelector("textarea");
    first?.focus({preventScroll: true});
    first?.scrollIntoView?.({block: "center"});
  }
  function action(row, config) {
    const button = stateButton(config.label, () => {
      const ready = () => active() && edit() && button.isConnected && !button.hidden;
      if (!ready()) return;
      const previous = body.querySelector("form");
      if (!previous) return form(row, config, button);
      return leaveEditors(previous, () => {
        previous.previousElementSibling.hidden = false;
        previous.remove();
        form(row, config, button);
      }, {current: () => ready() && previous.isConnected});
    });
    return button;
  }
  function report(row, data) {
    const warning = stateAttention(row);
    const status = row.confirmation ? "確認 " + postTime(row.confirmation.at) : row.witness ? "" : "確認の記録なし";
    const summary = el("summary", null, "", el("span", null, "state-lines",
      el("span", row.label + "　" + stateWhen(row)),
      el("span", [stateSpeaker(row), status].filter(Boolean).join("　"), "hc-quiet"),
      warning ? el("span", warning, "state-note") : null));
    const node = el("details", null, "hc-details", summary, el("p", row.text), original(row));
    if (data.available && edit() && !row.witness) node.append(action(row, stateConfirmation(row)));
    node.append(stateDetails(row, data.rooms));
    if (!brief && row.confirmation) {
      const target = el("div");
      node.append(stateButton("確認の履歴を見る", () => load({history: row.item}, target, result => {
        const history = result.history.filter(event => event.subject_key === row.key || event.scope.rows?.includes(row.key));
        target.replaceChildren(...history.map(event => el("p", [stateTime(event.created_at), event.actor_name,
          stateMethods[event.decision] || stateResolutions[event.decision] || "見直し", event.scope.premise?.day, event.reason].filter(Boolean).join("・"))));
      })), target);
    }
    return node;
  }
  function pairRow(pair, rows, available) {
    const columns = el("div", null, "state-comparison");
    for (const key of pair.rows) {
      const row = rows.get(key), checked = row.confirmation;
      const basis = [row.subject_label, checked?.informant || row.profession, row.source_label,
        checked?.place, stateScenes[checked?.scene], checked?.target, checked?.denominator].filter(Boolean);
      columns.append(el("div", null, "previsit-lines", el("strong", stateWhen(row)),
        el("p", basis.join("・"), "hc-quiet"), el("p", row.text),
        checked?.value ? el("p", checked.value + (checked.unit || "")) : null, original(row)));
    }
    const days = [...new Set(pair.rows.map(key => stateWhen(rows.get(key))))].join(" ／ ");
    const prior = pair.resolution;
    const status = prior ? stateResolutions[prior.decision] : "";
    const reports = pair.rows.map(key => {
      const row = rows.get(key), value = row.confirmation || row.witness;
      return [stateSpeaker(row), value?.value && value.value + (value.unit || "")].filter(Boolean).join(" ");
    });
    const box = el("details", null, "hc-details", el("summary", null, "", el("span", null, "state-lines",
      el("span", [pair.label, pair.reason, status].filter(Boolean).join("　")),
      reports.every(Boolean) ? el("span", reports.join(" ／ ")) : null,
      el("span", days, "hc-quiet"))), columns);
    if (prior) box.append(el("p", [stateTime(prior.created_at), prior.actor_name, prior.reason].join("・")));
    if (available && edit()) {
      const text = pair.rows.map(key => {
        const row = rows.get(key);
        return [stateWhen(row), row.source_label, row.text, stateEdition(row.source)].join("・");
      }).join(" ／ ");
      box.append(action({...pair, text}, {kind: "resolve", label: "この2件を整理", spec: [
        ["decision", "整理結果（必須）", "select", {"": "選択してください", ...stateResolutions}],
        ["reason", "理由（必須）", "textarea"]]}));
    }
    return box;
  }
  function basisRow(group, rows, available) {
    const chosen = group.active;
    const describe = event => {
      const s = event.scope;
      const kind = {selected: "記録から選択", reported: "本人が述べた普段", withdrawn: "撤回"}[event.decision];
      return el("div", null, "previsit-lines",
        el("p", kind + "・" + stateBasisText(s) + "（観察" + s.count + "回）"),
        el("p", s.starts_on + " 〜 " + (s.ends_on || "終了日の登録なし")),
        el("p", [stateTime(event.created_at), event.actor_name, event.reason].join("・"), "hc-quiet"),
        ...s.observations.map(ref => rows.has(ref.key) ? el("div", null, "",
          el("span", stateWhen(rows.get(ref.key)), "hc-quiet"), original(rows.get(ref.key))) : null));
    };
    const title = group.target + "　" + (chosen ? "普段 " + stateBasisText(chosen.scope) : group.reason);
    const node = el("details", null, "hc-details", el("summary", title));
    if (chosen) node.append(describe(chosen));
    if (available && edit() && (group.candidates.length || chosen)) node.append(action(group, stateBaseline(group, rows)));
    const past = el("div");
    node.append(stateButton("以前の期間と選んだ理由を見る", () => load({history: group.item}, past, result => {
      const history = result.history.filter(e => e.kind === "baseline" && e.subject_key === group.key);
      past.replaceChildren(...(history.length ? history.map(describe) : [el("p", "表示できる基準の履歴はありません。")]));
    })), past);
    return node;
  }
  function checkRow(check, rows, available) {
    const status = {due: "未確認", planned: "予定・実施未確認", future: "今後の予定", stale: "変更元を再確認"};
    const who = rows.get(check.rows[0]).confirmation;
    const target = who ? [who.target, who.place, stateScenes[who.scene], stateRoles[who.role]].filter(Boolean).join("・")
      : "訂正後の原文を確認してください。";
    const basis = (check.premise.transition_id ? "退院照合 " + check.premise.transition_id :
      "生活の変更 " + check.premise.exception_id) + "・第" + check.premise.version + "版";
    const box = el("details", null, "hc-details", el("summary", null, "",
      el("span", null, "state-lines", el("span", [check.day, check.reason, status[check.status]].join("　")),
        el("span", target, "hc-quiet"))), el("p", basis, "hc-quiet"));
    for (const key of check.rows) {
      const row = rows.get(key);
      box.append(el("p", stateWhen(row) + "　" + row.text), original(row));
    }
    if (available && edit() && check.status === "due") box.append(action({...check, text: [check.day, check.reason, target, basis].join("・")},
      {kind: "review", label: "この理由の確認を記録", decision: "rechecked", spec: [["reason", "確認内容（必須）", "textarea"]]}));
    return box;
  }
  function changeRow(change, group, rows) {
    const current = rows.get(change.current), usual = group?.active?.scope;
    const label = {changed: "変化", not_comparable: "比較不可", same: "同じ条件", no_baseline: "基準なし", unconfirmed: "未確認"};
    const describe = (row, link) => {
      const c = row.confirmation || {};
      return el("div", null, "previsit-lines", el("p", [stateWhen(row), stateSpeaker(row)].filter(Boolean).join("・")),
        el("p", [c.place, stateScenes[c.scene], c.condition, c.denominator, c.scale].filter(Boolean).join("・"), "hc-quiet"),
        link ? original(row) : null);
    };
    const value = current?.confirmation;
    const left = usual ? stateBasisText(usual) : "基準なし";
    const right = value?.value ? value.value + (value.unit || "") : current ? "値は未確認" : "未確認";
    const changed = change.comparison === "changed";
    const comparable = changed || change.comparison === "same";
    const summary = el("summary", null, "", el("span", null, "state-lines",
      el("span", (group?.target || change.label) + "　" + label[change.comparison]),
      comparable ? el("span", "普段 " + left + " ／ 今回 " + right, "state-values") : null,
      el("span", [change.reason, change.delta].filter(Boolean).join("　"), changed ? "state-note" : "hc-quiet"),
      current ? el("span", [stateWhen(current), stateSpeaker(current)].filter(Boolean).join("・"), "hc-quiet") : null));
    const columns = el("div", null, "state-comparison",
      el("div", null, "", el("strong", comparable ? "普段の根拠" : "普段　" + left),
        ...(usual?.observations || []).map(ref => describe(rows.get(ref.key), true))),
      el("div", null, "", el("strong", comparable ? "今回の条件" : "今回　" + right),
        current ? describe(current, !changed) : null,
        ...(change.undated || []).map(key => {
          const row = rows.get(key), c = row.confirmation;
          return el("div", null, "", el("strong", (c?.value || "値は未確認") + (c?.unit || "")), describe(row, true));
        })));
    const detail = el("details", null, "hc-details", summary, columns);
    return changed && current ? el("div", null, "state-change", detail, original(current, "今回の原文を開く")) : detail;
  }
  function display(data, notice) {
    viewKey = data.view_key;
    const nodes = [];
    if (notice) nodes.push(el("p", notice, "state-note", {role: "status"}));
    const status = {unavailable: "原資料を取得できません。患者と部屋の紐付けや閲覧範囲を確認してください。",
      empty: data.items.length ? "投稿に表示できる記録はありません。" : "表示できる過去の記録はありません。", partial: "一部の資料は取得・解析を確認できません。"};
    if (status[data.status]) nodes.push(el("p", status[data.status], data.status === "empty" ? "hc-quiet" : "state-note"));
    if (data.status === "partial") {
      const notes = new Set(Object.values(data.rooms).map(room => room.analysis_label).filter(Boolean));
      for (const note of notes) nodes.push(el("p", note, "hc-quiet"));
    }
    if (!data.available) nodes.push(el("p", "確認履歴を取得できません。画面を更新してください。", "state-note"));
    const rows = new Map(data.items.map(row => [row.key, row]));
    const groups = new Map((data.baselines || []).map(group => [group.key, group]));
    const changes = data.changes || [];
    const remaining = [];
    for (const change of changes) {
      const entry = changeRow(change, groups.get(change.group), rows);
      if (change.comparison === "changed") nodes.push(entry);
      else remaining.push(entry);
    }
    const pending = (data.pairs || []).filter(pair => pair.pending);
    if (pending.length) {
      nodes.push(el("h4", "未解決の相違"));
      for (const pair of pending) nodes.push(pairRow(pair, rows, data.available));
    }
    if (data.reviews?.length) {
      nodes.push(el("h4", data.reviews.some(row => row.premise.transition_id) ? "退院や生活の変更に伴う見直し" : "生活の変更に伴う見直し"));
      for (const check of data.reviews) nodes.push(checkRow(check, rows, data.available));
    }
    nodes.push(...remaining);
    const attention = [], records = [];
    for (const row of data.items) {
      // Changes in support already have their own dated review above.
      if (row.needs_review || row.counterpart_cancelled || row.counterpart_missing) attention.push(report(row, data));
      else if (!brief) records.push(report(row, data));
    }
    if (attention.length) nodes.push(el("h4", "再確認が必要な記録"), ...attention);
    if (brief) {
      if (!nodes.length) nodes.push(el("p", "比較できる観察はまだありません。", "hc-quiet"));
      body.replaceChildren(...nodes);
      return;
    }
    const past = (data.pairs || []).filter(pair => !pair.pending);
    if (past.length) nodes.push(el("details", null, "hc-details", el("summary", "ほかの観察の違いと整理結果"),
      ...past.map(pair => pairRow(pair, rows, data.available))));
    if (data.baselines?.length) {
      nodes.push(el("h4", "普段の基準"));
      for (const group of data.baselines) nodes.push(basisRow(group, rows, data.available));
    }
    if (records.length) {
      if (data.changes?.length || records.length > 3)
        nodes.push(el("details", null, "hc-details", el("summary", "観察と確認の記録"), ...records));
      else nodes.push(el("h4", "観察と確認の記録"), ...records);
    }
    if (!data.items.length && data.status === "ok" && data.available)
      nodes.push(el("p", "表示できる観察の記録はありません。", "hc-quiet"));
    if (data.total > rows.size) {
      const more = stateButton("残りの観察" + (data.total - rows.size) + "件も表示", () => leaveEditors(body, () => {
        generation++;
        return load({archive: "1"}, body, result => {
          display(result, "観察を全" + result.items.length + "件表示しました。");
          body.querySelector("summary")?.focus();
        });
      }, {current: active, reloading: true}));
      nodes.push(more);
    }
    body.replaceChildren(...nodes);
  }
  function refresh(notice = "") {
    if (!active()) return;
    generation++;
    return load({}, body, data => display(data, typeof notice === "string" ? notice : ""));
  }
  if (brief) display(brief, "");
  else Promise.resolve().then(refresh);
  return section;
}
