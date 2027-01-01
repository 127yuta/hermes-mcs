"use strict";
// The shared runtime of the DOM contract checks: a fake DOM, the sandbox the page scripts run in, and the
// helpers every suite uses. Requiring it loads the scripts named in process.argv and runs the load-time asserts.
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
// Insertion reconnects the subtree, matching what a browser reports for isConnected.
// connectByParent (off by default, switched on only inside the checks that need it) follows the
// browser more closely: a new element is disconnected, and an inserted one takes its parent's state.
// Checks assign it, and an assignment to an imported binding cannot reach this module, so it is a global.
globalThis.connectByParent = false;
function reconnect(node) {
  node.isConnected = connectByParent ? Boolean(node.parentNode?.isConnected) : true;
  // A later suite can insert a subtree whose IDs were released while it was detached.
  restoreId(node);
  for (const child of node.children || []) reconnect(child);
}
const dataKey = name => name.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
class Element {
  constructor(tag) {this.tagName = tag; if (tag === "input") this.checked = false; this.children = []; this.className = ""; this.textContent = ""; this.hidden = this.inert = false; this.value = ""; this.scrollTop = 0; this.scrollHeight = 0; this.dataset = {}; this.style = {setProperty(name, value) {this[name] = String(value);}, removeProperty(name) {delete this[name];}}; this.isConnected = !connectByParent; const names = new Set(); this.classList = {add: name => names.add(name), remove: name => names.delete(name), toggle: (name, on) => on ? names.add(name) : names.delete(name), contains: name => names.has(name)};}
  append(...nodes) {for (let node of nodes) {if (typeof node === "string") {const text = new Element("#text"); text.textContent = node; node = text;} if (node.tagName === "fragment") this.append(...node.children); else {if (node.parentNode) node.parentNode.children = node.parentNode.children.filter(x => x !== node); node.parentNode = this; reconnect(node); this.children.push(node);}}}
  prepend(...nodes) {const items = nodes.flatMap(node => node.tagName === "fragment" ? node.children : [node]); for (const item of items) {item.parentNode = this; reconnect(item);} this.children.unshift(...items);}
  replaceChildren(...nodes) {this.children = []; this.append(...nodes);}
  get childElementCount() {return this.children.filter(node => node.tagName !== "#text").length;}
  get firstElementChild() {return this.children[0];}
  get lastElementChild() {return this.children[this.children.length - 1] || null;}
  get firstChild() {return this.children[0];}
  get lastChild() {return this.children[this.children.length - 1] || null;}
  get nextElementSibling() {const siblings = this.parentNode?.children || []; return siblings[siblings.indexOf(this) + 1] || null;}
  get previousElementSibling() {const siblings = this.parentNode?.children || []; return siblings[siblings.indexOf(this) - 1] || null;}
  remove() {if (!this.parentNode) return; this.parentNode.children = this.parentNode.children.filter(node => node !== this); this.parentNode = null; this.isConnected = false;}
  after(node) {if (node.parentNode) node.parentNode.children = node.parentNode.children.filter(x => x !== node); const siblings = this.parentNode.children; node.parentNode = this.parentNode; reconnect(node); siblings.splice(siblings.indexOf(this) + 1, 0, node);}
  before(...nodes) {for (const node of nodes) if (node !== this) this.parentNode?.insertBefore(node, this);}
  insertBefore(node, ref) {
    if (node.parentNode) node.parentNode.children = node.parentNode.children.filter(x => x !== node);
    node.parentNode = this;
    reconnect(node);
    const at = ref ? this.children.indexOf(ref) : -1;
    if (at < 0) this.children.push(node);
    else this.children.splice(at, 0, node);
    return node;
  }
  closest(selector) {for (let node = this; node; node = node.parentNode) if (node.matches?.(selector)) return node; return null;}
  get parentElement() {return this.parentNode || null;}
  get id() {return this._id ?? "";}
  set id(value) {this._id = value; assignedIds.set(value, this);}
  // A data-* attribute and dataset are one value, as in a browser.
  // inert is a reflected boolean, as in a browser: code sets either the property or the attribute.
  setAttribute(name, value) {this[name] = name === "inert" || value; if (name.startsWith("data-")) this.dataset[dataKey(name)] = String(value);}
  getAttribute(name) {if (name === "inert") return this.inert ? "" : null; return name.startsWith("data-") ? this.dataset[dataKey(name)] ?? null : this[name] ?? null;}
  removeAttribute(name) {if (name === "inert") this.inert = false; else delete this[name]; if (name.startsWith("data-")) delete this.dataset[dataKey(name)];}
  removeEventListener(type, handler) {
    const handlers = this.handlers?.[type];
    if (handlers?.delete(handler) && !handlers.size) delete this.listeners[type];
  }
  scrollIntoView(options) {this.scrollOptions = options;}
  select() {}
  // The caret moves where the page puts it, as a text field does.
  setSelectionRange(start, end) {this.selectionStart = start; this.selectionEnd = end;}
  focus() {document.activeElement = this;}
  contains(node) {for (; node; node = node.parentNode) if (node === this) return true; return false;}
  click() {this.onclick?.({preventDefault() {}});}
  cloneNode(deep) {
    const copy = new Element(this.tagName);
    copy.className = this.className; copy.textContent = this.textContent; copy.value = this.value; copy.hidden = this.hidden;
    if (deep) for (const child of this.children) copy.append(child.cloneNode(true));
    return copy;
  }
  get options() {return this.children.filter(node => node.tagName === "option");}
  matches(selector) {
    if (selector === "[name]") return this.name != null;
    if (selector.includes(", ")) return selector.split(", ").some(part => this.matches(part));
    if (selector.endsWith("[open]")) return Boolean(this.open) && this.matches(selector.slice(0, -6));
    const attr = selector.match(/^(.*?)\[data-([a-z-]+)="([^"]*)"\]$/);
    if (attr) {
      const key = attr[2].replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      if (this.dataset?.[key] !== attr[3]) return false;
      selector = attr[1];
      if (!selector) return true;
    }
    // Only aria-* presence ([aria-expanded]): other presence selectors ([hidden], [inert]) keep their old answer.
    const aria = selector.match(/^(.*?)\[(aria-[a-z]+)\]$/);
    if (aria) {
      if (this.getAttribute(aria[2]) == null) return false;
      selector = aria[1];
      if (!selector) return true;
    }
    return selector === this.tagName || (selector.startsWith(".") && this.className.split(" ").includes(selector.slice(1))) || (selector.startsWith('[name="') && this.name === selector.slice(7, -2));}
  querySelector(selector) {return this.querySelectorAll(selector)[0] || null;}
  querySelectorAll(selector) {const out = []; const walk = node => {for (const child of node.children) {if (child.matches && child.matches(selector)) out.push(child); walk(child);}}; walk(this); return out;}
  addEventListener(type, handler) {
    // Validation and dirty tracking both listen to the same form events.
    const handlers = (this.handlers ||= {})[type] ||= new Set();
    handlers.add(handler);
    (this.listeners ||= {})[type] = event => {
      let result;
      for (const callback of handlers) result = callback.call(this, event);
      return result;
    };
  }
  // An event reaches the target's listeners first and then, when it bubbles, each ancestor's, as in a browser.
  dispatchEvent(event) {
    if (event.target == null) event.target = this;
    for (let node = this; node; node = node.parentNode) {
      event.currentTarget = node;
      node.listeners?.[event.type]?.(event);
      if (!event.bubbles || event.propagationStopped) break;
    }
    return !event.defaultPrevented;
  }
  // patient text reaches the page only as textContent, never parsed as HTML
  set innerHTML(value) {throw new Error("innerHTML is not allowed in the local chat UI");}
}
// The page's own events (new Event(...)): the type, whether it bubbles, and the two calls a listener may make.
class StubEvent {
  constructor(type, options = {}) {this.type = type; this.bubbles = Boolean(options.bubbles); this.cancelable = Boolean(options.cancelable); this.defaultPrevented = false; this.propagationStopped = false; this.target = null;}
  preventDefault() {if (this.cancelable) this.defaultPrevented = true;}
  stopPropagation() {this.propagationStopped = true;}
}
// The page shell is created on first lookup. Some of its roots are never appended to body.
const nodes = new Map(), assignedIds = new Map();
const listeners = {};
const document = {
  body: Object.assign(new Element("body"), {dataset: {}}), activeElement: null,
  addEventListener(type, handler) {(listeners[type] ||= []).push(handler);},
  removeEventListener(type, handler) {if (listeners[type]) listeners[type] = listeners[type].filter(callback => callback !== handler);},
  getElementById(id) {
    if (assignedIds.has(id)) return assignedIds.get(id);
    if (!nodes.has(id)) nodes.set(id, new Element("div"));
    return nodes.get(id);
  },
  querySelectorAll: () => [], createElement: tag => new Element(tag), createElementNS: (_, tag) => new Element(tag),
  createTextNode: text => {const node = new Element("#text"); node.textContent = String(text); return node;},
  createDocumentFragment: () => new Element("fragment"),
};
function restoreId(node) {
  const id = node?.id;
  if (id && !assignedIds.has(id)) assignedIds.set(id, node);
}
// Rebuild the index: a discarded input can retain a whole editor and shadow a live control's ID.
// Follow children because replaceChildren leaves old parentNode and isConnected values in place.
function releaseDetachedIds() {
  assignedIds.clear();
  const mounted = new Set([document.body, ...nodes.values()]);
  for (const parent of mounted) {
    restoreId(parent);
    for (const child of parent?.children || []) mounted.add(child);
  }
}
// A shell root must keep its current subtree even before it is added to body below.
{
  const header = document.getElementById("site-header"), group = new Element("div"), child = new Element("input");
  child.id = "mock-input";
  group.append(child);
  header.append(group);
  releaseDetachedIds();
  assert.equal(document.getElementById(child.id), child);
  const temporary = new Element("input");
  temporary.id = child.id;
  releaseDetachedIds();
  assert.equal(document.getElementById(child.id), child, "a discarded duplicate must not hide a mounted control");
  header.replaceChildren();
  releaseDetachedIds();
  assert.equal(document.getElementById("site-header"), header);
  assert.equal(assignedIds.has(child.id), false, "the ID index must release discarded subtrees");
  document.body.append(group);
  assert.equal(document.getElementById(child.id), child, "reinsertion must restore descendant IDs immediately");
  releaseDetachedIds();
  assert.equal(document.getElementById(child.id), child);
  group.remove();
  releaseDetachedIds();
  assert.equal(assignedIds.has(child.id), false);
}
// Polls wait on timers the checks step by hand; dialogs answer what each check sets.
const timers = [];
function Option(text, value) {const option = new Element("option"); option.textContent = text; option.value = value; return option;}
// Columns read lazily when scrolled into view. By default the mock viewport intersects
// everything at observe time; a check can set sandbox.ioIntersects(target, options) to make
// only chosen columns intersect (options.rootMargin tells "near" from "in view") and use
// ioFire() to deliver a later callback, as a scroll would.
const ioInstances = new Set();
class IntersectionObserverMock {
  constructor(callback, options = {}) {this.callback = callback; this.options = options; this.targets = new Set(); ioInstances.add(this);}
  observe(target) {this.targets.add(target); this.callback([{isIntersecting: Boolean(sandbox.ioIntersects(target, this.options)), target}], this);}
  unobserve(target) {this.targets.delete(target);}
  disconnect() {this.targets.clear(); ioInstances.delete(this);}
}
function ioFire(target, isIntersecting, test = () => true) {
  for (const observer of [...ioInstances]) if (observer.targets.has(target) && test(observer.options)) observer.callback([{isIntersecting, target}], observer);
}
// The fixtures are written against the end of 2026. Pin the clock so the contracts do not depend on the day they run.
const PINNED_NOW = Date.UTC(2026, 11, 31, 3, 0, 0);
class PinnedDate extends Date {
  constructor(...args) {args.length ? super(...args) : super(PINNED_NOW);}
  static now() {return PINNED_NOW;}
}
const sandbox = {document, Node: Element, Event: StubEvent, URLSearchParams, Option, location: {}, fetch: () => new Promise(() => {}), setTimeout: step => timers.push(step), clearTimeout: () => {},
  IntersectionObserver: IntersectionObserverMock, ioIntersects: () => true, Date: PinnedDate,
  prompt: () => null, confirm: () => false, alert: () => {}};
