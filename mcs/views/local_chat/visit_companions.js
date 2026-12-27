"use strict";
// Staff who go along on a visit: the picker of the visit form and the wording the schedule and the history share.
const COMPANION_BUSY = "この職員は、この訪問に同行しています。ほかの職員を選ぶか、患者の「訪問」で先に同行から外してください。";
const COMPANION_SAME = "訪問する職員と同じ人です。同行から外すか、「訪問する職員」を変えてください。";
const companionIds = visit => (visit?.companions || []).map(entry => entry.staff_id);
// Whether one person's list holds the visit: their own, or one they go along on. "none" is a visit without its own staff member.
const visitIncludes = (visit, key) => (visit.staff_id ?? "none") === key || companionIds(visit).includes(key);
function companionText(visit) {
  const names = (visit?.companions || []).map(({staff_id: id, name}) =>
    hc.staff.some(person => person.staff_id === id) ? staffLabel(id) : name || staffLabel(id));
  return names.length ? "同行 " + names.join("・") : "";
}
function validCompanions(visit) {
  const list = visit.companions;
  return list === undefined || Array.isArray(list) && companionIds(visit).every(id => Number.isSafeInteger(id) && id > 0) &&
    new Set([visit.staff_id, ...companionIds(visit)]).size === list.length + 1;
}
// The time grid has a column per person. The visit stays one record: only its place in the companions' columns is added here.
function visitGridRows(shown, separate, who) {
  const all = who === "all";
  return [...separate.filter(visit => all || (visit.staff_id ?? "none") === who),
    ...shown.flatMap(visit => (visit.companions || []).filter(entry => all || entry.staff_id === who)
      .map(entry => ({...visit, staff_id: entry.staff_id, staff_name: entry.name, joined: true})))];
}

// An editor beside the visit form's own fields (``additions`` of recordForm). A visit without companions sends no such field.
// Once anyone was chosen it is always sent: a form that stays open after a save must be able to remove them again.
function visitCompanionEditor(record) {
  const held = record?.companions || [];
  const node = field(["companions", "同行する職員", "attendees"], companionIds(record), "visit");
  const boxes = [...node.querySelectorAll("input")];
  for (const box of boxes) box.setAttribute("data-draft-choice", "");
  const chosen = () => boxes.filter(box => box.checked).map(box => Number(box.value));
  const same = main => boxes.find(box => box.checked && Number(box.value) === main);
  const issue = main => {
    const box = same(main);
    return box ? [{input: box, text: COMPANION_SAME}] : [];
  };
  let staff = null, send = Boolean(held.length);
  return {node,
    place(form) {
      staff = form.querySelector('[name="staff_id"]');
      staff.closest(".hc-field").after(node);
      // The person who makes the visit is not offered, unless already chosen: then the form says which to change.
      const sync = () => {
        for (const box of boxes) {
          box.closest("label").hidden = !box.checked && box.value === staff.value;
          if (box.getAttribute("aria-invalid")) box.dispatchEvent(new Event("input", {bubbles: true}));
        }
        node.hidden = boxes.every(box => box.closest("label").hidden);
      };
      staff.addEventListener("change", sync);
      staff.setAttribute("data-draft-change", "");
      sync();
    },
    collect(form, values) {
      const ids = chosen(), kept = held.filter(entry => ids.includes(entry.staff_id));
      const added = ids.filter(id => !kept.some(entry => entry.staff_id === id));
      send ||= Boolean(ids.length);
      if (send) {
        values.companions = [...kept.map(({staff_id, role}) => ({staff_id, role})), ...added.map(id => ({staff_id: id, role: ""}))];
      }
      return issue(values.staff_id);
    },
    problems(error) {
      if (!error.fields?.includes("companions")) return [];
      const problem = issue(Number(staff.value));
      const input = boxes.find(box => box.checked) || boxes[0];
      return problem.length || !input ? problem : [{input, text: "同行する職員が現在も選べるか確かめてください。"}];
    }};
}
