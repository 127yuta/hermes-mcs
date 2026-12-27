"use strict";
// One form, one owner, one ordered stream of conditional writes. No persistent browser storage.
// A restored draft is never replaced until the caller chooses "restore" or "replace" explicitly.
function editorDraftTransport({request, status, live, restored}) {
  let opening, tail, stored, desired, idle, limit, last, version = "";
  let revision = 0, stopped = false, held = false;
  function cancel() {
    clearTimeout(idle);
    clearTimeout(limit);
    idle = limit = undefined;
  }
  function stop() {
    cancel();
    stopped = true;
    desired = stored = version = undefined;
  }
  function current() {
    if (!stopped && !live()) stop();
    return !stopped;
  }
  function show(code) {
    if (last === code) return;
    last = code;
    status(code);
  }
  async function send(op, value) {
    if (!current()) return false;
    try {
      const reply = await request(op === "save" ? {op, version, value} : {op, version});
      if (!current()) return false;
      if (typeof reply?.version !== "string" || !/^[a-f0-9]{64}$/.test(reply.version) ||
          !(reply.value === null || typeof reply.value === "string") ||
          (op !== "read" && reply.value !== null && reply.value !== value)) throw new Error();
      version = reply.version;
      stored = op === "read" ? reply.value : value;
      return true;
    } catch (error) {
      if (current()) {
        stop();
        show(error?.status === 409 || error?.code === "version_conflict" ? "conflict" : op === "read" ? "error" : "unknown");
      }
      return false;
    }
  }
  function choose(action) {
    if (!current() || !held || !["restore", "replace"].includes(action)) return false;
    held = false;
    if (action === "replace") return desired === undefined ? clear() : flush();
    revision++;
    desired = undefined;
    show("saved");
    return true;
  }
  function start() {
    if (!current()) return Promise.resolve(false);
    if (!opening) {
      opening = tail = Promise.resolve().then(() => send("read")).then(ok => {
        if (!ok || !current()) return false;
        if (stored !== null) {
          cancel();
          held = true;
          show("restore");
          if (current()) restored(stored, choose);
        } else show(desired === undefined ? "ready" : "pending");
        return true;
      });
      show("reading");
    }
    return opening;
  }
  function flush() {
    cancel();
    if (!current() || held) return Promise.resolve(false);
    start();
    const at = revision;
    tail = tail.then(async () => {
      if (!current() || held || revision !== at) return false;
      if (desired === undefined) return true;
      if (desired !== stored) {
        show("saving");
        if (!current() || revision !== at || !await send(desired === null ? "drop" : "save", desired)) return false;
        // An older acknowledgement advances the version but cannot mark newer input as saved.
        if (!current() || revision !== at) return false;
      }
      desired = undefined;
      show(stored === null ? "cleared" : "saved");
      return true;
    });
    return tail;
  }
  function change(value) {
    if (!current() || typeof value !== "string" || value === desired) return;
    start();
    desired = value;
    revision++;
    if (held) return;
    clearTimeout(idle);
    idle = setTimeout(flush, 500);
    limit ??= setTimeout(flush, 3000);
    show("pending");
  }
  function clear() {
    if (!current()) return Promise.resolve(false);
    cancel();
    revision++;
    // Returning to the initial form forgets pending input, not an unchosen restored draft.
    desired = held || !version ? undefined : null;
    return flush();
  }
  return {start, change, flush, clear, stop};
}

