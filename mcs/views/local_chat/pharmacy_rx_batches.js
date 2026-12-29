"use strict";

// Only the current unsaved prescription owns this operation. A calculated end arriving
// after the click is not an individual edit. An explicitly entered end is.
function rxBatchState(grid, rp) {
  const {endDerived, endCleared, startFromBand} = rp.carry();
  const shared = rp.values();
  if (endDerived) shared.ended_on = null;
  const rows = grid.rowsOf(rp).map(row => [row.dataset.key, rxDrugValues(row), !!rp.directions.chosenFor(row)]);
  const partial = [...Object.values(rp.inputs), ...grid.rowsOf(rp).flatMap(row => Object.values(row.inputs))]
    .filter(input => input.validity?.badInput).map(input => input.name);
  return JSON.stringify([shared, rows, !!startFromBand, endCleared, partial]);
}

function rxBatchHistory(grid, edited, home = null) {
  const bar = el("div", null, "rx-undo-bar rx-change-undo", {role: "status", hidden: true});
  const clear = () => {bar.hidden = true; bar.replaceChildren();};
  const warn = text => bar.replaceChildren(el("span", text));
  const remember = (summary, operation, apply) => {
    if (home && bar.parentNode !== home) home.append(bar);
    const scope = grid.changeScope?.();
    const undo = el("button", operation + "を戻す", "text-button", {type: "button"});
    bar.replaceChildren(el("span", summary), undo);
    bar.hidden = false;
    undo.onclick = () => {
      if (!bar.contains(undo) || (scope && !scope())) return;
      if (grid.prepInput || grid.pendingChoice()) {
        bar.firstChild.textContent = "選択中の候補や調剤方法を確定するか、閉じてから戻してください。";
        return;
      }
      const {focus, note} = apply();
      if (note) warn(note);
      else clear();
      if (focus) {
        edited();
        revealEditorField(focus);
        focus.focus({preventScroll: true});
      }
    };
  };
  const order = (label, groups, focus, restore) => {
    const after = groups.map(rp => [rp, rxBatchState(grid, rp)]);
    const reasons = [...grid.mixPlan().changes.values()].map(({mix, reason}) => "元の混合" + mix.mix_no + " " + reason);
    const summary = [label, ...reasons, reasons.length ? "調剤欄で確認してください。" : ""].filter(Boolean).join("　");
    remember(summary, "行の操作", () => {
      if (after.some(([rp, state]) => !grid.table.contains(rp) || state !== rxBatchState(grid, rp))) {
        return {note: "対象の薬や用法が変わったため戻せません。剤の内容を確認し、行の操作から直してください。"};
      }
      restore();
      return {focus};
    });
  };
  return {bar, remember, order, clear};
}

// A date or a day count belongs to an entire rp. A search hit on just one medicine
// cannot select its siblings for a write. Selection for preparation is independent.
function rxBatchPlan(grid, field, scope = null) {
  return grid.rps().map(rp => {
    const rows = grid.rowsOf(rp), input = rp.inputs[field];
    const {form, interval_days: interval} = rp.inputs;
    let reason = "";
    if (scope && !rows.some(row => scope.has(row))) reason = "絞り込み外";
    else if (scope && !rows.every(row => scope.has(row))) reason = "同じ剤に非表示の薬あり";
    else if (input.validity?.badInput) reason = "入力途中";
    else if (field === "started_on") {
      if (input.value && !rp.startFromBand) reason = "開始日を個別に入力済み";
    } else if (!rows.some(row => row.inputs.drug_name.value.trim())) reason = "薬剤名なし";
    else if (form.value !== "1") reason = RX_EP_FORMS[form.value] || "剤形未入力";
    else if (rp.directions.supplements.fields.some(item => item.kind.value === "1")) reason = "漸減";
    else if (rp.hasSpacing()) reason = "隔日・間隔指定";
    else if (interval.validity?.valid === false) reason = "間隔を確認";
    return {rp, rows, input, reason, before: input.value};
  });
}

function rxBatchStale(grid, field, scope, plan) {
  const basis = plan.map(({rp}) => rxBatchState(grid, rp));
  return () => {
    const current = rxBatchPlan(grid, field, scope);
    return current.length !== plan.length || current.some(({rp, reason}, i) =>
      rp !== plan[i].rp || reason !== plan[i].reason || rxBatchState(grid, rp) !== basis[i]);
  };
}

