"use strict";
const RECEIPT_INSTRUCTION = ["residual_instruction", "残薬を確認した場合の対応", "select",
  {"": "未確認", none: "指示なし", inquiry: "保険医療機関へ疑義照会した上で調剤",
    reduce_inform: "調剤する薬剤を減量した上で、保険医療機関へ情報提供", inform: "保険医療機関へ情報提供（以前の様式）"}];
const RECEIPT_CHANNELS = {fax: "FAX", original: "原本", visit_physician: "訪問で医師から",
  visit_family: "訪問で患者・家族から", office: "事務所で", other: "その他"};

// A pending read belongs to one operator looking at one patient, even in a nested history.
function rxPaperReadGuard() {
  const scope = careScopeGuard(), {patient, view} = hc;
  return () => scope() && patient === hc.patient && view === hc.view;
}

// Load the choices only when the operator opens the form, including after a new prescription was saved.
function rxPaperAction(label, build) {
  const add = adder(label, () => {
    const area = el("div");
    const load = async () => {
      const current = rxPaperReadGuard();
      area.replaceChildren(el("p", "読み込んでいます…", "state-note"));
      let form;
      try {form = await build();}
      catch (error) {form = readProblem("入力欄を開けませんでした。", error, load);}
      if (!current()) {
        // Retire only the request that lost its scope, never a replacement editor.
        if (area.parentNode === add.area) add.close();
        return;
      }
      area.replaceChildren(form);
      if (document.activeElement === add.button) form.querySelector("input,select,textarea,button")?.focus();
    };
    load();
    return area;
  });
  add.button.style.minHeight = "44px";
  return el("div", null, "", add.button, add.area);
}

