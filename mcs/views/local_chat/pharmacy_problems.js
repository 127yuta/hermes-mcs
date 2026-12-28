"use strict";
// A pharmacist selects each source. Neither the order nor the displayed dates imply a relationship.
const PROBLEM_KINDS = {visit: "訪問", record: "訪問記録", prescription: "処方", inquiry: "提案・照会",
  carryover: "申し送り", post: "MCSの投稿"};
const PROBLEM_RELATIONS = {observation: "観察", prescription: "処方", action: "対応", review: "再評価"};
const PROBLEM_CHANGES = {create: "登録", update: "訂正", close: "追跡を終了", reopen: "追跡を再開"};
const problemWhen = value => value ? value.replace("T", " ").slice(0, 16) : "時点不明";
const problemButton = (label, onclick, cls = "button") => el("button", label, cls, {type: "button", onclick});
const problemNote = text => el("p", text, "hc-quiet");

function problemRevision(item) {
  if (!item.version_change || item.kind === "post") return "訂正・取消し・閲覧範囲の変更を確認してください。";
  const previous = item.version_change.linked.split(":"), latest = item.version_change.current.split(":");
  const labels = item.kind === "record" ? ["訪問記録", "訪問"] : item.kind === "carryover" ? ["訪問"] : [PROBLEM_KINDS[item.kind]];
  const changes = labels.flatMap((name, index) => previous[index] === latest[index] ? [] :
    [`${name}は関連付け時に第${previous[index]}版、現在は第${latest[index]}版です。`]);
  if (item.kind === "carryover" && previous[1] !== latest[1]) changes.push("関連付け後に申し送りの確認履歴が増えました。");
  return changes.join("");
}

function problemOriginal(source, patient, linked = null) {
  const original = source.original;
  if (source.kind === "record") return pharmacyRecordContents(original);
  if (source.kind === "prescription") {
    const line = original?.lines?.find(row => row.position === source.row_key);
    if (!line || original.patient_id !== (patient ?? hc.patient) || original.prescription_id !== source.source_id ||
        String(original.version) !== source.source_version || original.voided_at != null ||
        (linked && (linked.source_id !== source.source_id || linked.row_key !== source.row_key ||
          linked.source_version !== source.source_version))) throw Object.assign(new Error(), {code: "version_conflict"});
    const selected = {...original, position: source.row_key, line};
    const detail = el("div", null, "rx-change-reasons",
      el("h5", linked ? "関連付けた処方行" : "選択した処方行"), el("p", rxChangeLine(selected), "hc-note"));
    if (linked) {
      const data = source.change_reasons;
      detail.append(el("h5", `変更理由（${postTime(source.linked_at)}の関連付け時）`));
      if (!hc.resident || !rxProfession() || !data) detail.append(problemNote("変更理由を参照できません。"));
      else {
        if (data.items.every(item => item.reason_kind === "related" && ["current", "historical"].includes(item.state))) {
          detail.append(el("p", "記録なし"));
        }
        for (const item of data.items) {
          const target = item.pair.after || item.pair.before;
          if (item.prescription_version !== original.version || item.position !== source.row_key ||
              target.prescription_id !== source.source_id || target.version !== original.version ||
              target.position !== source.row_key || !Number.isFinite(item.created_at) ||
              !Number.isFinite(source.linked_at) || item.created_at > source.linked_at) {
            throw Object.assign(new Error(), {code: "version_conflict"});
          }
          detail.append(rxReasonEntry({...data, selected}, item, null, null, false));
        }
      }
    }
    const view = rxReadView(original);
    detail.append(el("h5", view.querySelector(".rx-patient-caution") ? "処方全体と現在の患者の注意事項" : "処方全体"), view);
    return detail;
  }
  if (source.kind === "visit") return kv([["訪問", recordVisitLabel(original)], ["目的", visitPurposeText(original)], ["メモ", original.note || "記録なし"]]);
  if (source.kind === "post") return el("p", source.situation, "post-body");
  const details = kv([[source.kind === "inquiry" ? "根拠" : "申し送り", source.situation || "記録なし"],
    [source.kind === "inquiry" ? "内容" : "メモ", source.action || "記録なし"], ["結果", source.result || "記録なし"]]);
  if (!patient || !source.proposal_id) return details;
  return el("div", null, "", details, proposalOutcomes({patient_id: patient, inquiry_id: source.proposal_id,
    version: Number(source.source_version), fromProblem: true}));
}

