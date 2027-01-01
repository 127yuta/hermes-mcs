"use strict";
// A fact is a range in a saved source. Only the offsets and classification go back to the ledger.
const HEARING_PEOPLE = {patient: "本人", family: "家族", staff: "職員", other: "その他", unknown: "不明"};
const HEARING_KINDS = {statement: "発言", observation: "観察", plan: "今後の予定", assessment: "専門職の評価"};
const HEARING_CERTAINTY = {direct: "直接確認", reported: "伝聞", unknown: "不明"};
const HEARING_USES = {record: "訪問記録", profile: "患者情報", carryover: "次回確認", schedule: "訪問予定の見直し",
  dispensing: "調剤の見直し", plan: "計画書", doctor: "医師への報告", care_manager: "ケアマネへの報告", organize: "整理候補の作成"};
const HEARING_ORIGIN = ["source_kind", "source_id", "source_version", "source_digest", "field"];
const hearingQuote = (src, start, end) => [...src.body].slice(start, end).join("");
const hearingSame = (row, src) => HEARING_ORIGIN.every(key => row[key] === src[key]);
const HEARING_RESERVED = "引用済みの箇所は、元の聞き取りで使い道を選んでください。";
const hearingReserved = (src, start, end) => src.reserved?.some(([a, b]) => start < b && a < end);
const hearingButton = (text, onclick) => el("button", text, "button", {type: "button", onclick});
const hearingWho = (row, key) => [HEARING_PEOPLE[row[key]], row[key + "_name"]].filter(Boolean).join(" ");
function hearingInfo(row) {
  return [HEARING_KINDS[row.kind], hearingWho(row, "speaker") + "から", hearingWho(row, "subject") + "について",
    HEARING_CERTAINTY[row.certainty], row.observed_on || "日付不明",
    (row.starts_on || row.ends_on) && (row.starts_on || "開始不明") + "〜" + (row.ends_on || "")].filter(Boolean).join(" ・ ");
}