function rxPaperForm(label, op, spec, defaults, reload, request, context = [],
  {preview = null, reviewInputs = null, inline = null, failure = null, guard = null, onReviewChanged = null,
    draft = null, clock = null, verifyResult = null} = {}) {
  const form = el("form", null, "visit-task-form"), actions = recordActions(label, reload);
  const grid = el("div", null, "work-fields", spec.map(s => rxPaperField(s, defaults[s[0]])));
  const submit = el("button", label, "button button-primary", {type: "submit"});
  submit.style.minHeight = "44px";
  if (inline) {
    grid.style.gridTemplateColumns = "minmax(0, 1fr)";
    for (const input of grid.querySelectorAll("input, select, textarea")) input.style.minHeight = "44px";
  }
  actions.controls.append(grid, submit);
  form.append(actions.box);
  const reset = guardForm(form, label, inline ? dirty => {
    actions.message.textContent = dirty ? "入力した内容は未登録です。" : "";
  } : null);
  if (draft) {
    // Only the caller knows the identity and version. Constructing a request here would run submit logic.
    for (const key of ["file_id", ...(op === "discharge.save" ? ["state"] : [])]) {
      const input = grid.querySelector('[name="' + key + '"]');
      if (input) input.dataset.noDraft = "true";
    }
    if (clock) grid.querySelector('[name="' + clock + '"]').dataset.draftClock = "true";
    // An outstanding worklist GET suspends registration, not ownership of an in-flight draft.
    // A retired task may discard its own draft, but cannot save new values or restore it.
    const owner = reload?.readBackRoot?.writeOwner;
    const permitted = owner && reload.ownsDraft ? () => reload.ownsDraft() && owner.permitsDraft() &&
      form.isConnected && reload.readBackRoot.contains(form) : inline?.current;
    // Worklist refreshes replace clean forms. A pending draft removal must
    // stay mounted, and its receipt must not clear a more recent edit.
    if (owner) form.retainDraftRemoval = pending => {
      if (!form.dataset.unsaved) trackEditor(form, pending, label + "の下書き");
    };
    bindEditorDraft(form, ["rxPaper", op, ...(typeof draft === "function" ? draft() : draft)], permitted, owner?.editable);
  }
  form.onsubmit = event => {
    event.preventDefault();
    const values = formValues(grid, spec);
    const fields = [...context];
    for (const [key, name, type, options] of spec) {
      const input = grid.querySelector('[name="' + key + '"]');
      if (name.endsWith("（必須）") && !String(values[key] ?? "").trim()) {
        actions.message.textContent = name + "を入力してください。";
        if (input.parentNode.hidden) grid.querySelector("button")?.focus();
        else input.focus();
        return;
      }
      if (reviewInputs) continue;
      if (values[key] || key === "residual_instruction" || type === "checkbox") fields.push([name, type === "select" ? options[values[key]] :
        type === "staff" ? staffLabel(values[key]) : type === "checkbox" ? (values[key] ? "はい" : "いいえ") : values[key]]);
    }
    const body = request(values);
    if (typeof body === "string") {actions.message.textContent = body; return;}
    if (reviewInputs) fields.push(...reviewInputs(values));
    const decision = {op: "pharmacy/" + op, body, clearDraft: reset, saved: "保存しました。",
      onReviewChanged: onReviewChanged ? () => onReviewChanged(reset) : null,
      review: {title: "記録内容の確認", fields, accept: label},
      onDenied: reload?.onDenied, onReadBack: reload?.onReadBack, readBackRoot: reload?.readBackRoot,
      blocked: inline?.blocked,
      failure: inline ? error => inline.recover?.(error, reset) || (error.code === "outcome_unknown" ?
        "保存結果を確認できませんでした。画面を更新してください。" : "保存できていません。" + error.message) : failure && (error => failure(error, body)),
      onResult: inline ? ({record}) => {
        reset();
        actions.message.textContent = "保存しました。";
        if (inline.once) actions.controls.disabled = true;
        const result = inline.saved(record);
        if (typeof draft === "function") bindEditorDraft(form, ["rxPaper", op, ...draft()], inline?.current);
        return result;
      } : null,
      verify: data => {
        const {record} = data;
        return record?.version === (body.expected_version || 0) + 1 && (!verifyResult || verifyResult(data, body)) &&
          (!inline || inline.verify(record, body.values || body)) &&
          (body.item_key ? record.item_key === body.item_key : body.id ?
            (record.receipt_id ?? record.adjustment_id ?? record.inquiry_id ?? record.work_item_id) === body.id :
            record.patient_id === body.values.patient_id);
      }};
    return actions.submit(preview ? async () => {
      try {
        fields.push(...await preview(body));
        return decision;
      } catch (error) {
        return {notice: error.message, stale: error.code === "version_conflict"};
      }
    } : decision, {guard: inline?.current || guard || rxPaperReadGuard()});
  };
  return form;
}

const rxChoicePages = new WeakMap();

function rxPaperField(spec, value) {
  const wrap = field(spec, value, "rx-paper");
  const choices = spec[3], next = rxChoicePages.get(choices);
  if (!next) return wrap;
  const select = wrap.querySelector("select");
  const more = el("button", next.label, "button", {type: "button"});
  more.style.minHeight = "44px";
  const status = el("p", "", "hc-quiet", {role: "status"});
  more.onclick = async () => {
    more.disabled = true;
    try {
      const keys = new Set(Object.keys(choices));
      await next.load();
      const added = Object.entries(choices).filter(([key]) => !keys.has(key));
      for (const [key, text] of added) select.append(el("option", text, "", {value: key}));
      more.hidden = !rxChoicePages.has(choices);
      status.textContent = added.length + "件追加しました。" + (more.hidden ? "これで最後です。" : "");
      select.focus();
    } catch (error) {status.textContent = error.message || "候補を読み込めませんでした。もう一度お試しください。";}
    finally {more.disabled = false;}
  };
  return el("div", null, "", wrap, more, status);
}

