"use strict";
// A patient's tags and care period (#645): the visit sheet's card, the marks shown during a visit, and the office's list.
// The server decides which tags each screen receives; a screen without tags never says that nothing applies.
const TAG_CATEGORIES = {safety: "安全", access: "入り方", contact: "連絡", other: "その他"};
const TAG_VISIBILITIES = {everywhere: "一覧・予定にも出す", visit_sheet_only: "訪問票だけに出す"};
const TAG_NAME_FIELD = ["name", "名前（必須・12字まで）"];

const validPatientTags = (data, patientId) => data?.patient_id === patientId && typeof data.revision === "string" &&
  Number.isSafeInteger(data.limit) && [data.tags, data.tag_ids, data.choices].every(Array.isArray);

// The whole set is saved at once against the revision that was read, so two people never mix their choices.
function patientTagEditor(patientId, saved, current) {
  const editor = el("div");
  const active = () => current() && editor.isConnected;
  // Reading again removes the control that was pressed. Focus moves to the new choices, or to the next retry.
  async function reload() {
    await load();
    if (active() && document.activeElement === document.body) editor.querySelector("input, button")?.focus();
  }
  async function load() {
    editor.replaceChildren(el("p", "タグを読み込んでいます…", "hc-quiet is-loading", {role: "status"}));
    const data = await api("hc/patient-tags", {patient: patientId}).catch(() => null);
    if (!active()) return;
    if (!validPatientTags(data, patientId)) {
      editor.replaceChildren(readProblem("タグを読み込めませんでした。", null, reload));
      return;
    }
    editor.replaceChildren(form(data));
  }
  function form(data) {
    const set = el("fieldset", null, "hc-field hc-checks", el("legend", `タグ（${data.limit}個まで）`));
    for (const tag of data.choices) {
      const box = el("input", null, "", {type: "checkbox", name: "tag", value: String(tag.tag_id)});
      box.setAttribute("data-draft-choice", "");
      box.checked = data.tag_ids.includes(tag.tag_id);
      const notes = [tag.visibility === "visit_sheet_only" && "訪問票だけ", !tag.active && "無効"].filter(Boolean);
      set.append(el("label", null, "", box, el("span", tag.name + (notes.length ? `（${notes.join("・")}）` : ""))));
    }
    const message = el("p", null, "state-note", {role: "status", tabIndex: -1});
    const save = el("button", "保存", "button button-primary", {type: "submit"});
    const node = el("form", null, "hc-form", set, save, message), reset = guardForm(node, "タグ");
    bindEditorDraft(node, ["patientTags", patientId, data.revision]);
    const tell = text => {delete message.dataset.tone; message.textContent = text; message.focus();};
    node.onsubmit = async event => {
      event.preventDefault();
      if (save.disabled) return;
      const chosen = [...set.querySelectorAll("input")].filter(box => box.checked).map(box => Number(box.value));
      if (chosen.length > data.limit) return tell(`タグは${data.limit}個までです。`);
      save.disabled = true; set.inert = true;
      node.setAttribute("aria-busy", "true");
      message.dataset.tone = "draft";
      message.textContent = "保存しています…";
      let record;
      try {
        ({record} = await hcPost("patient-tags.save", {patient: patientId, tag_ids: chosen, expected_revision: data.revision},
          {verify: result => validPatientTags(result.record, patientId)}));
      } catch (error) {
        node.removeAttribute("aria-busy");
        tell(error.message);
        // The choices may be out of date or already stored. Only a fresh read can be saved again.
        if (["version_conflict", "outcome_unknown"].includes(error.code)) {
          message.append(el("button", "タグを更新する", "text-button",
            {type: "button", onclick: () => leaveEditors(node, reload, {reloading: true}).catch(fail)}));
        } else {save.disabled = false; set.inert = false;}
        return;
      }
      node.removeAttribute("aria-busy");
      reset();
      if (active()) saved(record);
    };
    return node;
  }
  void load();
  return editor;
}