function hearingSelection(src, start, end, prior, operation, remove) {
  const selected = el("fieldset", null, "hc-field hearing-selection");
  const quote = hearingQuote(src, start, end);
  const clinical = canConfirmClinical() && rxProfession();
  const kinds = {...HEARING_KINDS};
  if (!clinical) delete kinds.assessment;
  const spec = [["kind", "内容", "select", kinds], ["certainty", "確認方法", "select", HEARING_CERTAINTY],
    ["speaker", "誰の言葉・観察か", "select", HEARING_PEOPLE], ["speaker_name", "話者の続柄・呼び名"],
    ["subject", "誰についてか", "select", HEARING_PEOPLE], ["subject_name", "対象者の続柄・呼び名"],
    ["observed_on", "聞いた日・観察日", "date"], ["starts_on", "適用開始日", "date"], ["ends_on", "適用終了日", "date"]];
  if (operation === "supersedes") spec.push(["reason", "訂正理由（必須）"]);
  const defaults = operation === "supersedes" ? {...prior, reason: ""} :
    {kind: "statement", speaker: "unknown", subject: "unknown", certainty: "unknown"};
  const controls = Object.fromEntries(spec.map(s => [s[0], rxPaperField(s, defaults[s[0]])]));
  const pair = (...keys) => el("div", null, "work-fields", keys.map(k => controls[k]));
  const people = pair("speaker", "subject");
  const aliases = el("details", null, "hc-details hearing-names", el("summary", "続柄・呼び名を補う（任意）"),
    pair("speaker_name", "subject_name"));
  const showNames = () => {
    aliases.open = ["speaker", "subject"].some(k => controls[k + "_name"].querySelector("input").value ||
      ["family", "other", "staff"].includes(controls[k].querySelector("select").value));
  };
  showNames();
  for (const input of people.querySelectorAll("select")) input.addEventListener("input", showNames);
  const fields = el("div", null, "hearing-fields", people, aliases, pair("kind", "certainty"),
    controls.observed_on, el("strong", "この情報が当てはまる期間", "hearing-title"), pair("starts_on", "ends_on"));
  if (controls.reason) fields.append(controls.reason);
  const uses = el("fieldset", null, "hearing-uses", el("legend", "利用を許可する範囲"),
    el("p", "選ばなければ閲覧のみです。ここで保存しても、書類への転記や送信は行いません。", "hc-quiet"));
  const groups = [
    ["記録と支援", ["record", "profile", "carryover", "schedule", "dispensing"]],
    ["計画書と宛先別の報告", ["plan", "doctor", "care_manager"]],
    ["事業所内での自動整理", ["organize"]]
  ];
  const correcting = operation === "supersedes";
  const previous = correcting && !prior.stale ? prior.purposes : null;
  const unchanged = previous && hearingSame(prior, src) && start === prior.start && end === prior.end;
  const names = keys => keys.map(key => HEARING_USES[key]).join("、") || "閲覧のみ";
  const checks = [];
  const scope = el("p", "", "hearing-scope", {role: "status", "aria-atomic": "true"});
  const allowed = () => checks.filter(c => c.checked).map(c => c.value);
  const updateScope = () => {scope.textContent = "保存後の利用範囲　" + names(allowed());};
  for (const [title, keys] of clinical ? groups : groups.slice(0, 1)) {
    const group = el("fieldset", null, "hc-checks", el("legend", title));
    uses.append(group);
    for (const key of keys) {
      const checkbox = el("input", null, "", {type: "checkbox", name: "purpose", value: key});
      checkbox.checked = Boolean(unchanged && previous.includes(key));
      checkbox.addEventListener("change", updateScope);
      checks.push(checkbox);
      group.append(el("label", null, "", checkbox, el("span", HEARING_USES[key])));
    }
  }
  updateScope();
  uses.append(scope);
  if (correcting) {
    const before = el("p", previous ? "訂正前の使い道　" + names(previous) : "訂正前の使い道を照合できません。", "hc-quiet");
    const notice = el("p", "", "hc-caution", {role: "status"});
    const reset = () => {
      for (const input of checks) input.checked = false;
      updateScope();
      notice.textContent = "訂正後に使える範囲を選び直してください。選ばずに保存すると閲覧のみになります。";
    };
    if (!unchanged) reset();
    for (const [key] of spec) {
      if (key !== "reason") fields.querySelector('[name="' + key + '"]').addEventListener("input", reset);
    }
    fields.append(before, notice);
  }
  const title = correcting ? "訂正" : operation ? "追記" : "選択した箇所";
  selected.append(el("legend", title + " ・ " + src.label), el("p", quote, "hc-memo-old"), fields, uses,
    hearingButton("選択を外す", () => remove(selected)));
  selected.values = () => ({...Object.fromEntries(HEARING_ORIGIN.map(k => [k, src[k]])), start, end,
    ...formValues(fields, spec), purposes: allowed(),
    ...(operation ? {[operation]: prior.fact_id, expected_version: prior.version} : {})});
  selected.review = () => {
    const value = selected.values();
    const lines = [quote];
    if (correcting) {
      lines.push("訂正前の使い道　" + (previous ? names(previous) : "照合できません"));
      lines.push("訂正後の使い道　" + names(value.purposes));
      if (previous) {
        const removed = previous.filter(key => !value.purposes.includes(key));
        const added = value.purposes.filter(key => !previous.includes(key));
        if (removed.length) lines.push("外す使い道　" + names(removed));
        if (added.length) lines.push("追加する使い道　" + names(added));
      }
    } else lines.push(names(value.purposes));
    return [hearingInfo(value), [...lines, value.reason].filter(Boolean).join("　")];
  };
  return selected;
}

function hearingEntry(card, src, start, end) {
  const number = el("strong"), who = el("span", "", "hc-quiet"), uses = el("span", "", "hc-quiet");
  const brief = el("span", null, "hearing-brief", number, el("span", hearingQuote(src, start, end)), who, uses);
  const context = el("div", null, "hearing-context");
  const entry = el("details", null, "hc-details hearing-entry", el("summary", null, "", brief),
    el("div", null, "hearing-pair", context, el("div", null, "hearing-input", card)));
  entry.open = true;
  const describe = () => {
    const values = card.values();
    who.textContent = hearingInfo(values);
    uses.textContent = card.querySelector(".hearing-scope").textContent;
  };
  entry.ontoggle = () => {if (!entry.open) describe();};
  entry.renumber = (i, total) => {
    number.textContent = i + 1 + "件目";
    if (total === 1) entry.open = true;
    if (!entry.open) describe();
  };
  entry.showOriginal = original => {
    context.replaceChildren();
    if (!original || hearingReserved(original, start, end)) return;
    // Keep only the continuous text around this choice. Never bridge a reserved quotation.
    const chars = [...original.body];
    let from = 0, to = chars.length;
    for (const [a, b] of original.reserved || []) {
      if (b <= start) from = Math.max(from, b);
      if (a >= end) to = Math.min(to, a);
    }
    context.append(el("strong", original.label + "の原文"),
      el("p", null, "hc-note", (from ? "…" : "") + chars.slice(from, start).join(""),
        el("mark", chars.slice(start, end).join("")), chars.slice(end, to).join("") + (to < chars.length ? "…" : "")));
  };
  entry.showOriginal(src);
  return entry;
}

