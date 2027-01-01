"use strict";
// 訪問会話からの約束用件化（VA44）・宛先別個別再利用（VA45）・変更時影響再確認（VA46）・
// 次回訪問前質問戻し（VA47）のパネル。共通の画面部品と読取り・保存処理を使い、ブラウザ保存領域は使わない。

// 聞き取りと宛先別の転記では、処方のコピーと同じエラーコードを別の意味で使う。
function hearingReuseProblem(error, denied = "この内容は選んだ欄に使えません。引用する範囲と反映先を確認してください。") {
  return error?.code === "copy_not_allowed" ? denied : error?.message || "";
}

const TRANSCRIPT_FOLLOWUP_PROMISE_KINDS = {
  carryover: "次回確認",
  inquiry: "提案・照会の下書き",
  contact: "連絡記録へ紐付け",
  task: "事業所タスク",
};
const TRANSCRIPT_FOLLOWUP_ASSIGNEES = {
  undecided: "未定",
  pharmacy_staff: "薬局職員",
  family: "家族",
  patient: "本人",
  other: "その他",
};
const TRANSCRIPT_FOLLOWUP_PURPOSES = {
  record: "訪問記録",
  profile: "患者情報",
  plan: "指導計画",
  carryover: "次回確認",
  doctor: "医師への報告",
  care_manager: "ケアマネへの報告",
};
const TRANSCRIPT_FOLLOWUP_RISK_LABELS = {
  personal_wish: "本人希望（初期未選択）",
  family_private: "家族の私事（初期未選択）",
  unconfirmed: "未確認（初期未選択）",
  duplicate_utterance: "重複発話（初期未選択）",
};
const TRANSCRIPT_FOLLOWUP_BLOCK_REASONS = {
  confirmed_record_required: "確定した訪問記録が必要です。",
  pharmacist_required: "この宛先は薬剤師のみ保存できます。",
  wish_restricted: "共有許可を確認できません。",
  outside_period: "適用期間の外のため、この宛先では使えません。",
  outside_confirmed_record: "確定した訪問記録の許容範囲外です。",
  transcript_reuse_disabled: "文字起こし出典の再利用設定が無効です。",
  reselect_verification_required: "確定記録からの再確認チェックが必要です。",
  raw_transcript_excerpt_forbidden: "会話原文の直送は禁止されています（VA39）。",
  speaker_label_forbidden: "話者ラベルが含まれるため除外されました（VA39）。",
  internal_marker_forbidden: "内部識別子が含まれるため除外されました（VA39）。",
  consent_revoked: "録音の同意が取り消されています。",
  visit_refused: "この訪問は録音拒否のため利用できません。",
  restored_hold: "復元保留中のため利用できません。",
};
const TRANSCRIPT_FOLLOWUP_RECONFIRM_TARGETS = {
  record: "訪問記録",
  hearing_use: "聞き取り採用",
  report: "報告書",
  promise: "約束の用件",
  carryover: "次回確認",
  plan: "指導計画",
};
const TRANSCRIPT_FOLLOWUP_HANDLING_LABELS = {
  editing_diff: "編集中：差分を確認して見直し",
  confirmed_correction: "確定済み：自動上書きせず訂正経路で対応",
  provided_historical_ref: "提供済み：当時の版と宛先を確認",
};
const TRANSCRIPT_FOLLOWUP_QUESTION_METHODS = {
  patient: "本人に確認",
  companion: "同席者に確認",
  physical: "現物を確認",
  phone_ok: "電話で確認可",
  undecided: "確認方法未定",
};
const TRANSCRIPT_FOLLOWUP_QUESTION_STATES = {
  open: "未確認",
  candidate_resolved: "解決候補あり（要確認）",
  partial: "一部回答",
  answered: "回答済み",
  carried_over: "次回へ持越し",
};

let followupOpSeq = 0;
function followupOperationId(prefix) {
  if (typeof newRequestKey === "function") {
    const key = newRequestKey();
    if (typeof key === "string" && key.length >= 16) return key;
  }
  followupOpSeq += 1;
  const stamp = Date.now().toString(36);
  const seq = String(followupOpSeq).padStart(4, "0");
  return `${prefix}-${stamp}-${seq}-00000000`.slice(0, 48);
}

function followupSelect(label, name, choices, initial = "") {
  const select = el("select", null, "", {name, "aria-label": label});
  for (const [value, text] of Object.entries(choices)) {
    const option = el("option", text, "", {value});
    if (value === initial) option.selected = true;
    select.append(option);
  }
  select.value = initial;
  return {select, node: el("label", null, "hc-field", el("span", label), select)};
}

function followupInput(label, name, attrs = {}) {
  const input = el("input", null, "", {name, autocomplete: "off", "aria-label": label, ...attrs});
  return {input, node: el("label", null, "hc-field", el("span", label), input)};
}

function followupTextarea(label, name, attrs = {}) {
  const textarea = el("textarea", null, "hc-memo-text", {name, rows: 2, autocomplete: "off", "aria-label": label, ...attrs});
  return {textarea, node: el("label", null, "hc-field", el("span", label), textarea)};
}