function rxBatchSummary(plan) {
  const targets = plan.filter(item => !item.reason);
  const drugs = targets.reduce((n, item) => n + item.rows.length, 0);
  const reasons = [...new Set(plan.map(item => item.reason).filter(Boolean))];
  return {targets, count: targets.length + "剤" + drugs + "薬",
    excluded: reasons.length ? "対象外" + (plan.length - targets.length) + "剤（" + reasons.join("・") + "）" : ""};
}

function rxBatchPeriod(rp) {
  const {started_on, ended_on, days} = rp.inputs;
  return {start: started_on.value, end: ended_on.value, days: days.value, state: rp.carry()};
}

// The user may have made a later exception to one rp. Restore independent rps
// only, leaving any new date, period or instruction and its calculation intact.
function rxRememberDates(grid, targets, summary, action, restoreBand) {
  const records = targets.map(({rp, original, input}) => ({rp, original, input, after: rxBatchState(grid, rp)}));
  grid.history.remember(summary, action, () => {
    const kept = [], restored = [];
    for (const {rp, original, input, after} of records) {
      if (!grid.table.contains(rp) || after !== rxBatchState(grid, rp)) {
        kept.push("剤" + rp.number);
        continue;
      }
      rp.restorePeriod(original);
      restored.push(input);
    }
    const band = restored.length && restoreBand?.();
    const note = kept.length ? kept.join("・") + "は個別の変更を残しました。用法の詳細で確認してください。" : "";
    return {focus: band || restored[0], note};
  });
}

function rxRpCaption(grid, rp, issues, required) {
  const rows = grid.rowsOf(rp), {form, usage, days, times} = rp.inputs;
  const flags = rp.values().direction.supplements.map(rxSupplementText);
  if (rp.hasSpacing()) flags.push("間隔指定");
  if (rp.periodWarning.textContent) flags.push("期間を確認");
  if (rows.some(row => row.line.pack_exclusion)) flags.push("包外あり");
  if (rows.some(row => row.line.mix_no)) flags.push("混合あり");
  const count = issues.filter(issue => rp.contains(issue.input)).length +
    grid.instructionUnconfirmedForRp(rp, required);
  return ["剤" + rp.number + "・" + rows.length + "薬", usage.value.trim() || RX_EP_FORMS[form.value] || "用法未入力",
    days.value && days.value + "日", times.value && times.value + "回分", ...flags, "要入力" + count + "件"].filter(Boolean).join("　");
}

// Search only the navigation list. Neither form controls nor read positions are
// hidden, detached, disabled or renumbered by a filter.
function rxBatchMatches(grid, issues, text, unresolved) {
  const query = rxDrugKey(text);
  const matches = [], shown = new Set(), hits = new Map();
  const required = new Set(issues.map(issue => issue.input));
  for (const rp of grid.rps()) {
    const caption = rxRpCaption(grid, rp, issues, required);
    const shared = rxDrugKey(caption + " " + rxTimings(rp.values().timings)).includes(query);
    const rows = grid.rowsOf(rp);
    for (const row of rows) {
      const {drug_name, drug_code} = row.inputs;
      if (!shared && !rxDrugKey(drug_name.value + " " + drug_code.value).includes(query)) continue;
      const label = row.drugLabel + "　" + (drug_name.value || "薬剤名なし");
      hits.set(row, {row, rp, caption, label});
      if (!unresolved) {shown.add(row); matches.push(hits.get(row));}
    }
  }
  let reception = 0, unbound = 0;
  // A shared target contributes all matching drugs to the filter, but only
  // one destination to the list, even when it spans several RPs.
  if (unresolved) for (const issue of issues) {
    const {input, prefix, text} = issue;
    const row = grid.drugOf(input), rp = grid.rpOf(input);
    const rows = row ? [row] : rp ? grid.rowsOf(rp) : input.rxTargets?.() || [];
    if (!rows.length) {
      if (input.closest(".rx-date, .rx-reception, .rx-note")) {reception++; continue;}
      unbound++;
      const label = prefix + text;
      if (rxDrugKey(label).includes(query)) matches.push({issue, label, caption: "対象の薬を確認"});
      continue;
    }
    const found = rows.filter(item => hits.has(item));
    if (!found.length) continue;
    found.forEach(item => shown.add(item));
    const hit = hits.get(found[0]);
    matches.push({...hit, issue, label: hit.label + "　" + (input.rxTargets ? prefix : "") + text});
  }
  for (const hit of matches) if (hit.rp) hit.hidden = grid.rowsOf(hit.rp).filter(row => !shown.has(row)).length;
  return {matches, shown, reception, unbound};
}

