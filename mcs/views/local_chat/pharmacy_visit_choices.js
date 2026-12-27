"use strict";
// Codes are stored by field. Neither the tap order nor the order of keys in a read changes the selection.
function pharmacyChoiceSignature(choices) {
  return JSON.stringify(Object.keys(choices).sort().map(key => [key, [...choices[key]].sort()]));
}
// Codes describe taps only. Never infer them from a clinician's prose or copy that prose from another visit.
function pharmacyChoiceField(key, title, input, data, choices) {
  const options = data.fields[key];
  // With two matching paragraphs there is no way to identify the line added by the button.
  const uniqueLine = (lines, label) => {
    const index = lines.indexOf(label);
    return index === lines.lastIndexOf(label) ? index : -1;
  };
  const initial = input.value.split("\n");
  const selected = new Set((data.choices[key] || []).filter(code =>
    options.some(item => item.code === code && uniqueLine(initial, item.label) >= 0)));
  const conflicts = data.conflicts?.[key] || [];
  // Keep previously saved prose intact, but don't select contradictory labels from an older editor.
  for (const code of conflicts.filter(pair => pair.every(code => selected.has(code))).flat()) selected.delete(code);
  const buttons = new Map();
  const message = el("div", null, "hc-quiet", {role: "status"});
  const group = el("div", null, "check-presets visit-choices", {role: "group", "aria-label": title});
  const sync = () => {
    for (const [code, button] of buttons) button.setAttribute("aria-pressed", String(selected.has(code)));
    if (selected.size) choices[key] = [...selected];
    else delete choices[key];
  };
  let edit, choiceEvent;
  const apply = (next, notice = "") => {
    // Only remove an intact selected line. Edits, including additions to that line, belong to the writer.
    const remove = options.filter(item => selected.has(item.code) && !next.has(item.code));
    const lines = input.value ? input.value.split("\n") : [];
    // An identical hand-written line must never become removable by toggling a choice.
    if (options.some(item => next.has(item.code) && !selected.has(item.code) && lines.includes(item.label))) {
      message.textContent = "同じ文が入力済みのため、選択は変更していません。";
      return;
    }
    for (const item of remove) {
      const index = uniqueLine(lines, item.label);
      if (index >= 0) lines.splice(index, 1);
    }
    for (const item of options) if (next.has(item.code) && !lines.includes(item.label)) lines.push(item.label);
    const text = lines.join("\n");
    if (text.length > input.maxLength) {
      message.textContent = `${input.maxLength}字を超えるため、追加できません。文を短くしてください。`;
      return;
    }
    selected.clear();
    for (const code of next) selected.add(code);
    input.value = text;
    choiceEvent = new Event("input", {bubbles: true});
    input.dispatchEvent(choiceEvent);
    choiceEvent = null;
    message.textContent = notice;
  };
  // A replacement can contain the very same line. Only retain codes for lines outside the edit
  // whose prefix or suffix is still intact. Without a known range the prose belongs to the writer.
  input.addEventListener("beforeinput", event => {
    edit = selected.size && !event.inputType?.startsWith("history") ?
      {text: input.value, start: input.selectionStart, end: input.selectionEnd} : null;
  });
  const untouched = (before, label) => {
    if (!before) return false;
    const start = `\n${before.text}\n`.indexOf(`\n${label}\n`);
    const end = start + label.length;
    // Include the boundary: "label + note" followed by a new "label" is a different line.
    return start >= 0 && ((end <= before.start && (input.value + "\n").startsWith(before.text.slice(0, end) + "\n")) ||
      (start >= before.end && ("\n" + input.value).endsWith("\n" + before.text.slice(start))));
  };
  input.addEventListener("input", event => {
    const before = edit;
    edit = null;
    const lines = input.value.split("\n");
    message.textContent = "";
    for (const item of options) {
      if (!selected.has(item.code) || event === choiceEvent) continue;
      const unique = uniqueLine(lines, item.label) >= 0;
      if (unique && untouched(before, item.label)) continue;
      selected.delete(item.code);
      if (lines.includes(item.label)) message.textContent = unique ? "入力した文を残して選択を外しました。" :
        "同じ文が複数あるため、文を残して選択を外しました。";
    }
    sync();
  });
  for (const {code, label} of options) {
    const button = el("button", label, "button", {type: "button"});
    button.onclick = () => {
      const next = new Set(selected);
      if (!next.delete(code)) {
        if (data.single.includes(key)) next.clear();
        for (const pair of conflicts) if (pair.includes(code)) for (const other of pair) next.delete(other);
        next.add(code);
      }
      apply(next);
    };
    buttons.set(code, button);
    group.append(button);
  }
  const previous = data.previous;
  const prior = previous?.choices[key]?.filter(code => buttons.has(code));
  if (["adherence", "storage", "support"].includes(key) && prior?.length)
    group.append(el("button", "前回と同じ", "button", {type: "button",
      onclick: () => apply(new Set(prior), `前回（${previous.visit_date}）の選択を入れました。`)}));
  sync();
  return el("div", null, "visit-choice-field", group, message);
}