// Keep recovery separate from the ledger. Only explicitly bound editors can send a draft.
// No key, value or receipt is written to browser storage, a URL or analytics.
const editorDrafts = new WeakMap();
const draftSelector = 'textarea, input[type=hidden][data-draft-dates], select:not([multiple]), input[type=checkbox][data-draft-choice], input:is([type=text],[type=tel],[type=date],[type=time],[type=datetime-local],[type=number],[type=email],:not([type]))';
function draftFields(form) {
  return [...form.querySelectorAll(draftSelector)].filter(field =>
    field.closest("[data-draft-bound]") === form && !field.readOnly &&
    !field.closest('[data-no-draft],[data-autosave="true"],.action-review:not(.compose-dialog),[contenteditable]') &&
    !/password|one-time-code|token|secret|credential|passkey|api[_-]?key|signature|confirm|approval|auth_id|login|password|admin|security|one_time/i.test(
      [field.name, field.id, field.autocomplete].join(" ")));
}
const draftValue = field => field.type === "checkbox" ? field.checked : field.value;
function draftFieldSignature(field) {
  return [field.tagName, field.type, field.name, field.type === "checkbox" && field.value, field.getAttribute("aria-label"), field.placeholder,
    field.name ? null : field.closest("label")?.firstChild?.textContent, field.options && [...field.options].map(o => [o.value, o.disabled])];
}
async function draftDigest(value) {
  const bytes = await globalThis.crypto.subtle.digest("SHA-256", new TextEncoder().encode(value));
  return [...new Uint8Array(bytes)].map(n => n.toString(16).padStart(2, "0")).join("");
}
function clearEditorDraft(form) {
  return editorDrafts.get(form.closest?.("[data-draft-bound]") || form)?.clear();
}
function bindEditorDraft(form, identity, permitted = () => true) {
  if (!globalThis.crypto?.subtle || !form?.addEventListener) return;
  editorDrafts.get(form)?.stop();
  const bound = new AbortController();
  const listen = (name, listener) => form.addEventListener(name, listener, {signal: bound.signal});
  form.dataset.draftBound = "true";
  let active, clearing, composing = false, applying = false;
  const note = el("div", null, "state-note editor-draft", {role: "status", hidden: true});
  const display = (text, ...controls) => {
    if (bound.signal.aborted || !form.isConnected) return;
    if (!note.isConnected && text) {
      const target = document.activeElement;
      const anchor = form.querySelector("[data-draft-anchor]") || target?.closest?.("label") || target;
      if (anchor && form.contains(anchor) && anchor !== form) anchor.after(note);
      else form.prepend(note);
    }
    note.hidden = !text;
    note.replaceChildren(text, ...controls);
  };
  const states = {
    pending: "下書きを保存中…", saving: "下書きを保存中…", saved: "一時保存済み（未登録）",
    conflict: "別の画面で下書きが変わりました。この入力は一時保存していません。",
    unknown: "一時保存の結果を確認できません。入力を残したまま、通常の保存をお使いください。",
    error: "下書きを取得できません。入力後は通常の保存をお使いください。",
  };
  function begin() {
    if (active || !form.isConnected || !permitted() || !hc.enabled || !hc.actor || !hc.csrf || hc.readOnly || closingSession) return;
    const {actor, patient, mode, scope, assignmentRevision, csrf} = hc;
    const level = hc.meta?.write_level;
    if (!["nonclinical_write", "clinical_draft", "clinical_confirm"].includes(level)) return;
    if (!canDraftClinical() && identity[0] === "record" &&
        !["patient", "staff", "organization", "organization-contact", "tag", "facility", "facility-contact",
          "office-calendar", "absence", "staff-event", "visit", "keyperson", "series"].includes(identity[1])) return;
    const allowed = careScopeGuard();
    const fields = draftFields(form);
    if (!fields.length) return;
    const initial = fields.map(draftValue);
    const signature = JSON.stringify(fields.map(draftFieldSignature));
    const key = draftDigest(JSON.stringify([1, identity, actor, patient, mode, scope, assignmentRevision, signature,
      initial.map((v, i) => fields[i].hasAttribute("data-draft-clock") ? null : v)]));
    const sameOwner = () => allowed() && permitted() && level === hc.meta?.write_level &&
      patient === hc.patient && mode === hc.mode && csrf === hc.csrf;
    const structure = () => {
      const now = draftFields(form);
      return now.length === fields.length && fields.every((f, i) => now[i] === f) &&
        signature === JSON.stringify(now.map(draftFieldSignature));
    };
    const request = async body => {
      const id = await key;
      if (!sameOwner()) throw new Error();
      const result = await csrfPost("api/hc/editor-draft", {...body, actor, key: id, write_level: level}, csrf, {signal: globalThis.AbortSignal?.timeout?.(10000)});
      if (!result.ok) throw Object.assign(new Error(), {status: result.status});
      return result.data;
    };
    const changes = () => fields.flatMap((f, i) =>
      draftValue(f) === initial[i] || f.matches(":disabled") ? [] : [[i, draftValue(f)]]);
    function restored(value, choose) {
      let entries;
      try {entries = JSON.parse(value);} catch {entries = null;}
      const applicable = () => sameOwner() && form.isConnected && structure() &&
        Array.isArray(entries) && entries.length && entries.every(pair => {
          if (!Array.isArray(pair) || pair.length !== 2) return false;
          const [i, text] = pair, field = fields[i];
          return Number.isInteger(i) && field && !field.matches(":disabled") &&
            (field.type === "checkbox" ? typeof text === "boolean" : typeof text === "string") &&
            (!field.draftAccept || field.draftAccept(text)) &&
            (!field.options || [...field.options].some(o => !o.disabled && o.value === text));
        });
      const restore = el("button", "下書きを復元", "text-button", {type: "button"});
      const discard = el("button", "前の下書きを破棄", "text-button", {type: "button"});
      restore.onclick = () => {
        if (composing) return;
        if (!applicable() || changes().length) {
          display("入力や項目が変わったため復元を止めました。現在の入力を残せます。", discard);
          return;
        }
        if (!choose("restore")) return;
        applying = true;
        try {
          for (const [i, text] of entries) {
            if (fields[i].type === "checkbox") fields[i].checked = text;
            else fields[i].value = text;
          }
          for (const [i] of entries) {
            if (!sameOwner() || !fields[i].isConnected) break;
            const notify = type => fields[i].dispatchEvent(Object.assign(new Event(type, {bubbles: true}),
              {rxFilled: true, draftRestored: true}));
            notify("input");
            if (fields[i].matches("select[data-draft-change], input[type=checkbox][data-draft-change]")) notify("change");
          }
        } finally {applying = false;}
        if (sameOwner()) fields[entries[0][0]].focus();
      };
      discard.onclick = () => {
        if (sameOwner() && form.isConnected && !composing) {
          display("");
          choose("replace");
        }
      };
      display("前の下書きがあります。", ...(applicable() ? [restore] : []), discard);
    }
    const stream = editorDraftTransport({request, live: sameOwner, restored, status: code => display(states[code] || "")});
    active = {stream, sameOwner, clean: () => structure() && !changes().length, edit() {
      if (!structure()) {
        stream.stop();
        display("入力欄が変わりました。通常の保存をお使いください。");
        return;
      }
      if (fields.some(f => f.validity?.badInput)) return;
      const values = changes();
      if (values.length) stream.change(JSON.stringify(values));
      else stream.clear();
    }};
    stream.start();
  }
  const update = event => {
    if (!applying && !composing && !event.isComposing && event.target.closest?.("[data-draft-bound]") === form) {
      if (!active) return;
      if (!active.sameOwner()) {
        active.stream.stop();
        display("担当や表示範囲が変わったため一時保存を止めました。");
      } else active.edit();
    }
  };
  listen("focusin", begin);
  listen("beforeinput", begin);
  listen("compositionstart", () => {composing = true;});
  listen("compositionend", event => {composing = false; update(event);});
  listen("input", update);
  listen("change", update);
  listen("focusout", () => {if (!composing) active?.stream.flush();});
  editorDrafts.set(form, {clear() {
    if (!active) return;
    clearing = active.stream.clear();
    return clearing;
  }, stop() {
    bound.abort();
    if (clearing) clearing.finally(() => active.stream.stop());
    else active?.stream.stop();
    note.remove();
  }});
  form.refreshDraftActor = () => {
    if (!active) return;
    const clean = active.clean() && !composing && !form.dataset.unsaved;
    active.stream.stop();
    note.remove();
    if (clean) active = null;
  };
  if (form.contains(document.activeElement)) begin();
}
