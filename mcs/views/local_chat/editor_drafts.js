"use strict";
// One form, one owner, one ordered stream of conditional writes. No persistent browser storage.
// A restored draft is never replaced until the caller chooses "restore" or "replace" explicitly.
function editorDraftTransport({request, status, live, restored, beforeSave, audience = false}) {
  let opening, tail, stored, desired, idle, limit, state, uncertainSave, version = "";
  let revision = 0, stopped = false, held = false, retireOnly = false, needsRead = false;
  let queuedEdit, sending;
  // Only automatic edits wait for worklist verification. The serialized
  // stream knows exactly when a request leaves the queue.
  function editState() {
    return {
      queued: queuedEdit === revision && desired !== undefined,
      removing: sending === null && desired === null,
      ownsCopy: !held && (stored != null || sending != null || uncertainSave !== undefined),
    };
  }
  function cancel() {
    clearTimeout(idle);
    clearTimeout(limit);
    idle = limit = undefined;
  }
  function stop() {
    cancel();
    stopped = true;
    desired = stored = version = uncertainSave = undefined;
  }
  function current() {
    if (!stopped && !live()) stop();
    return !stopped;
  }
  function show(code) {
    if (state === code) return;
    state = code;
    status(code);
  }
  function validReply(reply) {
    return typeof reply?.version === "string" && /^[a-f0-9]{64}$/.test(reply.version) &&
      (reply.value === null || typeof reply.value === "string");
  }
  async function send(op, value, token = version, checking) {
    if (!current()) return false;
    try {
      const reply = await request(op === "save" ? {op, version: token, value} : {op, version: token});
      if (!current() || checking !== undefined && revision !== checking) return false;
      if (!validReply(reply) || (op !== "read" && reply.value !== null && reply.value !== value)) throw new Error();
      version = reply.version;
      stored = op === "read" ? reply.value : value;
      return true;
    } catch (error) {
      if (current()) {
        const conflict = error?.status === 409 || error?.code === "version_conflict";
        // An unrelated directory change can reject an in-flight save. Keep only the
        // revision for an explicit submit. The server must still retire that exact copy.
        if ([401, 403].includes(error?.status)) stop();
        else if (audience && op === "save" && conflict) {
          cancel();
          retireOnly = true;
          stored = undefined;
          if (desired !== null) desired = undefined;
        } else if (!audience && op === "drop" && !conflict) {
          // The same operator may explicitly retry this exact revision after a lost reply.
          // Never auto-save or retarget a deletion whose outcome is unknown.
          cancel();
          retireOnly = true;
          desired = undefined;
        } else {
          // An explicit discard can check this key again, but a failed read or write
          // never hands a new revision to an automatic save or a pending submission.
          cancel();
          if (op === "save" && !conflict) uncertainSave = token;
          needsRead = true;
          desired = undefined;
        }
        show(conflict ? "conflict" : op === "read" ? "error" : "unknown");
      }
      return false;
    }
  }
  function choose(action) {
    if (!current() || needsRead || !held || !["restore", "replace"].includes(action)) return false;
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
    if (!current() || needsRead || held || (retireOnly && desired !== null)) return Promise.resolve(false);
    start();
    const at = revision;
    tail = tail.then(async () => {
      if (!current() || needsRead || held || revision !== at || (retireOnly && desired !== null)) return false;
      if (desired === undefined) return true;
      let value = desired;
      if (typeof value === "function") {
        // An editor may need an asynchronous receipt for this exact revision.
        // A newer edit, discard or owner change invalidates it before dispatch.
        try {value = await desired();}
        catch {
          if (current() && revision === at) show("encodeError");
          return false;
        }
        if (!current() || revision !== at) return false;
      }
      const automatic = queuedEdit === at;
      queuedEdit = undefined;
      if (value !== stored) {
        show("saving");
        if (!current() || revision !== at) return false;
        // The panel can close while this edit is waiting behind an earlier save.
        // A local pause must not consume the previous acknowledgement's version.
        if ((value !== null || automatic) && beforeSave?.() === false) return false;
        sending = value;
        try {
          if (!await send(sending === null ? "drop" : "save", sending)) return false;
        } finally {sending = undefined;}
        if (!current()) return false;
        if (revision !== at) {
          // A paused edit can return to empty while this drop is in flight.
          // Its receipt settles only that removal, never a newer save or leave.
          if (stored === null && desired === undefined && state === "pendingRemoval") show("cleared");
          return false;
        }
      }
      desired = undefined;
      if (!audience && stored === null) retireOnly = false;
      show(stored === null ? "cleared" : "saved");
      return true;
    });
    return tail;
  }
  function change(value) {
    if (!current() || !["string", "function"].includes(typeof value) || value === desired) return;
    if (needsRead || retireOnly) {revision++; return;}
    start();
    desired = value;
    revision++;
    if (held) return;
    queuedEdit = revision;
    clearTimeout(idle);
    idle = setTimeout(flush, 500);
    limit ??= setTimeout(flush, 3000);
    show("pending");
  }
  async function checkDiscard(at) {
    if (!current() || revision !== at || !needsRead) return false;
    const token = version;
    if (!await send("read", undefined, "", at) || !current() || revision !== at) return false;
    opening = Promise.resolve(true);
    if (stored !== null && (version !== token || held)) {
      // The previous decision never covers another tab's copy or an unchosen draft.
      uncertainSave = undefined;
      held = true;
      needsRead = retireOnly = false;
      show("restore");
      restored(stored, choose);
      return false;
    }
    // An empty read can overtake a timed-out save. Retire that exact revision so
    // the delayed request cannot recreate the draft after we report it discarded.
    if ((stored !== null || version === uncertainSave) && !await send("drop", null)) return false;
    uncertainSave = undefined;
    if (!current() || revision !== at) return false;
    needsRead = retireOnly = held = false;
    show("cleared");
    return true;
  }
  function clear({leaving = false, discard = false, automatic = false} = {}) {
    if (!current()) return Promise.resolve(false);
    // input and the later change on blur can describe the same empty field.
    if (automatic && desired === null) return tail;
    cancel();
    revision++;
    if (!audience && retireOnly && !leaving && !discard) return Promise.resolve(false);
    if (needsRead) {
      if (!leaving && !discard) return Promise.resolve(false);
      const at = revision;
      tail = tail.then(() => checkDiscard(at));
      return tail;
    }
    // Returning to the initial form forgets pending input, not an unchosen restored draft.
    desired = held || !version ? undefined : null;
    if (automatic && desired === null) queuedEdit = revision;
    const clearing = flush();
    // Leaving abandons the current input only. A prior draft still awaiting a choice belongs to neither action.
    return leaving ? clearing.then(ok => ok || current() && held) : clearing;
  }
  function pause(reason = "invalid") {
    cancel();
    const snapshot = typeof desired === "function" ? desired : undefined;
    desired = undefined;
    revision++;
    if (!held && !retireOnly && !needsRead && current()) show(reason);
    return snapshot;
  }
  async function verify() {
    if (!current() || needsRead || !held) return false;
    const expected = stored, token = version;
    if (!await send("read")) return false;
    if (version !== token || stored !== expected) {
      needsRead = true;
      show("conflict");
      return false;
    }
    return current() && held;
  }
  // An open form can outlive its draft. Pin the exact copy (or a fresh empty
  // revision) BEFORE checking history. Only an explicit restart can use it.
  async function prepareReceipt() {
    const at = revision;
    const ready = () => current() && !audience && !held && !retireOnly && revision === at;
    if (!ready()) return;
    flush();
    await tail;
    if (!ready()) return;
    let copy;
    try {copy = await request({op: "read", version: ""});} catch {return;}
    if (!ready() || !validReply(copy)) return;
    if (copy.value !== null && (copy.version !== version || copy.value !== stored)) {
      show("conflict");
      return;
    }
    if (copy.value === null) show("missing");
    return value => {
      if (!ready()) return false;
      version = copy.version;
      stored = copy.value;
      uncertainSave = undefined;
      needsRead = false;
      opening = Promise.resolve(true);
      change(value);
      return flush();
    };
  }
  async function retire() {
    if (!await start() || needsRead || held || !current() || (!audience && retireOnly)) return false;
    cancel();
    const at = ++revision;
    desired = undefined;
    // Invalidate the version even if the last read was empty. Another tab may still hold it.
    tail = tail.then(async () => {
      if (!current() || needsRead || held || (!audience && retireOnly) || revision !== at || !await send("drop")) return false;
      if (!current() || revision !== at) return false;
      stop();
      return true;
    });
    return tail;
  }
  return {start, change, flush, clear, stop, pause, verify, prepareReceipt, retire, editState};
}

