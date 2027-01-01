"use strict";
// A search belongs to the visible sheet. Only an explicit submit starts reads.
// The global search and this sheet share the private query header, highlighting and dialog controls.
function patientEvidenceSearch(patient, current, signal) {
  const open = el("button", null, "text-button", {type: "button"}, icon("search"), "この患者の記録を検索");
  open.onclick = () => {
    if (!current() || !open.isConnected || document.querySelector("dialog[open]")) return;
    const dialog = el("dialog", null, "care-search-dialog", {"aria-label": "この患者の記録を検索"});
    const close = () => {if (dialog.open) dialog.close();};
    const search = patientEvidenceSection(patient, () => dialog.open && current(), close);
    dialog.append(search.box);
    // Keep the search form and its events outside the editor's validation and draft capture.
    (open.closest("form") || open).parentElement.append(dialog);
    dialog.showModal();
    const viewport = fitReviewViewport(dialog);
    const hide = () => {if (document.hidden) close();};
    const dispose = () => {
      search.cancel();
      viewport?.abort();
      document.removeEventListener("visibilitychange", hide);
      window.removeEventListener("pagehide", close);
      signal?.removeEventListener("abort", dispose);
      dialog.remove();
      if (current() && open.isConnected) open.focus({preventScroll: true});
    };
    dialog.onclose = dispose;
    dialog.oncancel = event => {
      if (search.back()) event.preventDefault();
    };
    document.addEventListener("visibilitychange", hide);
    window.addEventListener("pagehide", close);
    signal?.addEventListener("abort", dispose, {once: true});
    search.input.focus({preventScroll: true});
  };
  return open;
}