// A bounded selection keeps every result reachable on a short screen. Only the
// selected destination is expanded; Enter in search opens that same destination.
function rxBatchDialog(trigger, title, patientId, valid, build) {
  if (!valid()) return;
  const dialog = el("dialog", null, "action-review rx-batch-dialog", {"aria-label": title});
  const close = el("button", "閉じる", "text-button", {type: "button", onclick: () => dialog.close()});
  const heading = el("div", null, "lookup-head", el("h2", title), el("p", rxPatient(patientId)[1]), close);
  const content = el("div", null, "rx-batch-body");
  dialog.append(heading, content);
  document.body.append(dialog);
  const finish = proceed => {
    if (!dialog.open) return;
    dialog.close();
    if (valid()) proceed();
  };
  const field = build(content, finish);
  dialog.onkeydown = event => {if (event.key === "Escape") event.stopPropagation();};
  dialog.showModal();
  const watch = watchReviewOwner(trigger, dialog, null);
  dialog.onclose = () => {
    watch?.disconnect();
    dialog.remove();
    if (valid() && (document.activeElement === document.body || dialog.contains(document.activeElement))) trigger.focus();
  };
  field.focus();
}

function rxBatchNavigator(form, patientId, navigation, readFocus, days, starts) {
  const grid = form.grid;
  return function find(trigger, previous) {
    if (!readFocus.ready()) return;
    const valid = navigation.scope();
    rxBatchDialog(trigger, "剤・薬を探す", patientId, valid, (body, finish) => {
      const query = el("input", null, "", {type: "search", "aria-label": "薬名・剤番号・用法・日数・時点", placeholder: "薬名・剤番号・用法・日数・時点"});
      const unresolved = el("input", null, "", {type: "checkbox"});
      const status = el("p", "", "state-note", {role: "status"});
      const choices = el("select", null, "rx-batch-choices", {"aria-label": "移動先"});
      const detail = el("p", null, "rx-batch-caption");
      const open = el("button", "移動", "button button-primary", {type: "button"});
      const bulk = el("button", "該当する剤の日数を変更", "button", {type: "button"});
      const date = el("button", "開始日を変更", "button", {type: "button"});
      let result, currentRevision, composing = false;
      const selected = () => choices.value !== "" && result.matches[Number(choices.value)];
      const describe = () => {
        const current = selected();
        detail.textContent = current ? current.label + "　" + current.caption + (current.hidden ? "　この剤で非表示" + current.hidden + "薬" : "") : "";
      };
      const update = (restore = null) => {
        const problems = readFocus.currentIssues({recheck: !result || !currentRevision()});
        currentRevision = grid.displayRevision();
        result = rxBatchMatches(grid, problems, query.value, unresolved.checked);
        const {matches, shown, reception, unbound} = result, total = grid.rows().length;
        choices.replaceChildren(...matches.map(({label}, i) => el("option", label, "", {value: String(i)})));
        const index = restore ? matches.findIndex(hit => restore.issue ?
          rxSameReference(hit.issue?.ref, restore.issue.ref) : hit.row === restore.row) : 0;
        choices.value = matches[index] ? String(index) : "";
        choices.disabled = !matches.length;
        open.disabled = !selected();
        status.textContent = shown.size + "薬 / 全" + total + "薬　非表示" + (total - shown.size) + "薬";
        if (unresolved.checked) {
          const lines = problems.length - reception - unbound;
          status.textContent += `　要入力${problems.length}件（明細${lines}件・受付とメモ${reception}件` +
            (unbound ? `・対象未確定${unbound}件` : "") + `）　表示${matches.length}件`;
        }
        if (restore && !selected()) status.textContent += "　修正した項目は現在の検索結果にありません。";
        date.disabled = bulk.disabled = !!grid.bulkDays || !matches.length || unresolved.checked;
        describe();
      };
      open.onclick = () => {
        const current = selected();
        if (!current || composing) return;
        if (!currentRevision()) {
          update();
          status.textContent = "入力が変わりました。対象を選び直してください。";
          choices.value = "";
          open.disabled = true;
          describe();
          return;
        }
        finish(() => {
          if (!readFocus.ready() || current.row && (!grid.table.contains(current.row) || grid.rpOf(current.row) !== current.rp)) return;
          const origin = {label: "検索結果", canRestore: readFocus.ready, restore: same => {
            if (!same) return {heading: trigger, reason: "処方の版が変わりました。もう一度検索してください。"};
            find(trigger, {query: query.value, unresolved: unresolved.checked, current});
            return {handled: true};
          }};
          if (!current.issue) return navigation.move({input: current.row.inputs.drug_name}, origin);
          const live = readFocus.currentIssues().find(issue => rxSameReference(issue.ref, current.issue.ref));
          if (live) readFocus.focus(live, null, origin);
          else trigger.focus();
        });
      };
      bulk.onclick = () => finish(() => days(trigger, result.shown));
      date.onclick = () => finish(() => starts(trigger, result.shown));
      query.addEventListener("compositionstart", () => {composing = true;});
      query.addEventListener("compositionend", () => {composing = false; update();});
      query.addEventListener("input", event => {if (!event.isComposing && !composing) update();});
      unresolved.addEventListener("change", () => update());
      choices.addEventListener("change", () => {open.disabled = !selected(); describe();});
      query.addEventListener("keydown", event => {
        if (event.key === "Enter" && !event.repeat && !rxEditingKey(event)) {
          event.preventDefault();
          if (!open.disabled) open.click();
        }
      });
      body.append(el("div", null, "hc-inline", query, el("label", null, "rx-batch-check", unresolved, el("span", "要入力のみ"))),
        status, choices, detail, el("div", null, "hc-inline", open, bulk, date));
      if (previous) {
        query.value = previous.query;
        unresolved.checked = previous.unresolved;
      }
      update(previous?.current);
      return previous && selected() ? choices : query;
    });
  };
}

