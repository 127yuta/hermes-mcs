"use strict";
// 「進み」: how far each declared workflow has come for this patient, its deadline and the next step (#1190). The names,
// the steps and the deadlines come from the server; no occupation is named here. A sheet without a declaration has no card.
const WORKFLOW_STANDING = {overdue: ["期限超過", "warn"], soon: ["期限が近い", "warn"]};

const workflowTitle = (item, row) => [item.label, row.period && `${monthLabel(row.period)}分`,
  row.round > 1 && `${row.round}回目`].filter(Boolean).join("　");
function workflowDue(row) {
  if (!row.due_on) return null;
  return longDay(row.due_on) + (row.due_unconfirmed ? "（休業日・祝日の登録が未確認）" : "");
}
// Who may take a step this operator may not; empty when nothing but the qualification or the sign-in is in the way.
function workflowNeeds(step, label) {
  if (!canWriteNonclinical() || canWriteQualified(step.requires)) return "";
  const names = step.requires.map(code => hc.meta.qualification_labels?.[code]).filter(Boolean).join("・");
  return `「${label}」にできるのは、職員認証でログインした${names || "資格のある職員"}だけです。`;
}
function workflowHistory(row) {
  const list = el("ul", null, "staff-assignments-list");
  for (const event of row.events) {
    list.append(el("li", null, "", el("span", [postTime(event.at), event.staff_name,
      event.from_label ? `${event.from_label} → ${event.to_label}` : `${event.to_label}（開始）`,
      event.reason && `理由　${event.reason}`].filter(Boolean).join("　"))));
  }
  return el("details", null, "hc-expand", el("summary", `履歴（${row.events.length}件）`), list);
}

function patientWorkflowsCard(patient, current) {
  const id = patient.patient_id, body = el("div"), box = card("進み", [body]);
  let turn = 0;

  async function load() {
    const seq = ++turn, focused = document.activeElement;
    const held = body.contains(focused) || (box.isConnected && focused === document.body);
    let data = null, denied = false;
    if (!body.childElementCount) body.append(el("p", "進みを読み込んでいます…", "hc-quiet is-loading", {role: "status"}));
    try {
      data = await patientApi("hc/patient-workflows", {patient: id});
    } catch (error) {
      denied = patientScopeDenied(error);
    }
    if (seq !== turn || !current() || hc.patient !== id) return;
    if (denied) return invalidatePatient();
    if (Array.isArray(data?.items)) {
      body.replaceChildren(...data.items.flatMap(entries));
      // Workflows of a module that is off are named only while they have a record.
      box.hidden = !data.items.length;
    } else body.replaceChildren(readProblem("進みを読み込めませんでした。", null, load));
    // The rows were replaced: a reader who was on one of them continues at the card's heading.
    if (held && !box.hidden) {
      const heading = box.querySelector("h3");
      heading.tabIndex = -1; heading.focus({preventScroll: true});
    }
  }

  // The change is saved against what this card showed; another person's earlier change refuses it.
  function step(actions, {title, label, ask, from, needs, op, body: request}) {
    if (!canWriteQualified(needs.requires)) return;
    const button = el("button", label, "button", {type: "button", "aria-label": `${title}　${label}`});
    button.onclick = () => {
      const reason = el("textarea", null, "", {rows: 2, maxLength: 200, autocomplete: "off"});
      actions.submit({op, body: choice => request(choice.reason),
        verify: result => result?.record?.patient_id === id,
        review: {title: ask, fields: [patientRef(patient), ["工程", title], ...(from ? [["いまの状態", from]] : [])],
          controls: [reviewField("理由・メモ（任意・200文字まで）", reason)], accept: "記録する",
          // An object: an empty reason is still an acceptance.
          collect: () => ({reason: reason.value.trim()})},
        saved: "記録しました。"}, {guard: patientWriteGuard(id)});
    };
    actions.controls.append(button);
  }

  function entry(title, chips, pairs, notes, actions, history = null) {
    const node = el("article", null, "ledger-entry", el("h4", null, "", el("span", title), ...chips));
    if (pairs.some(([, value]) => value)) node.append(kv(pairs));
    node.append(...notes.map(note => el("p", note, "hc-quiet")));
    if (actions?.controls.childElementCount) node.append(actions.box);
    if (history) node.append(history);
    return node;
  }
  const standing = row => WORKFLOW_STANDING[row.standing] ? [chip(...WORKFLOW_STANDING[row.standing])] : [];

  function startEntry(item, start) {
    const next = {...start, round: start.round + 1}, title = workflowTitle(item, next);
    const actions = recordActions(`${title}の操作`, load);
    step(actions, {title, label: start.round ? "次の回を始める" : "始める",
      ask: start.round ? "次の回を始めますか" : "始めますか", needs: start, op: "workflow.start",
      body: reason => ({patient: id, expected_round: start.round, values: {kind: item.kind, period: start.period, reason}})});
    const notes = [!start.round && "記録が見つかりません。", workflowNeeds(start, start.state_label)].filter(Boolean);
    return entry(title, standing(start), [["期限", workflowDue(start)]], notes, actions);
  }
  function rowEntry(item, row) {
    const title = workflowTitle(item, row), actions = recordActions(`${title}の操作`, load);
    for (const next of row.next) {
      step(actions, {title, label: `「${next.label}」にする`, ask: `「${next.label}」にしますか`, from: row.state_label, needs: next, op: "workflow.advance",
        body: reason => ({id: row.workflow_id, expected_version: row.version, values: {state: next.state, reason}})});
    }
    const notes = row.next.map(next => workflowNeeds(next, next.label)).filter(Boolean);
    return entry(title, [chip(row.state_label), ...standing(row)], [["期限", workflowDue(row)]], notes, actions, workflowHistory(row));
  }
  function entries(item) {
    const nodes = [...item.starts.map(start => startEntry(item, start)), ...item.rows.map(row => rowEntry(item, row))];
    if (!item.enabled) nodes.push(el("p", `${item.label}の機能はいま使われていません。記録だけを表示しています。`, "hc-quiet workflow-note"));
    if (item.omitted) nodes.push(el("p", `${item.label}の終わった回がほかに${item.omitted}件あります。`, "hc-quiet workflow-note"));
    return nodes;
  }

  void load();
  return box;
}