function patientEvidenceSection(patient, current, close) {
  const id = patient.patient_id, permitted = careScopeGuard();
  const activeModules = hc.enabledModules();
  const sources = {};
  for (const mod of activeModules) {
    if (mod.evidenceSources) Object.assign(sources, mod.evidenceSources);
  }
  // The registry's declarations are authoritative; module scripts may still supply them in synthetic/test pages.
  Object.assign(sources, hc.meta?.evidence_sources || {});
  sources.chat = "MCS投稿";
  const providers = activeModules.filter(mod => mod.evidenceSources || mod.evidenceSearch);
  const searchSpec = providers.length === 1 && providers[0].evidenceSearch || {};
  const input = el("input", null, "search-input", {type: "search", placeholder: searchSpec.placeholder || "検索語を入力",
    "aria-label": "記録の検索語", maxLength: 500, autocomplete: "off", spellcheck: false, enterKeyHint: "search"});
  const submit = el("button", "検索", "button button-primary", {type: "submit", disabled: true});
  const clear = el("button", null, "search-clear", {type: "button", hidden: true, "aria-label": "検索語を消す"}, icon("close"));
  const line = el("div", null, "search-line", el("div", null, "search-entry", icon("search"), input, clear), submit);
  const today = siteToday();
  const from = el("input", null, "", {type: "date", required: true, value: shiftDay(today, -89)});
  const to = el("input", null, "", {type: "date", required: true, value: today});
  const kind = el("select", null, "", new Option("すべて", "all"),
    ...Object.entries(sources).map(([key, label]) => new Option(label, key)));
  kind.value = "all";
  const field = (label, control) => el("label", null, "hc-field", el("span", label), control);
  const filters = el("div", null, "profile-row", field("開始日", from), field("終了日", to), field("種類", kind));
  const form = el("form", null, "search-toolbar", {role: "search", autocomplete: "off"}, line, filters);
  const heading = el("div", null, "search-top", el("h2", "記録を検索"),
    el("button", null, "search-exit", {type: "button", "aria-label": "検索を閉じる", onclick: close}, icon("close")));
  const header = el("div", null, "search-toolbar", heading, el("strong", patient.name + "（患者ID " + id + "）"));
  const output = el("div", null, "search-output", {"aria-label": "検索結果", role: "region"});
  const box = el("section", null, "care-search patient-evidence", header, form, output);
  const reads = sectionRuntime({index: 0}, "index");
  let submitting = false, searching = false, revision = "", returnTo = null;
  const message = (text, cls = "hc-quiet") => el("p", text, cls, {role: "status"});
  const active = () => box.isConnected && current() && permitted() && scopeAllowsPatient(id);
  const prompt = () => output.replaceChildren(message(searchSpec.prompt ||
    "空白で区切ると、すべての語を含む記録を探します。期間は最長731日です。"));
  function reset() {
    reads.cancel();
    revision = "";
    returnTo = null;
    form.hidden = false;
    clear.hidden = !input.value;
    submit.disabled = !input.value.trim();
    searching = false;
    prompt();
  }
  function cancel() {
    input.value = "";
    reset();
    output.replaceChildren();
  }
  box.checkScope = () => {
    if (!active()) {cancel(); close();}
  };
  function stale() {
    reset();
    output.replaceChildren(message("記録か閲覧範囲が変わりました。もう一度検索してください。", "state-note"));
    input.focus({preventScroll: true});
  }
  input.oninput = from.oninput = to.oninput = kind.onchange = reset;
  clear.onclick = () => {input.value = ""; reset(); input.focus();};
  // Share IME handling with global search. Typing alone must never send a term.
  const flush = bindDebouncedSearch(input, () => "", () => {
    reset();
    if (!from.value || !to.value || from.value > to.value || (dayOf(to.value) - dayOf(from.value)) / 86400000 >= 731) {
      output.replaceChildren(message("開始日から終了日までを731日以内で指定してください。", "state-note"));
      return;
    }
    const selected = kind.value === "all" ? Object.keys(sources) : [kind.value];
    return show(Object.fromEntries(selected.map(source => [source, []])));
  }, {enabled: () => submitting && active() && !searching});
  form.onsubmit = event => {
    event.preventDefault();
    if (event.isComposing) return;
    submitting = true;
    try {return flush();}
    finally {submitting = false;}
  };

  async function read(run, source, options) {
    const values = scopeParams({group: "patient_evidence", q: input.value.trim(), source, patient: id,
      actor: hc.actor, from: from.value, to: to.value, limit: 6, ...options});
    let data;
    try {
      data = await patientApi("search-all", values, run.signal, () => {
        if (!run.current()) throw new DOMException("Search changed", "AbortError");
      });
    } catch (error) {
      if (!run.current()) {box.checkScope(); return null;}
      if (patientScopeDenied(error) || [401, 403].includes(error.status) || error.code === "actor_required") {
        cancel(); close(); invalidatePatient();
        return null;
      }
      if (error.code === "cursor_scope_or_generation_changed") {stale(); return null;}
      if (error.code === "bad_search_filter") return {state: "invalid", items: []};
      return {state: "missing", items: []};
    }
    if (!run.current()) {box.checkScope(); return null;}
    if (data?.patient_id !== id || data.source !== source || !data.revision || revision && data.revision !== revision ||
        !Array.isArray(data.items) || data.items.some(row => source === "chat" && !scopeAllowsProject(row.project_id))) {
      stale();
      return null;
    }
    revision = data.revision;
    return data;
  }
  function label(source, row) {
    const at = typeof row.at === "number" ? postTime(row.at) : [row.at, row.actual_start_time].filter(Boolean).join(" ");
    return at + "　" + row.field + (row.line ? "（" + row.line + "行目）" : "");
  }
  async function show(pages, place = null) {
    const run = reads.begin(active);
    form.hidden = false;
    returnTo = null;
    output.replaceChildren();
    output.scrollTop = 0;
    searching = true;
    const terms = input.value.trim().split(/\s+/u), previousFocus = document.activeElement;
    async function load(source, section, cursors, moved) {
      if (!run.current() || section.getAttribute("aria-busy") === "true") return;
      section.setAttribute("aria-busy", "true");
      const title = el("h3", sources[source], "", {tabIndex: -1});
      section.replaceChildren(el("div", null, "search-group-head", title), message("検索しています…", "is-loading"));
      const result = await read(run, source, {cursor: cursors.at(-1)});
      if (!result || !run.current()) return;
      section.removeAttribute("aria-busy");
      section.lastChild.remove();
      if (moved) focusSearchTarget(title);
      const move = (text, next) => el("button", text, "text-button", {type: "button",
        onclick: () => load(source, section, next, true)});
      if (result.state === "invalid") {
        section.append(message("検索条件を確認できませんでした。開始日、終了日、種類を選び直して検索してください。", "state-note"));
        return;
      }
      if (result.state === "missing") {
        section.append(message(source === "chat" ? "本人の部屋の投稿を取得できませんでした。" : "取得できませんでした。", "state-note"),
          move("もう一度取得", cursors));
        return;
      }
      pages[source] = cursors;
      if (result.state === "partial") section.append(message("未取得の投稿があります。取得できた範囲を表示します。", "state-note"));
      if (!result.items.length) {
        section.append(message("検索できた範囲に一致する記録はありません。"));
        return;
      }
      const hits = el("ul", null, "search-hits");
      let focus;
      for (const row of result.items) {
        const button = el("button", null, "search-hit", {type: "button", title: "原文を開く"},
          el("span", null, "hit-content", el("span", label(source, row), "hit-title"),
            searchResultText(row.excerpt, terms, "hit-excerpt")), icon("chevron"));
        button.onclick = () => {
          if (!run.current()) return;
          const position = {source, key: row.detail, scroll: output.scrollTop, outer: box.closest("dialog")?.scrollTop};
          return original(source, row.detail, () => show(pages, position));
        };
        if (!moved && place?.source === source && place.key === row.detail) focus = button;
        hits.append(el("li", null, "", button));
      }
      section.append(hits, el("div", null, "search-shortcuts",
        cursors.length ? move("前のページ", cursors.slice(0, -1)) : null,
        result.next_cursor ? move("次のページ", [...cursors, result.next_cursor]) : null));
      // A delayed source must not gate the return to a checked row or steal focus after the user moves.
      if (focus && document.activeElement === previousFocus) {
        output.scrollTop = place.scroll;
        const dialog = box.closest("dialog");
        if (dialog) dialog.scrollTop = place.outer;
        focus.focus({preventScroll: true});
      }
    }
    await Promise.all(Object.entries(pages).map(([source, cursors]) => {
      const section = el("section", null, "search-group", {"aria-label": sources[source]});
      output.append(section);
      return load(source, section, cursors, false);
    }));
    if (run.current()) searching = false;
  }
  async function original(source, detail, back) {
    const run = reads.begin(active);
    returnTo = () => run.current() && back();
    form.hidden = true;
    searching = false;
    const button = el("button", "検索結果に戻る", "text-button", {type: "button", onclick: returnTo});
    output.replaceChildren(button, message("原文を確認しています…", "is-loading"));
    output.scrollTop = 0;
    button.focus();
    const result = await read(run, source, {detail});
    if (!result || !run.current()) return;
    const row = result.items[0];
    output.lastChild.remove();
    if (!row?.original || row.detail !== detail) {
      output.append(message("原文を取得できませんでした。検索結果に戻ってもう一度お試しください。", "state-note"));
      return;
    }
    output.append(el("h3", sources[source] + "　" + label(source, row)),
      message((source === "chat" ? "取得日時　" : "記録の更新　") + postTime(row.recorded_at)));
    let target;
    for (const {label: name, text} of row.original) {
      const body = el("p", text, "post-body");
      if (name === row.field) target = searchMark(body, row);
      output.append(el("h4", name), body);
    }
    if (target && document.activeElement === button) focusSearchTarget(target);
  }
  prompt();
  return {box, input, cancel, back: () => {
    if (!returnTo) return false;
    returnTo();
    return true;
  }};
}