// Keep recovery separate from the ledger. Only explicitly bound editors can send a draft.
// No key, value or receipt is written to browser storage, a URL or analytics.
const editorDrafts = new WeakMap();
const draftSelector = 'textarea, input[type=hidden][data-draft-dates], input[type=hidden][data-draft-rows], select:not([multiple]), input[type=checkbox][data-draft-choice], input:is([type=text],[type=tel],[type=date],[type=time],[type=datetime-local],[type=number],[type=email],:not([type]))';
function draftFields(form) {
  return [...form.querySelectorAll(draftSelector)].filter(field =>
    field.closest("[data-draft-bound]") === form && !field.readOnly &&
    !field.closest('[data-no-draft],[data-autosave="true"],.action-review:not(.compose-dialog),[contenteditable]') &&
    !/password|one-time-code|token|secret|credential|passkey|api[_-]?key|signature|confirm|approval|auth_id|login|password|admin|security|one_time/i.test(
      [field.name, field.id, field.autocomplete].join(" ")));
}
const draftValue = field => field.type === "checkbox" ? field.checked : field.value;
// Validate the entire sparse draft, including its controlling choices, before changing any field.
function draftRestoreValues(form, fields, entries) {
  if (!Array.isArray(entries) || !entries.length || form.draftRestoreBlock?.()) return null;
  const values = new Map();
  for (const pair of entries) {
    if (!Array.isArray(pair) || pair.length !== 2 || !Number.isInteger(pair[0])) return null;
    const [i, text] = pair, field = fields[i];
    if (!field || values.has(field) ||
        (field.type === "checkbox" ? typeof text !== "boolean" : typeof text !== "string") ||
        (field.draftAccept && !field.draftAccept(text))) return null;
    if (field.options) {
      const option = [...field.options].find(o => o.value === text);
      if (!option || option.closest("optgroup[disabled]")) return null;
      // Only the designated option can depend on another proposed choice. The form must
      // approve it below, and once selected it must actually be enabled on revalidation.
      const pending = option.disabled && option === field.draftDynamicOption && form.draftAccept && field.value !== text;
      if (!pending && (option.disabled || !field.matches(":disabled") && !option.matches(":enabled"))) return null;
    }
    values.set(field, text);
  }
  if (form.draftAccept && !form.draftAccept(values)) return null;
  for (const field of values.keys()) {
    if (!field.matches(":disabled")) continue;
    const {select, container, toggle, allows} = field.draftEnabledBy || {};
    if (!select?.matches("select[data-draft-change]:enabled") || !allows?.(values)) return null;
    const group = field.closest("fieldset:disabled");
    if (container) {
      if (!values.has(select) || group !== container || field.disabled || container.parentElement.closest("fieldset:disabled")) return null;
    } else {
      const checked = toggle?.matches("input[type=checkbox][data-draft-change]:enabled") && values.get(toggle) === true;
      if (group || !field.disabled || !(values.has(select) || checked)) return null;
    }
  }
  return values;
}