// Start dates still follow the common field as they are typed. A new rp and the
// initial previous-prescription suggestion use the same rule without creating an edit.
function rxBatchStarts(grid, band, input, changed, patientId) {
  const status = el("p", null, "rx-start-plan hc-quiet", {role: "status"});
  band.append(status);
  let prior = input.value;
  const refresh = () => {
    const {targets, count, excluded} = rxBatchSummary(rxBatchPlan(grid, "started_on"));
    const dates = [...new Set(targets.map(item => item.before || "未入力"))];
    const text = [count, dates.length === 1 && dates[0], excluded].filter(Boolean).join("　");
    if (status.textContent !== text) status.textContent = text;
  };
  const write = (targets, value, follow) => {
    const changes = targets.filter(item => item.before !== value);
    for (const item of changes) {
      item.original = rxBatchPeriod(item.rp);
      item.input.value = value;
      item.rp.startFromBand = follow;
      item.rp.refreshPeriod();
    }
    return changes;
  };
  const choose = (trigger, scope) => {
    const valid = grid.changeScope();
    const plan = rxBatchPlan(grid, "started_on", scope);
    const stale = rxBatchStale(grid, "started_on", scope, plan);
    const {targets, count, excluded} = rxBatchSummary(plan);
    rxBatchDialog(trigger, "開始日を変更", patientId, valid, (body, done) => {
      const date = el("input", null, "", {type: "date", "aria-label": "変更後の開始日"});
      const status = el("p", "", "state-note", {role: "status"});
      const before = el("select", null, "", {"aria-label": "変更する剤と現在の開始日"});
      for (const item of targets) before.append(el("option", "剤" + item.rp.number + "　" +
        (item.before || "未入力") + "　" + item.rows.length + "薬"));
      before.hidden = !targets.length;
      const accept = el("button", "開始日を反映", "button button-primary", {type: "button"});
      const show = () => {
        accept.disabled = !date.value || !targets.length;
        const dates = [...new Set(targets.map(item => item.before || "未入力"))];
        const from = dates.length === 1 ? dates[0] : "剤ごとの開始日";
        status.textContent = targets.length ? from + " → " + (date.value || "日付を選ぶ") : "対象の剤がありません。";
      };
      accept.onclick = () => {
        if (accept.disabled || !valid()) return;
        if (stale()) {
          status.textContent = "対象の薬や指示が変わりました。閉じて対象を選び直してください。";
          return;
        }
        done(() => {
          // A chosen subset must not change the default for newly added medicines.
          const changes = write(targets, date.value, false);
          if (!changes.length) return;
          rxRememberDates(grid, changes, changes.length + "剤の開始日 → " + date.value, "開始日");
          grid.edited();
        });
      };
      date.addEventListener("input", show);
      body.append(el("p", ["対象 " + count, excluded].filter(Boolean).join("　")), before, status,
        rxLabeled("対象の全剤に入れる開始日", date), accept);
      show();
      return targets.length ? date : body.closest("dialog").querySelector("button");
    });
  };
  const apply = (only = null, staff = false) => {
    if (input.validity?.badInput) return;
    const before = prior, value = input.value;
    prior = value;
    if (!value) return;
    const plan = rxBatchPlan(grid, "started_on");
    const {targets, excluded} = rxBatchSummary(only ? plan.filter(item => item.rp === only) : plan);
    const changes = write(targets, value, true);
    if (!changes.length) return;
    if (staff) {
      const summary = [changes.length + "剤の開始日　" + (before || "未入力") + " → " + value, excluded].filter(Boolean).join("　");
      rxRememberDates(grid, changes, summary, "開始日", () => {
        if (input.value === value) input.value = prior = before;
        return input;
      });
      if (!band.closest(".tabbed-panel")?.hidden) band.append(grid.history.bar);
    }
    changed();
  };
  input.addEventListener("input", event => {
    if (event.draftRestored) prior = input.value;
    else apply(null, true);
  });
  input.addEventListener("change", () => apply(null, true));
  return {refresh, apply, choose};
}