// The first visit stands in for a start date nobody entered. It is labelled so and never written to the register.
function carePeriod(patient) {
  if (carePeriodNeedsReview(patient)) {
    return [["開始日", "要確認（初回の訪問日が終了日より後です）"],
      ["初回の訪問日", longDay(patient.first_visit_on)], ["終了日", longDay(patient.care_ended_on)]];
  }
  const start = patient.care_started_on ? longDay(patient.care_started_on) :
    patient.first_visit_on ? `${longDay(patient.first_visit_on)}（初回の訪問日）` : null;
  return [["開始日", start], ["終了日", patient.care_ended_on && longDay(patient.care_ended_on)]].filter(([, value]) => value);
}
function patientTagCard(patient, current) {
  if (!Array.isArray(patient.tags)) return null;
  const marks = el("div", null, "patient-tag-marks");
  const draw = tags => marks.replaceChildren(tagChips(tags) || chip("タグ未登録", "muted"));
  draw(patient.tags);
  const period = carePeriod(patient);
  const edit = adder("タグを変更", () => patientTagEditor(patient.patient_id, record => {
    patient.tags = record.tags;
    draw(record.tags);
    const held = document.activeElement === document.body || edit.area.contains(document.activeElement);
    edit.close();
    if (held) edit.button.focus();
    // The list beside the sheet carries tags too.
    void loadHcPatients().catch(fail);
  }, current));
  restrictToActor(edit.button, canWriteNonclinical);
  return card("タグと利用期間", [marks, ...(period.length ? [kv(period)] : []), edit.area], {actions: [edit.button]});
}

// Read when the visit opens: the day's rows never carry the tags limited to the visit sheet.
function visitTagLine(visit, current) {
  const line = el("div", null, "visit-run-tags");
  const read = async () => {
    const data = await api("hc/patient-tags", {patient: visit.patient_id}).catch(() => null);
    if (!current()) return;
    const known = validPatientTags(data, visit.patient_id), marks = known && tagChips(data.tags);
    line.replaceChildren(...(known ? marks ? [marks] : [] : [readProblem("タグを読み込めませんでした。", null, read)]));
  };
  void read();
  return line;
}

// The office's list. Everyone reads it; only an administrator adds, renames or stops a tag.
function officeTagCard(current, editable) {
  const body = el("div", null, "hc-section-body");
  const changers = new Map();
  let turn = 0;
  const add = editable ? sectionAdder("＋ タグを追加", saved => tagForm(null, saved), () => load()) : null;
  const box = card("患者のタグ", [
    el("p", "短い印です。患者ごとの事情は備考や注意事項に書いてください。", "hc-quiet"),
    ...(add ? [add.area] : []), body], {wide: true, actions: add ? [add.button] : []});

  function tagForm(tag, saved) {
    const spec = tag ? [TAG_NAME_FIELD, ["active", "新しく付けられる", "checkbox", true]] :
      [TAG_NAME_FIELD, ["category", "分類", "select", TAG_CATEGORIES],
        ["visibility", "出す範囲（追加後は変えられません）", "select", TAG_VISIBILITIES]];
    const form = recordForm("tag", spec, tag, saved, {defaults: {category: "other", visibility: "visit_sheet_only"}, onConflict: load});
    const name = form.querySelector('[name="name"]');
    name.maxLength = 12;
    form.focusEntry = () => name.focus();
    return form;
  }
  function tagRow(tag) {
    const item = el("li", null, "", el("span", null, "chips", chip(tag.name), tag.active ? null : chip("無効", "muted"),
      el("span", `${TAG_CATEGORIES[tag.category] || "その他"}・${TAG_VISIBILITIES[tag.visibility] || "出す範囲不明"}`, "hc-quiet")));
    if (!editable) return item;
    const edit = sectionAdder("変更", saved => tagForm(tag, saved), () => reloadFor(tag.tag_id, edit.area));
    edit.button.setAttribute("aria-label", `変更　${tag.name}`);
    changers.set(tag.tag_id, edit.button);
    item.append(edit.button, edit.area);
    return item;
  }
  // Reading again draws a changed row anew, with the button that opened its form (``area``). A failed read leaves the retry.
  async function reloadFor(tagId, area) {
    await load();
    const at = document.activeElement, opener = changers.get(tagId);
    if (at !== document.body && !area.contains(at)) return;
    (opener?.isConnected ? opener : body.querySelector("button"))?.focus();
  }
  async function load() {
    const seq = ++turn, data = await api("hc/tags").catch(() => null);
    if (seq !== turn || !current() || preserveEditors(body, load, "患者のタグ", !Array.isArray(data?.items))) return;
    if (!Array.isArray(data?.items)) {
      body.replaceChildren(readProblem("患者のタグを読み込めませんでした。", null, load));
      return;
    }
    body.replaceChildren(data.items.length ? el("ul", null, "staff-assignments-list", data.items.map(tagRow)) :
      el("p", "タグはまだありません。", "hc-quiet"));
  }

  void load();
  return box;
}
