"use strict";
let photoDialogSeq = 0;
const PHOTO_EXIF_TRANSFORM = {
  1: "", 2: "scaleX(-1)", 3: "rotate(180deg)", 4: "scaleY(-1)",
  5: "rotate(90deg) scaleY(-1)", 6: "rotate(90deg)",
  7: "rotate(90deg) scaleX(-1)", 8: "rotate(-90deg)",
};
// Only a signed-in writable site can serve the contents. Never fetch a photo until the user requests it.
function fileViewer(patient, row) {
  const url = workspaceRequest(`api/hc/file?id=${row.file_id}`);
  if (row.format === "pdf") return el("a", "PDFを別タブで開く", "button", {
    href: url, target: "_blank", rel: "noopener noreferrer", "aria-label": `「${row.title}」のPDFを別タブで開く`});
  const open = el("button", "写真を見る", "button", {type: "button", "aria-label": `「${row.title}」の写真を見る`});
  open.onclick = () => {
    const opener = document.activeElement || open;
    const seq = ++photoDialogSeq;
    const titleId = `photo-title-${seq}`, patientId = `photo-patient-${seq}`;
    const dialog = el("dialog", null, "patient-photo", {"aria-labelledby": titleId, "aria-describedby": patientId});
    let zoomed = false, rotation = 0;
    const orientation = row.orientation >= 1 && row.orientation <= 8 ? row.orientation : 1;
    const stage = el("div", null, "photo-stage"), status = el("p", "写真を読み込んでいます…", "", {role: "status"});
    const image = el("img", null, `photo-turn-${orientation}`, {alt: row.title, referrerPolicy: "no-referrer", hidden: true});
    const zoomBtn = el("button", "拡大", "button", {type: "button", disabled: true, "aria-pressed": "false", "aria-label": "写真の拡大・等倍を切り替え"});
    const rotateBtn = el("button", "90°回転", "button", {type: "button", disabled: true, "aria-label": "写真を時計回りに90度回転（現在0度）"});
    const close = el("button", "閉じる", "button", {type: "button", autofocus: true, onclick: () => dialog.close()});
    function applyTransform() {
      const parts = [];
      if (rotation) parts.push(`rotate(${rotation}deg)`);
      if (zoomed) parts.push("scale(2)");
      if (PHOTO_EXIF_TRANSFORM[orientation]) parts.push(PHOTO_EXIF_TRANSFORM[orientation]);
      if (image.style) image.style.transform = parts.join(" ");
      stage.classList.toggle("photo-zoomed", zoomed);
      if (stage.style) stage.style.overflow = zoomed ? "auto" : "";
      zoomBtn.textContent = zoomed ? "等倍に戻す" : "拡大";
      zoomBtn.setAttribute("aria-pressed", String(zoomed));
      rotateBtn.setAttribute("aria-label", `写真を時計回りに90度回転（現在${rotation}度）`);
    }
    zoomBtn.onclick = () => {zoomed = !zoomed; applyTransform();};
    rotateBtn.onclick = () => {rotation = (rotation + 90) % 360; applyTransform();};
    const controls = el("div", null, "photo-actions", rotateBtn, zoomBtn, close);
    dialog.append(el("div", null, "card-head", el("h2", row.title, "", {id: titleId}), controls),
      el("p", patientRef(patient)[1], "hc-quiet", {id: patientId}), stage);
    image.onload = () => {
      status.hidden = true; image.hidden = false;
      zoomBtn.disabled = false; rotateBtn.disabled = false;
      applyTransform();
    };
    image.onerror = () => {
      status.textContent = "写真を表示できませんでした。一度閉じて、最新の一覧と職員のログイン状態を確認してください。";
    };
    stage.append(status, image);
    dialog.onclose = () => {
      image.removeAttribute("src");
      dialog.remove();
      if (opener?.isConnected) opener.focus();
      else if (open.isConnected) open.focus();
    };
    dialog.onkeydown = event => {if (event.key === "Escape") event.stopPropagation();};
    document.body.append(dialog);
    dialog.showModal();
    image.src = url;
  };
  return open;
}