async function rxPagedChoices(patient, path, add, label = "候補をさらに表示", lazy = false, query = {}) {
  const choices = {"": "選択してください"};
  let offset = 0, revision;
  const current = rxPaperReadGuard();
  const load = async () => {
    if (!current()) throw new Error("画面を更新して候補を確認してください。");
    const data = await api(path, offset ? {...query, patient, offset} : {...query, patient});
    if (!current()) throw new Error("画面を更新して候補を確認してください。");
    if (offset && revision !== data.history_revision) throw new Error("履歴が変わりました。入力欄を開き直してください。");
    if (data.items.some(row => row.patient_id !== patient) || (data.more && !data.items.length)) throw new Error("候補を照合できませんでした。");
    revision = data.history_revision;
    for (const row of data.items) add(choices, row);
    offset += data.items.length;
    if (!data.more) rxChoicePages.delete(choices);
  };
  rxChoicePages.set(choices, {label, load});
  if (!lazy) await load();
  return choices;
}

function rxPaperChoices(patient, visits = false, addLines = null, query = {}) {
  return rxPagedChoices(patient, visits ? "hc/visits" : "hc/pharmacy/prescriptions", (choices, row) => {
    if (visits) {
      if (row.status !== "cancelled") choices[row.visit_id] = [row.visit_date, row.start_time, row.staff_name].filter(Boolean).join(" ");
    } else if (row.voided_at == null) {
      const source = [pharmacyRxLabel(row), row.department, row.prescriber].filter(Boolean).join(" ");
      const label = [source, row.lines?.[0]?.drug_name].filter(Boolean).join(" ");
      if (addLines) addLines(choices, row, label, source);
      else choices[row.prescription_id] = label;
    }
  }, undefined, false, query);
}

async function rxReceiptFile(patient) {
  return ["file_id", "患者のファイル", "select", await rxPagedChoices(patient, "hc/files", (choices, row) => {
    if (row.withdrawn_at == null) choices[row.file_id] = [row.title, row.taken_on, "番号 " + row.file_id].filter(Boolean).join(" ・ ");
  }, "ファイルを選ぶ", true)];
}

