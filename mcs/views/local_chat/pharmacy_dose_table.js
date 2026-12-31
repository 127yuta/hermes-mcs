"use strict";

// Editor, review and history share the same projection and navigation checks.
function rxDrawDoseView(body, rx, view, jump, context) {
  body.replaceChildren();
  const model = rxDoseProjection(rx, {forDisplay: true});
  const activate = jump && ((ref, button) => {
    if (model.index.current() && canWriteNonclinical() && body.contains(button)) jump(ref, button, view);
  });
  if (model.missing) body.append(el("p", RX_MISSING_TARGET_NOTICE, "hc-caution"));
  if (rx.pending) body.append(el("p", "編集中の指示はまだ表示に反映されていません。", "hc-caution"));
  for (const mix of model.mixes) {
    if (!mix.change) continue;
    body.append(el("p", [rxMixLabel(mix.mix_no, rx.mixNumbers) + "　解除の確認が必要です。", mix.change,
      mix.ratio_text && "元の比率 " + mix.ratio_text].filter(Boolean).join("　"), "hc-caution"));
  }
  let shown;
  if (view === "prep") rxViewGroups(body, model, activate);
  else {
    const schedules = new Map(model.rows.map(row => [row, rxSchedulePeriods(row)]));
    rxViewScheduleDiff(body, model, activate, schedules, context);
    shown = rxViewTiming(body, model, activate, schedules);
    rxViewSchedule(body, model, activate, schedules);
  }
  if (model.instructions.length > (shown?.size || 0)) body.append(rxViewInstructions(model, activate, shown));
  if (!model.rows.length) body.append(el("p", "薬品名を入力すると、ここに表示します。", "hc-quiet"));
}

function rxViewButtons(choices, select) {
  const buttons = choices.map(([key, label]) => el("button", label, "text-button", {type: "button",
    "data-rx-view": key, onclick: () => select(key)}));
  const bar = el("div", null, "rx-view-switch", {role: "group", "aria-label": "処方内容の表示"}, ...buttons);
  bar.show = key => buttons.forEach((button, i) => button.setAttribute("aria-pressed", String(choices[i][0] === key)));
  return bar;
}

// A saved revision and the final check share one lazy read-only view.
function rxDoseTable(read, jump, context) {
  const body = el("div", null, "rx-dose-body");
  let view = "dose";
  function select(key) {
    view = key;
    bar.show(key);
    rxDrawDoseView(body, read(), key, jump, context);
  }
  let bar;
  const panel = el("details", null, "rx-dose-table", el("summary", "調剤別・服用時点の表"), body);
  panel.ontoggle = () => {
    if (!panel.open) {
      bar?.remove();
      bar = null;
      body.replaceChildren();
      return;
    }
    if (!bar) {
      bar = rxViewButtons([["prep", "調剤別"], ["dose", "服用・投与"]], select);
      panel.insertBefore(bar, body);
    }
    select(view);
  };
  return panel;
}