function fileProblems(file, form, rules) {
  const issues = [], input = name => form.querySelector(`[name="${name}"]`);
  const problem = (name, text) => issues.push({input: input(name), text});
  const kind = input("kind").value;
  if (!file?.size) problem("content", "空でないファイルを1つ選んでください。");
  else if (file.size > rules.max_bytes) problem("content", `${fileSize(rules.max_bytes)} 以下のファイルを選んでください。`);
  else if (file.type && !Object.values(rules.types).includes(file.type)) problem("content", "JPEG・PNG・PDFのいずれかを選んでください。");
  if (!Object.hasOwn(rules.kinds, kind)) problem("kind", "区分を選んでください。");
  else if ((file?.type === rules.types.pdf || /\.pdf$/i.test(file?.name || "")) && kind !== "document") {
    problem("kind", "PDFを登録するときは、区分で「書類」を選んでください。");
  }
  if (!input("title").value.trim()) problem("title", "題名を入力してください。");
  if (input("taken_on").validity?.badInput) problem("taken_on", "日付を最後まで入力するか、空欄にしてください。");
  return issues;
}

function fileForm(patient, rules, reload, documentTitle = "", replaces = null) {
  const form = el("form", null, "hc-form file-form", {noValidate: true});
  const actions = recordActions("写真・書類を登録", reload), problems = formProblems(form);
  const source = field(["content", "ファイル（必須）", "file"], "", "attachment"), picker = source.querySelector("input");
  picker.accept = Object.values(rules.types).join(",");
  const kinds = field(["kind", "区分（必須）", "select", {"": "選択してください", ...rules.kinds}], "", "attachment");
  const title = field(["title", "題名（必須）"], "", "attachment"), day = field(["taken_on", "撮影日・作成日", "date"], "", "attachment");
  const kind = kinds.querySelector("select"), titleInput = title.querySelector("input"), taken = day.querySelector("input");
  titleInput.maxLength = 100;
  if (documentTitle) {
    kind.value = "document"; kind.disabled = true;
    titleInput.value = documentTitle;
  }
  const replacingNote = replaces ?
    el("p", `「${replaces.title}」（番号${replaces.file_id}）の新しい版として登録します。もとの登録は残ります。`, "hc-quiet") : null;
  if (replaces) form.append(el("input", null, "", {type: "hidden", name: "replaces", value: String(replaces.file_id)}));
  const info = el("p", "", "hc-quiet", {role: "status"});
  picker.onchange = () => {
    const file = picker.files[0];
    info.textContent = file ? `${file.name}（${fileSize(file.size)}）` : "";
    if (file?.type === rules.types.pdf && !kind.value) kind.value = "document";
  };
  actions.controls.append(el("p", patientRef(patient)[1], "sheet-subject"), problems.summary,
    el("p", `JPEG・PNG・PDFを1件ずつ登録できます。上限は1件 ${fileSize(rules.max_bytes)} です。`, "hc-quiet"),
    ...(replacingNote ? [replacingNote] : []),
    source, info, kinds, title, day, el("button", "登録内容を確認", "button button-primary", {type: "submit"}));
  form.append(actions.box);
  const clearDraft = guardForm(form, "写真・書類の登録");
  bindEditorDraft(form, ["fileMetadata", patient.patient_id, patient.version, documentTitle]);
  form.onsubmit = event => {
    event.preventDefault();
    const file = picker.files[0];
    if (problems.show(fileProblems(file, form, rules))) return;
    const meta = {patient_id: patient.patient_id, kind: kind.value, title: titleInput.value.trim(), taken_on: taken.value};
    if (replaces) meta.replaces = replaces.file_id;
    const description = meta.kind === "document" ? "書類の内容と登録先を確かめてください。PDF内の作成者などの情報は残ります。" :
      "住所や写り込みを確認してください。撮影した写真は端末に残ることがあります。";
    actions.submit({op: "file.upload", clearDraft, saved: "写真・書類を登録しました。",
      body: () => new Blob([JSON.stringify(meta), "\n", file], {type: "application/octet-stream"}),
      review: {title: "写真・書類を登録", description, accept: "登録する",
        fields: [patientRef(patient), ["区分", rules.kinds[meta.kind]], ["題名", meta.title],
          ...(replaces ? [["旧版", `「${replaces.title}」（番号${replaces.file_id}）`]] : []),
          ["ファイル", `${file.name}（${fileSize(file.size)}）`], ["日付", meta.taken_on || "指定なし"]]}});
  };
  return form;
}

const fileSession = () => Boolean(hc.enabled && hc.resident && hc.user);
const canOpenPatientFiles = () => fileSession() && canRecordAction("core.file", "active", "file.view");
const canUploadPatientFiles = () => fileSession() && canRecordAction("core.file", "new", "file.upload");
const sharedPdfNotice = rows => isSharedPC() && rows?.some(row => row.format === "pdf") ?
  "交代前にPDFのタブを閉じてください。「職員切替」では閉じません。" : "";