// 1件の用件または1つの反映先ごとに、照会と再送で最初の操作番号と内容を共有する。
function followupSubmission({root, buttons, status, guard, verb, route, lookup, describe, problem, onSaved, onConflict}) {
  let busy = false, pending = null, retryConflict = null, locked = [];
  const canStart = () => !busy && !pending && guard();
  const isConflict = error => onConflict && ["version_conflict", "visit_cancelled"].includes(error?.code);

  function offerCheck(payload, mayRetry = false) {
    pending = payload;
    const action = (label, check) => el("button", label, "button", {type: "button", onclick: () => {
      if (pending === payload) return run(payload, check);
    }});
    status.className = "state-note";
    status.replaceChildren(mayRetry
      ? `${verb}結果をまだ確認できません。同じ内容だけを再送できます。`
      : `${verb}結果が分かりません。二重${verb}を防ぐため先に結果を確認してください。`,
      el("span", null, "hearing-actions", action("保存結果を確認する", true),
        ...(mayRetry ? [action("同じ内容を再送する", false)] : [])));
    // 押したボタンは使えなくなるので、ほかへ移っていなければ、続きの操作がある場所へ焦点を移す。
    if (document.activeElement === document.body || document.activeElement?.disabled) status.focus();
  }

  async function run(payload, check = false) {
    if (busy || !guard() || (pending && pending !== payload) || (retryConflict && !check)) return;
    busy = true;
    root.setAttribute("aria-busy", "true");
    if (!pending) {
      // Keep this receipt reachable when a different destination saves and asks the parent to reload.
      // The status must keep announcing the next action even after the request has stopped.
      status.dataset.awaitingResult = "true";
      trackEditor(status, true, verb + "結果の確認");
      locked = [...buttons, ...root.querySelectorAll("input, select, textarea")].filter(control => !control.disabled);
      for (const control of locked) control.disabled = true;
    }
    status.className = "hc-quiet";
    status.textContent = check ? `${verb}結果を確認しています。` : `${verb}しています。`;
    let record, rejected = null;
    try {
      if (check) {
        record = await lookup(payload);
      } else {
        const res = await hcPost(route, payload, {quiet: true});
        record = res?.record || res;
      }
      if (!guard()) return;
      // 再送が競合した後、同じ操作番号で未保存を確認できたときだけ選び直せる。
      if (retryConflict && check && record === null) rejected = retryConflict;
      else if (!record) return offerCheck(payload, check && record === null);
      retryConflict = null;
      pending = null;
      if (!rejected) status.textContent = describe(record, payload, check);
    } catch (error) {
      if (!guard()) return;
      // 再送の拒否は、最初に送った分が保存されなかったことを示さない。
      if (pending && !check && isConflict(error)) retryConflict = error;
      if (pending || error?.code === "outcome_unknown") return offerCheck(payload);
      rejected = error;
    } finally {
      busy = false;
      root.setAttribute("aria-busy", "false");
      if (!pending) {
        delete status.dataset.awaitingResult;
        trackEditor(status, false);
        for (const control of locked) control.disabled = false;
        locked = [];
      }
    }
    if (rejected) {
      status.className = "state-note";
      status.textContent = verb + "できませんでした。" + problem(rejected);
      if (isConflict(rejected)) await onConflict(rejected);
    } else await onSaved?.(record);
  }

  return {canStart, send: run};
}

// ---- VA44 (#1703): 約束→既存用件化パネル ----

