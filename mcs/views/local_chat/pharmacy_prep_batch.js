"use strict";

// Only compare the live source and its row references. No scan text, document
// contents or undo data belongs in the prescription request or the draft.
function rxPrepBasis(grid) {
  const {read, receipt, header, link} = grid.prepContext?.() || {};
  const draft = read?.source.draft;
  return {header, link, read: read?.terms(), version: draft?.source_version, receipt: receipt?.receipt_id,
    receiptVersion: receipt?.version, unresolvedPaper: !!(grid.unresolvedPaperPrep?.({batch: true}) ||
      grid.record?.paper_instruction_extract?.unresolved?.length)};
}

// Keep the original objects for group/mix bindings. Neither displayed numbers nor
// product names identify an editable row. Selection and page are not edits.
function rxPrepRevision(grid, selecting = false) {
  const form = grid.table.closest("form"), allowed = grid.operationScope();
  // Opening an editor or previewing a source cancels searches, but changes
  // neither the prescription nor the operation that can be undone.
  const unchanged = selecting && form.drugSearchScope();
  const person = ledgerPatient(hc.patient), rows = grid.rows(), rps = grid.rps();
  const groups = [...grid.prep.groups], mixes = [...grid.prep.mixes], items = [...grid.instructions];
  const same = (before, now) => before.length === now.length && before.every((item, i) => item === now[i]);
  const state = () => {
    const {viewSource: source, lines, instructions, instruction_state, unreadable_targets} = grid.displayRx();
    const paper = source?.paper_origin;
    // An automatic end can hide a value and flag a course or mixture for
    // review. Undo compares the input and its live targets, not those display
    // changes. A new plan still checks the full display, including stale.
    const edits = selecting ? instructions : items.map(({_rps, _preps, ...item}, i) => [item, instructions[i].targets]);
    return JSON.stringify([form.reviewPatient(), person?.version, hc.resident, hc.meta?.write_level, grid.actorInfo(),
      source?.patient_id, source?.prescription_id, source?.version, paper?.version, paper?.work_digest,
      source?.read_source_version, paper?.trace, rxPrepBasis(grid),
      rows.map((row, i) => [row.dataset.key, row.loadedPosition, lines[i].rp_no, lines[i].direction_master,
        lines[i].unreadable_direction, selecting && row.dataset.selected === "1"]),
      grid.prep, rps.map(rp => rxBatchInputs(grid, rp, null, {prepUndo: !selecting})), edits, instruction_state, unreadable_targets]);
  };
  const previous = state();
  return () => allowed() && (!unchanged || unchanged()) && rxCanEnter(hc.patient) && (!hc.resident || !!hc.actor) &&
    !!person && person === ledgerPatient(hc.patient) && same(rows, grid.rows()) && same(rps, grid.rps()) &&
    same(groups, grid.prep.groups) && same(mixes, grid.prep.mixes) && same(items, grid.instructions) &&
    state() === previous;
}

function rxPrepPeriodProblem(grid, rows) {
  for (const rp of new Set(rows.map(grid.rpOf))) {
    const {calculating, calculationFailed, warning} = rp.carry();
    if (calculating) return "剤" + rp.number + "の終了日を計算しています。";
    if (calculationFailed) return "剤" + rp.number + "の" + warning;
  }
  return "";
}