// the page keeps no patient data in browser storage; a swallowed throw is still recorded
document.body.append(document.getElementById("site-header"), document.getElementById("sidebar"), document.getElementById("workspace"));
const scopeIcon = new Element("svg");
scopeIcon.className = "scope-icon";
document.getElementById("hc-scope-bar").append(scopeIcon, document.getElementById("hc-scope"));
const createMenu = document.getElementById("hc-create");
createMenu.className = "hc-create";
createMenu.append(new Element("summary"), document.getElementById("create-message"), document.getElementById("create-task"));
const accountMenu = new Element("div");
document.getElementById("viewer-tools").hidden = true;
accountMenu.className = "hc-account-menu";
const actorRow = new Element("label");
actorRow.className = "hc-actor";
actorRow.append(document.getElementById("hc-actor"));
accountMenu.append(actorRow, document.getElementById("account-settings"), document.getElementById("account-system"), document.getElementById("account-login"), document.getElementById("account-logout"));
const accountSummary = new Element("summary");
accountSummary.append(document.getElementById("hc-account-name"), document.getElementById("hc-account-scope"));
document.getElementById("hc-account").append(accountSummary, accountMenu);
const profile = document.getElementById("hc-profile");
profile.append(document.getElementById("hc-bar-help"), document.getElementById("hc-account"));
document.getElementById("hc-tools").append(document.getElementById("hc-modes"), createMenu, document.getElementById("hc-scope-bar"), profile);
document.getElementById("site-header").append(document.getElementById("hc-tools"), document.getElementById("scope-outside"));
document.getElementById("sidebar").append(document.getElementById("close-list"), document.getElementById("patient-browser"));
document.getElementById("patient-browser").append(document.getElementById("patient-form"), document.getElementById("patients"));
document.getElementById("patient-form").append(document.getElementById("patient-search"));
document.getElementById("workspace").inert = false;
const storageUses = [];
for (const name of ["localStorage", "sessionStorage"]) {
  const deny = (use, key) => {storageUses.push(`${name} ${use} ${String(key)}`); throw new Error(`${name} is not allowed in the local chat UI`);};
  sandbox[name] = new Proxy({}, {get: (_, key) => deny("get", key), set: (_, key) => deny("set", key), has: (_, key) => deny("has", key)});
}
// Only the 899px phone breakpoint is answered so a check can exercise the
// navigation and chat listeners together. Withdraw the answer after loading.
const chatBreakpoint = {media: "(max-width: 899px)", matches: false, listeners: new Set(),
  addEventListener(type, handler) {if (type === "change") this.listeners.add(handler);},
  removeEventListener(type, handler) {this.listeners.delete(handler);},
  change(matches) {this.matches = matches; for (const handler of this.listeners) handler({matches, media: this.media});}};