let followupSummarySeq = 0;
function pharmacyTranscriptPromisePanel({patient, visit, fact, guard = () => true, onSaved = null}) {
  const panel = el("section", null, "hearing-panel transcript-followup-promise", {"aria-label": "約束を既存用件として整理"});
  const help = typeof actionHelp === "function"
    ? actionHelp("約束の用件化", "選んだ聞き取りから既存の次回確認・照会下書き・連絡紐付け・タスクへ登録します。MCS投稿や電話発信は行いません。")
    : null;
  const head = el("div", null, "with-help", el("h4", "約束を既存用件として整理"), help);
  const scopeNote = el("p", "MCS投稿・電話発信・外部通知・予定変更は自動実行しません。", "hc-quiet");
  panel.append(head, scopeNote);

  const reportedOnly = fact?.certainty !== "direct" ||
    (["patient", "family", "unknown"].includes(fact?.speaker) && fact?.kind === "statement");
  if (reportedOnly) {
    panel.append(el("p", "患者・家族からの伝聞です。医師の指示として扱わず、確認用の下書き・次回確認として整理してください。", "hc-caution"));
  }

  const kindCtrl = followupSelect("登録先の種類", "target_kind", TRANSCRIPT_FOLLOWUP_PROMISE_KINDS, "carryover");
  const targetIdCtrl = followupInput("紐付け先の既存番号（連絡記録は必須）", "target_id", {type: "number", min: "1", step: "1"});
  const counterpartyCtrl = followupInput("相手（不明なら空欄）", "counterparty", {maxLength: 80, placeholder: "不明・未定なら空欄"});
  const assigneeCtrl = followupSelect("担当区分", "assignee_kind", TRANSCRIPT_FOLLOWUP_ASSIGNEES, "undecided");
  const hintCtrl = followupInput("期日の目安（例: 明日・3日後・来週火曜）", "relative_hint", {maxLength: 40, placeholder: "曖昧な表現は空欄のまま保存"});
  const dueCtrl = followupInput("期日（日付指定）", "due_on", {type: "date"});
  const holdCtrl = followupInput("保留理由（任意）", "hold_reason", {maxLength: 200});
  const summaryError = el("span", "", "hc-caution", {role: "status", id: "followup-summary-error-" + ++followupSummarySeq});
  const summaryCtrl = followupTextarea("用件の要点", "summary", {"aria-describedby": summaryError.id});
  summaryCtrl.node.append(summaryError);

  const status = el("p", "", "state-note", {role: "status", tabIndex: -1});
  const submitBtn = el("button", "既存の用件として登録", "button button-primary", {type: "button"});
  const actions = el("div", null, "hearing-actions", submitBtn);

  function checkSummary(submitting = false) {
    const task = kindCtrl.select.value === "task";
    const text = summaryCtrl.textarea.value.trim();
    const limit = task ? 160 : 200;
    let message = "";
    if (submitting && kindCtrl.select.value !== "contact" && !text) message = "用件の要点を入力してください。";
    else if ([...text].length > limit) message = `用件の要点を${limit}文字以内に短くしてください。`;
    else if (task && /[\r\n\t]/.test(text)) message = "タスクの要点から改行とタブを取り除いてください。";
    if (summaryError.textContent !== message) summaryError.textContent = message;
    if (message) summaryCtrl.textarea.setAttribute("aria-invalid", "true");
    else summaryCtrl.textarea.removeAttribute("aria-invalid");
    return !message;
  }
  summaryCtrl.textarea.addEventListener("input", event => {
    if (!event.isComposing) checkSummary();
  });
  summaryCtrl.textarea.addEventListener("compositionend", () => checkSummary());

  const updateKind = () => {
    // 番号は登録先の種類ごとに別のものを指すので、種類を変えたら引き継がない。
    targetIdCtrl.input.value = "";
    targetIdCtrl.node.hidden = kindCtrl.select.value !== "contact";
    const task = kindCtrl.select.value === "task";
    const summaryLabel = task ? "用件の要点（160文字以内・改行なし）" : "用件の要点";
    summaryCtrl.node.firstElementChild.textContent = summaryLabel;
    summaryCtrl.textarea.setAttribute("aria-label", summaryLabel);
    // タスクは貼り付けた文を切らず、サーバーと同じく Unicode の文字数で確かめる。
    if (task) summaryCtrl.textarea.removeAttribute("maxlength");
    else summaryCtrl.textarea.maxLength = 200;
    checkSummary();
  };
  kindCtrl.select.addEventListener("change", updateKind);
  updateKind();

  const submission = followupSubmission({
    root: panel, buttons: [submitBtn], status, guard, onSaved, verb: "登録", route: "pharmacy/transcript-followup.promise",
    problem: error => hearingReuseProblem(error, "この聞き取りを使えません。次回確認への利用が許可されているか確認してください。"),
    async lookup(payload) {
      const data = await api("hc/pharmacy/transcript-followup", {
        part: "promises", patient, visit: visit.visit_id, fact: fact.fact_id,
      });
      if (!Array.isArray(data?.items)) return;
      return data.items.find(item => item.operation_id === payload.operation_id) || null;
    },
    describe(rec, payload, check) {
      const target = `${TRANSCRIPT_FOLLOWUP_PROMISE_KINDS[rec.target_kind]}（番号 ${rec.target_id}）`;
      if (check) return target + "として登録済みです。";
      if (rec.duplicate_prevented) return `同じ出典・目的の既存用件（${TRANSCRIPT_FOLLOWUP_PROMISE_KINDS[rec.target_kind]} 番号 ${rec.target_id}）を表示しています。二重登録はしていません。`;
      return target + "を登録しました。外部送信や自動通知は行っていません。";
    },
  });

  submitBtn.onclick = () => {
    if (!submission.canStart()) return;
    const targetKind = kindCtrl.select.value;
    const rawTargetId = targetIdCtrl.input.value.trim();
    const summaryText = summaryCtrl.textarea.value.trim();
    if (targetKind === "contact" && !rawTargetId) {
      status.className = "state-note";
      status.textContent = "連絡記録へ紐付ける場合は既存番号を入力してください。";
      targetIdCtrl.input.focus();
      return;
    }
    if (!checkSummary(true)) {
      summaryCtrl.textarea.focus();
      return;
    }
    const payload = {
      patient,
      visit: visit.visit_id,
      fact_id: fact.fact_id,
      target_kind: targetKind,
      counterparty: counterpartyCtrl.input.value.trim(),
      assignee_kind: assigneeCtrl.select.value,
      due_on: dueCtrl.input.value.trim(),
      relative_hint: hintCtrl.input.value.trim() || null,
      hold_reason: holdCtrl.input.value.trim(),
      summary: summaryText,
      operation_id: followupOperationId("promise"),
    };
    if (rawTargetId) payload.target_id = Number(rawTargetId);
    return submission.send(payload);
  };

  panel.append(
    el("div", null, "hearing-fields",
      el("div", null, "work-fields", kindCtrl.node, assigneeCtrl.node),
      targetIdCtrl.node,
      counterpartyCtrl.node,
      el("div", null, "work-fields", hintCtrl.node, dueCtrl.node),
      holdCtrl.node,
      summaryCtrl.node,
      actions,
      status,
    ),
  );
  return panel;
}

// ---- VA45 (#1704): 必要範囲の個別採用パネル（初期選択なし・個別保存・結果照会） ----