// Use the existing one-operation history. Only preparation fields can be restored.
// In particular no copy of a prior pharmacist's evidence goes into an undo record.
function rxPrepUndo(grid, focus, summary, processing) {
  const form = grid.table.closest("form");
  if (!form || !grid.history.bar || !focus) return () => {};
  const groups = grid.prep.groups.map(group => [group, {label: "", note: "", timings: [], ...group}]);
  const marks = grid.rows().map(row => {
    const {one_pack, pack_exclusion, pack_exclusion_note} = row.line;
    return [row, {one_pack, pack_exclusion, pack_exclusion_note}];
  });
  const instructions = [...grid.instructions];
  const restoreChoices = grid.onetime?.rememberChoices();
  const restoreCarry = grid.readCarry?.captureUndo();
  const restoreDefaults = grid.defaultPrep?.captureUndo();
  return () => {
    const current = rxPrepRevision(grid);
    const scope = grid.operationScope();
    const expired = () => (scope() ? "処方の入力内容か原本の版が変わったため戻せません。" :
      "受付、担当者、または編集権限が変わったため戻せません。") +
      "処方順で該当する薬の調剤欄か追加指示を直してください。";
    const {bar} = grid.history;
    grid.history.remember(summary, processing ? "直前の加工変更" : "直前の包装変更", [], () => {
      if (!current()) return {note: expired()};
      restoreChoices?.();
      grid.prep.groups = groups.map(([group, before]) => Object.assign(group, before));
      for (const [row, mark] of marks) Object.assign(row.line, mark);
      grid.instructions = instructions;
      restoreCarry?.();
      restoreDefaults?.();
      grid.checkPrepBindings();
      // prepEdited performs the redraw and comparison together. Returning a
      // focus to the date/row callback as well would request a second comparison.
      grid.prepEdited();
      revealEditorField(focus);
      focus.focus();
      return {};
    });
    const undo = bar.querySelector("button");
    grid.prepPanel.before(bar);
    if (!grid.refreshPrepUndo) {
      grid.refreshPrepUndo = () => bar.querySelector("button")?.checkPrepUndo?.();
      for (const type of ["input", "change"]) form.addEventListener(type, grid.refreshPrepUndo);
    }
    undo.checkPrepUndo = () => {
      if (bar.querySelector("button") === undo && !current()) bar.replaceChildren(el("span", expired()));
    };
    undo.addEventListener("focus", undo.checkPrepUndo);
  };
}

const RX_PREP_BATCH_TITLE = "選んだ薬の包装・加工";

function rxPrepBatchDescription(row) {
  const labels = row.groups.map(g => rxInstructionLine(rxGroupName(g), rxScopeText(g), g.note));
  if (row.standalonePack) labels.push("一包化の印");
  if (row.line.pack_exclusion) labels.push(rxInstructionLine(rxExclusionText(row.line.pack_exclusion), row.line.pack_exclusion_note));
  for (const {item} of row.instructions) if (["packing", "processing"].includes(item.kind)) labels.push(rxMethodText(item));
  return labels.join("、") || "包装・加工の指定なし";
}