function applyDraftValues(form, values, current, valid, choose) {
  const pending = new Set([...values.keys()].filter(f => f.matches(":disabled")));
  const controls = new Set(), toggles = new Set();
  for (const field of values.keys()) {
    const {select, toggle} = field.draftEnabledBy || {};
    if (pending.has(field) && values.has(select)) controls.add(select);
    if (values.get(toggle) === true) toggles.add(toggle);
  }
  const before = pending.size || form.draftAccept ? new Map() : null;
  const assign = (field, text) => {
    if (field.type === "checkbox") field.checked = text;
    else field.value = text;
  };
  const signal = field => {
    if (!current() || !field.isConnected) return;
    const notify = type => field.dispatchEvent(Object.assign(new Event(type, {bubbles: true}),
      {rxFilled: true, draftRestored: true}));
    notify("input");
    if (current() && field.isConnected &&
        field.matches("select[data-draft-change], input[type=checkbox][data-draft-change]")) notify("change");
  };
  const ready = () => valid() && [...values.keys()].every(field => !field.matches(":disabled"));
  if (!before && !choose("restore")) return false;
  for (const [field, text] of values) {
    before?.set(field, draftValue(field));
    if (!pending.has(field)) assign(field, text);
  }
  // Only the editor's own change handler may enable a dependent field.
  for (const field of controls) signal(field);
  // A choice inside the newly enabled group can in turn unlock its detail fields.
  for (const field of toggles) {
    if (!current() || !field.isConnected || !field.matches("input[type=checkbox][data-draft-change]:enabled")) continue;
    assign(field, values.get(field));
    signal(field);
  }
  const enabled = !pending.size || ready();
  if (enabled) {
    for (const field of pending) if (!toggles.has(field)) assign(field, values.get(field));
    for (const field of values.keys()) if (!controls.has(field) && !toggles.has(field)) signal(field);
  }
  if (!before || (enabled && ready() && [...values].every(([f, text]) => draftValue(f) === text) && choose("restore"))) return true;
  for (const [field, text] of before) assign(field, text);
  for (const field of before.keys()) signal(field);
  return false;
}
function draftFieldSignature(field, initialLocks) {
  return [field.tagName, field.type, field.name, field.type === "checkbox" && field.value, field.getAttribute("aria-label"), field.placeholder,
    field.name ? null : field.closest("label")?.firstChild?.textContent,
    field.options && [...field.options].map(o => [o.value, initialLocks.get(o) ?? o.disabled])];
}
async function draftDigest(value) {
  const bytes = await globalThis.crypto.subtle.digest("SHA-256", new TextEncoder().encode(value));
  return [...new Uint8Array(bytes)].map(n => n.toString(16).padStart(2, "0")).join("");
}
function clearEditorDraft(form, options) {
  return editorDrafts.get(form.closest?.("[data-draft-bound]") || form)?.clear(options);
}
async function retireEditorDraft(form) {
  const binding = editorDrafts.get(form);
  if (!binding) return !form.dataset.draftBound;
  if (!await binding.retire() || editorDrafts.get(form) !== binding) return false;
  binding.stop();
  editorDrafts.delete(form);
  delete form.dataset.draftBound;
  return true;
}
function bindEditorDraft(form, identity, permitted = () => true, editable = () => true, receipt = null) {
  if (hc.editorDrafts === false || !globalThis.crypto?.subtle || !form?.addEventListener) return;
  editorDrafts.get(form)?.stop();
  const bound = new AbortController();
  const listen = (name, listener) => form.addEventListener(name, listener, {signal: bound.signal});
  form.dataset.draftBound = "true";
  let active, clearing, composing = false, applying = false;
  const note = el("div", null, "state-note editor-draft", {role: "status", hidden: true});
  // Focus can start a read between pointerdown and click. Wait for the
  // browser to finish the gesture before inserting a notice above its target.
  let press = null;
  function finishPress(show = true) {
    const current = press;
    if (!current) return;
    press = null;
    document.removeEventListener("pointerup", release, true);
    document.removeEventListener("pointercancel", release, true);
    document.removeEventListener("click", release, true);
    globalThis.removeEventListener?.("blur", blur);
    if (show && current.notice && active?.sameOwner()) display(...current.notice);
  }
  const blur = () => finishPress();
  function release(event) {
    const current = press;
    if (!current || (event.pointerId != null && event.pointerId !== current.id)) return;
    if (event.type === "pointercancel") return finishPress();
    // On touch, pointerup can precede even mousedown and focus. The click
    // fixes its target first. A drag or a cancelled click needs a fallback.
    const delay = event.type === "pointerup" && event.pointerType === "touch" ? 400 : 0;
    setTimeout(() => {if (press === current) finishPress();}, delay);
  }
  listen("pointerdown", event => {
    if (event.isPrimary === false || event.button !== 0) return;
    press = {id: event.pointerId, notice: press?.notice};
    document.addEventListener("pointerup", release, true);
    document.addEventListener("pointercancel", release, true);
    document.addEventListener("click", release, true);
    globalThis.addEventListener?.("blur", blur);
  });
  function placeNotice(target) {
    // A tab list must contain only tabs, even if focus moved while the read was pending.
    const anchor = form.querySelector("[data-draft-anchor]") ||
      (target?.matches?.("input, textarea, select") && (target.closest("label") || target));
    // Moving a hidden notice on focus can shift the pressed button between pointerdown and click.
    const panel = anchor && anchor.closest('[role="tabpanel"]');
    if (panel && form.contains(panel)) form.prepend(note);
    else if (anchor && anchor !== form && form.contains(anchor) && !anchor.closest('[role="tablist"], [hidden]')) anchor.after(note);
    else form.prepend(note);
  }
  const display = (text, ...controls) => {
    if (bound.signal.aborted) return;
    if (press) {
      press.notice = [text, ...controls];
      return;
    }
    // A recipient's form can be temporarily detached. Keep its notice with that form.
    if (!form.contains(note) && text) placeNotice(document.activeElement);
    note.hidden = !text;
    note.replaceChildren(text, ...controls);
  };
  const states = {
    invalid: "入力途中の値があるため一時保存を待っています。",
    unverified: "元の作業を確認できるまで、追記は一時保存していません。",
    pendingRemoval: "元の作業を確認できるまで、下書きの削除を待っています。",
    pending: "下書きを保存中…", saving: "下書きを保存中…",
    saved: form.draftSavedNote ?? (receipt ? "一時保存済み" : "一時保存済み（未登録）"),
    conflict: "下書きの状態を確認できません。この入力は一時保存していません。画面を閉じずに内容を確認してください。",
    missing: "一時保存した下書きが見つかりません。入力を残すには画面を閉じないでください。",
    unknown: "一時保存の結果を確認できません。画面を閉じずに入力を残してください。",
    error: "下書きを取得できません。入力した内容は画面を閉じると失われます。",
    encodeError: "受付番号を作れないため、一時保存できません。入力を残して内容を確認してください。",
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
    // Keep the original key even when an option is locked on first focus.
    // Only the structure check uses this snapshot. Restore still checks live permissions.
    const initialLocks = new Map();
    for (const {draftDynamicOption: option} of fields) if (option) initialLocks.set(option, option.disabled);
    const signatureOf = controls => JSON.stringify(controls.map(field => draftFieldSignature(field, initialLocks)));
    const signature = signatureOf(fields);
    const key = draftDigest(JSON.stringify([1, identity, actor, patient, mode, scope, assignmentRevision, signature,
      initial.map((v, i) => fields[i].hasAttribute("data-draft-clock") ? null : v)]));
    const sameOwner = () => allowed() && permitted() && level === hc.meta?.write_level &&
      patient === hc.patient && mode === hc.mode && csrf === hc.csrf;
    const structure = () => {
      const now = draftFields(form);
      return now.length === fields.length && fields.every((f, i) => now[i] === f) &&
        signature === signatureOf(now);
    };
    const audience = /^(message|task)/.test(identity[0]) ? {audience: true} : {};
    let id, refreshChoice, deferred, pendingRemoval = false;
    const request = async body => {
      // Only the first read awaits the key. Dispatch an already verified
      // change in the same turn as its final ownership check.
      id ??= await key;
      if (!sameOwner()) throw new Error();
      const result = await csrfPost("api/hc/editor-draft", {...body, ...audience, actor, key: id, write_level: level}, csrf, {signal: globalThis.AbortSignal?.timeout?.(10000)});
      if (!result.ok) throw Object.assign(new Error(), {status: result.status});
      return result.data;
    };
    // Use the same explicit-edit rule for recovery, replacement and every subsequent save.
    const changes = () => fields.flatMap((f, i) => {
      const changed = f.draftChanged ? f.draftChanged() : draftValue(f) !== initial[i];
      return changed && !f.matches(":disabled") ? [[i, draftValue(f)]] : [];
    });
    const incomplete = () => fields.some(f => f.validity?.badInput || f.draftInvalid?.());
    // The bound editor owns the receipt format. Store it atomically with
    // these entries and restore it only after verifying this draft revision.
    const withReceipt = (entries, stamp) => JSON.stringify({entries, ...stamp});
    // Snapshot the payload with its sparse entries, never from a later edit
    // (e.g. while the IME is active). Compute its key only when actually saving.
    function encode(entries) {
      if (!receipt) return JSON.stringify(entries);
      const payload = receipt.read();
      return async () => {
        const stamp = await receipt.snapshot(payload);
        if (!stamp) throw new Error();
        return withReceipt(entries, stamp);
      };
    }
    function restored(value, choose) {
      let entries, stamp;
      try {entries = JSON.parse(value);} catch {entries = null;}
      if (receipt?.accepts(entries)) {
        stamp = entries;
        entries = entries.entries;
      }
      const applicable = () => sameOwner() && editable() && structure() && draftRestoreValues(form, fields, entries);
      const restore = el("button", "下書きを復元", "text-button", {type: "button"});
      const discard = el("button", "", "text-button", {type: "button"});
      const message = el("span");
      let checking = false, refused = false, previous;
      function refresh(invalid = incomplete(), changed = changes().length > 0) {
        const blocked = form.draftRestoreBlock?.();
        const state = !editable() ? "unverified" : blocked ? "blocked" : invalid ? "invalid" : changed ? "replace" : checking ? "checking" :
          refused || !applicable() ? "incompatible" : "restore";
        const busy = composing || checking || applying;
        restore.disabled = busy || state !== "restore";
        discard.disabled = busy || invalid || state === "unverified" || state === "blocked";
        if (previous === state) return true;
        previous = state;
        restore.hidden = state !== "restore" && state !== "checking";
        discard.hidden = state === "unverified" || state === "blocked";
        discard.textContent = changed ? "今の入力で置き換える" : "前の下書きを破棄";
        message.textContent = {
          restore: "前の下書きがあります。",
          checking: "前の下書きを確認中…",
          blocked,
          unverified: "元の作業を確認できるまで、前の下書きは復元も置換もできません。",
          replace: "今の入力は未保存です。前の下書きが残っています。",
          invalid: "入力途中のため一時保存できません。前の下書きは残っています。",
          incompatible: "入力欄が変わったため、前の下書きは復元できません。"
        }[state];
        return false;
      }
      restore.onclick = async () => {
        if (!restore.isConnected || !sameOwner() || !refresh() || restore.disabled) return;
        checking = true;
        refresh();
        const verified = await stream.verify();
        checking = false;
        if (!sameOwner()) return display("担当や表示範囲が変わったため復元を止めました。");
        if (!verified || refreshChoice !== refresh) return;
        refresh();
        if (!restore.isConnected || restore.disabled) return;
        applying = true;
        try {
          const values = applicable();
          refused = !values || !applyDraftValues(form, values, sameOwner, applicable, choose);
        } finally {applying = false;}
        if (refused) return refresh();
        if (stamp) receipt.restore(receipt.read(), stamp);
        else if (receipt) active.edit(); // Upgrade an explicitly restored legacy draft.
        if (sameOwner()) fields[entries[0][0]].focus();
      };
      discard.onclick = () => {
        // Never switch a visible discard to a replacement (or vice versa) on the same click.
        if (!discard.isConnected || !sameOwner() || !refresh() || discard.disabled) return;
        if (!active.edit()) return;
        const next = fields[changes()[0]?.[0] ?? 0];
        refreshChoice = null;
        display("");
        choose("replace");
        if (sameOwner() && next.isConnected) next.focus();
      };
      // #1980 復元・置換を選ぶ前に、下書きで実際に変わる欄だけを今の入力と並べて示す。
      // 同じ内容の欄は復元しても変わらないので出さない。欄を特定できる情報だけを載せ、本文は短く切る。
      const shorten = value => {
        if (typeof value === "boolean") return value ? "する" : "しない";
        const text = String(value ?? "").replace(/\s+/g, " ").trim();
        return text.length > 40 ? text.slice(0, 40) + "…" : text || "（空欄）";
      };
      const draftDiffDetails = () => {
        if (!Array.isArray(entries) || !entries.length) return null;
        const rows = [];
        for (const [i, text] of entries) {
          const field = fields[i];
          if (!field) continue;
          const now = field.type === "checkbox" ? Boolean(field.checked) : field.value;
          if (now === text) continue;
          const label = (field.closest("label")?.textContent || "").trim() || field.getAttribute("aria-label") || field.name || `欄${i + 1}`;
          rows.push({label, draft: text, current: now});
        }
        if (!rows.length) return null;
        const list = el("ul");
        for (const row of rows) list.append(el("li", `${row.label}　下書き：${shorten(row.draft)}　今の入力：${shorten(row.current)}`));
        return el("details", null, "editor-draft-diff", el("summary", `変わる欄を比べる（${rows.length}欄）`), list);
      };
      const diff = draftDiffDetails();
      refreshChoice = refresh;
      refresh();
      display(message, el("div", null, "editor-draft-actions", restore, discard), ...(diff ? [diff] : []));
    }
    function beforeSave() {
      if (editable()) return true;
      deferEdit();
      return false;
    }
    const stream = editorDraftTransport({request, live: sameOwner, restored, beforeSave, audience: audience.audience, status: code => {
      if (code === "cleared") {
        if (pendingRemoval) form.retainDraftRemoval?.(false);
        pendingRemoval = false;
      }
      refreshChoice = null;
      if (applying && code === "saved" && form.draftRestoredNote) return display(form.draftRestoredNote);
      display(states[deferred && code === "ready" ? "unverified" : code] || "");
    }});
    // Pausing an unsent edit advances its revision. An older acknowledgement
    // can update the server version, but cannot mark the new text as saved.
    function retainRemoval(empty) {
      // Returning to the original fields removes the ordinary edit guard. A
      // saved or in-flight copy still needs this form and its original key.
      pendingRemoval = empty && Boolean(form.retainDraftRemoval) && stream.editState().ownsCopy;
      if (pendingRemoval) form.retainDraftRemoval(true);
    }
    function deferEdit() {
      if (!receipt?.locked?.()) retainRemoval(!incomplete() && !changes().length);
      if (pendingRemoval && stream.editState().removing) return;
      deferred = {snapshot: stream.pause(pendingRemoval ? "pendingRemoval" : "unverified")};
      refreshChoice?.();
    }
    function edit(snapshot) {
      const locked = receipt?.locked?.();
      if (locked && !snapshot || !beforeSave()) return false;
      deferred = undefined;
      if (!structure()) {
        stream.stop();
        display("入力欄が変わりました。通常の保存をお使いください。");
        return false;
      }
      // The submit lock makes every field match :disabled. Resume only
      // the exact edit captured before the lock, never infer a deletion.
      if (locked) {
        stream.change(snapshot);
        return true;
      }
      const invalid = incomplete(), values = changes();
      refreshChoice?.(invalid, values.length > 0);
      if (invalid) {stream.pause(); return false;}
      retainRemoval(!values.length);
      if (values.length) stream.change(encode(values));
      else stream.clear({automatic: true});
      return true;
    }
    async function prepareReceipt() {
      const ready = () => !composing && !applying && !deferred && !receipt.locked() && sameOwner() &&
        editable() && structure() && !incomplete();
      if (!ready()) return;
      const entries = changes();
      if (!entries.length) return;
      const save = await stream.prepareReceipt();
      if (save && ready()) return stamp => ready() && save(withReceipt(entries, stamp));
    }
    active = {stream, sameOwner, edit, prepareReceipt, clean: () => structure() && !changes().length,
      refreshChoice: () => refreshChoice?.(), cancelDeferred() {deferred = undefined;}};
    form.refreshDraftAvailability = () => {
      if (bound.signal.aborted || active?.stream !== stream || !sameOwner()) return;
      if (!editable()) {
        if (stream.editState().queued) deferEdit();
        else refreshChoice?.();
        return;
      }
      stream.start();
      if (deferred && !composing && !applying) active.edit(deferred.snapshot);
      else refreshChoice?.();
    };
    if (editable()) stream.start();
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
  listen("focusin", event => {
    begin();
    if (form.draftRestoreBlock && !applying && active?.sameOwner()) active.refreshChoice();
    if (note.isConnected && !note.hidden && note.closest("[hidden]") && !event.target.closest("[hidden]")) {
      placeNotice(event.target);
    }
  });
  listen("beforeinput", begin);
  listen("compositionstart", () => {composing = true; active?.refreshChoice();});
  listen("compositionend", event => {composing = false; update(event);});
  listen("input", update);
  listen("change", update);
  listen("focusout", () => {if (!composing) active?.stream.flush();});
  editorDrafts.set(form, {async retire() {
    if (composing || applying) return false;
    const editor = active;
    if (!editor) return true;
    editor.cancelDeferred();
    const retired = await editor.stream.retire();
    if (editor !== active) return false;
    if (!editor.sameOwner()) {
      display("担当や表示範囲が変わったため一時保存を止めました。");
      return false;
    }
    return retired;
  }, clear(options) {
    if ((options?.leaving || options?.discard) && (composing || applying)) return Promise.resolve(false);
    if (!active) return;
    active.cancelDeferred();
    clearing = active.stream.clear(options);
    return clearing;
  }, stop() {
    finishPress(false);
    bound.abort();
    if (clearing) clearing.finally(() => active.stream.stop());
    else active?.stream.stop();
    note.remove();
  }});
  form.refreshDraftActor = () => {
    finishPress(false);
    if (!active) return;
    const clean = active.clean() && !composing && !form.dataset.unsaved;
    active.stream.stop();
    note.remove();
    if (clean) active = null;
  };
  if (form.contains(document.activeElement)) begin();
  if (receipt) return () => active?.prepareReceipt();
}