function pharmacyTranscriptSelectiveReusePanel({patient, visit, factIds, recordId = null, guard = () => true, onSaved = null}) {
  const panel = el("section", null, "hearing-panel transcript-followup-reuse", {"aria-label": "必要範囲の宛先別再利用"});
  const help = typeof actionHelp === "function"
    ? actionHelp("宛先別再利用", "初期選択はありません。一括確定・一括提供は行わず、宛先ごとに個別確認して保存します。")
    : null;
  const list = el("div", null, "hearing-selections");
  const status = el("p", "", "state-note", {role: "status", tabIndex: -1});
  panel.append(
    el("div", null, "with-help", el("h4", "必要範囲の宛先別再利用"), help),
    el("p", "初期選択はありません。一括確定・一括提供は行わず、宛先ごとに1件ずつ確認して保存します。", "hc-quiet"),
    status,
    list,
  );

  // ほかの聞き取りからも同じ下書きへ保存するので、保存で進んだ版をパネル全体で使う。
  const savedVersions = new Map();
  let loading = false;
  async function load() {
    if (!guard() || loading) return;
    loading = true;
    status.className = "hc-quiet";
    status.textContent = "再利用できる宛先を確認しています。";
    try {
      const params = {part: "selective-plan", patient, visit: visit.visit_id, fact_ids: factIds.join(",")};
      if (recordId) params.record = recordId;
      const plan = await api("hc/pharmacy/transcript-followup", params);
      if (!guard()) return;
      savedVersions.clear();
      render(plan);
      status.textContent = "";
    } catch {
      if (guard()) {
        status.className = "state-note";
        status.replaceChildren("再利用計画を読み込めませんでした。",
          el("button", "もう一度確認する", "button", {type: "button", onclick: load}));
      }
    } finally {
      loading = false;
    }
  }

  function renderDestination(item, dest) {
    const box = el("div", null, "document-check");
    const external = ["doctor", "care_manager"].includes(dest.purpose);
    const title = TRANSCRIPT_FOLLOWUP_PURPOSES[dest.purpose] || dest.purpose;
    box.append(el("strong", title));
    if (!dest.allowed) {
      const msg = TRANSCRIPT_FOLLOWUP_BLOCK_REASONS[dest.reason] || "この宛先では利用できません。";
      box.append(el("p", msg, "hc-quiet"));
      return box;
    }
    // 保存先の番号と版はサーバーが返したものだけを使う。選べる下書きが無いときに番号を推測して送らない。
    const targets = Array.isArray(dest.targets) ? dest.targets : [];
    if (!targets.length) {
      box.append(el("p", "保存先の下書きがありません。下書きを作ってから、もう一度開いてください。", "hc-quiet"));
      return box;
    }
    const choose = (rows, key) => ({...(rows.length > 1 ? {"": "選んでください"} : {}),
      ...Object.fromEntries(rows.map(row => [String(row[key]), row.label]))});
    const only = (rows, key) => rows.length === 1 ? String(rows[0][key]) : "";
    // 同じ名前の下書きは番号で見分ける。
    const named = targets.map(row => targets.filter(other => other.label === row.label).length > 1
      ? {...row, label: `${row.label}（番号 ${row.target_id}）`} : row);
    const fields = targets[0].fields || [];
    const targetCtrl = followupSelect("保存先", "target_id", choose(named, "target_id"), only(targets, "target_id"));
    const fieldCtrl = followupSelect("保存先の欄", "field", choose(fields, "field"), only(fields, "field"));
    const selectedTarget = () => targets.find(row => String(row.target_id) === targetCtrl.select.value);
    const additionCtrl = followupTextarea("職員の加筆（任意）", "addition", {maxLength: 500});
    const defaultRange = dest.ranges?.[0] || [0, [...(item.quote || "")].length];
    const startCtrl = followupInput("引用開始文字位置", "start", {maxLength: 6, value: String(defaultRange[0])});
    const endCtrl = followupInput("引用終了文字位置", "end", {maxLength: 6, value: String(defaultRange[1])});
    const reselectChecks = {};
    if (external) {
      const gateLabels = [
        ["confirmed_record", "確定済みの業務記録から選んでいることを確認しました"],
        ["human_selected", "引用する文字範囲を自分で確認・選択しました"],
        ["recipient_reverified", "提供先の宛先（医師・ケアマネ）を再確認しました"],
        ["purpose_reverified", "提供目的が適切であることを再確認しました"],
        ["procedure_reverified", "会話原文を直送せず所定の手順で作成することを確認しました"],
      ];
      for (const [key, label] of gateLabels) {
        const input = el("input", null, "", {type: "checkbox", checked: false});
        reselectChecks[key] = input;
        box.append(el("label", null, "hc-check", input, el("span", label)));
      }
    }
    const rowStatus = el("p", "", "state-note", {role: "status", tabIndex: -1});
    const saveBtn = el("button", `${title}へ個別保存`, "button button-primary", {type: "button"});
    const rejectBtn = el("button", `${title}は見送る`, "button", {type: "button"});
    const submission = followupSubmission({
      root: box, buttons: [saveBtn, rejectBtn], status: rowStatus, guard, onSaved, verb: "保存",
      route: "pharmacy/transcript-followup.reuse", problem: hearingReuseProblem,
      async lookup(payload) {
        const res = await api("hc/pharmacy/transcript-followup", {
          part: "selective-receipt", patient, visit: visit.visit_id, fact: item.fact_id, operation_id: payload.operation_id,
        });
        if (res?.operation_id !== payload.operation_id) return;
        if (res.found === false && res.status === "unknown" && !res.record) return null;
        if (res.found === true && res.record?.operation_id === payload.operation_id && res.record.status === payload.decision) {
          return res.record;
        }
      },
      describe(rec, payload, check) {
        // 同じ下書きの次の保存は更新後の版へ。次回確認は元の訪問の版のまま。
        if (dest.purpose !== "carryover" && Number.isInteger(rec.target_version)) {
          savedVersions.set(`${dest.purpose}:${payload.target_id}`, rec.target_version);
        }
        if (check) return rec.status === "saved" ? `${title}へ保存済みです。` : `${title}の見送りを記録済みです。`;
        return rec.status === "saved"
          ? `${title}へ個別に保存しました（確定・提供はしていません）。`
          : `${title}の見送りを記録しました。`;
      },
    });

    function submit(decision) {
      if (!submission.canStart()) return;
      const missingGate = external && decision === "saved"
        ? Object.values(reselectChecks).find(chk => !chk.checked)
        : null;
      if (missingGate) {
        rowStatus.className = "state-note";
        rowStatus.textContent = "外部宛先へ保存する前に、確定記録・範囲・宛先・目的・手順の5項目すべての再確認チェックを付けてください。";
        missingGate.focus();
        return;
      }
      const target = selectedTarget();
      if (!target || !fieldCtrl.select.value) {
        rowStatus.className = "state-note";
        rowStatus.textContent = "保存先と保存先の欄を選んでください。";
        (target ? fieldCtrl : targetCtrl).select.focus();
        return;
      }
      const start = Number(startCtrl.input.value);
      const end = Number(endCtrl.input.value);
      if (!Number.isInteger(start) || !Number.isInteger(end) || start < 0 || end <= start) {
        rowStatus.className = "state-note";
        rowStatus.textContent = "引用する文字範囲を正しく指定してください。";
        startCtrl.input.focus();
        return;
      }
      const payload = {
        patient,
        visit: visit.visit_id,
        fact_id: item.fact_id,
        purpose: dest.purpose,
        target_id: target.target_id,
        target_version: savedVersions.get(`${dest.purpose}:${target.target_id}`) ?? target.target_version,
        field: fieldCtrl.select.value,
        start,
        end,
        decision,
        addition: decision === "saved" ? additionCtrl.textarea.value.trim() : "",
        operation_id: followupOperationId("reuse"),
        ...(dest.confirmed_record_id ? {record_id: dest.confirmed_record_id} : {}),
        ...(external && decision === "saved" ? {
          reselect: {
            confirmed_record: Boolean(reselectChecks.confirmed_record?.checked),
            human_selected: Boolean(reselectChecks.human_selected?.checked),
            recipient_reverified: Boolean(reselectChecks.recipient_reverified?.checked),
            purpose_reverified: Boolean(reselectChecks.purpose_reverified?.checked),
            procedure_reverified: Boolean(reselectChecks.procedure_reverified?.checked),
          },
        } : {}),
      };
      return submission.send(payload);
    }

    saveBtn.onclick = () => submit("saved");
    rejectBtn.onclick = () => submit("rejected");
    box.append(
      el("div", null, "work-fields", targetCtrl.node, fieldCtrl.node),
      el("div", null, "work-fields", startCtrl.node, endCtrl.node),
      additionCtrl.node,
      el("div", null, "hearing-actions", saveBtn, rejectBtn),
      rowStatus,
    );
    return box;
  }

  function render(plan) {
    list.replaceChildren();
    const items = plan?.items || [];
    if (!items.length) {
      list.append(el("p", "対象となる聞き取りはありません。", "hc-quiet"));
      return;
    }
    for (const item of items) {
      const card = el("fieldset", null, "hearing-selection");
      card.append(el("legend", `聞き取り ${item.fact_id}`));
      if (item.risk_flags?.length) {
        const chips = el("div", null, "chips",
          ...item.risk_flags.map(flag => el("span", TRANSCRIPT_FOLLOWUP_RISK_LABELS[flag] || flag, "chip")));
        card.append(chips);
      }
      if (item.quote) card.append(el("p", item.quote, "hc-memo-old"));
      if (!item.available) {
        card.append(el("p", "元の聞き取りは現在利用できません。", "hc-quiet"));
      } else if (!item.destinations?.length) {
        card.append(el("p", "利用できる宛先はありません。", "hc-quiet"));
      } else {
        for (const dest of item.destinations) card.append(renderDestination(item, dest));
      }
      list.append(card);
    }
  }

  load();
  return {panel, reload: load};
}