function rxPrepBatch(grid, trigger, apply) {
  const selection = grid.readSelection();
  if (rxBatchPendingInput(grid) || selection.reason || selection.selected.length < 2) return;
  const valid = rxPrepRevision(grid, true);
  // Page membership matters until the operator explicitly includes off-page medicines.
  // Selection keys, edit generation and evidence still have to match in either case.
  let all = false;
  const current = (checkPage = !all) => valid() && selection.current({checkPage, periodRows: []});
  let model = rxDoseProjection(selection.rx);
  const selected = selection.selected.map(row => model.index.byKey.get(row.dataset.key));
  const visible = new Set(selection.page.map(row => row.dataset.key));
  const stale = "処方や対象、編集条件が変わりました。閉じて薬を選び直してください。";
  rxBatchDialog(trigger, RX_PREP_BATCH_TITLE, hc.patient, current, (body, finish) => {
    const panel = el("div", null, "rx-prep-editor");
    const choices = {"": "変更内容を選ぶ", "group.one_pack": "一包化の組を作る", "group.separate": "別包の組を作る",
      "group.crush": "粉砕の組を作る",
      "line.excluded": "薬全体を一包化から外す", "instruction.one_pack": "一包化の指示", "instruction.separate": "別包の指示",
      "instruction.excluded": "包外の指示"};
    for (const [key, text] of Object.entries(RX_IX_PROC_METHODS)) choices["instruction." + key] = text;
    const method = rxSelect("batch_method", choices);
    const fields = el("div", null, "rx-prep-fields");
    const targets = el("div", null, "rx-prep-members", {role: "group", "aria-label": "対象と変更前後"});
    const changes = new Map();
    for (const row of selected) {
      const include = el("input", null, "", {name: "batch_member", type: "checkbox", checked: true});
      const outcome = el("span", "", "rx-prep-outcome");
      const name = rxInstructionLine(row.source.drugLabel, row.line.drug_name || "薬品名未入力",
        rxPublicDrugCode(row.line), !visible.has(row.key) && "開始時は表示外");
      targets.append(el("label", null, "", include, el("span", null, "rx-prep-comparison",
        el("b", name), el("span", rxPrepBatchDescription(row)), outcome)));
      changes.set(row.key, {include, outcome});
    }
    const time = el("fieldset", null, "rx-prep-fields", el("legend", "服用時点"));
    const timings = Object.entries({all: "全時点", ...RX_TIMINGS}).map(([key, name]) => {
      const input = el("input", null, "", {type: "checkbox", name: "batch_timing", value: key});
      time.append(el("label", null, "", input, el("span", name)));
      input.addEventListener("input", () => {
        if (input.checked) for (const other of timings) if ((other === timings[0]) !== (input === timings[0])) other.checked = false;
      });
      return input;
    });
    const label = el("input", null, "", {name: "batch_label", maxLength: 20});
    const reason = rxSelect("batch_reason", {"": "理由を選ぶ", ...RX_PACK_EXCLUSIONS});
    const separate = el("option", "粉砕後に別包", "", {value: "crushed_separate"});
    const note = el("input", null, "", {name: "batch_note", maxLength: 100});
    const detail = el("input", null, "", {name: "batch_exclusion_note", maxLength: 100});
    const start = el("input", null, "", {name: "batch_start", type: "date"});
    const end = el("input", null, "", {name: "batch_end", type: "date"});
    const group = rxSelect("batch_group", {"": "選んだ薬"});
    const groups = new Map();
    const configure = () => {
      const [type, kind] = method.value.split(".");
      time.hidden = !type || type === "line";
      fields.replaceChildren();
      groups.clear();
      group.replaceChildren(el("option", "選んだ薬", "", {value: ""}));
      group.value = "";
      if (type === "instruction") {
        for (const g of model.groups) if (g.kind === kind) {
          groups.set(String(g.group_no), g.source);
          group.append(el("option", rxInstructionLine(rxGroupName(g), rxScopeText(g)), "", {value: String(g.group_no)}));
        }
        if (groups.size) fields.append(rxLabeled("指示の対象", group));
        fields.append(rxLabeled("適用開始日（任意）", start), rxLabeled("適用終了日（任意）", end));
      }
      if (type === "group") fields.append(rxLabeled("組の名前（任意）", label), rxLabeled("指示（任意）", note));
      if (kind === "excluded") {
        if (type === "instruction") reason.append(separate);
        else {
          if (reason.value === separate.value) reason.value = "";
          separate.remove();
        }
        fields.append(rxLabeled(type === "line" ? "包外の理由" : "包外の理由（任意）", reason),
          rxLabeled("理由の補足（その他は必須）", detail));
      }
      fields.hidden = !fields.firstChild;
    };
    const includeAll = el("button", "", "text-button", {type: "button", hidden: true});
    const narrow = el("button", "", "text-button", {type: "button", hidden: true});
    const status = el("div", null, "rx-batch-caption rx-prep-summary", {role: "status"});
    const countLine = ([total, ...parts]) => el("div", null, "rx-prep-counts", el("strong", total),
      parts.map(part => el("span", part)));
    const problem = el("p", "", "hc-caution", {role: "alert"});
    const accept = el("button", "入力に反映", "button button-primary", {type: "button", disabled: true});
    let plan, operation, composing = false;
    const expired = (fromApply = false) => {
      accept.disabled = true;
      accept.textContent = "入力に反映";
      narrow.hidden = true;
      plan = null;
      status.replaceChildren();
      for (const {outcome} of changes.values()) outcome.textContent = "";
      if (!all && current(false) && !current()) {
        const outside = grid.readSelection().hidden.length;
        problem.textContent = "ページに表示する薬が変わりました。選択した" + selected.length + "薬のうち、現在の表示外は" + outside + "薬です。";
        includeAll.textContent = "ページに関係なくチェックした薬を確認";
        includeAll.hidden = false;
        if (fromApply) includeAll.focus();
      } else {
        includeAll.hidden = true;
        problem.textContent = stale;
      }
    };
    const assess = ({keys, ...intent}, previous = null) => grid.packagingOperation(
      grid.readSelection(), "selected", intent, previous, null, {included: new Set(keys), includeHidden: all});
    const intent = () => {
      const [type, kind] = method.value.split(".");
      const keys = selected.filter(r => changes.get(r.key).include.checked).map(r => r.key);
      const picks = timings.slice(1).filter(t => t.checked).map(t => t.value);
      const request = {keys, type, method: kind,
        timings: type === "line" || timings[0].checked && !picks.length ? null : picks,
        unresolvedPaper: rxPrepBasis(grid).unresolvedPaper};
      if (type === "instruction") Object.assign(request, {starts_on: start.value, ends_on: end.value, group: groups.get(group.value)});
      if (type === "group") Object.assign(request, {label: label.value, note: note.value});
      if (kind === "excluded") Object.assign(request, {reason: reason.value, note: detail.value});
      return request;
    };
    const describe = request => {
      const {method: kind, type} = request;
      const what = type === "group" ? RX_PREP_KINDS[kind] + (request.label.trim() || "") :
        kind === "excluded" ? rxExclusionText(request.reason) : RX_IX_PROC_METHODS[kind] || RX_PREP_KINDS[kind];
      return rxInstructionLine(request.group && rxGroupName(request.group),
        request.timings === null ? rxTimings(request.group?.timings) || "全時点" : "",
        rxScopeText(request), what, request.note?.trim());
    };
    const periodProblem = request => rxPrepPeriodProblem(grid, request.keys.map(key => model.index.byKey.get(key).source));
    const update = (periodChanged = false) => {
      accept.disabled = true;
      narrow.hidden = true;
      const request = intent();
      if (!current() || rxBatchPendingInput(grid) || (!periodChanged && !model.index.current())) return expired();
      if (periodChanged) model = rxDoseProjection(grid.displayRx());
      const period = periodProblem(request);
      operation = request.type && !period ? assess(request) : null;
      plan = operation?.plan;
      const to = plan ? describe(request) : "";
      const dated = request.type === "instruction";
      const badDate = dated && (start.validity?.badInput || end.validity?.badInput);
      problem.textContent = badDate ? "適用日を最後まで入力してください。" :
        request.method === "excluded" && !reason.value && (request.type === "line" || detail.value.trim()) ? "包外の理由を選んでください。" :
        request.method === "excluded" && reason.value === "other" && !detail.value.trim() ? "その他の理由を補足してください。" :
        plan?.problem?.reason || "";
      const counts = problem.textContent ? null : plan?.counts;
      const outside = request.keys.filter(key => !visible.has(key)).length;
      // Before assessment the operator can include off-page drugs up front.
      // Once assessed, only a "hidden" exclusion is lifted by this action.
      includeAll.hidden = all || !outside || (!!counts && !plan.excluded.some(row => row.code === "hidden"));
      if (!includeAll.hidden) includeAll.textContent = "表示外の" + outside + "薬も候補に含める";
      const scope = ["選択" + selected.length + "薬"];
      if (outside && all) scope.push("開始時に表示外の" + outside + "薬を含む");
      else if (outside) scope.push("表示" + (request.keys.length - outside) + "薬", "表示外" + outside + "薬");
      const omitted = selected.length - request.keys.length;
      if (omitted) scope.push("選び直して除外" + omitted + "薬");
      const effect = counts ? ["変更候補" + counts.changed + "薬",
        counts.unchanged && "変更なし" + counts.unchanged + "薬", counts.excluded && "対象外" + counts.excluded + "薬"].filter(Boolean) : [];
      const check = counts?.changed && Object.hasOwn(RX_IX_PROC_METHODS, request.method) ?
        el("strong", "候補の" + counts.changed + "薬は", "state-note", el("span", "薬剤師未確認", "hc-key")) : null;
      const review = plan?.affected.reviewKeys.length;
      const warnings = [review && "同じ組・混合などの選択外" + review + "薬も確認してください。", period].filter(Boolean);
      const caption = [...scope, ...effect, effect.length && to, check?.textContent, ...warnings].filter(Boolean).join("");
      if (status.textContent !== caption) {
        const summary = [countLine(scope)];
        if (effect.length) {
          const detail = el("div", null, "", el("span", to));
          if (check) detail.append(check);
          summary.push(countLine(effect), detail);
        }
        status.replaceChildren(...summary, ...warnings.map(text => el("strong", text, "state-note")));
      }
      for (const [key, {include, outcome}] of changes) {
        const result = plan?.rows.find(r => r.key === key);
        outcome.textContent = !include.checked ? "今回の変更から除外" : !result || problem.textContent ? "" :
          result.state === "excluded" ? "対象外　" + result.reason : result.state === "same" ? "変更なし" :
            request.type === "line" ? "→ " + to : "→ " + to + "を追加";
      }
      if (counts?.excluded && counts.changed && !request.group) {
        narrow.textContent = "変更できる" + counts.changed + "薬だけを選ぶ";
        narrow.hidden = false;
      }
      accept.disabled = !plan?.ready || !!problem.textContent || composing;
      accept.textContent = accept.disabled ? "入力に反映" : counts.changed + "薬に反映";
    };
    includeAll.onclick = () => {all = true; update(); method.focus();};
    narrow.onclick = () => {
      if (!plan || narrow.hidden) return;
      for (const [key, {include}] of changes) include.checked = plan.candidates.includes(key);
      update();
      (accept.disabled ? method : accept).focus();
    };
    panel.addEventListener("compositionstart", () => {composing = true; accept.disabled = true;});
    panel.addEventListener("compositionend", () => {composing = false; update();});
    panel.addEventListener("input", event => {
      if (event.target === method) configure();
      if (!composing && !event.isComposing) update();
    });
    accept.onclick = () => {
      if (accept.disabled || composing || !plan?.ready) return;
      const request = intent();
      const verified = current() && !rxBatchPendingInput(grid) && !periodProblem(request) &&
        (request.type !== "instruction" || !start.validity?.badInput && !end.validity?.badInput) &&
        assess(request, operation).plan;
      if (!verified?.ready) return expired(true);
      accept.disabled = true;
      finish(() => apply(verified, describe(request) + "　" + verified.targets.length + "薬に反映しました。"));
    };
    panel.append(rxLabeled("変更内容", method), time, fields, status, problem, includeAll, targets, narrow);
    if (!grid.undoBar.hidden) panel.append(el("p", "反映すると、外した薬は元に戻せません。", "hc-caution"));
    panel.append(accept);
    body.append(panel);
    configure();
    update();
    // The calculated end invalidates the display index. Recheck the current
    // choices against the new dates without accepting or losing any input.
    for (const rp of grid.rps()) if (rp.periodRead && rp.carry().calculating) {
      const read = rp.periodRead;
      read.then(() => {
        if (!body.closest("dialog")?.open || rp.periodRead !== read) return;
        // Several RPs can share the same calculation and display refresh.
        if (!rp.inputs.ended_on.value || !model.index.current()) update(true);
      });
    }
    return method;
  });
}