function filesCard(patient, rows, rules, current) {
  const canOpen = canOpenPatientFiles();
  const body = el("div", null, "file-list"), note = el("p", "", "hc-quiet");
  let generation = 0;
  let latestRows = rows;
  const filesRows = () => latestRows;
  const reload = async () => {
    const turn = ++generation;
    const data = await api("hc/files", {patient: patient.patient_id}).catch(() => null);
    if (!current() || generation !== turn || !body.isConnected) return false;
    draw(data?.items);
    const title = body.closest(".card").querySelector("h3");
    if (!add || !hasEditors(add.area)) {title.tabIndex = -1; title.focus();}
    return Array.isArray(data?.items);
  };
  let replacing = null;
  const makeForm = saved => {
    const target = replacing;
    replacing = null;
    return fileForm(patient, rules, saved, "", target);
  };
  const add = canUploadPatientFiles() && rules ? sectionAdder("写真・書類を登録", makeForm, reload) : null;
  function item(row) {
    const actions = recordActions("写真・書類の操作", reload);
    const category = rules?.kinds[row.kind] || row.kind;
    const details = [category, row.taken_on, row.format.toUpperCase(), fileSize(row.size)].filter(Boolean).join(" · ");
    if (canOpen && row.withdrawn_at == null) actions.controls.append(fileViewer(patient, row));
    const withdraw = el("button", "取り下げる", "text-button", {type: "button", "aria-label": `「${row.title}」を取り下げる`});
    withdraw.onclick = () => actions.submit({op: "file.withdraw", body: {id: row.file_id}, saved: "写真・書類を取り下げました。",
      review: {title: "写真・書類を取り下げる", fields: [patientRef(patient), ["題名", row.title], ["内容", details],
        ["登録日時", fmt(row.added_at)], ["登録番号", String(row.file_id)]],
        description: "一覧から外れ、ファイルは開けなくなります。登録と取り下げの記録は残ります。", accept: "取り下げる"}});
    if (row.withdrawn_at == null && canRecordAction("core.file", "active", "file.withdraw")) actions.controls.append(withdraw);
    if (row.withdrawn_at == null && add && canUploadPatientFiles()) {
      const replace = el("button", "新しい版で置き換え", "text-button", {type: "button", "aria-label": `「${row.title}」を新しい版で置き換え`});
      replace.onclick = () => {
        replacing = {file_id: row.file_id, title: row.title};
        add.close();
        add.area.reveal();
        add.area.firstChild?.focusEntry?.();
      };
      actions.controls.append(replace);
    }
    const linkage = [];
    if (row.replaces != null) linkage.push(`番号 ${row.replaces} の新しい版`);
    const superseded = (filesRows() || []).find(other => other.replaces === row.file_id);
    if (superseded) linkage.push(`番号 ${superseded.file_id} に置き換え済み`);
    return el("li", null, "file-row", {"data-file-id": row.file_id}, el("div", null, "", el("h4", row.title),
      el("p", details, "hc-quiet"), el("p", `登録 ${fmt(row.added_at)} · 番号 ${row.file_id}`, "hc-quiet"),
      ...(linkage.length ? [el("p", linkage.join(" · "), "hc-quiet")] : [])), actions.box);
  }
  function draw(items) {
    latestRows = items;
    const known = Array.isArray(items);
    if (add) {
      add.button.disabled = !known || items.length >= rules.limit;
      // Even when the first read-back failed, keep the form’s read-back action reachable.
      add.area.inert = add.button.disabled && !add.area.querySelector(".record-result button");
    }
    const count = known && rules ? `${items.length}件登録済み（上限${rules.limit}件）` : "";
    const message = canOpen ? "ファイルを開くと閲覧記録が残ります。" : fileSession() ? "ファイルの閲覧は利用できません。" :
      "ファイルを開いたり登録したりするには、職員認証付きのまちそいが必要です。";
    note.replaceChildren(...(count ? [el("span", count, "file-count")] : []), el("span", message));
    const notice = canOpen && known && sharedPdfNotice(items);
    if (notice) note.append(el("span", notice));
    if (!known) body.replaceChildren(readProblem("写真・書類の一覧を読み込めませんでした。", null, reload));
    else if (items.length) body.replaceChildren(el("ul", null, "", items.map(item)));
    else body.replaceChildren(...(count ? [] : [el("p", "登録はありません。", "hc-quiet")]));
  }
  draw(rows);
  return card("写真・書類", [note, ...(add ? [add.area] : []), body], {wide: true, actions: add ? [add.button] : []});
}