// Textarea offsets count UTF-16 units. The API and the existing sentence splitter count Unicode code points.
function hearingOrigin(src, choose) {
  const source = el("textarea", null, "hc-memo-text", {value: src.body, readOnly: true, rows: 4,
    "aria-label": src.label + "の原文", autocomplete: "off"});
  const notice = el("p", "", "hc-quiet", {role: "status"});
  const add = hearingButton("選択した部分を使う", () => {
    const [start, end] = [source.selectionStart, source.selectionEnd].map(n => [...src.body.slice(0, n)].length);
    if (!hearingQuote(src, start, end).trim()) {
      notice.textContent = "原文から使う部分を選択してください。";
      source.focus();
      return;
    }
    if (hearingReserved(src, start, end)) {
      notice.textContent = "引用済みの箇所が含まれています。その部分を除いて選び直してください。";
      source.focus();
      return;
    }
    notice.textContent = "";
    choose(src, start, end);
  });
  const node = el("details", null, "hc-details hearing-source", el("summary", src.label + " ・ " + postTime(src.recorded_at)));
  const chars = [...src.body];
  const reserved = [...(src.reserved || [])].sort(([a], [b]) => a - b);
  if (reserved.length) node.append(el("p", HEARING_RESERVED, "hc-quiet"));
  // Never join words across a restricted range. Each remaining fragment requires its own explicit choice.
  const offer = (start, end, whole) => {
    if (start >= end) return;
    const text = chars.slice(start, end).join("");
    if (text.trim()) node.append(hearingButton((whole ? "この文を使う　" : "この部分を使う　") + text,
      () => choose(src, start, end)));
  };
  for (const [start, end] of src.ranges) {
    let cursor = start;
    for (const [a, b] of reserved) {
      if (a >= end) break;
      if (b <= cursor) continue;
      offer(cursor, a, false);
      cursor = b;
    }
    offer(cursor, end, cursor === start);
  }
  const full = reserved.reduce((end, [a, b]) => a <= end ? Math.max(end, b) : end, 0) === chars.length;
  const partial = el("details", null, "hc-details", el("summary", full ? "引用済みの原文を確認" : "原文から一部分を選ぶ"),
    source, full ? null : add, notice);
  partial.open = !src.ranges.length || reserved.length > 0;
  node.append(partial);
  return node;
}