function rxPaperList(title, route, patient, current, render, create = null, params = {}, count = null) {
  const root = el("details", null, "rx-estimate-source");
  if (patient && !params.prescription && Object.hasOwn(hc.modules.pharmacy.registerParents, route)) {
    root.dataset.registerChild = route;
  }
  const summary = el("summary", count == null ? title : title + "（" + count + "件）");
  summary.style.minHeight = "44px";
  root.append(summary);
  root.ontoggle = () => {
    if (!root.open || root.children.length > 1) return;
    const key = route.startsWith("residual") ? "item_key" : route.startsWith("inquiries") ? "inquiry_id" : "receipt_id";
    const work = current.workTarget;
    let selected = route === "inquiries" && !params.prescription && work?.inquiry;
    let samePage, restore;
    const locate = selected && ((box, retry) => root.open && (retry || document.activeElement === summary) &&
      samePage() && work.current() && (box.querySelector(".rx-record[open]")?.querySelector("summary") ||
        box.querySelector(".read-problem")?.querySelector("button") || summary));
    const pageGuard = () => {
      const same = samePage;
      return () => current() && same === samePage && same?.();
    };
    const fetchPage = async (offset, onDenied = null) => {
      const valid = pageGuard();
      if (!valid()) throw new Error("画面を更新して記録を確認してください。");
      const query = {patient, offset, ...params};
      if (selected) {
        if (!work.current() || work.patient !== patient ||
            ![selected.id, selected.version].every(n => Number.isSafeInteger(n) && n > 0)) {
          throw new Error("照会の対象を確認できません。連絡から開き直してください。");
        }
        query.id = selected.id;
      }
      let page;
      try {page = await api("hc/pharmacy/" + route, query);}
      catch (error) {
        // The server may have refused the read even when the response body was lost.
        if (valid() && root.isConnected && ([401, 403].includes(error?.status) ||
            ["bad_scope", "project_not_allowed"].includes(error?.code))) {
          summary.textContent = title;
          const refusal = new Error("この履歴を表示できません。閲覧範囲と権限を確認してください。");
          onDenied?.(refusal);
          throw refusal;
        }
        throw error;
      }
      if (!valid() || patient && page.items.some(row => row.patient_id !== patient) ||
          params.item_key && page.items.some(row => row.item_key !== params.item_key))
        throw new Error("画面を更新して記録を確認してください。");
      return page;
    };
    const read = async () => {
      samePage = rxPaperReadGuard();
      const resume = restore;
      restore = null;
      const first = await fetchPage(0);
      // Rebuild the visible range on request, searching at most two more pages for a displaced row.
      if (!resume) return {data: first};
      const matches = row => Number.isSafeInteger(resume.id) && Number.isSafeInteger(resume.version) &&
        row.patient_id === resume.patient && row[key] === resume.id && row.version === resume.version;
      const rows = [...first.items];
      let page = first, extra = 2;
      resume.row = rows.find(matches);
      while (page.more && (rows.length < resume.shown || (!resume.row && extra > 0))) {
        if (rows.length >= resume.shown) extra--;
        page = await fetchPage(rows.length);
        if (page.history_revision !== first.history_revision || !page.items.length)
          throw new Error("履歴が再び変わりました。表示を更新してください。");
        resume.row ||= page.items.find(matches);
        rows.push(...page.items);
      }
      return {data: {...first, items: rows, more: page.more}, resume};
    };
    const part = pharmacyPart(title, current, read, ({data, resume}, reload) => {
      if (selected) {
        const [row] = data.items;
        if (!work.current() || data.more || data.items.length !== 1 ||
            row.inquiry_id !== selected.id || row.version !== selected.version) {
          return readProblem("連絡で選んだ提案・照会の版を照合できません。連絡から開き直してください。", null, reload);
        }
        const entry = render(row, reload);
        // A subsequent edit or an explicit return to the list must read the current edition.
        selected = null;
        entry.open = true;
        return el("div", null, "", entry, el("button", "提案・照会を一覧で見る", "text-button", {type: "button", onclick: reload}));
      }
      const list = el("div"), valid = pageGuard();
      const countRows = (n, more) => {
        if (params.prescription) summary.textContent = title + "（" + n + (more ? "件以上" : "件") + "）";
      };
      countRows(data.items.length, data.more);
      if (resume && !resume.row) {
        const reason = data.more ? "表示した範囲に同じ版の記録がありません。「さらに表示」で続きを確認してください。" :
          "更新後の一覧に同じ版の記録がありません。一覧を確認してください。";
        resume.target = el("p", "元の位置に戻れませんでした。" + reason, "hc-caution", {role: "status"});
        list.append(resume.target);
      }
      if (data.unanswered_count > 0) list.append(el("p", "回答の記録なし　" + data.unanswered_count + "件", "hc-quiet"));
      if (data.profile_status) list.append(el("p", "プロフィールでの処方箋の状況　" + data.profile_status, "hc-quiet"));
      if (create) list.append(create(reload));
      if (!data.items.length) list.append(el("p", "該当する記録はありません。", "hc-quiet"));
      let shown = 0, last;
      const draw = row => {
        const node = render(row, reload);
        last = row;
        shown++;
        if (resume?.row === row) resume.target = node;
        return node;
      };
      const retire = error => {
        if (!list.isConnected) return;
        const focused = part.box.contains(document.activeElement);
        part.box.replaceChildren(readProblem(error.message, null, reload, valid));
        if (focused && root.open) part.box.querySelector("button").focus();
      };
      const next = async offset => {
        const page = await fetchPage(offset, retire);
        if (valid() && list.isConnected && page.history_revision === data.history_revision) {
          countRows(offset + page.items.length, page.more);
          if (resume && !resume.row) resume.target.remove();
        }
        return page;
      };
      const resync = async () => {
        const place = restore = {id: last?.[key], version: last?.version, patient: last?.patient_id, shown};
        const loading = reload();
        // A sibling editor can postpone the read. A later manual retry starts from page one.
        if (restore === place) restore = null;
        await loading;
        const target = place.target;
        if (target?.isConnected && document.activeElement === part.box && root.open && current() && samePage()) {
          target.tabIndex = -1;
          target.focus({preventScroll: true});
          target.scrollIntoView({block: "start", inline: "nearest"});
        }
      };
      const more = historyPages(list, data, draw, next, "さらに表示", valid, resync);
      return el("div", null, "", list, more);
    }, locate);
    root.classList.add("actor-restricted");
    root.refreshActor = () => {
      restore = null;
      if (!root.isConnected || !current()) return;
      if (params.prescription) summary.textContent = title;
      if (root.open || hasEditors(part.box)) return part.refresh();
      // A closed list is read under the new scope the next time it is opened.
      samePage = null;
      part.box.remove();
    };
    root.append(part.box);
  };
  return root;
}