function pharmacyProblems(patientId, current) {
  const body = el("div", null, "hc-section-body");
  const section = card("薬学的課題", [body], {wide: true});
  section.dataset.registerSection = "problems";
  section.classList.add("actor-restricted");
  let generation = 0, owner = hc.actor, listOffset = 0, closed = false;
  const pharmacist = () => hc.resident && rxProfession();
  let qualified = pharmacist();
  const canEdit = () => !hc.readOnly && pharmacist();
  const reset = () => {
    generation++;
    listOffset = 0;
    closed = false;
    body.replaceChildren(problemButton("課題を開く", () => list()));
  };
  section.refreshActor = section.refreshActorRead = () => {
    if (owner !== hc.actor || qualified !== pharmacist()) {owner = hc.actor; qualified = pharmacist(); reset();}
  };
  const active = () => current() && section.isConnected && hc.patient === patientId && scopeAllowsPatient(patientId);
  const guard = () => {
    const turn = generation, scope = patientWriteGuard(patientId);
    return () => turn === generation && active() && scope();
  };
  const read = (path, params) => patientApi("hc/pharmacy/" + path, {patient: patientId, ...params});
  const move = proceed => leaveEditors(body, proceed, {current: guard()});
  // Only actions that replace the detail can discard decisions or goal edits.
  const navigate = (label, open, cls) => problemButton(label, () => move(open), cls);
  const heading = label => el("h4", label, "", {tabIndex: -1});
  function show(...nodes) {
    body.replaceChildren(...nodes);
    body.querySelector("h4")?.focus();
  }
  // A new page replaces the old one immediately, even when the new read fails.
  async function load(target, request, render, retry) {
    if (!active()) return;
    if (target === body) generation++;
    const valid = guard();
    // A detail keeps its heading while previews and outdated rows close.
    // A different page (including a local edit) replaces that heading.
    const page = target === body ? body : body.querySelector("h4");
    target.replaceChildren(el("p", "読み込んでいます…", "state-note", {role: "status"}));
    try {
      const data = await request();
      if (valid() && body.contains(target)) render(data);
    } catch (error) {
      if (!valid() || !body.contains(page)) return;
      if (patientScopeDenied(error)) return invalidatePatient();
      const denied = pharmacyReferenceDenied(error) || error.status === 404 || error.code === "not_found";
      const changed = error.status === 409 || error.code === "version_conflict";
      if (denied || changed) {
        const focused = body.contains(document.activeElement);
        if (!denied && target !== body && hasEditors(body)) {
          // A changed original invalidates the timeline and its counts. Keep
          // unrelated inputs mounted with their exact versions and owners.
          for (const block of [...body.children]) if (block !== page && !hasEditors(block)) block.remove();
          preserveEditors(body, () => valid() && list(), "課題", false,
            "記録が変わったため、入力を残して経過を閉じました。保存するか、破棄して表示を更新してください。");
          if (focused && !body.contains(document.activeElement)) {
            body.querySelector(".draft-refresh").querySelector("button").focus();
          }
          return;
        }
        generation++;
        const notice = readProblem("最新の課題と閲覧範囲を確認してください。", error, list);
        body.replaceChildren(notice);
        if (focused) notice.querySelector("button").focus();
      } else if (body.contains(target)) target.replaceChildren(readProblem("記録を読み込めませんでした。", error, retry));
    }
  }
  function pages(offset, more, change) {
    return el("div", null, "card-actions",
      offset ? problemButton("前の25件", () => change(Math.max(0, offset - 25))) : null,
      more ? problemButton("次の25件", () => change(offset + 25)) : null);
  }
  function list(returnTo = null) {
    const status = closed ? "closed" : "tracking";
    return load(body, () => read("problems", {status, offset: listOffset}), data => {
      const label = closed ? "終了した課題" : "追跡中の課題";
      const choices = data.items.map(item => {
        const choose = problemButton(item.title, () => detail(item.problem_id), "text-button");
        choose.append(el("small", item.started_on ? `開始　${item.started_on}` : "開始日不明", "hc-quiet"));
        return choose;
      });
      show(heading(label), el("div", null, "problem-list", choices.length ? choices : problemNote(`${label}はありません。`)),
        pages(listOffset, data.more, offset => {listOffset = offset; list();}),
        el("div", null, "card-actions",
          canEdit() && !closed ? problemButton("課題を登録", () => edit()) : null,
          problemButton(closed ? "追跡中の課題に戻る" : `終了した課題を表示（${data.closed_count}件）`, () => {closed = !closed; listOffset = 0; list();}, "text-button")));
      const target = choices[data.items.findIndex(item => item.problem_id === returnTo)];
      if (target) {target.focus({preventScroll: true}); target.scrollIntoView({block: "nearest"});}
    }, () => list(returnTo));
  }
  function operation(problem, action, label, spec = [], defaults = {}, prepare = () => ({}), context = [], reselect = null) {
    const valid = guard();
    const reload = () => problem ? detail(problem.problem_id) : list();
    const actions = recordActions(label, reload);
    const form = el("form", null, "problem-edit", {autocomplete: "off"}, actions.box);
    const fields = spec.map(item => field(item, defaults[item[0]], "problem"));
    const submit = el("button", label, "button button-primary", {type: "submit"});
    actions.controls.append(...fields, el("div", null, "card-actions", submit,
      problemButton("戻る", () => move(reload), "text-button")));
    for (const input of form.querySelectorAll('[aria-required="true"]')) input.required = true;
    const resetDraft = guardForm(form, label);
    if (spec.length && action !== "link") {
      bindEditorDraft(form, ["pharmacyProblem", patientId, action, problem?.problem_id ?? "create", problem?.version ?? 0]);
    }
    form.onsubmit = event => {
      event.preventDefault();
      const values = formValues(form, spec);
      const data = prepare(values);
      if (typeof data === "string") {actions.message.textContent = data; actions.message.focus(); return;}
      const request = {patient_id: patientId, ...data};
      if (problem) Object.assign(request, {id: problem.problem_id, expected_version: problem.version});
      const review = [rxPatient(patientId), ...(problem ? [["課題", problem.title]] : []), ...context,
        ...spec.map(([key, name, type, options]) => [name, type === "select" ? options[values[key]] : values[key]])];
      return actions.submit({op: "pharmacy/problem." + action, body: request, review: {title: label, fields: review, accept: label},
        verify: ({record}) => record?.version === (problem?.version || 0) + 1 && Number.isSafeInteger(record.problem_id) &&
          (!problem || record.problem_id === problem.problem_id),
        onResult: ({record}) => {
          resetDraft();
          if (action === "close" || action === "reopen") {closed = action === "close"; listOffset = 0;}
          if (reselect) return selectSource({...problem, version: record.version}, reselect, 0, "関連付けを解除しました。");
          return detail(record.problem_id, {}, 0, "保存しました。");
        },
      }, {guard: () => valid() && canEdit()});
    };
    return form;
  }
  function edit(problem = null) {
    const people = Object.fromEntries(hc.staff.filter(s => s.active && s.qualifications?.includes("pharmacy.pharmacist"))
      .map(s => [s.staff_id, staffOptionLabel(s)]));
    const spec = [["title", "課題名（必須）"], ["assessment", "評価（必須）", "textarea"],
      ["assignee", "担当薬剤師（必須）", "select", people],
      ["precision", "開始日の精度", "select", {day: "日まで", month: "月まで", unknown: "不明"}], ["started_on", "開始日", "date"]];
    const form = operation(problem, problem ? "update" : "create", problem ? "訂正を保存" : "登録する",
      spec, problem || {assignee: hc.actor, precision: "unknown"}, values => {
        if (!values.title.trim() || !values.assessment.trim()) return "課題名と評価を入力してください。";
        return {values: {...values, assignee: Number(values.assignee)}};
      });
    const [precision, start, title, assessment] = ["precision", "started_on", "title", "assessment"]
      .map(key => form.querySelector(`[name="${key}"]`));
    title.maxLength = 80;
    assessment.maxLength = 1000;
    const adjust = () => {
      start.type = precision.value === "month" ? "month" : "date";
      start.parentNode.querySelector("span").textContent = precision.value === "month" ? "開始月（必須）" : "開始日（必須）";
      start.required = precision.value !== "unknown";
      start.parentNode.hidden = !start.required;
      if (!start.required) start.value = "";
    };
    adjust();
    start.value = problem?.started_on || "";
    precision.onchange = adjust;
    precision.dataset.draftChange = "true";
    show(heading(problem ? "課題を訂正" : "課題を登録"), form);
    title.focus();
  }
  function selectSource(problem, kind = "visit", offset = 0, notice = "") {
    const choice = field(["kind", "根拠の種類", "select", PROBLEM_KINDS], kind, "problem");
    const options = el("div", null, "problem-list");
    show(heading(problem.title), el("span", notice, "", {role: "status"}),
      problemButton("経過に戻る", () => detail(problem.problem_id), "text-button"), choice, options);
    choice.querySelector("select").onchange = event => selectSource(problem, event.target.value);
    const retry = () => selectSource(problem, kind, offset);
    return load(options, () => read("problem-sources", {kind, offset}), data => {
      const rows = data.items.map(item => {
        const {source_id, row_key, source_version} = item;
        const summary = [PROBLEM_KINDS[kind], item.occurred ? problemWhen(item.occurred) : `記録 ${problemWhen(item.recorded)}`,
          kind === "prescription" && `${row_key}行目`,
          item.situation, item.action, item.result].filter(Boolean).join("　");
        return problemButton(summary, () => load(body,
          () => read("problem-sources", {kind, source_id, row_key}), ({source}) => {
            if (source.kind !== kind || source.source_id !== source_id || source.row_key !== row_key ||
                source.source_version !== source_version) {
              show(heading(problem.title), readProblem("記録が変わりました。根拠を選び直してください。", null, retry));
              return;
            }
            const spec = [["relation", "この課題との関係（必須）", "select", {"": "選択してください", ...PROBLEM_RELATIONS}]];
            show(heading(problem.title), problemNote(`${PROBLEM_KINDS[kind]}　記録　${problemWhen(source.recorded)}`),
              problemOriginal(source), operation(problem, "link", "根拠を関連付ける", spec, {},
                values => ({source: {kind, source_id, row_key, source_version}, relation: values.relation}), [["根拠", summary]]));
          }, retry), "text-button");
      });
      options.replaceChildren(...rows);
      if (data.state === "missing") options.append(problemNote("本人の部屋の投稿を取得できませんでした。"));
      else if (!rows.length) options.append(problemNote("関連付けられる記録はありません。"));
      if (data.state === "partial") options.append(problemNote("取得できた投稿のうち直近25件までを表示しています。"));
      options.append(pages(offset, data.more, next => selectSource(problem, kind, next)));
    }, retry);
  }
  function history(problem, offset = 0) {
    const retry = () => history(problem, offset);
    return load(body, () => read("problem", {id: problem.problem_id, history: 1, version: problem.version, offset}), data => {
      show(heading(problem.title + "の評価履歴"), problemButton("経過に戻る", () => detail(problem.problem_id), "text-button"),
        ...data.items.map(row => el("div", null, "hc-details",
          el("strong", [postTime(row.updated_at), PROBLEM_CHANGES[row.action], row.actor_name].join("　")),
          kv([["課題名", row.title], ["評価", row.assessment], ["開始", row.started_on || "不明"],
            ["担当", row.assignee_name], ["終了理由", row.reason]]))),
        pages(offset, data.more, next => history(problem, next)));
    }, retry);
  }
  function planReference(problem) {
    const panel = el("div");
    const open = problemButton("確定した指導計画を読む", () => {
      const target = el("div", null, "pharmacy-evidence");
      const close = problemButton("計画を閉じる", () => {
        panel.replaceChildren(open);
        open.focus();
      }, "text-button");
      panel.replaceChildren(close, target);
      close.focus();
      const retry = () => load(target,
        () => read("problem", {id: problem.problem_id, version: problem.version, plan: 1}), ({plan}) => {
          if (!plan) return target.replaceChildren(problemNote("この患者の確定した指導計画はありません。"));
          if (plan.patient_id !== patientId || plan.status !== "confirmed") {
            target.replaceChildren(problemNote("この患者の確定した指導計画を確認できませんでした。"));
            return;
          }
          target.replaceChildren(heading(`この患者の直近の確定計画（第${plan.version}版）`),
            problemNote(`確定　${postTime(plan.confirmed_at)}　関連付けた目標とは別に直近の版を表示しています。`), planInfo(plan));
        }, retry);
      return retry();
    }, "text-button");
    panel.append(open);
    return panel;
  }
  function detail(id, filters = {}, offset = 0, notice = "") {
    const retry = () => detail(id, filters, offset);
    return load(body, () => read("problem", {id, ...filters, offset}), data => {
      const problem = data.problem, tracking = problem.status === "tracking";
      const tools = el("div", null, "card-actions", navigate("課題の一覧", () => list(id), "text-button"),
        navigate("評価履歴", () => history(problem), "text-button"));
      if (canEdit()) {
        if (tracking) tools.append(navigate("根拠を選ぶ", () => selectSource(problem)), navigate("課題を訂正", () => edit(problem)));
        const label = tracking ? "追跡を終了" : "追跡を再開";
        tools.append(navigate(label, () => show(heading(problem.title),
          operation(problem, tracking ? "close" : "reopen", label,
            tracking ? [["reason", "終了理由（必須）", "textarea"]] : [], {}, values => values)), "text-button"));
      }
      const order = filters.order || "occurred";
      const spec = [["order", "並び順", "select", {occurred: "発生が新しい順", recorded: "記録が新しい順"}],
        ["kind", "種類", "select", {"": "すべて", ...PROBLEM_KINDS}], ["from", "開始日", "date"], ["to", "終了日", "date"]];
      const form = el("form", null, "work-fields", spec.map(item => field(item, filters[item[0]], "problem")),
        el("button", "絞り込む", "button", {type: "submit"}));
      form.onsubmit = event => {
        event.preventDefault();
        const values = formValues(form, spec);
        const end = form.querySelector('[name="to"]');
        if (values.from && values.to && values.from > values.to) {
          end.setCustomValidity("終了日は開始日以降を選んでください。");
          end.reportValidity();
          form.oninput = () => end.setCustomValidity("");
          return;
        }
        return move(() => detail(id, values));
      };
      const filterTools = boardTools("期間・種類・並び順", form);
      const selected = [PROBLEM_KINDS[filters.kind], filters.from && `${filters.from}から`,
        filters.to && `${filters.to}まで`, order === "recorded" && "記録が新しい順"].filter(Boolean);
      setBoardToolsActive(filterTools, selected.length > 0);
      show(heading(problem.title), el("span", notice, "", {role: "status"}),
        kv([["状態", tracking ? "追跡中" : "終了"], ["開始", problem.started_on || "不明"], ["担当", problem.assignee_name],
          ["最終評価", problem.assessment], ["確認日時", postTime(data.confirmed_at)], ["終了理由", problem.reason],
          ["次に確認すること", tracking ? data.next_check || "関連付けた未解決の申し送りはありません。" : null]]));
      if (tracking && data.outstanding) body.append(navigate(`申し送りを表示（未解決 ${data.outstanding}件）`,
        () => detail(id, {kind: "carryover"}), "text-button"));
      if (tracking) body.append(planReference(problem));
      if (tracking && canEdit()) body.append(problemCandidates(patientId, problem,
        adopted => {
          const reread = () => {
            if (adopted) return detail(id, {...filters, version: problem.version + 1}, 0, "根拠を関連付けました。");
            const latest = {...filters};
            delete latest.version;
            return detail(id, latest, 0, "課題が更新されました。最新の根拠と判断を確認してください。");
          };
          if (!preserveEditors(body, reread, "課題", false, "課題が更新されました。入力を確認してから表示を更新してください。")) return reread();
        },
        guard(), PROBLEM_KINDS, problemOriginal));
      body.append(wishGoals(patientId, {problem: problem.problem_id, version: problem.version}, planInfo, proposalOutcomes));
      body.append(tools, filterTools, problemNote(selected.length ? selected.join(" ・ ") : "発生が新しい順"));
      if (!data.items.length) body.append(problemNote("この条件に該当する根拠の記録はありません。"));
      timeline(problem, data.items, order);
      body.append(pages(offset, data.more, next => move(() => detail(id, {...filters, version: problem.version}, next))));
    }, retry);
  }
  function timeline(problem, entries, order) {
    const id = problem.problem_id, tracking = problem.status === "tracking";
    let opened = null;
    for (const [key, label] of [["known", "経過"], ["unknown", "時点不明"], ["stale", "再確認が必要な根拠"]]) {
      const items = entries.filter(item => (item.stale ? "stale" : item[order] ? "known" : "unknown") === key);
      if (!items.length) continue;
      const headers = ["日付・根拠", "状況", "対応", "結果", "操作"];
      const grid = rowTable(headers, {label, className: "hc-table problem-history"});
      body.append(el("h4", label), grid.table);
      for (const item of items) {
        const type = PROBLEM_KINDS[item.kind], relation = PROBLEM_RELATIONS[item.relation];
        const actions = el("div", null, "card-actions");
        const open = problemButton("原文を開く", () => {
          opened?.remove();
          const original = el("td", null, "", {colSpan: headers.length});
          opened = el("tr", null, "hc-form-row", original);
          row.after(opened);
          const back = problemButton("経過に戻る", () => {
            opened.remove();
            open.focus({preventScroll: true});
            open.scrollIntoView({block: "nearest"});
          });
          const readOriginal = () => load(original,
            () => read("problem-sources", {id, version: problem.version, link: item.link_id}),
            answer => {
              if (answer.source.kind !== item.kind) throw Object.assign(new Error(), {code: "version_conflict"});
              original.replaceChildren(heading(type + "の原文"), back, problemOriginal(answer.source, patientId, item));
              if (document.activeElement === open) back.focus();
            }, readOriginal);
          open.focus({preventScroll: true});
          return readOriginal();
        }, "text-button");
        if (!item.stale) actions.append(open);
        if (canEdit() && tracking) actions.append(navigate(item.stale ? "解除して選び直す" : "解除", () => show(heading(problem.title),
          problemNote("この課題との関連付けだけを解除します。原文は残ります。"),
          operation(problem, "unlink", "関連付けを解除", [], {}, () => ({link_id: item.link_id, expected_link_version: item.version}),
            [["根拠", [type, relation, item.occurred, item.situation].filter(Boolean).join("　")]], item.stale ? item.kind : null)), "text-button"));
        const date = el("div", null, "", el("strong", type === relation ? type : type + "・" + relation),
          !item.stale && item.kind === "prescription" ? problemNote(`処方${item.source_id}・第${item.source_version}版・${item.row_key}行目`) : null,
          item.stale ? null : [problemNote(`発生　${problemWhen(item.occurred)}`), problemNote(`記録　${problemWhen(item.recorded)}`)]);
        const cells = item.stale ? [date, problemRevision(item), "", "", actions] :
          [date, item.situation || "記録なし", item.action || "記録なし", item.result || "記録なし", actions];
        const row = plainRow(cells);
        for (let i = 1; i <= 3; i++) if (cells[i]) row.children[i].prepend(el("span", headers[i], "problem-heading", {"aria-hidden": "true"}));
        if (item.stale) {
          row.children[1].colSpan = 3;
          row.children[3].remove();
          row.children[2].remove();
        }
        grid.body.append(row);
      }
    }
  }
  section.openProblem = (id, version, kind = "inquiry") => move(() => detail(id, {version, kind}));
  reset();
  return section;
}