function rxBatchDays(form, bulk, {counter, unmark, changed, message, focusField, patientId}) {
  const grid = form.grid;
  const close = () => {
    if (grid.bulkDays) unmark(grid.bulkDays);
    grid.bulkDays = null;
    bulk.replaceChildren();
    bulk.remove();
  };
  const begin = (back, scope = null) => {
    if (grid.bulkDays) {focusField(grid.bulkDays); return;}
    const valid = grid.changeScope();
    if (!valid()) return;
    const plan = rxBatchPlan(grid, "days", scope);
    const {targets, excluded, count} = rxBatchSummary(plan);
    const first = targets[0];
    if (!first) {
      message.textContent = "一括入力できる内服がありません。" + excluded + "。剤ごとに確認してください。";
      return;
    }
    const original = first.before;
    if (!original || targets.some(item => item.before !== original)) {
      message.textContent = "日数がそろっていません。剤ごとに確認してください。";
      focusField(first.input);
      return;
    }
    const stale = rxBatchStale(grid, "days", scope, plan);
    const input = el("input", null, "", {type: "number", name: "bulk_days", min: "1", max: "999", value: original});
    const cancel = el("button", "一括入力をやめる", "button", {type: "button"});
    const accept = el("button", "日数を反映", "button", {type: "button"});
    const list = el("button", count + "の内訳", "text-button", {type: "button", "aria-haspopup": "dialog"});
    const finish = () => {
      close();
      changed();
      back.focus();
    };
    list.onclick = () => rxBatchDialog(list, "日数を変更する剤", patientId, valid, (body, done) => {
      const choices = el("select", null, "", {"aria-label": "剤ごとの変更と対象外の理由"});
      const detail = el("p", "", "rx-batch-caption");
      const go = el("button", "この剤へ移動", "button", {type: "button"});
      plan.forEach(({rp, reason, before}, i) => choices.append(el("option",
        "剤" + rp.number + "　" + (reason || before + "日 → " + (input.value || "未入力") + "日"), "", {value: String(i)})));
      choices.value = "0";
      const describe = () => {
        const item = plan[Number(choices.value)];
        detail.textContent = item.rows.map(row => row.inputs.drug_name.value || "薬名未入力").join("、");
      };
      choices.addEventListener("change", describe);
      go.onclick = () => done(() => {
        const item = plan[Number(choices.value)];
        if (!stale()) focusField(item.rows[0].inputs.drug_name);
        else input.focus();
      });
      body.append(choices, detail, go);
      describe();
      return choices;
    });
    cancel.onclick = () => {if (grid.bulkDays === input) finish();};
    accept.onclick = () => {
      if (grid.bulkDays !== input || !valid()) return;
      if (stale()) {
        message.textContent = "対象の薬や指示が変わりました。一括入力をやめて、もう一度開いてください。";
        return;
      }
      if (!/^[1-9][0-9]{0,2}$/.test(input.value)) {
        message.textContent = "日数は1〜999の整数で入力してください。";
        input.focus();
        return;
      }
      if (input.value !== original) {
        grid.applyingDays = true;
        try {
          for (const item of targets) {
            item.original = rxBatchPeriod(item.rp);
            item.input.value = input.value;
            rxNotify(item.input, {byStaff: true});
          }
        } finally {grid.applyingDays = false;}
        rxRememberDates(grid, targets, count + "　" + original + "日 → " + input.value + "日", "日数");
      }
      message.textContent = input.value === original ? "日数は同じです。" : "服用期間を確認してください。";
      finish();
    };
    counter?.choose("days");
    grid.bulkDays = input;
    if (!bulk.parentNode) form.querySelector(".rx-starts").append(bulk);
    bulk.append(list, rxLabeled("日数 " + original + "日 →", input), accept, cancel);
    if (excluded) bulk.append(el("span", excluded, "hc-quiet"));
    input.focus();
    input.select();
  };
  return {begin, close};
}
