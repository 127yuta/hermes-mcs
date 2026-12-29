"use strict";
// MCSの部屋の受け入れと、投稿の記録がない部屋の整理。どちらも人が内容を確認してから、既存の操作を順に呼ぶ。
// 患者・担当は原本DB、通知レベルは台帳にあり、まとめて取り消せない。項目ごとに結果を示す。
const LINK_REASONS = {
  same_name: "同じ氏名の患者が登録されています。同じ人か確かめてください。",
  no_name: "登録に使える氏名をMCSから取得できていません。",
  no_chart: "MCSのカルテ番号を取得できていません。",
  duplicate_rooms: "同じカルテに同じ種類の部屋が複数あります。MCSで部屋を確かめてください。",
  names_differ: "医療者側と患者側の部屋で氏名が違います。MCSの氏名を確かめてください。",
  room_changed: "カルテと部屋の組み合わせが前回から変わっています。MCSで部屋を確かめてください。",
  under_review: "対応付けの見直しが残っています。患者の画面で先に見直してください。",
  sibling_unavailable: "組になるもう一方の部屋を確認できません。",
  room_linked: "片方の部屋だけが患者と対応付いています。患者の画面で対応付けを確かめてください。",
  patients_differ: "組になる部屋が別々の患者と対応付いています。患者の画面で対応付けを確かめてください。",
  shared_room: "組になる部屋が共有の部屋として対応付いています。患者の画面で対応付けを確かめてください。",
  room_unlinked: "対応付けを外した部屋が含まれています。患者の画面で対応付けを確かめてください。",
};
// The rest must be put right in MCS or on the patient's own screen first.
const LINK_ACCEPTABLE = new Set([undefined, "same_name", "no_name", "no_chart"]);
const INTAKE_PAGE = 20, LEVEL_BATCH_MAX = 100, NAME_MAX = 60;
const roomIds = room => room.project_ids || [room.project_id];
const roomTitle = room => `${room.patient_name || "名前未取得"}（MCS ID ${roomIds(room).join(" / ")}）`;
function roomLevels(room, ids = roomIds(room)) {
  return [...new Set(ids.map(id => notifyLevelLabel(room.notify_levels?.[id])))].join("・");
}
function levelFields(first) {
  const level = el("select", null, "", {name: "level"}), days = el("input", null, "",
    {type: "number", name: "review_after_days", min: "1", max: "365", step: "1", value: "30", inputMode: "numeric"});
  if (first === "") level.append(new Option("変更しない", ""));
  for (const [key, label] of Object.entries(notifyLevelChoices)) level.append(new Option(label, key));
  level.value = first;
  const daysField = reviewField("再確認までの日数（1〜365）", days);
  const sync = () => {daysField.hidden = !level.value || level.value === "all";};
  level.setAttribute("data-draft-change", "");
  level.addEventListener("change", sync); sync();
  const problem = () => {
    const value = Number(days.value);
    if (daysField.hidden || Number.isInteger(value) && value >= 1 && value <= 365) return "";
    days.focus();
    return requestErrors.bad_review_after_days;
  };
  const values = () => ({level: level.value, ...(daysField.hidden ? {} : {review_after_days: Number(days.value)})});
  return {level, nodes: [reviewField("通知レベル", level), daysField], problem, values};
}
// One reviewed change for every listed room. The confirmation is built from the server's preview, so it shows
// each room that the command holds. Returns {state, text}; state is applied, unsent, rejected or unknown.
async function changeRoomLevels(body, outcome, live, canApprove = live, recheck = null) {
  let run, stale = false;
  try {
    run = await runOpsCommand("notify-level-batch", body, async preview => {
      const {payload, rooms} = preview, ids = rooms?.map(room => room.project_id) || [];
      if (!canApprove()) return false;
      if (ids.join() !== body.project_ids.join() || payload.entries?.map(entry => entry.project_id).join() !== ids.join() ||
          payload.level !== body.level || payload.reason !== body.reason ||
          (payload.review_after_days ?? null) !== (body.review_after_days ?? null)) throw new Error("bad_preview");
      if (recheck && !/^[a-f0-9]{64}$/.test(payload.quiet_guard)) {stale = true; return false;}
      const next = notifyLevelLabel(payload.level);
      const ok = await reviewAction({title: `${rooms.length}室の通知レベルを変更しますか`,
        fields: [["変更後", next], ["再確認", payload.level === "all" ? "" : `約${payload.review_after_days ?? 30}日後`],
          ["理由", payload.reason], ...rooms.map(room => [room.patient_name || "名前未取得",
            `MCS ID ${room.project_id}\n${notifyLevelLabel(room.notify_level)} → ${next}`])],
        description: notifyImmediateNotice + "理由と操作者が記録に残ります。MCSの部屋はアーカイブしません。",
        accept: `${rooms.length}室を変更`});
      if (!ok || !canApprove()) return false;
      if (recheck && !await recheck()) {stale = true; return false;}
      return canApprove();
    });
  } catch (error) {return {state: "rejected", text: requestErrorText(error)};}
  if (stale) return staleQuietChange();
  if (!run) return {state: "unsent", text: "通知レベルは変更していません。"};
  if (!live()) return {state: "unknown", text: ""};
  outcome.textContent = "通知レベルの記録を確認しています…";
  let result = await run.receipt;
  if (live() && !["applied", "rejected"].includes(result?.outcome)) {
    outcome.textContent = "記録の結果を確認できません。再送せずに処理結果を確認してください。";
    result = await checkNotifyLevelReceipt(run, outcome, live);
  }
  if (result?.outcome === "applied") return {state: "applied", text: `${body.project_ids.length}室の通知レベルを変更しました。一覧の表示は、次にMCSの情報を取得したあとに変わります。`};
  if (result?.outcome === "rejected") {
    if (result.error === "quiet_room_changed") return staleQuietChange();
    return {state: "rejected", text: `どの部屋も変更していません。${requestErrors[result.error] || "表示を更新して確かめてください。"}`};
  }
  return {state: "unknown", text: "通知レベルの結果を確認できませんでした。"};
}
// The operator is part of what was reviewed. Without one, say where to choose.
function intakeActor(message) {
  if (hc.actor != null) return hc.actor;
  message.textContent = hc.resident ? "職員としてログインしてから確認してください。" : "画面上部で操作者を選んでから、もう一度確認してください。";
  focusOperator();
  return null;
}
// What was sent is settled: the only way on is a fresh read.
const focusHeld = form => document.activeElement === document.body || form.contains(document.activeElement);
function offerReload(submit, label) {
  const held = focusHeld(submit.closest("form")), reload = el("button", label, "button", {type: "button", onclick: reloadLinkReview});
  submit.after(reload); submit.remove();
  if (held) reload.focus({preventScroll: true});
}
// Reading again draws the page anew, without the button that was pressed. The focus continues at its first heading, or
// at the retry of a failed read.
async function reloadLinkReview() {
  if (!await showLinkReview() || document.activeElement !== document.body) return;
  const target = hc.page.querySelector(".read-problem")?.querySelector("button") || hc.page.querySelector("h3");
  if (target.tagName.toLowerCase() === "h3") target.tabIndex = -1;
  target.focus({preventScroll: true});
}
// A disabled button loses focus. Give it back with the form, unless the person has moved on meanwhile.
function lockIntake(form, submit, locked) {
  for (const input of form.querySelectorAll("input, select, textarea, button")) input.disabled = locked;
  if (!locked && focusHeld(form)) submit.focus({preventScroll: true});
}
function acceptRoomForm(room, patients, current) {
  const form = el("form", null, "notify-level-form", {noValidate: true, autocomplete: "off"});
  const problems = formProblems(form);
  const choice = field(["target", "患者", "select", {existing: "登録済みの患者と結ぶ", create: "新しい患者として登録"}],
    patients.length && room.reason === "same_name" ? "existing" : "create", "intake");
  const target = choice.querySelector("select");
  const who = field(["patient", "結ぶ患者（必須）", "select", Object.fromEntries([["", "患者を選択"], ...patients.map(row => [row.patient_id,
    [`${row.name}（患者ID ${row.patient_id}）`, row.birth_date && `${row.birth_date}生`].filter(Boolean).join(" ")])])], "", "intake");
  const patient = who.querySelector("select");
  const selected = () => target.value === "existing" && patients.find(row => String(row.patient_id) === patient.value);
  const comparison = el("div", null, "patient-difference difference-choices", {role: "status"});
  function compare() {
    const person = selected();
    comparison.hidden = !person;
    comparison.replaceChildren();
    if (!person) return;
    const column = (label, lines) => el("div", null, "", el("strong", label), el("span", lines.filter(Boolean).join("\n")));
    const team = Array.isArray(person.team) ?
      person.team.map(member => roleLabel(member.role) + "　" + teamMemberLabel(member)).join("\n") || "担当の登録なし" : "担当は未確認";
    comparison.append(column("MCSの部屋", [roomTitle(room), room.first_seen_at != null && `初回取得 ${shortDate(room.first_seen_at)}`]),
      column("選んだ患者", [ledgerIdentity(person.name, person.patient_id), person.kana,
        person.birth_date ? `${person.birth_date}生` : "生年月日は確認できません", team]));
  }
  patient.addEventListener("change", compare);
  const fresh = [["name", "氏名（必須）", "text"], ["kana", "フリガナ", "text"], ["phone", "本人の電話番号（必須）", "tel"]]
    .map(spec => field(spec, spec[0] === "name" ? room.patient_name || "" : "", "intake"));
  const [name, kana, phone] = fresh.map(node => node.querySelector("input"));
  name.maxLength = kana.maxLength = NAME_MAX; phone.maxLength = 20;
  const roles = hc.meta?.roles || {};
  const roleBox = field(["role", "担当の役割", "select", {"": "今は決めない", ...Object.fromEntries(Object.entries(roles)
    .map(([code, spec]) => [code, spec.label]))}], "", "intake");
  const staffBox = field(["staff", "担当にする職員（必須）", "select", {}], "", "intake");
  const role = roleBox.querySelector("select"), staff = staffBox.querySelector("select");
  const levels = opsAvailable() ? levelFields("") : null;
  const reason = el("textarea", null, "", {name: "reason", rows: 2, maxLength: 200});
  const submit = el("button", "受け入れの内容を確認", "button button-primary", {type: "submit"});
  const outcome = el("p", null, "request-outcome", {role: "status"}), results = el("ul", null, "", {role: "status"});
  const sync = () => {
    const existing = target.value === "existing";
    who.hidden = !existing;
    patient.value = "";
    compare();
    for (const node of fresh) node.hidden = existing;
    patient.required = existing; name.required = phone.required = !existing;
  };
  const syncStaff = () => {
    const needs = roles[role.value]?.requires || [];
    staffBox.hidden = !role.value; staff.required = Boolean(role.value);
    staff.replaceChildren(el("option", "職員を選択", "", {value: ""}), ...hc.staff
      .filter(row => row.active && row.qualifications?.some(code => needs.includes(code)))
      .map(row => el("option", staffOptionLabel(row), "", {value: String(row.staff_id)})));
    staff.value = "";
  };
  for (const field of [target, patient, role]) field.setAttribute("data-draft-change", "");
  target.addEventListener("change", sync); role.addEventListener("change", syncStaff); sync(); syncStaff();
  form.append(problems.summary, choice, who, comparison, ...fresh, roleBox, staffBox, ...(levels ? levels.nodes : []),
    reviewField("理由（通知レベルを変えるときは必須）", reason),
    el("p", levels ? notifyImmediateNotice : "通知レベルは、職員としてログインすると変更できます。", "hc-note"), submit, results, outcome);
  const resetDraft = guardForm(form, "部屋の受け入れ");
  bindEditorDraft(form, ["roomIntake", roomIds(room), room.revision, room.intake_revision, room.notify_levels,
    patients.map(row => [row.patient_id, row.expected_patient_version, row.expected_history])]);
  const live = () => current() && form.isConnected && hc.scope === "all";
  const lock = locked => lockIntake(form, submit, locked);
  function stale(message) {
    patient.value = "";
    compare();
    outcome.textContent = message;
    offerReload(submit, "候補を更新する");
  }
  // A create whose answer was lost is sent again only as the same request, which the server stores once.
  let pending = null;
  async function perform(plan) {
    lock(true);
    const say = (label, text) => results.append(el("li", `${label}：${text}`));
    let person = plan.person, changed = false, label = "患者の登録";
    // The account menu remains usable while this form is locked. Settle the write
    // already sent, then check the reviewed operator before sending the next one.
    const reviewedScope = careScopeGuard();
    const canContinue = () => live() && reviewedScope();
    async function finish(interrupted = false) {
      if (!live()) return;
      resetDraft();
      if (interrupted) outcome.textContent = "操作者か閲覧範囲が変わったため、ここで止めました。保存済みの内容は残っています。";
      if (changed && await loadHcPatients() === false && live()) outcome.textContent += "患者一覧を更新できませんでした。";
      if (live()) offerReload(submit, "候補を更新する");
    }
    results.replaceChildren(); outcome.textContent = "保存しています…";
    try {
      if (plan.create) {
        const retry = Boolean(pending);
        const {record} = await hcPost("patient.create", plan.create, {quiet: true,
          verify: data => data.record?.patient_id && data.linked_project === room.project_id});
        if (!live()) return;
        pending = null; changed = true;
        person = record;
        say(label, `${ledgerIdentity(person.name, person.patient_id)}を登録しました。`);
        say("対応付け", "対応付けました。");
        // A replay confirms the original transaction, not the current team or notification choices.
        if (retry && (plan.role || plan.level)) {
          outcome.textContent = "登録時の対応付けを確認しました。担当と通知レベルは変更していません。最新の内容を確認してください。";
          return finish();
        }
      } else {
        label = "対応付け";
        const linked = await hcPost("link.bulk", {reason: plan.reason, rows: [{patient: person.patient_id, project: room.project_id,
          expected_room: room.revision, expected_intake: room.intake_revision, expected_history: person.expected_history,
          expected_patient_version: person.expected_patient_version}]}, {quiet: true, verify: data => typeof data.results?.[0]?.ok === "boolean"});
        if (!live()) return;
        if (!linked.results[0].ok) {
          const code = linked.results[0].error;
          throw Object.assign(new Error(HC_ERRORS[code] || "表示を更新して確かめてください。"), {code});
        }
        changed = true;
        say(label, "対応付けました。");
      }
      if (plan.role) {
        if (!canContinue()) return finish(true);
        label = "担当";
        await hcPost("team.assign", {patient: person.patient_id, role: plan.role, staff: plan.staff, assignments: plan.assignments}, {quiet: true});
        if (!live()) return;
        say(label, `${staffLabel(plan.staff)}を担当にしました。`);
      }
      if (plan.level) {
        if (!canContinue()) return finish(true);
        label = "通知レベル";
        const result = await changeRoomLevels({...plan.level, project_ids: roomIds(room), reason: plan.reason}, outcome, live, canContinue);
        say(label, result.text);
      }
      outcome.textContent = "";
    } catch (error) {
      if (!live()) return;
      const unknown = error.code === "outcome_unknown" || label === "患者の登録" && error.code === "access_log_unavailable";
      if (label === "患者の登録" && plan.create.request_key) {
        // Once an answer was lost, only the server's word that the key is unused releases the request.
        pending = !error.requestKeyUnused && (pending || unknown) ? plan : null;
      }
      if (!changed && ["already_linked", "version_conflict"].includes(error.code)) {
        pending = null;
        if (!canContinue()) return finish(true);
        outcome.textContent = "現在の対応付けを確認しています…";
        const latest = await linkedPatientHeader(room.project_id).catch(() => null);
        if (!canContinue()) return finish(true);
        const person = latest?.kind === "patient_room" && latest.patient;
        comparison.replaceChildren();
        patient.value = "";
        outcome.textContent = person?.patient_id
          ? `現在の対応付けは${ledgerIdentity(person.name, person.patient_id)}です。この画面からは変更していません。`
          : "候補か部屋の状況が変わったため、保存していません。候補を更新して確認してください。";
        return finish();
      }
      say(label, unknown ? "保存結果を確認できませんでした。" : `できませんでした。${error.message}`);
      if (pending) {
        submit.disabled = false; submit.textContent = "同じ内容をもう一度送信";
        if (focusHeld(form)) submit.focus({preventScroll: true});
        outcome.textContent = "同じ内容の再送では、患者は二重に登録されません。";
        return;
      }
      outcome.textContent = changed ? "これより後の項目は行っていません。登録した内容は残っています。" :
        unknown ? "患者一覧を更新して、登録の有無を確かめてください。" : "";
      if (!changed && !unknown) {lock(false); problems.show([]); return;}
    }
    return finish();
  }
  form.onsubmit = async event => {
    event.preventDefault();
    if (submit.disabled || !live()) return;
    const actor = intakeActor(outcome);
    if (actor == null) return;
    if (pending) return pending.actor === actor ? perform(pending) : void (outcome.textContent = "送信した操作者に戻してから、もう一度送信してください。");
    outcome.textContent = "";
    const values = levels?.values(), why = reason.value.trim();
    reason.required = Boolean(values?.level);
    const refused = [[patient, "結ぶ患者を選んでください。"], [name, "氏名を入力してください。"], [phone, "本人の電話番号を入力してください。"],
      [staff, "担当にする職員を選んでください。"], [reason, "理由を入力してください。"]].filter(([input]) => input.required && !input.value.trim());
    // maxLength does not stop a longer name that came from MCS.
    if (name.required && [...name.value.trim()].length > NAME_MAX) refused.push([name, `氏名は${NAME_MAX}文字以内で入力してください。`]);
    if (problems.show(refused.map(([input, text]) => ({input, text})))) return;
    const problem = levels?.problem();
    if (problem) {outcome.textContent = problem; return;}
    const existing = selected(), reviewed = careScopeGuard();
    if (!room.revision || !room.intake_revision || !existing && target.value !== "create") {
      outcome.textContent = "候補を更新して、患者と部屋を選び直してください。";
      return;
    }
    const plan = {actor, reason: why, role: role.value, staff: Number(staff.value), assignments: [], level: values?.level ? values : null};
    let holders = [];
    if (existing) {
      plan.person = existing;
      if (plan.role) {
        lock(true);
        let latest;
        try {latest = await api("hc/patient", {patient: existing.patient_id});}
        catch {if (live()) stale("いまの担当を確認できませんでした。候補を更新してください。"); return;}
        if (!live()) return;
        if (!reviewed() || existing !== selected() || latest?.clinical_restricted ||
            latest?.patient?.patient_id !== existing.patient_id ||
            latest.patient.version !== existing.expected_patient_version || !Array.isArray(latest.team)) {
          return stale("操作者、患者情報、閲覧範囲のいずれかが変わりました。候補を更新してください。");
        }
        holders = latest.team.filter(row => row.role === plan.role);
        plan.assignments = holders.map(row => row.assignment_id);
        const displayed = existing.team?.filter(row => row.role === plan.role);
        if (displayed && (displayed.length !== holders.length ||
            displayed.some(row => !plan.assignments.includes(row.assignment_id)))) {
          return stale("担当が変わりました。候補を更新して患者と担当を選び直してください。");
        }
        lock(false);
      }
    } else {
      plan.create = {values: {name: name.value.trim(), kana: kana.value.trim(), phone: halfWidthNumber(phone.value.trim()),
        intake_room: {project: room.project_id, expected_room: room.revision, expected_intake: room.intake_revision, reason: why}}};
      const key = hc.meta?.request_key_ops?.includes?.("patient.create") && newRequestKey();
      if (key) plan.create.request_key = key;
    }
    const handover = roles[plan.role]?.single && holders.length;
    const ok = await reviewAction({title: "部屋の受け入れを確認", fields: [["MCSの部屋", roomTitle(room)],
      ["患者", existing ? [ledgerIdentity(existing.name, existing.patient_id), existing.kana, existing.birth_date && `${existing.birth_date}生`].filter(Boolean).join("\n")
        : `新しく登録\n${[name.value, kana.value, plan.create.values.phone].filter(Boolean).join("\n")}`],
      ["担当", plan.role ? `${roleLabel(plan.role)}　${staffLabel(plan.staff)}` : "今は決めない"],
      ["いまの担当", holders.map(teamMemberLabel).join("、")],
      ["通知レベル", plan.level ? `${notifyLevelLabel(plan.level.level)}（次の画面でもう一度確認します）` : "変更しない"], ["理由", why]],
      description: (handover ? "いまの担当を外して交代します。" : "") + "患者と部屋の対応付けを保存してから、担当、通知レベルの順に進みます。途中で止まっても、保存済みの内容は残ります。",
      accept: "受け入れる"});
    if (!ok || !live()) return;
    if (!reviewed() || existing !== selected()) {outcome.textContent = "操作者、表示範囲または患者が変わったため、受け入れを中止しました。"; return;}
    return perform(plan);
  };
  return form;
}
function intakeRow(room, patients, current) {
  const row = el("li", null, "file-row"), about = el("div", null, "", el("b", roomTitle(room)),
    el("p", LINK_REASONS[room.reason] || (room.reason ? "対応付けを確かめてください。" : "対応付ける患者が決まっていません。")),
    el("p", [room.first_seen_at != null && `最初に取得した日 ${shortDate(room.first_seen_at)}`, `通知レベル ${roomLevels(room)}`]
      .filter(Boolean).join(" · "), "hc-quiet"));
  row.append(about);
  if (room.waiting || !LINK_ACCEPTABLE.has(room.reason) || !canWriteNonclinical()) return row;
  const holder = el("div"), toggle = el("button", "受け入れる", "button", {type: "button", "aria-expanded": "false",
    "aria-label": `${roomTitle(room)}を受け入れる`});
  holder.hidden = true;
  toggle.onclick = () => {
    holder.hidden = !holder.hidden;
    toggle.setAttribute("aria-expanded", String(!holder.hidden));
    if (!holder.hidden && !holder.firstChild) holder.append(acceptRoomForm(room, patients, current));
  };
  holder.className = "hc-link-accept";
  row.append(toggle, holder);
  return row;
}
function intakeCard(data, current) {
  const rooms = [...data.rooms, ...(data.waiting || []).map(row => ({...row, waiting: true}))]
    .sort((a, b) => (b.first_seen_at || 0) - (a.first_seen_at || 0));
  if (!rooms.length) return null;
  const list = el("ul"), more = el("button", null, "text-button", {type: "button"});
  let shown = 0;
  const page = () => {
    const start = shown;
    list.append(...rooms.slice(start, start + INTAKE_PAGE).map(room => intakeRow(room, data.patients, current)));
    shown += INTAKE_PAGE;
    more.hidden = shown >= rooms.length;
    more.textContent = `さらに表示（残り ${rooms.length - shown}室）`;
    if (start) {const next = list.children[start]; next.tabIndex = -1; next.focus();}
  };
  more.onclick = page; page();
  return card(`患者が決まっていないMCSの部屋　${rooms.length}室`, [el("p", "自動では対応付けません。新しく取得した部屋から並べています。", "hc-quiet"),
    el("div", null, "file-list", list), more], {wide: true});
}
function staleQuietChange() {
  return {state: "stale", text: "訪問予定や部屋の状況を確認できませんでした。通知レベルは変更していません。一覧を更新してください。"};
}
function quietCard(quiet, current) {
  // An old read has no link generation. It must not populate the form or restore a previous selection.
  const rooms = quiet.rooms.filter(room => room.patient_ids?.length === 1 && /^[a-f0-9]{64}$/.test(room.quiet_check));
  const unverified = (quiet.unverified || 0) + quiet.rooms.length - rooms.length;
  const title = `${quiet.days}日以上、投稿の記録がありません　${rooms.length}室`;
  const nodes = [rooms.length ? el("p", "対応が終わったとは限りません。訪問予定と患者の状況を確かめてください。", "hc-quiet")
    : el("p", "該当する部屋はありません。")];
  const apart = [quiet.unfetched && `未取得 ${quiet.unfetched}室`, quiet.undated && `投稿日時を確認できない部屋 ${quiet.undated}室`,
    quiet.unpaired && `組の部屋を確認できない部屋 ${quiet.unpaired}室`,
    unverified && `訪問予定を確認できない部屋 ${unverified}室`].filter(Boolean);
  if (apart.length) nodes.push(el("p", `${apart.join("・")}は、この一覧に含みません。`, "hc-quiet"));
  if (quiet.rooms.length > rooms.length) nodes.push(el("p", "一覧を更新して患者の対応付けと訪問予定を確認してください。", "hc-caution"));
  if (!rooms.length) return card(title, nodes, {wide: true});
  const writable = Boolean(opsAvailable()), list = el("ul");
  const checks = rooms.map(room => {
    const box = writable ? el("input", null, "", {type: "checkbox"}) : null;
    const text = el("span", null, "", el("b", roomTitle(room)), el("small", [`最終投稿 ${shortDate(room.latest_at)}`,
      `通知レベル ${roomLevels(room, room.change_ids)}`].join(" · "), "hc-quiet"));
    list.append(el("li", null, "file-row", el("div", null, "", box ? el("label", null, "hc-link-pick", box, text) : text)));
    return {room, box};
  });
  if (!writable) {
    return card(title, [...nodes, el("p", "通知レベルは、職員としてログインすると変更できます。", "hc-quiet"), el("div", null, "file-list", list)], {wide: true});
  }
  const form = el("form", null, "", {noValidate: true, autocomplete: "off"}), problems = formProblems(form);
  const levels = levelFields("digest_only");
  const reason = el("textarea", null, "", {name: "reason", rows: 2, maxLength: 2000, required: true});
  const all = el("button", null, "text-button", {type: "button"}), count = el("p", null, "hc-quiet", {role: "status"});
  const submit = el("button", "変更する部屋を確認", "button button-primary", {type: "submit"});
  const outcome = el("p", null, "request-outcome", {role: "status"});
  const chosen = () => checks.filter(({box}) => box.checked).flatMap(({room}) => room.change_ids);
  const sync = () => {
    const ids = chosen();
    count.textContent = ids.length > LEVEL_BATCH_MAX ? `${ids.length}室を選んでいます。一度に変更できるのは${LEVEL_BATCH_MAX}室までです。`
      : `${ids.length}室を選んでいます。`;
    submit.disabled = !ids.length || ids.length > LEVEL_BATCH_MAX;
    all.textContent = checks.some(({box}) => box.checked) ? "選択をすべて外す" : "すべて選ぶ";
  };
  all.onclick = () => {
    const on = !checks.some(({box}) => box.checked), total = checks.flatMap(({room}) => room.change_ids).length;
    // Rows are taken from the top as long as the rooms of the next one still fit in one change.
    let taken = 0, open = on;
    for (const {room, box} of checks) {
      open &&= taken + room.change_ids.length <= LEVEL_BATCH_MAX;
      box.checked = open;
      if (open) taken += room.change_ids.length;
    }
    sync();
    if (on && taken < total) count.textContent = `先頭の${taken}室を選びました（全${total}室）。`;
  };
  for (const {box} of checks) {
    box.setAttribute("data-draft-choice", "");
    box.setAttribute("data-draft-change", "");
    box.addEventListener("change", sync);
  }
  sync();
  form.append(all, el("div", null, "file-list", list), count, el("div", null, "notify-level-form", problems.summary, ...levels.nodes,
    reviewField("理由（必須・記録に残ります）", reason), el("p", notifyImmediateNotice, "hc-note"), submit, outcome));
  const resetDraft = guardForm(form, "通知レベルの変更");
  bindEditorDraft(form, ["roomNotifications", quiet.days, rooms.map(room =>
    [roomIds(room), room.change_ids, room.patient_ids, room.latest_at, room.notify_levels, room.quiet_check])]);
  const live = () => current() && form.isConnected && hc.scope === "all";
  const lock = locked => lockIntake(form, submit, locked);
  form.onsubmit = async event => {
    event.preventDefault();
    if (submit.disabled || !live()) return;
    outcome.textContent = "";
    if (problems.show(reason.value.trim() ? [] : [{input: reason, text: "理由を入力してください。"}])) return;
    const problem = levels.problem();
    if (problem) {outcome.textContent = problem; return;}
    lock(true);
    const reviewed = careScopeGuard();
    const selected = checks.filter(({box}) => box.checked).map(({room}) => room);
    const recheck = async () => {
      const latest = (await api("hc/link-candidates", {quiet_only: "1", guarded: "1"})).quiet;
      if (latest?.days !== quiet.days || !Array.isArray(latest.rooms)) return false;
      const rooms = new Map(latest.rooms.map(room => [room.project_id, room]));
      const facts = room => JSON.stringify([roomIds(room), room.change_ids, room.patient_ids, room.latest_at, room.patient_name, room.notify_levels, room.quiet_check]);
      return selected.every(room => rooms.has(room.project_id) && facts(rooms.get(room.project_id)) === facts(room));
    };
    const quiet_checks = selected.flatMap(room => room.change_ids.map(() => room.quiet_check));
    const result = await changeRoomLevels({...levels.values(), project_ids: chosen(), quiet_checks, reason: reason.value.trim()},
      outcome, live, () => live() && reviewed(), recheck);
    if (!live()) return;
    outcome.textContent = result.text;
    // An uncertain change stays locked: only a fresh read can say which level each room has now.
    if (["applied", "unknown", "stale"].includes(result.state)) {
      resetDraft();
      if (result.state === "applied") outcome.dataset.state = "applied";
      offerReload(submit, "一覧を更新する");
      return;
    }
    lock(false); sync();
  };
  return card(title, [...nodes, form], {wide: true});
}