function receiptState(row) {
  return row.cancelled_at != null ? "取消" : row.voided_at != null ? "処方は取消済み" :
    row.prescription_id ? "入力済" : "未入力";
}

function receiptEntry(row, reload, office) {
  const label = [row.received_at.replace("T", " "), RECEIPT_CHANNELS[row.channel], receiptState(row)].join("・");
  const node = el("div", null, "hc-section-body");
  if (office && !scopeAllowsPatient(row.patient_id)) {
    node.append(...coopScopedOpen("処方入力・紐付けの確認", false, pharmacyPatientOpen(row.patient_id, "prescriptions")));
    return node;
  }
  node.append(el("strong", label), el("p", [row.visit_id && "訪問 " + row.visit_id, "受取 " + row.receipt_id,
    "第" + row.version + "版"].filter(Boolean).join(" ・ "), "hc-quiet"), el("p", [row.name, row.receiver && "受領者 " + row.receiver,
    row.visit_date && "訪問 " + row.visit_date, row.institution, row.prescriber,
    row.issued_on && "交付日 " + row.issued_on, row.prescription_date && "登録処方 " + row.prescription_date,
    row.note].filter(Boolean).join("・")));
  const instruction = RECEIPT_INSTRUCTION[3][row.residual_instruction] || "未確認";
  node.append(el("p", RECEIPT_INSTRUCTION[1] + "　" + instruction));
  if (row.file_id) node.append(el("p", "患者のファイル　番号 " + row.file_id));
  if (row.cancelled_at != null) return node;
  const base = {id: row.receipt_id, expected_version: row.version};
  const context = [["患者", row.name], ["受取", label]];
  node.append(rxPaperAction("残薬の指示を訂正", () => rxPaperForm("指示を訂正", "receipt.instruction",
    [RECEIPT_INSTRUCTION, ["reason", "訂正理由（必須）"]], row, reload,
    values => ({...base, ...values}), [...context, ["訂正前", instruction]], {draft: [row.patient_id, base.id, base.expected_version]})));
  const reason = (text, op) => rxPaperAction(text, () => rxPaperForm(text, op,
    [["reason", "理由（必須）"]], {}, reload, values => ({...base, ...values}), context, {draft: [row.patient_id, base.id, base.expected_version]}));
  if (row.prescription_id) node.append(reason("処方との紐付けを解除", "receipt.unlink"));
  else {
    if (office) {
      const entry = el("button", "処方を入力", "button rx-create-entry", {type: "button",
        onclick: () => {
          const patient = row.patient_id, actor = hc.actor, scope = careRangeGuard();
          return setScreen("patients", {patient, tab: "edit", section: "prescriptions", onShown: tab => {
            if (tab !== "edit" || hc.mode !== "patients" || hc.patient !== patient || actor !== hc.actor ||
                !scope() || !scopeAllowsPatient(patient) || hc.patientIdentity?.patient_id !== patient ||
                !canWriteNonclinical()) return;
            hc.page?.querySelector('[data-register-section="prescriptions"]')?.openReceipt?.(row);
          }});
        }});
      entry.style.minHeight = "44px";
      node.append(entry);
    }
    node.append(rxPaperAction("既存の処方に結ぶ", async () => rxPaperForm("処方に結ぶ", "receipt.link",
      [["prescription", "登録済みの処方（必須）", "select", await rxPaperChoices(row.patient_id)]],
      {}, reload, values => ({...base, prescription: Number(values.prescription)}), context, {draft: [row.patient_id, base.id, base.expected_version]})));
  }
  node.append(reason("受取を取り消す", "receipt.cancel"));
  return node;
}

