"use strict";

// ---------- 確定した訪問記録を薬歴へ写す（#1418・#1417） ----------
// The text arrives only with its output record, and the screen never keeps it. The "copied to the chart" mark is
// set only when the pharmacist presses for it (owner decision 2026-12-24, 20-7); copying alone never marks.

const CHART_COPY_CORRECTED = "薬歴へ写した後に、この記録が訂正されています。今の内容を写し直してください。";
const CHART_COPY_RENAMED = "薬歴へ写した後に、患者名や訪問日・担当の名前が変わっています。今の内容を写し直してください。";
const CHART_COPY_STALE = "記録が変わりました。表示を更新して最新の記録を確認してから写してください。";
const CHART_COPY_RECOPY = "写した後に内容が変わりました。もう一度写してから記録してください。";

function chartCopyMarkText(mark) {
  const by = hc.staff.find(person => person.staff_id === mark.actor_staff_id);
  return [`第${mark.record_version}版を薬歴へ写した`, postTime(mark.created_at),
    by ? staffRef(by)[1] : "職員ID " + mark.actor_staff_id].join(" ・ ");
}
const chartCopyPairs = rows => Array.isArray(rows) && rows.every(row => Array.isArray(row) && row.length === 2 &&
  row.every(value => typeof value === "string"));
// The read answers for this record of this patient, confirmed, at the version on the screen, with the items to review.
function chartCopyCurrent(state, record) {
  return state?.record_id === record.record_id && state.patient_id === record.patient_id &&
    state.version === record.version && state.status === "confirmed" && typeof state.digest === "string" && !!state.digest &&
    chartCopyPairs(state.review?.header) && chartCopyPairs(state.review?.fields);
}
// What the review shows is what the read that gave the digest holds: names, the visit day and every filled item.
function chartCopyReview(state) {
  const area = el("div", null, "pharmacy-record-text");
  area.append(state.review.fields.length ? kv(state.review.fields) : el("p", "記入された項目はありません。", "hc-quiet"));
  return area;
}