function hearingWork(data, guard, refresh, invalidate) {
  const patient = data.patient_id, visit = data.visit;
  const form = el("form", null, "visit-task-form hearing-work"), options = el("div", null, "hearing-originals"),
    selections = el("div", null, "hearing-selections"), existing = el("div");
  const status = el("p", "", "state-note", {role: "status", tabIndex: -1});
  const problems = formProblems(form);
  const save = el("button", "使い道を保存", "button button-primary", {type: "submit", hidden: true});
  const chooseAgain = el("p", "", "hc-quiet", {role: "status"});
  const resume = hearingButton("未保存の入力に戻る", () => {
    if (guard() && !pending) focusChangedEditor(editingControls(form));
  });
  resume.hidden = true;
  let target = null, pending = false, uncertain = false;
  const cards = () => [...selections.querySelectorAll(".hearing-selection")];
  const renumber = () => {
    problems.clear();
    const entries = [...selections.children];
    entries.forEach((entry, i) => entry.renumber(i, entries.length));
  };
  const reasons = () => [...existing.querySelectorAll("input")].filter(input => input.value);
  const resumeState = () => {
    const editors = editingControls(form);
    resume.hidden = !editors.length;
    resume.textContent = uncertain || changedField.get(editors[0])?.getAttribute("role") === "status" ?
      "保存結果の確認に戻る" : "未保存の入力に戻る";
  };
  const dirty = (announce = true) => {
    const changed = Boolean(target || cards().length || pending || uncertain || reasons().length);
    save.hidden = !cards().length;
    trackEditor(form, changed, "記録の使い道");
    if (changed) {
      form.dataset.unsaved = "true";
      changedField.set(form, uncertain ? again : reasons()[0] || chooseAgain.querySelector("button") ||
        selections.querySelector("select") || status);
    } else {
      delete form.dataset.unsaved;
      changedField.delete(form);
    }
    resumeState();
    if (announce && !pending && !uncertain) status.textContent = changed ? "使い道は未保存です。" : "";
  };
  function choose(src, start, end, selection = target) {
    if (!guard() || pending || uncertain || !data.sources.includes(src)) return;
    if (hearingReserved(src, start, end)) {
      status.textContent = HEARING_RESERVED;
      status.focus();
      return;
    }
    if (cards().length >= 50) {status.textContent = "一度に選べるのは50件までです。"; return;}
    const card = hearingSelection(src, start, end, selection?.row, selection?.op, node => {
      if (pending || uncertain) return;
      node.closest(".hearing-entry").remove();
      renumber();
      dirty();
      options.querySelector("summary")?.focus();
    });
    for (const previous of selections.children) previous.open = false;
    selections.append(hearingEntry(card, src, start, end));
    renumber();
    target = null;
    for (const detail of options.querySelectorAll(".hearing-source")) detail.open = false;
    chooseAgain.replaceChildren();
    dirty();
    const first = card.querySelector("select");
    first.focus();
    changedField.set(form, first);
  }
  function change(row, op) {
    if (!guard() || pending || uncertain) return;
    target = {row, op};
    const cancel = hearingButton("選び直しをやめる", () => {target = null; chooseAgain.replaceChildren(); dirty();});
    chooseAgain.replaceChildren(el("span", "記録 " + row.fact_id + " の" + (op === "supersedes" ? "訂正" : "追記") +
      "に使う箇所を選んでください。"), cancel);
    dirty();
    options.querySelector("summary")?.focus();
  }
  function action(row, text, op) {
    return hearingButton(text, () => {
      if (pending || uncertain || !guard()) return;
      const original = data.sources.find(src => hearingSame(row, src));
      if (op === "supersedes" && original) {
        choose(original, row.start, row.end, {row, op});
      } else change(row, op);
    });
  }
  function renderSources() {
    const originals = data.sources.map(src => hearingOrigin(src, choose));
    options.replaceChildren(chooseAgain, ...originals);
    if (originals.length === 1 && !activeRows.length) originals[0].open = true;
    for (const entry of selections.children) {
      const values = entry.querySelector(".hearing-selection").values();
      entry.showOriginal(data.sources.find(src => hearingSame(values, src)));
    }
  }
  function blocked(facts) {
    for (const [i, fact] of facts.entries()) {
      const src = data.sources.find(s => hearingSame(fact, s));
      if (src && !hearingReserved(src, fact.start, fact.end)) continue;
      selections.children[i].showOriginal(null);
      selections.children[i].open = true;
      status.textContent = (i + 1) + "件目の選択を外してください。" + (src ? HEARING_RESERVED : "元の記録が変わりました。");
      status.focus();
      return true;
    }
    return false;
  }
  const activeRows = data.items.filter(r => !r.stale);
  const checked = row => row.patient_id === patient && row.visit_id === visit.visit_id;
  const again = hearingButton("保存できたか確かめる", async () => {
    if (!guard() || pending) return;
    again.disabled = true;
    try {
      const result = await api("hc/pharmacy/hearings", {patient, visit: visit.visit_id, actor: hc.actor, sources: "1"});
      if (!guard()) return;
      if (result.patient_id !== patient || result.visit.visit_id !== visit.visit_id || result.visit.version !== visit.version ||
          result.visit.visit_date !== visit.visit_date || result.items.some(r => !checked(r)) ||
          result.sources.some(s => s.visit_id !== visit.visit_id)) throw new Error();
      const matches = cards().every(card => {
        const values = card.values();
        return result.items.some(r => !r.stale && Object.entries(values).every(([k, v]) => k === "purposes" ?
          v.length === r.purposes.length && v.every(use => r.purposes.includes(use)) :
          k === "expected_version" || (typeof v === "string" ? v.trim() : v) === r[k]));
      });
      if (matches && cards().length) return complete();
      if (withdrawal && result.items.some(r => r.supersedes === withdrawal.id && r.withdrawn)) return complete();
      data.sources = result.sources;
      renderSources();
      uncertain = false;
      lock(false);
      if (blocked(cards().map(c => c.values()))) return;
      status.textContent = "保存内容と一致する記録がありません。入力を確認してください。";
    } catch (error) {
      if (guard(error)) status.replaceChildren("保存結果が分かりません。", again);
    } finally {again.disabled = false;}
  });
  function lock(busy) {
    form.setAttribute("aria-busy", String(pending));
    options.inert = selections.inert = existing.inert = save.disabled = busy;
    dirty(false);
  }
  function complete() {
    pending = uncertain = false;
    target = null;
    for (const input of reasons()) input.value = "";
    selections.replaceChildren();
    problems.clear();
    dirty();
    status.textContent = "保存しました。";
    return refresh();
  }
  let withdrawal = null;
  async function submit(event, row, reason) {
    event.preventDefault();
    if (!guard() || pending || uncertain || !canDraftClinical()) return;
    if (hasEditors(existing)) {status.textContent = "反映先に未保存の入力があります。先に保存するか、選択を取り消してください。"; return;}
    if (target || row && cards().length) {status.textContent = "選択中の箇所を先に保存するか、選択を外してください。"; return;}
    if (reasons().some(input => input !== reason)) {status.textContent = "入力中の撤回理由を先に確認してください。"; return;}
    if (row && !reason.value.trim()) {status.textContent = "撤回理由を入力してください。"; reason.focus(); return;}
    if (!row && !cards().length) return;
    const facts = cards().map(c => c.values());
    if (blocked(facts)) return;
    const errors = [];
    for (const [i, fact] of facts.entries()) {
      const missing = fact.supersedes && !fact.reason.trim();
      if (missing || fact.starts_on && fact.ends_on && fact.ends_on < fact.starts_on) {
        const text = missing ? "訂正理由を入力してください。" : "適用終了日は開始日以降の日付を選んでください。";
        const input = cards()[i].querySelector(missing ? '[name="reason"]' : '[name="ends_on"]');
        errors.push({input, text, prefix: facts.length > 1 ? i + 1 + "件目　" : ""});
      }
    }
    if (problems.show(errors)) {
      const first = errors[0].input;
      first.closest(".hearing-entry").open = true;
      changedField.set(form, first);
      first.focus();
      return;
    }
    const review = row ? [["撤回する記録", row.quote || "記録 " + row.fact_id], ["理由", reason.value.trim()]] :
      cards().map(c => c.review());
    const label = row ? "使い道を撤回" : "使い道を保存";
    withdrawal = row ? {id: row.fact_id, expected_version: row.version, reason: reason.value.trim()} : null;
    pending = true;
    lock(true);
    try {
      if (!await reviewAction({title: label, fields: [rxPatient(patient), ["訪問日", visit.visit_date], ...review],
        description: "元の記録は変わりません。下書きへの反映は使い先ごとに選びます。", accept: label}) || !guard()) return;
      if (blocked(facts)) return;
      invalidate();
      await hcPost(row ? "pharmacy/hearing.withdraw" : "pharmacy/hearing.save",
        {patient, visit: visit.visit_id, expected_visit_version: visit.version, ...(withdrawal || {facts})},
        {quiet: true, verify: ({record}) => record?.patient_id === patient && record.visit_id === visit.visit_id &&
          record.visit_version === visit.version && record.fact_ids?.length > 0 && record.fact_ids.every(Number.isSafeInteger)});
      if (guard()) await complete();
    } catch (error) {
      if (!guard(error)) return;
      if (error.code === "outcome_unknown") {
        uncertain = true;
        status.replaceChildren("保存結果が分かりません。入力は残しています。", again);
      } else if (error.code === "version_conflict") {
        status.replaceChildren("元の記録が変わりました。使う箇所を選び直してください。", hearingButton("画面を更新する", () =>
          leaveEditors(form, refresh, {reloading: true, current: guard})));
      } else status.textContent = "保存できていません。" + error.message;
    } finally {
      pending = false;
      if (form.isConnected) lock(uncertain);
    }
  }
  if (canDraftClinical()) {
    renderSources();
    selections.addEventListener("input", event => {
      if (!pending && !uncertain && selections.contains(event.target)) changedField.set(form, event.target);
    });
    form.append(resume, el("div", null, "hearing-compare", options, selections), problems.summary, save);
  }
  form.onsubmit = event => submit(event);
  form.append(status, existing);
  for (const row of data.items) {
    if (row.replaced_by || row.withdrawn) continue;
    const heading = el("span", row.stale ? "記録 " + row.fact_id + " ・ 元の記録を再確認" : hearingInfo(row));
    const node = el("details", null, "hc-details", el("summary", null, "", heading), el("p", row.stale ? "元の版を照合できません。使い道を選び直してください。" : row.quote, "hc-memo-old"));
    node.dataset.hearingFact = String(row.fact_id);
    node.dataset.hearingVersion = String(row.version);
    if (!row.stale) node.append(el("p", row.purposes.map(k => HEARING_USES[k]).join("、") || "閲覧のみ", "hc-quiet"),
      el("p", [row.author, postTime(row.created_at), "記録 " + row.fact_id + " ・ 第" + row.version + "版",
        row.supersedes && "記録 " + row.supersedes + " を訂正", row.supplements && "記録 " + row.supplements + " に追記"]
        .filter(Boolean).join("　"), "hc-quiet"));
    if (canDraftClinical()) {
      const reason = el("input", null, "", {type: "text", maxLength: 200, autocomplete: "off", "aria-label": "撤回理由"});
      reason.addEventListener("input", () => dirty());
      const remove = el("details", null, "hc-details", el("summary", "撤回する"), el("label", "撤回理由", "hc-field", reason),
        hearingButton("使い道を撤回", event => submit(event, row, reason)));
      if (canConfirmClinical() && !row.stale && row.purposes.some(p => p !== "organize")) {
        const marker = el("span", "", "hc-caution", {role: "status"});
        heading.append(marker);
        node.append(hearingReuse({
          patient, visit, fact: row, guard, invalidate, refresh: () => refresh(row), labels: HEARING_USES, button: hearingButton,
          onState: state => {
            if (marker.textContent !== state) marker.textContent = state;
            resumeState();
          }
        }));
      }
      node.append(action(row, "使い道を訂正", "supersedes"));
      if (!row.stale) node.append(hearingButton("使う箇所を選び直す", () => change(row, "supersedes")),
        action(row, "追記する", "supplements"));
      node.append(remove);
    }
    existing.append(node);
  }
  form.activeRows = activeRows;
  return form;
}