function pharmacyReceipts(patient, current) {
  if (!patient) return card("処方箋", [rxPaperList("処方入力・紐付けの確認", "receipts.pending", null, current,
    (row, reload) => receiptEntry(row, reload, true))], {wide: true});
  return rxPaperList("処方箋の受取", "receipts", patient, current, receiptEntry, reload =>
    rxPaperAction("受取を記録", async () => rxPaperForm("受取を記録", "receipt.record", [
      ["received_at", "受取日時（必須）", "datetime-local"],
      ["channel", "経路（必須）", "select", {"": "選択してください", ...RECEIPT_CHANNELS}],
      ["visit_id", "訪問で受け取った場合の訪問", "select", await rxPaperChoices(patient, true)],
      ["received_by", "受領者（必須）", "staff"], ["issued_on", "交付日", "date"],
      await rxReceiptFile(patient), RECEIPT_INSTRUCTION, ["institution", "医療機関"], ["prescriber", "処方医"], ["note", "メモ", "textarea"]
    ], {received_at: rxReceivedNow(), received_by: hc.actor}, reload, values => {
      if (values.channel.startsWith("visit_") !== Boolean(values.visit_id)) return "訪問で受け取った場合だけ、訪問を選択してください。";
      return {values: {...values, patient_id: patient, file_id: Number(values.file_id) || null, visit_id: Number(values.visit_id) || null, issued_on: values.issued_on || null}};
    }, [rxPatient(patient)], {draft: [patient, "create"], clock: "received_at"})));
}

// Refresh the list independently so another unfinished entry stays in place.
function visitPaperSection(visit, current, changed, title, route, describe, build, folded = false) {
  const patient = visit.patient_id, id = visit.visit_id;
  const read = async offset => {
    const page = await api("hc/pharmacy/" + route, {patient, visit: id, offset});
    if (page.items.some(row => row.patient_id !== patient || row.visit_id !== id)) throw new Error();
    return page;
  };
  const history = pharmacyPart(title, current, () => read(0), (page, reload) => {
    const list = el("div");
    const more = historyPages(list, page, row => el("p", describe(row)), read, "さらに表示", current, reload);
    return el("div", null, "", list, more);
  });
  const notice = el("p", "", "hc-quiet", {role: "status"});
  const form = pharmacyPart(title + "の入力", current, () => build({
    current, once: true,
    saved: () => {
      notice.textContent = route === "receipts" ? "保存しました。薬局の「処方入力・紐付けの確認」に表示されます。" : "下書きを保存しました。";
      history.refresh();
      form.refresh();
      return changed();
    },
  }), node => node);
  return el("section", null, "hc-section-body", el("h3", title), history.box, notice,
    folded ? el("details", null, "hc-details", el("summary", title + "を入力"), form.box) : form.box);
}

function visitEntryAssignment(visit, current, changed) {
  const patient = visit.patient_id;
  return pharmacyPart("入力担当への引継ぎ", current, async () => {
    const {episode} = await api("hc/pharmacy/episodes", {patient, visit: visit.visit_id});
    if (!episode || episode.phase === "cancelled") return [];
    if (episode.patient_id !== patient || episode.visit_id !== visit.visit_id) throw new Error();
    const entries = [];
    let before;
    while (current()) {
      const page = await api("hc/pharmacy/work-items", {patient, episode: episode.episode_id, status: "open",
        ...(before ? {before} : {})});
      for (const item of page.items) {
        if (item.patient_id !== patient || item.episode_id !== episode.episode_id || item.visit_id !== visit.visit_id) throw new Error();
        if (item.kind === "entry" && item.status === "open") entries.push(item);
      }
      if (!page.more) break;
      if (!page.next_before || (before && page.next_before >= before)) throw new Error();
      before = page.next_before;
    }
    return entries;
  }, (entries, reload) => el("div", null, "", entries.map(item =>
    rxPaperForm("入力担当への引継ぎ", "work_item.assign", [["staff_id", item.title + "の担当（必須）", "staff"]],
      {staff_id: item.assignee_staff_id}, reload,
      values => ({id: item.work_item_id, expected_version: item.version, staff_id: values.staff_id}),
      [rxPatient(patient), ["訪問", visitWhen(visit)]], {
        draft: [patient, visit.visit_id, visit.version, visit.visit_date, item.work_item_id, item.version], inline: {current, once: true,
        verify: (record, body) => record.patient_id === patient && record.episode_id === item.episode_id &&
          record.assignee_staff_id === body.staff_id &&
          record.visit_id === visit.visit_id && record.kind === "entry",
        saved: () => {showNotice("入力担当を保存しました。", "done"); reload(); return changed();}
      }})))).box;
}