function pharmacyChartCopy(record, reload) {
  const id = record.record_id;
  const status = el("div", null, "chart-copy-state", {role: "status", tabIndex: -1});
  const area = el("div", null, "chart-copy-output copy-output");
  const actions = recordActions("薬歴へ写す", reload);
  const box = el("section", null, "chart-copy actor-restricted", {"aria-label": "薬歴へ写す"},
    el("h4", "薬歴へ写す"), status, actions.box, area);
  const read = async () => (await api("hc/pharmacy/chart-copy", {id})).record;
  const facts = (state, ...extra) => [...state.review.header, ["記録", `記録ID ${id} ・ 第${state.version}版`], ...extra];
  // The version and digest of the text this screen copied, and who copied it: the mark names exactly that copy, and only
  // the operator who copied it may set it.
  let copied = null, shown = null, generation = 0;
  const copiedByNow = () => copied && copied.actor === hc.actor;

  const draw = (state, {focus = false} = {}) => {
    shown = state;
    status.replaceChildren();
    const writable = canWriteNonclinical();
    actions.controls.replaceChildren(...(writable ? [copy] : []));
    const current = state.mark && !state.changed;
    if (!state.mark) status.append(el("p", "まだ薬歴へ写した印はありません。", "hc-quiet"));
    else {
      status.append(el("p", chartCopyMarkText(state.mark), "hc-quiet"));
      if (state.corrected) status.append(el("p", CHART_COPY_CORRECTED, "hc-caution"));
      else if (state.text_changed) status.append(el("p", CHART_COPY_RENAMED, "hc-caution"));
      if (writable) actions.controls.append(reverse(state.mark));
    }
    const copiedNow = copiedByNow() && copied.version === state.version && copied.digest === state.digest;
    if (!writable) status.append(el("p", "閲覧のみのため、薬歴への転記や印の変更はできません。", "hc-quiet"));
    else if (!current && copiedNow) actions.controls.append(mark);
    else if (!current) status.append(el("p", "写して薬歴に貼り付けた後に、写したことを記録できます。", "hc-quiet"));
    if (focus) status.focus();
  };
  const load = async options => {
    const started = ++generation;
    status.replaceChildren(el("p", "読み込んでいます…", "hc-quiet"));
    try {
      const state = await read();
      if (!box.isConnected || started !== generation) return;
      if (!chartCopyCurrent(state, record)) {
        status.replaceChildren(el("p", CHART_COPY_STALE, "state-note"));
        actions.controls.replaceChildren(el("button", "画面を更新する", "text-button", {type: "button",
          onclick: () => refreshAfterWrite(reload, false)}));
        return;
      }
      draw(state, options);
    } catch (error) {
      if (box.isConnected && started === generation) status.replaceChildren(readProblem("薬歴へ写した記録を読み込めませんでした。", error, load));
    }
  };

  const copy = el("button", "要点を薬歴へ写す", "button", {type: "button"});
  copy.onclick = () => {
    area.replaceChildren();
    const started = generation, allowed = patientWriteGuard(record.patient_id);
    const guard = () => started === generation && box.isConnected && allowed();
    return actions.submit(async () => {
      const state = await read();
      if (!chartCopyCurrent(state, record)) return {stale: true, notice: CHART_COPY_STALE};
      return {op: "pharmacy/chart-copy.text", body: {id, expected_version: state.version, expected_digest: state.digest},
        review: {title: "患者名を含めて薬歴へ写しますか？", fields: facts(state, ["写す内容", "記入のある欄すべて（空欄は写しません）"]),
          controls: [chartCopyReview(state)], accept: "患者名を含めて写す",
          description: "見出しの患者名・訪問日・担当と、記入のある欄を欄の名前つきで端末のクリップボードに写します。" +
            "貼り付け先の薬歴を確認してください。出力したことは記録に残ります。"},
        progress: "出力を記録しています…", staleNotice: "確認中に記録が変わりました。出力を止めました。画面を更新して最新の記録を確認してください。",
        verify: data => data?.record?.record_id === id && data.record.version === state.version &&
          data.record.digest === state.digest && typeof data.record.text === "string",
        onResult: async ({record: answer}) => {
          // The mark is the pharmacist's own step; copying offers it and never sets it.
          const marked = state.mark && !state.changed && state.mark.digest === answer.digest;
          await copyOrSelect(answer.text, {area, current: guard, message: actions.message, label: "薬歴へ写す内容（患者名を含む）",
            done: "患者名を含む内容を写しました。" + (marked ? "この内容は薬歴へ写したことを記録済みです。" :
              "薬歴に貼り付けたら「薬歴へ写したことを記録」を押してください。"),
            fallback: "クリップボードに入れられませんでした。枠の文字を選択してコピーしてください。出力は記録済みです。",
            onClose: () => copy.focus()});
          if (!guard()) return;
          copied = {version: answer.version, digest: answer.digest, actor: hc.actor};
          draw(state);
          // The controls were drawn again: the focus goes to the next step, unless the text waits to be selected.
          if (area.querySelector("textarea")) return;
          if (!marked && mark.isConnected) mark.focus();
          else copy.focus();
        }};
    }, {guard});
  };

  const mark = el("button", "薬歴へ写したことを記録", "button", {type: "button"});
  mark.onclick = () => {
    if (!copiedByNow() || !shown) return;
    const sent = copied, guard = patientWriteGuard(record.patient_id);
    return actions.submit({op: "pharmacy/chart-copy.mark", body: {id, expected_version: sent.version, expected_digest: sent.digest},
      review: {title: "薬歴へ写したことを記録しますか？", fields: facts(shown, ["写した版", `第${sent.version}版`]),
        description: "貼り付けた薬歴を確かめてから記録してください。写した後に内容が変わっていれば記録せず、写し直しを求めます。" +
          "誤って記録したときは打ち消せます。", accept: "写したことを記録"},
      progress: "記録しています…", staleNotice: CHART_COPY_RECOPY,
      verify: data => data?.record?.record_id === id && data.record.record_version === sent.version &&
        data.record.digest === sent.digest,
      onResult: () => {
        showNotice("薬歴へ写したことを記録しました。", "done");
        return load({focus: true});
      }}, {guard});
  };

  const reverse = held => {
    const button = el("button", "印を打ち消す", "text-button", {type: "button"});
    button.onclick = () => actions.submit({op: "pharmacy/chart-copy.reverse", body: {id: held.copy_id},
      review: {title: "「薬歴へ写した」の印を打ち消しますか？", fields: facts(shown, ["印", chartCopyMarkText(held)]),
        description: "元の印は残り、打ち消したことが記録されます。前に付けた印があれば、その印が今の印に戻ります。" +
          "薬歴の記載は変わりません。", accept: "印を打ち消す"},
      progress: "記録しています…", verify: data => data?.record?.reverses === held.copy_id,
      onResult: () => {
        showNotice("「薬歴へ写した」の印を打ち消しました。", "done");
        return load({focus: true});
      }}, {guard: patientWriteGuard(record.patient_id)});
    return button;
  };

  // Another operator: what the previous one copied, the text left to select by hand and the mark offered for it are
  // dropped, and the state is read again for the new operator.
  box.refreshActor = () => {
    copied = null;
    actions.controls.replaceChildren();
    area.replaceChildren();
    actions.message.textContent = "";
    load();
  };
  load();
  return box;
}