sandbox.matchMedia = query => query === chatBreakpoint.media ? chatBreakpoint : undefined;
vm.createContext(sandbox);
const source = process.argv.slice(2).map(path => fs.readFileSync(path, "utf8")).join("\n");
vm.runInContext(source, sandbox);
delete sandbox.matchMedia;
const originalMobileColumns = sandbox.mobileColumns;
const realApi = sandbox.api, realOpsPost = sandbox.opsPost;
const formatTime = vm.runInContext("fmt", sandbox);
for (const ts of [0, Date.UTC(2025, 11, 31, 14, 59, 59) / 1000, Date.UTC(2025, 11, 31, 15) / 1000, 1793582443.5]) {
  for (const options of [undefined, {}, {year: "numeric", month: "numeric", day: "numeric"},
    {year: "numeric", month: "long", day: "numeric", weekday: "short"}, {month: "numeric", day: "numeric"},
    {hour: "2-digit", minute: "2-digit"}, {year: "numeric", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit"}]) {
    assert.equal(formatTime(ts, options), new Date(ts * 1000).toLocaleString("ja-JP", {timeZone: "Asia/Tokyo", ...options}));
  }
}
assert.equal(formatTime(null), "時刻未取得");
assert.equal(formatTime(NaN, {year: "numeric"}), "時刻未取得");
assert.equal(vm.runInContext("timeFormats.size", sandbox), 5, "formatter keys never include the timestamp");
function content(node) {return [node.textContent, ...node.children.map(content)].join("\n");}
const section = vm.runInContext('contextSection({patient_context:[{text:"糖尿病",subject:"family",evidence:"母に糖尿病の既往あり",details:[]}]})', sandbox);
assert.match(content(section), /対象: 家族/);
assert.match(content(section), /母に糖尿病の既往あり/);
assert.equal(section.children.find(node => node.tagName === "blockquote").textContent, "母に糖尿病の既往あり");
const unknown = vm.runInContext('contextSection({patient_context:[{text:"合成記録",subject:"unspecified",evidence:"合成記録"}]})', sandbox);
assert.match(content(unknown), /本人か家族か未判定/);
const mixed = vm.runInContext('contextSection({patient_context:[{text:"アレルギー：なし",subject:"unspecified",evidence:"アレルギー：なし",source_evidence:"アレルギー：なし\\n訪問しました。体温36.5℃。",scope_note:"続きあり・分類範囲は未確認"}]})', sandbox);
assert.equal(mixed.children.find(node => node.tagName === "blockquote").textContent, "アレルギー：なし");
assert.doesNotMatch(mixed.children.filter(node => node.tagName === "p").map(content).join("\n"), /訪問しました/);
assert.match(content(mixed.children.find(node => node.className === "context-source")), /原文全体（どこまでがこの項目かは未判定）[\s\S]*訪問しました/);
function find(node, test) {if (test(node)) return node; for (const child of node.children || []) {const hit = find(child, test); if (hit) return hit;} return null;}
function findAll(node, test, out = []) {if (test(node)) out.push(node); for (const child of node.children || []) findAll(child, test, out); return out;}
const button = (node, text) => find(node, child => child.tagName === "button" && child.textContent === text);
const tick = () => new Promise(resolve => setImmediate(resolve));

// Both runs use the script list as the source of truth. A missing feature must fail the full configuration.
const pharmacyLoaded = process.argv.slice(2).some(file => /(^|\/)pharmacy[^/]*\.js$/.test(file));

const settle = async () => {for (let i = 0; i < 30; i++) await tick();};
const runTimers = async () => {for (const step of timers.splice(0)) step(); await settle();};
// Recording controls registered by one suite must not answer reads under the next suite's stub.
// The fake DOM keeps a replaced child's isConnected, so make the suite boundary explicit.
function resetAudioParts() {
  const parts = vm.runInContext("typeof audioForget === 'function' ? [...audioRecorders, ...transcriptBoxes] : []", sandbox);
  for (const item of parts) item.box.isConnected = false;
  if (parts.length) vm.runInContext("audioForget()", sandbox);
}
const reply = (data, ok = true, status = ok ? 200 : 400) => ({ok, status, json: async () => data});
// Answers whose outcome the page cannot know: no connection, a bare 5xx from a proxy in front, an unreadable 200.
const lostAnswers = () => [async () => {throw new TypeError("Failed to fetch");},
  async () => ({ok: false, status: 502, json: async () => {throw new SyntaxError("not JSON");}}),
  async () => ({ok: true, status: 200, json: async () => {throw new SyntaxError("not JSON");}})];
// An opened visit also reads the patient's tags. This answers that read with a patient who carries none.
const withoutTags = answer => async (route, params, options) => route === "hc/patient-tags" ?
  {patient_id: params.patient, tags: [], tag_ids: [], choices: [], limit: 5, revision: "0:"} : answer(route, params, options);
const buttonTexts = node => node.children.filter(child => child.tagName === "button").map(child => child.textContent);

module.exports = {Element, StubEvent, nodes, listeners, document, releaseDetachedIds, timers, Option, ioFire, sandbox, storageUses,
  chatBreakpoint, originalMobileColumns, realApi, realOpsPost, content, find, findAll, button, tick,
  pharmacyLoaded, settle, runTimers, resetAudioParts, reply, lostAnswers, withoutTags, buttonTexts};