function visitReceipts(visit, current, changed) {
  const patient = visit.patient_id;
  const section = visitPaperSection(visit, current, changed, "処方箋の受取", "receipts",
    row => [row.received_at.replace("T", " "), RECEIPT_CHANNELS[row.channel], row.institution, row.prescriber,
      receiptState(row), "受取 " + row.receipt_id, "第" + row.version + "版"].filter(Boolean).join(" ・ "),
    async inline => {
      const run = await api("hc/pharmacy/visit-run", {patient, visit: visit.visit_id});
      if (!current() || run.visit?.visit_id !== visit.visit_id || run.visit.patient_id !== patient ||
          run.visit.version !== visit.version || run.visit.staff_id !== visit.staff_id) throw new Error();
      const call = run.accompany?.state === "yes" ? run.accompany : null;
      const planned = call?.external_id ? run.planned_calls?.find(row => row.external_id === call.external_id) :
        run.planned_calls?.length === 1 ? run.planned_calls[0] : null;
      const institution = call?.organization || planned?.organization;
      const latest = institution && call?.doctor ? null :
        await residualLatestRx(patient, current, visit.visit_date).catch(() => null);
      const rx = latest?.record;
      const same = !institution || institution === rx?.institution;
      const source = institution || (!call?.doctor || call.doctor === rx?.prescriber ? rx?.institution : "");
      const spec = [["channel", "受け取った相手（必須）", "select", {"": "選択してください",
        visit_physician: "医師から", visit_family: "患者・家族から"}],
        ["received_at", "受取日時（必須）", "datetime-local"], ["institution", "医療機関"], ["prescriber", "処方医"],
        RECEIPT_INSTRUCTION, await rxReceiptFile(patient)];
      const form = rxPaperForm("受取を保存", "receipt.record", spec,
        {received_at: rxReceivedNow(), institution: source, prescriber: call?.doctor || (same ? rx?.prescriber : "")},
        changed, values => ({values: {...values, patient_id: patient, visit_id: visit.visit_id,
          received_by: hc.actor, file_id: Number(values.file_id) || null}}),
        [rxPatient(patient), ["訪問", visitWhen(visit)], ["受領者", staffLabel(hc.actor)]],
        {draft: [patient, "create", visit.visit_id, visit.version, visit.visit_date, run.episode?.version ?? null], clock: "received_at",
          inline: {...inline, verify: (row, values) => row.receipt_id > 0 && row.visit_id === visit.visit_id &&
          row.channel === values.channel && row.received_by === values.received_by && row.received_at === values.received_at}});
      const select = form.querySelector('[name="channel"]');
      const channels = ["visit_physician", "visit_family"];
      const buttons = channels.map(key => {
        const button = el("button", spec[0][3][key], "button", {type: "button", "aria-pressed": "false"});
        button.style.minHeight = "44px";
        button.onclick = () => {
          select.value = key;
          select.dispatchEvent(new Event("change", {bubbles: true}));
          for (const node of buttons) node.setAttribute("aria-pressed", String(node === button));
        };
        return button;
      });
      select.parentNode.hidden = true;
      select.addEventListener("input", () => {
        for (const [index, node] of buttons.entries())
          node.setAttribute("aria-pressed", String(select.value === channels[index]));
      });
      const group = el("div", null, "", {role: "group", "aria-label": spec[0][1]}, buttons);
      group.style.display = "grid";
      group.style.gap = "8px";
      select.parentNode.after(group);
      return form;
    });
  section.append(visitEntryAssignment(visit, current, changed));
  return section;
}