// Opening the optional section is the only trigger for the source read. No editor state is shared across visits.
function hearingPanel(row, current) {
  const patient = row.patient_id, visit = row.visit_id;
  const panel = pharmacyReadPanel(patient, "訪問メモと記録の使い道", async (reload, valid, summary, original) => {
    const version = row.version, same = rxPaperReadGuard();
    const loaded = await original("hc/pharmacy/hearings", {visit, actor: hc.actor, sources: "1"});
    if (!valid() || !same() || loaded.patient_id !== patient || loaded.visit?.visit_id !== visit ||
        loaded.visit.version !== version || loaded.visit.visit_date !== row.visit_date ||
        loaded.items.some(item => item.patient_id !== patient || item.visit_id !== visit) ||
        loaded.sources.some(src => src.visit_id !== visit)) throw new Error();
    const root = el("div", null, "hearing-panel");
    const selected = loaded.sources.find(src => src.source_kind === "memo");
    const latest = selected && {memo_id: selected.source_id, written_at: selected.recorded_at, written_by: selected.written_by,
      patient_id: patient, visit_id: visit, body: selected.body};
    const local = {...row, memo: latest ? {latest, versions: []} : null};
    const notice = el("p", "", "hc-quiet", {role: "status", tabIndex: -1});
    const guard = error => {
      if (same() && !visitAccessLost(error) && !["actor_required", "not_qualified", "pharmacist_required"].includes(error?.code) &&
          row.version === version && row.patient_id === patient && row.visit_id === visit) {
        // A folded panel can still own a pending receipt. Discarded or superseded panels cannot.
        return valid() || !panel.open && root.isConnected && current() && scopeAllowsPatient(patient);
      }
      for (const node of editingControls(root)) trackEditor(node, false);
      panel.refreshActorRead();
      return false;
    };
    const choices = el("details", null, "hc-details hearing-choices", el("summary", "記録の使い道"));
    let changed = false, addon;
    const invalidate = () => addon?.invalidateHearing?.();
    const refresh = async fact => {
      if (!guard()) return;
      const editors = editingControls(root);
      if (editors.length) {
        const message = editors.some(editorAwaitingResult) ? "ほかの保存結果を確認してから更新してください。" : "未保存の入力が残っています。";
        notice.replaceChildren(message, hearingButton("保存した内容を確認する", () =>
          leaveEditors(root, reload, {reloading: true, current: guard})));
        return;
      }
      await reload();
      if (panel.open && panel.isConnected) {
        const next = panel.querySelector(".hearing-choices");
        if (!next) return;
        next.open = true;
        const saved = Number.isSafeInteger(fact?.fact_id) && next.querySelector(`[data-hearing-fact="${fact.fact_id}"]`);
        if (saved && saved.dataset.hearingVersion === String(fact.version)) {
          saved.open = true;
          saved.querySelector("summary").focus();
        } else next.querySelector("summary").focus();
      }
    };
    const memo = memoEditor(local, null, (dirty, unsettled) => {
      // A successful save retires the source, including after an interrupted reply.
      // Keep memo edits available, but do not start a choice on an uncertain edition.
      if (!changed && choices.hidden !== unsettled) {
        notice.textContent = unsettled ? "メモの保存結果を確認してから、使い道を選べます。" : "";
      }
      choices.hidden = unsettled || changed;
      if (dirty || !changed) return;
      changed = false;
      refresh();
    }, {current: guard, ready: () => {
      if (!hasEditors(choices)) {invalidate(); return true;}
      notice.textContent = "使い道に未保存の入力があります。先に保存するか、選択を外してください。";
      notice.focus();
      return false;
    }, saved: () => {
      invalidate();
      changed = true;
      choices.replaceChildren(el("summary", "記録の使い道"));
      notice.replaceChildren("保存済みのメモが変わりました。", hearingButton("保存したメモを確認する", refresh));
    }});
    const sourceCurrent = error => guard(error) && !choices.hidden;
    const work = hearingWork(loaded, sourceCurrent, refresh, invalidate);
    choices.append(work);
    if (loaded.items.length && canConfirmClinical() && rxProfession()) {
      choices.append(hearingImpacts(patient, {visit, version}, sourceCurrent));
    }
    if (!loaded.sources.length) choices.append(el("p", "訪問メモを保存すると、使う箇所を選べます。", "hc-quiet"));
    if (typeof hearingOrganization === "function") {
      addon = hearingOrganization(patient, row, sourceCurrent, work.activeRows);
      choices.append(addon);
    }
    if (typeof transcriptClinicalWorkspace === "function") {
      if (loaded.transcript_clinical) {
        choices.append(transcriptClinicalWorkspace(loaded.transcript_clinical));
      } else if (loaded.sources.some(src => src.source_kind === "transcript") ||
          loaded.items.some(item => item.source_kind === "transcript")) {
        const clinicalWrap = el("details", null, "hc-details", el("summary", "会話からの臨床整理・申告差異・残薬・夜間確認"));
        const clinicalBody = el("div");
        clinicalWrap.append(clinicalBody);
        let loadedClinical = false;
        let loadingClinical = false;
        async function loadClinicalWorkspace() {
          if (loadingClinical || !clinicalWrap.open) return;
          loadingClinical = true;
          clinicalBody.replaceChildren(el("p", "会話由来の臨床照合を読み込んでいます…", "hc-quiet", {role: "status"}));
          try {
            const claims = loaded.items.filter(i => i.source_kind === "transcript" && !i.withdrawn && !i.replaced_by && !i.stale);
            const txIds = claims.map(item => item.fact_id);
            const readClaim = async item => {
              const result = await api("hc/pharmacy/transcript-leftover", {patient, visit, fact: item.fact_id});
              if (result && (result.patient_id !== patient || result.visit_id !== visit || result.visit_date !== row.visit_date ||
                  result.speaker_claim?.fact_id !== item.fact_id || result.speaker_claim.version !== item.version)) {
                throw new Error("version_conflict");
              }
              return result;
            };
            // The first statement as its latest correction reads. Its length and its version must be of the same text.
            const segmentOf = src => src.field.match(/^seg:(\d+):c:(\d+)$/)?.slice(1).map(Number) || [0, 0];
            const rawTx = loaded.sources.find(s => s.source_kind === "transcript");
            const [firstSegN] = rawTx ? segmentOf(rawTx) : [0];
            const firstTx = loaded.sources.filter(s => rawTx && s.source_kind === "transcript" && s.source_id === rawTx.source_id &&
              s.source_version === rawTx.source_version && segmentOf(s)[0] === firstSegN)
              .sort((a, b) => segmentOf(b)[1] - segmentOf(a)[1])[0];
            const firstLen = firstTx?.body ? [...firstTx.body].length : 0;
            const factParam = txIds.length ? txIds.join(",") : "";
            const specs = [
              ["usageContext", "使い道整理", firstTx && firstLen > 0 ? () => api("hc/pharmacy/transcript-usage-context", {
                patient, visit, audio: firstTx.source_id, version: firstTx.source_version,
                segment: firstSegN,
                selections: JSON.stringify([{start: 0, end: firstLen, correction_version: segmentOf(firstTx)[1], speaker: "unknown", subject: "patient"}]),
              }) : null],
              ["claimCompare", "申告差異の比較", new Set(txIds).size > 1 ? () => api("hc/pharmacy/transcript-claims", {patient, visit, fact_ids: factParam}) : null],
              ["leftoverLink", "残薬の照合", claims.length ? () => readClaim(claims[0]) : null],
              ["nightTimeline", "夜間頓用の時系列照合", factParam ? () => api("hc/pharmacy/transcript-night-prn", {patient, visit, fact_ids: factParam}) : null],
            ];
            const settled = await Promise.allSettled(specs.map(([, , run]) => (run ? run() : Promise.resolve(null))));
            if (!sourceCurrent() || !clinicalWrap.isConnected) return;
            if (settled.some(outcome => outcome.status === "rejected" && !sourceCurrent(outcome.reason))) return;
            const resolved = {};
            const failedLabels = [];
            specs.forEach(([key, label, run], idx) => {
              if (!run) {
                resolved[key] = null;
                return;
              }
              const outcome = settled[idx];
              if (outcome.status === "fulfilled") {
                resolved[key] = outcome.value;
              } else {
                resolved[key] = null;
                // The claim selector has its own retry and keeps the other statements available.
                if (key !== "leftoverLink" || claims.length < 2) failedLabels.push(label);
              }
            });
            loadedClinical = failedLabels.length === 0;
            const nodes = [];
            if (failedLabels.length) {
              const retryBtn = el("button", "もう一度読み込む", "text-button", {
                type: "button",
                onclick: () => {
                  loadedClinical = false;
                  loadClinicalWorkspace();
                },
              });
              nodes.push(el("div", null, "state-note", {role: "status"},
                el("p", `一部の臨床照合を読み込めませんでした（${failedLabels.join("・")}）。`, "hc-quiet"),
                retryBtn));
            }
            const hasAnyPanel = Boolean(resolved.usageContext || resolved.claimCompare || resolved.leftoverLink ||
              claims.length > 1 || resolved.nightTimeline);
            if (hasAnyPanel) {
              nodes.push(transcriptClinicalWorkspace({
                usageContext: resolved.usageContext,
                claimCompare: resolved.claimCompare,
                leftoverLink: resolved.leftoverLink,
                leftoverOptions: {claims, readClaim, guard: sourceCurrent},
                nightTimeline: resolved.nightTimeline,
                onSaved: () => refresh(),
                nightOptions: {onRefresh: () => refresh()},
              }));
            } else if (!failedLabels.length) {
              nodes.push(el("p", "表示できる会話由来の臨床照合はありません。", "hc-quiet"));
            }
            clinicalBody.replaceChildren(...nodes);
          } catch {
            if (sourceCurrent() && clinicalWrap.isConnected) {
              loadedClinical = false;
              const retryBtn = el("button", "もう一度読み込む", "text-button", {
                type: "button",
                onclick: () => loadClinicalWorkspace(),
              });
              clinicalBody.replaceChildren(el("div", null, "state-note", {role: "status"},
                el("p", "会話由来の臨床照合を読み込めませんでした。", "hc-quiet"),
                retryBtn));
            }
          } finally {
            loadingClinical = false;
          }
        }
        clinicalWrap.ontoggle = () => {
          if (!clinicalWrap.open || loadedClinical) return;
          loadClinicalWorkspace();
        };
        choices.append(clinicalWrap);
      }
    }
    if (latest) {
      const editor = el("details", null, "hc-details hearing-memo", el("summary", "保存した訪問メモ"), memo);
      editor.open = true;
      choices.ontoggle = () => {
        if (choices.open && !hasEditors(memo)) editor.open = false;
      };
      root.append(editor, notice, choices);
    } else root.append(memo, notice, choices);
    return root;
  }, {current, className: "hc-details"});
  return panel;
}