// Answers whether this page was drawn; a reader who left it meanwhile gets nothing here.
async function showLinkReview() {
  const current = hcScreen(); markPatient(null);
  shell.heading("MCSの対応付け", "患者情報");
  if (hc.scope !== "all") {
    const all = el("button", "全体に切り替えて候補を見る", "button");
    all.type = "button"; all.onclick = async () => {
      if (await applyScope("all") && current()) return setScreen("patients", {section: "links"});
    };
    hcMain(card("患者の範囲を確認", [el("p", "対応付け前のMCSの部屋は施設や担当が分からないため、候補は「全体」で確認できます。"), all]));
    return true;
  }
  hcMain(el("p", "対応付けの候補を読み込んでいます。", "empty is-loading", {role: "status"}));
  const started = batchNow();
  let data;
  try {data = await api("hc/link-candidates");} catch (error) {
    if (!current()) return false;
    hcMain(readProblem("対応付けの候補を読み込めませんでした。", error, reloadLinkReview));
    return true;
  }
  if (!current()) return false;
  const candidates = data.patients.filter(row => row.candidates.length);
  const pieces = [];
  if (candidates.length) {
    pieces.push(el("p", "氏名が一致する候補だけを並べています。自動では対応付けません。", "hc-quiet"),
      el("p", "「結ぶ」だけを保存します。「結ばない」「後で」は画面を離れると消えます。", "hc-quiet"),
      ...linkReviewForm(candidates, current, batchNow() - started));
  } else pieces.push(el("p", "氏名が一致する未連携の患者はいません。"));
  pieces.push(el("p", "施設のグループは候補に含みません。", "hc-quiet"));
  hcMain(el("div", null, "cards", ...[card(`対応付けの候補　${candidates.length}人`, pieces, {wide: true}), intakeCard(data, current),
    data.quiet && quietCard(data.quiet, current)].filter(Boolean)));
  return true;
}
patientSections.links = showLinkReview;