// ---- VA46 (#1705): 変更時の影響範囲再確認リスト ----

function pharmacyTranscriptReconfirmationPanel({patient, visit, audioId, guard = () => true, onUpdated = null}) {
  const panel = el("section", null, "hearing-panel transcript-followup-reconfirm", {"aria-label": "変更時の影響範囲再確認"});
  const notices = el("div");
  const list = el("div", null, "hearing-selections");
  const status = el("p", "", "state-note", {role: "status", tabIndex: -1});
  const refreshBtn = el("button", "影響範囲を再確認する", "text-button", {type: "button", onclick: () => load()});
  panel.append(
    el("div", null, "with-help", el("h4", "変更時の影響範囲再確認"), refreshBtn),
    notices,
    status,
    list,
  );

  let loading = false;
  async function load() {
    if (!guard() || loading) return;
    loading = true;
    status.className = "hc-quiet";
    status.textContent = "影響範囲を確認しています。";
    try {
      const data = await api("hc/pharmacy/transcript-followup", {
        part: "reconfirmations", patient, visit: visit.visit_id, audio: audioId,
      });
      if (!guard()) return;
      render(data);
      status.textContent = "";
    } catch {
      if (guard()) {
        status.className = "state-note";
        status.textContent = "影響範囲を確認できませんでした。";
      }
    } finally {
      loading = false;
    }
  }

  function render(data) {
    notices.replaceChildren();
    list.replaceChildren();
    if (data?.audio_retention_expired) {
      notices.append(el("p", "通常の音声保存期限が過ぎています。確定済みの記録・事実は否定されません。", "hc-quiet"));
    }
    if (data?.excluded_view_only_count > 0) {
      notices.append(el("p", `表示しただけの箇所（${data.excluded_view_only_count}件）は対象外です。採用済みの影響範囲だけを表示しています。`, "hc-quiet"));
    }
    const items = data?.items || [];
    if (!items.length) {
      list.append(el("p", "再確認が必要な採用先はありません。", "hc-quiet"));
      return;
    }
    for (const item of items) {
      const section = el("section", null, "document-check");
      const targetName = TRANSCRIPT_FOLLOWUP_RECONFIRM_TARGETS[item.target_kind] || item.target_kind;
      const heading = [targetName, `番号 ${item.target_id}`, item.target_field, `第${item.target_version}版`]
        .filter(Boolean).join(" ・ ");
      section.append(el("strong", heading));
      const modeLabel = item.handling_label || TRANSCRIPT_FOLLOWUP_HANDLING_LABELS[item.handling_mode] || "";
      if (modeLabel) section.append(el("p", modeLabel, "hc-caution"));
      for (const label of item.reason_labels || item.reasons || []) {
        section.append(el("p", label, "state-note"));
      }
      const rowStatus = el("p", item.queue_status === "resolved" ? "確認済み" :
        item.queue_status === "dismissed" ? "対象外として完了" : "", "hc-quiet", {role: "status"});
      const resolveBtn = el("button", "確認済みにする", "button button-primary", {type: "button"});
      const dismissBtn = el("button", "対象外として閉じる", "button", {type: "button"});
      let busy = false;
      const decide = async nextStatus => {
        if (!guard() || busy) return;
        busy = true;
        resolveBtn.disabled = dismissBtn.disabled = true;
        rowStatus.textContent = "記録しています。";
        try {
          const res = await hcPost("pharmacy/transcript-followup.reconfirm", {
            patient,
            visit: visit.visit_id,
            audio_id: audioId,
            segment_n: item.segment_n,
            target_kind: item.target_kind,
            target_id: item.target_id,
            target_field: item.target_field || "",
            target_version: item.target_version || 1,
            reasons: item.reasons,
            status: nextStatus,
            ...(item.impact_digest ? {expected_impact_digest: item.impact_digest} : {}),
            operation_id: followupOperationId("reconfirm"),
          }, {quiet: true});
          if (!guard()) return;
          rowStatus.textContent = nextStatus === "resolved" ? "確認済みとして記録しました。" : "対象外として閉じました。";
          onUpdated?.(res?.record || res);
        } catch (error) {
          if (guard()) {
            rowStatus.textContent = saveProblemText(error, "記録");
            resolveBtn.disabled = dismissBtn.disabled = false;
          }
        } finally {
          busy = false;
        }
      };
      resolveBtn.onclick = () => decide("resolved");
      dismissBtn.onclick = () => decide("dismissed");
      section.append(el("div", null, "hearing-actions", resolveBtn, dismissBtn), rowStatus);
      list.append(section);
    }
  }

  load();
  return {panel, reload: load};
}

