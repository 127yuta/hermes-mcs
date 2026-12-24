"use strict";

// ---------- 確定した訪問記録を薬歴へ写す（#1418・#1417） ----------
// The text arrives only with its output record, and the screen never keeps it. The "copied to the chart" mark is
// set only when the pharmacist presses for it (owner decision 2026-12-24, 20-7); copying alone never marks.

// The digest covers the whole text, names and the visit day included, so the wording says only that the content changed.
const CHART_COPY_CHANGED = "薬歴へ写した後に内容が変わりました。今の内容を写し直してください。";
const CHART_COPY_STALE = "記録が変わりました。最新の記録を読み直してから写してください。";

function chartCopyMarkText(mark) {
  const by = hc.staff.find(person => person.staff_id === mark.actor_staff_id);
  return [`第${mark.record_version}版を薬歴へ写した`, postTime(mark.created_at),
    by ? staffRef(by)[1] : "職員ID " + mark.actor_staff_id].join(" ・ ");
}
// The read answers for this record of this patient, confirmed, at the version on the screen.
function chartCopyCurrent(state, record) {
  return state?.record_id === record.record_id && state.patient_id === record.patient_id &&
    state.version === record.version && state.status === "confirmed" && typeof state.digest === "string" && !!state.digest;
}

function pharmacyChartCopy(record, reload) {
  const id = record.record_id;
  const status = el("div", null, "chart-copy-state", {role: "status"});
  const area = el("div", null, "chart-copy-output");
  const actions = recordActions("薬歴へ写す", reload);
  const box = el("section", null, "chart-copy", {"aria-label": "薬歴へ写す"},
    el("h4", "薬歴へ写す"), status, actions.box, area);
  const fields = (...extra) => [...recordOverview(record.patient_id, record, record), ...extra];
  const read = async () => (await api("hc/pharmacy/chart-copy", {id})).record;

  const draw = state => {
    status.replaceChildren();
    actions.controls.replaceChildren(copy);
    if (!state.mark) status.append(el("p", "まだ薬歴へ写した印はありません。", "hc-quiet"));
    else {
      status.append(el("p", chartCopyMarkText(state.mark), "hc-quiet"));
      if (state.changed) status.append(el("p", CHART_COPY_CHANGED, "hc-caution"));
      actions.controls.append(reverse(state.mark));
    }
    if (!state.mark || state.changed) actions.controls.append(mark);
  };
  const load = async () => {
    status.replaceChildren(el("p", "読み込んでいます…", "hc-quiet"));
    try {
      const state = await read();
      if (!box.isConnected) return;
      if (!chartCopyCurrent(state, record)) {
        status.replaceChildren(el("p", CHART_COPY_STALE, "state-note"));
        actions.controls.replaceChildren(el("button", "画面を読み直す", "text-button", {type: "button",
          onclick: () => refreshAfterWrite(reload, false)}));
        return;
      }
      draw(state);
    } catch (error) {
      if (box.isConnected) status.replaceChildren(readProblem("薬歴へ写した記録を読み込めませんでした。", error, load));
    }
  };
  // Each operation reads the record again, so the review and the request name the version and text now held.
  const checked = make => actions.submit(async () => {
    const state = await read();
    if (!chartCopyCurrent(state, record)) return {stale: true, notice: CHART_COPY_STALE};
    return make(state);
  });
  const answers = state => data => data?.record?.record_id === id && data.record.version === state.version &&
    data.record.digest === state.digest;

  const copy = el("button", "要点を薬歴へ写す", "button", {type: "button"});
  copy.onclick = () => {
    area.replaceChildren();
    return checked(state => ({op: "pharmacy/chart-copy.text",
      body: {id, expected_version: state.version, expected_digest: state.digest},
      review: {title: "患者名を含めて薬歴へ写しますか？", fields: fields(["写す内容", "記入のある欄すべて（空欄は写しません）"]),
        controls: [pharmacyRecordContents(record)], accept: "患者名を含めて写す",
        description: "患者名・訪問日・薬剤師と、記入のある欄を欄の名前つきで端末のクリップボードに写します。" +
          "貼り付け先の薬歴を確認してください。出力したことは記録に残ります。"},
      progress: "出力を記録しています…", staleNotice: "確認中に記録が変わりました。出力を止めました。最新の記録を読み直してください。",
      verify: data => answers(state)(data) && typeof data.record.text === "string",
      onResult: async ({record: copied}) => {
        // The mark is the pharmacist's own step; copying points to it and never sets it.
        const marked = state.mark && !state.changed;
        await copyOrSelect(copied.text, {area, message: actions.message, label: "薬歴へ写す内容（患者名を含む）",
          done: "患者名を含む内容を写しました。" + (marked ? "この内容は薬歴へ写したことを記録済みです。" :
            "薬歴に貼り付けたら「薬歴へ写したことを記録」を押してください。"),
          fallback: "クリップボードに入れられませんでした。枠の文字を選択してコピーしてください。出力は記録済みです。",
          onClose: () => copy.focus()});
      }}));
  };

  const mark = el("button", "薬歴へ写したことを記録", "button", {type: "button"});
  mark.onclick = () => checked(state => ({op: "pharmacy/chart-copy.mark",
    body: {id, expected_version: state.version, expected_digest: state.digest},
    review: {title: "薬歴へ写したことを記録しますか？", fields: fields(["写した版", `第${state.version}版`]),
      description: "貼り付けた薬歴を確かめてから記録してください。誤って記録したときは打ち消せます。", accept: "写したことを記録"},
    progress: "記録しています…", verify: data => data?.record?.record_id === id && data.record.record_version === state.version &&
      data.record.digest === state.digest,
    onResult: () => {
      showNotice("薬歴へ写したことを記録しました。", "done");
      return load();
    }}));

  const reverse = held => {
    const button = el("button", "印を打ち消す", "text-button", {type: "button"});
    button.onclick = () => actions.submit({op: "pharmacy/chart-copy.reverse", body: {id: held.copy_id},
      review: {title: "「薬歴へ写した」の印を打ち消しますか？", fields: fields(["印", chartCopyMarkText(held)]),
        description: "元の印は残り、打ち消したことが記録されます。薬歴の記載は変わりません。", accept: "印を打ち消す"},
      progress: "記録しています…", verify: data => data?.record?.reverses === held.copy_id,
      onResult: () => {
        showNotice("「薬歴へ写した」の印を打ち消しました。", "done");
        return load();
      }});
    return button;
  };

  load();
  return box;
}