// ---- VA47 (#1706): 次回訪問前質問リスト＆回答/部分回答/持越しパネル ----

function pharmacyTranscriptNextQuestionsPanel({patient, visit = null, targetVisit = null, guard = () => true, onSaved = null}) {
  const panel = el("section", null, "hearing-panel previsit-carry transcript-followup-questions", {"aria-label": "前回からの聞き残し・次回確認質問"});
  const help = typeof actionHelp === "function"
    ? actionHelp("次回確認の質問", "前回の聞き残しを次回訪問前の1枚へ集約します。自動消込は行わず、確認後に手入力で回答・一部回答・持越しを記録します。")
    : null;
  const notices = el("div");
  const list = el("div", null, "hearing-selections");
  const status = el("p", "", "state-note", {role: "status", tabIndex: -1});

  panel.append(
    el("div", null, "with-help", el("h4", "前回からの聞き残し・次回確認質問"), help),
    notices,
    status,
    list,
  );

  // 手入力追加フォーム（録音期限切れ・今回録音拒否でも利用可能）
  const addDetails = el("details", null, "hc-details", el("summary", "次回確認の質問を手入力で追加"));
  const methodCtrl = followupSelect("確認方法", "method", TRANSCRIPT_FOLLOWUP_QUESTION_METHODS, "undecided");
  const drugCtrl = followupInput("対象薬剤（任意）", "drug_name", {maxLength: 120});
  const storageCtrl = followupInput("保管場所（任意）", "storage_location", {maxLength: 80});
  const summaryCtrl = followupInput("確認したい内容（必須）", "question_summary", {maxLength: 200});
  const reasonCtrl = followupInput("聞き残した理由（任意）", "reason", {maxLength: 200});
  const addStatus = el("p", "", "state-note", {role: "status"});
  const addBtn = el("button", "質問を追加", "button button-primary", {type: "button"});
  let addBusy = false;

  addBtn.onclick = async () => {
    if (!guard() || addBusy) return;
    const summaryText = summaryCtrl.input.value.trim();
    const sourceVisitId = visit?.visit_id || targetVisit?.visit_id;
    if (!summaryText) {
      addStatus.textContent = "確認したい内容を入力してください。";
      summaryCtrl.input.focus();
      return;
    }
    addBusy = true;
    addBtn.disabled = true;
    addStatus.textContent = "質問を保存しています。";
    try {
      const res = await hcPost("pharmacy/transcript-followup.question", {
        patient,
        source_visit_id: sourceVisitId,
        ...(targetVisit ? {target_visit_id: targetVisit.visit_id} : {}),
        method: methodCtrl.select.value,
        drug_name: drugCtrl.input.value.trim(),
        storage_location: storageCtrl.input.value.trim(),
        question_summary: summaryText,
        reason: reasonCtrl.input.value.trim(),
        state: "open",
        operation_id: followupOperationId("question"),
      }, {quiet: true});
      if (!guard()) return;
      summaryCtrl.input.value = "";
      reasonCtrl.input.value = "";
      addStatus.textContent = "次回確認の質問を追加しました。";
      onSaved?.(res?.record || res);
      await load();
    } catch (error) {
      if (guard()) addStatus.textContent = saveProblemText(error);
    } finally {
      addBusy = false;
      addBtn.disabled = false;
    }
  };

  // 質問は元の訪問に付けて保存する。訪問が決まらない画面では、入力させてから断らずに選び方を示す。
  addDetails.append(!(visit?.visit_id || targetVisit?.visit_id)
    ? el("p", "質問は訪問に付けて保存します。訪問予定の「訪問を始める」から開くと、ここで追加できます。", "hc-quiet")
    : el("div", null, "hearing-fields",
      methodCtrl.node,
      el("div", null, "work-fields", drugCtrl.node, storageCtrl.node),
      summaryCtrl.node,
      reasonCtrl.node,
      el("div", null, "hearing-actions", addBtn),
      addStatus,
    ),
  );
  panel.append(addDetails);

  // 書きかけのメモは残す。対象の質問が入れ替わったら、選び直すまで記録しない。
  const noteDrafts = new Map();
  const topicOf = item => item.topic_key || item.question_id;
  // 表示中の質問。読み直す前の内訳・候補が後から届いても、ここに無ければ使わない。
  let shown = new Map();
  let loading = false, queued = null;
  async function load(done = "", reopen = null) {
    if (!guard()) return;
    if (loading) {
      queued = [done, reopen];
      return;
    }
    loading = true;
    status.className = "hc-quiet";
    status.textContent = "次回確認の質問を読み込んでいます。";
    try {
      const params = {part: "questions", patient};
      if (targetVisit?.visit_id) params.target_visit = targetVisit.visit_id;
      const data = await api("hc/pharmacy/transcript-followup", params);
      if (!guard()) return;
      render(data);
      status.textContent = done;
      if (done) status.focus();
      await shown.get(reopen?.topic)?.openMembers?.(reopen.lead);
    } catch {
      if (guard()) {
        status.className = "state-note";
        status.replaceChildren(done + "次回確認の質問を読み込めませんでした。",
          el("button", "もう一度読み込む", "button", {type: "button", onclick: () => load()}));
      }
    } finally {
      loading = false;
      const next = queued;
      queued = null;
      if (next) await load(...next);
    }
  }

  function render(data) {
    // 記録の結果を確かめている質問は、同じ操作番号で照会と再送を続けられるように残す。
    const waiting = new Map([...shown].filter(([, entry]) => entry.waiting()));
    shown = new Map(waiting);
    notices.replaceChildren();
    list.replaceChildren();
    const items = data?.items || [];
    if (data?.recording_refused || items.some(item => item.audio_expired)) {
      notices.append(el("p", "過去録音の保存期限切れや今回訪問の録音拒否があっても、手入力で回答・一部回答・持越しを記録できます。", "hc-quiet"));
    }
    const topics = new Set(items.map(topicOf));
    for (const [topic, draft] of noteDrafts) {
      if (draft.text.trim() && !topics.has(topic) && !waiting.has(topic)) {
        notices.append(el("p", `「${draft.question}」は未確認の一覧にありません。記録していないメモ：${draft.text}`, "state-note"));
      }
    }
    for (const [topic, entry] of waiting) if (!topics.has(topic)) list.append(entry.section);
    if (!items.length && !waiting.size) {
      list.append(el("p", "未確認の聞き残し質問はありません。", "hc-quiet"));
      return;
    }
    for (const item of items) {
      const topic = topicOf(item);
      const entry = waiting.get(topic) || questionEntry(item, topic);
      shown.set(topic, entry);
      list.append(entry.section);
    }
  }

  // 1つの用件。同じ質問が複数あるときも、選んだ質問だけを記録する。
  function questionEntry(item, topic) {
    const section = el("section", null, "document-check");
    const count = item.merged_question_ids?.length || 1;
    const draft = noteDrafts.get(topic);
    const reselect = draft && (draft.ids.length !== 1 || draft.ids[0] !== item.question_id);
    let chosen = reselect ? [] : [item];
    const live = () => guard() && shown.get(topic) === entry;
    const methodText = row => row.method_label || TRANSCRIPT_FOLLOWUP_QUESTION_METHODS[row.method] || row.method;
    const stateText = row => row.state_label || TRANSCRIPT_FOLLOWUP_QUESTION_STATES[row.state] || row.state;
    const about = [item.drug_name && `薬 ${item.drug_name}`, item.storage_location && `保管場所 ${item.storage_location}`];

    const readDetail = part => api("hc/pharmacy/transcript-followup", {
      part, patient, ...(targetVisit?.visit_id ? {target_visit: targetVisit.visit_id} : {}), record_id: item.question_id,
    });
    // 開いた時に1回だけ読む。失敗したときは、読み直すまで前の表示を増やさない。
    function detailBox(label, part, failed, draw) {
      const title = el("span", label), body = el("div", null, "", {"aria-live": "polite"});
      const box = el("details", null, "hc-details", el("summary", null, "", title), body);
      let started = false;
      // lead は、断られた記録の後に開き直すときの前置き。もう一度競合しても、記録していないことを伝え続ける。
      const read = async (lead = "") => {
        if (started || !live()) return;
        started = true;
        body.replaceChildren(el("p", "読み込んでいます。", "hc-quiet"));
        try {
          const data = await readDetail(part);
          if (live()) await draw(data, body, title, lead);
        } catch (error) {
          if (!live()) return;
          if (error?.code === "version_conflict") return changed(lead);
          started = false;
          body.replaceChildren(el("p", failed, "state-note"),
            el("button", "もう一度読み込む", "button", {type: "button", onclick: () => read(lead)}));
        }
      };
      box.ontoggle = () => box.open ? read() : undefined;
      return {box, open: lead => {
        box.open = true;
        return read(lead);
      }};
    }

    const target = count > 1 ? el("p", "", "hc-quiet", {role: "status"}) : null;
    const members = count > 1 ? detailBox(`同じ質問 ${count}件・元訪問${item.source_visit_ids.length}回`, "question-members",
      "内訳を読み込めませんでした。", drawMembers) : null;
    function drawMembers(data, body, title, lead) {
      const rows = data?.items || [];
      // 開くまでに別の担当が更新していたら、古い代表のまま選ばせない。
      const ids = new Set(rows.map(row => row.question_id));
      if (rows.length !== count || ids.size !== count || !ids.has(item.question_id) ||
          !item.merged_question_ids.every(id => ids.has(id))) return changed(lead);
      const picked = new Set(chosen.map(row => row.question_id));
      body.replaceChildren(el("p", "一緒に記録する質問を選んでください。選ばなかった質問は変わりません。", "hc-quiet"),
        ...rows.map(row => {
          const box = el("input", null, "", {type: "checkbox", checked: picked.has(row.question_id)});
          box.onchange = () => {
            if (entry.waiting()) {
              box.checked = !box.checked;  // 結果を確かめている間は、送った対象を変えない
              return;
            }
            if (box.checked) picked.add(row.question_id);
            else picked.delete(row.question_id);
            chosen = rows.filter(each => picked.has(each.question_id));
            if (noteDrafts.has(topic)) keepNote();
            showChosen();
          };
          const own = [
            row.question_summary !== item.question_summary && `登録した質問：${row.question_summary}`,
            row.reason && `理由：${row.reason}`,
            `対象の訪問：${row.target_visit_date || "指定なし"}`,
            row.resolution_note && `前回のメモ：${row.resolution_note}`,
          ].filter(Boolean).join(" ・ ");
          return el("div", null, "", el("label", null, "hc-field hc-check document-check-mark", box,
            el("span", `${row.source_visit_date} ・ ${methodText(row)} ・ ${stateText(row)}`)), el("p", own, "hc-quiet"));
        }));
    }

    const evidence = detailBox("関連する連絡記録（未照合）", "question-evidence", "連絡記録を読み込めませんでした。", (data, body, title) => {
      if (data?.question_id !== item.question_id) return changed();
      const {checked, candidates} = data;
      const found = candidates.length ? `候補あり ${candidates.length}件` : "候補なし";
      title.textContent = `関連する連絡記録（${checked.omitted ? "一部だけ照合・" : ""}${found}）`;
      body.replaceChildren(
        el("p", `${checked.since}以降の連絡記録${checked.count}件を照合しました。${checked.omitted ? "古い用件の一部は照合していません。" : ""}`
          + "MCSの返信と処方の変更は照合していません。", "hc-quiet"),
        ...(candidates.length ? [el("p", "記録の内容を確認してから、下のボタンで記録してください。", "hc-quiet")] : []),
        ...candidates.map(({record}) => el("div", null, "",
          el("p", [record.contacted_at.replace("T", " "), record.recipient_name, record.channel_label, record.direction_label,
            record.result_label, record.actor_name && `記録 ${record.actor_name}`].filter(Boolean).join(" ・ "), "hc-quiet"),
          el("p", record.memo, "hc-memo-old"))));
    });

    const noteCtrl = followupInput("確認結果メモ（任意）", "resolution_note", {maxLength: 200});
    const keepNote = () => noteDrafts.set(topic, {text: noteCtrl.input.value, question: item.question_summary,
      ids: chosen.map(row => row.question_id)});
    noteCtrl.input.oninput = keepNote;
    const rowStatus = el("p", "", "hc-quiet", {role: "status", tabIndex: -1});
    const actions = [["回答済みを記録", "answered", "button button-primary"], ["一部回答を記録", "partial", "button"],
      ["次回へ持越す", "carried_over", "button"]].map(([label, state, look]) =>
      el("button", label, look, {type: "button", onclick: () => record(state)}));

    function showChosen() {
      const notes = new Set(chosen.map(row => row.resolution_note || ""));
      noteCtrl.input.value = noteDrafts.get(topic)?.text ?? (notes.size === 1 ? [...notes][0] : "");
      for (const button of actions) button.disabled = !chosen.length;
      if (!target) return;
      const [row] = chosen;
      target.textContent = !row ? "記録の対象を選んでください。"
        : chosen.length > 1 ? `記録の対象：選択した${chosen.length}件（元訪問 ${chosen.map(each => each.source_visit_date).join("、")}）`
        : `記録の対象：この1件（元訪問 ${[row.source_visit_date, methodText(row), stateText(row)].join(" ・ ")}${row.reason ? ` ・ 理由：${row.reason}` : ""}）`;
    }
    // 更新された質問は記録せず、メモを残して最新の一覧から選び直してもらう。内訳を開き直すのは、断られた記録の後の1回だけ。
    function changed(lead = "", reopen = null, code = "version_conflict") {
      chosen = [];
      keepNote();
      showChosen();
      const reason = code === "visit_cancelled" ? "訪問が取り消されました。"
        : "ほかの操作で質問が更新されたため、最新の内容を読み直しました。";
      return load(`${lead}${reason}記録の対象を選び直してください。`,
        reopen && {topic: reopen, lead});
    }

    const submission = followupSubmission({
      root: section, buttons: actions, status: rowStatus, guard, verb: "記録",
      route: "pharmacy/transcript-followup.question", problem: error => error?.message || "",
      async lookup(payload) {
        const res = await api("hc/pharmacy/transcript-followup", {part: "question-receipt", patient, operation_id: payload.operation_id});
        if (res?.operation_id !== payload.operation_id) return;
        return res.record === null || res.record?.state === payload.state ? res.record : undefined;
      },
      describe: (saved, payload) => {
        const number = saved.superseded_ids?.length || payload.supersedes_ids?.length || 1;
        return `${TRANSCRIPT_FOLLOWUP_QUESTION_STATES[payload.state]}として${count > 1 ? `${number}件を` : ""}記録しました。`;
      },
      async onSaved(saved) {
        noteDrafts.delete(topic);
        onSaved?.(saved);
        await load(rowStatus.textContent);
      },
      onConflict(error) {
        return changed("記録していません。", topic, error.code);
      },
    });
    function record(state) {
      if (!live() || !submission.canStart() || !chosen.length) return;
      const lead = chosen.find(row => row.question_id === item.question_id) || chosen[0];
      const targetVisitId = state === "carried_over" ? null : (targetVisit?.visit_id || lead.target_visit_id || null);
      return submission.send({
        patient,
        source_visit_id: lead.source_visit_id,
        ...(lead.fact_id ? {fact_id: lead.fact_id} : {}),
        ...(targetVisitId ? {target_visit_id: targetVisitId} : {}),
        method: lead.method,
        drug_name: lead.drug_name || "",
        storage_location: lead.storage_location || "",
        question_summary: lead.question_summary,
        reason: lead.reason || "",
        state,
        resolution_note: noteCtrl.input.value.trim(),
        supersedes: lead.question_id,
        ...(chosen.length > 1 ? {supersedes_ids: chosen.map(row => row.question_id)} : {}),
        operation_id: followupOperationId("qstate"),
      });
    }

    if (members) {
      const meta = about.filter(Boolean).join(" ・ ");
      section.append(el("strong", item.question_summary));
      if (meta) section.append(el("p", meta, "hc-quiet"));
      section.append(members.box, evidence.box, target);
    } else {
      const meta = [item.source_visit_date && `元訪問 ${item.source_visit_date}`, ...about].filter(Boolean).join(" ・ ");
      section.append(el("div", null, "chips", el("span", methodText(item), "chip"), el("span", stateText(item), "chip")),
        el("strong", item.question_summary));
      if (meta) section.append(el("p", meta, "hc-quiet"));
      if (item.reason) section.append(el("p", `理由：${item.reason}`, "hc-quiet"));
      section.append(evidence.box);
      if (reselect) {
        const confirm = el("p", "記録する前に、残った質問とメモを確認してください。", "state-note",
          el("button", "この質問を選ぶ", "button", {type: "button", onclick: () => {
            if (!live()) return;
            chosen = [item];
            keepNote();
            showChosen();
            confirm.remove();
            noteCtrl.input.focus();
          }}));
        section.append(confirm);
      }
    }
    section.append(noteCtrl.node, el("div", null, "hearing-actions", ...actions), rowStatus);
    showChosen();
    const entry = {section, openMembers: members?.open, waiting: () => rowStatus.dataset.awaitingResult === "true"};
    return entry;
  }

  load();
  return {panel, reload: () => load()};
}
