"use strict";
// The sections of the office screen. Each file that draws one registers it here, so this frame names none of them.
// Loaded before those files; hc and the page helpers of homecare.js are read only when a section is shown.
const officeScreens = {
  items: Object.create(null),
  // available: false sends the reader to the section named by fallback. show receives the options of the link.
  register(key, definition) {
    if (this.items[key]) throw new Error(`duplicate office section: ${key}`);
    this.items[key] = {available: () => true, fallback: "staff", ...definition};
  }
};
function officeSection(key) {
  const requested = key || hc.officeSection, definition = officeScreens.items[requested];
  if (!definition) return "staff";
  return definition.available() ? requested : definition.fallback;
}
// The same registry supplies deep links, keyboard tabs, the compact screen picker and the search of screens.
function officeChoices() {
  return Object.entries(officeScreens.items).filter(([, definition]) => definition.available())
    .sort(([, a], [, b]) => a.order - b.order).map(([key, {label}]) => [key, label]);
}
function officePage(current, ...nodes) {
  const page = el("div", null, "office-page");
  // Carry only the return coordinates between consecutive office pages. Never keep
  // the old panel (or its capture callback) alive through a subsequent section.
  const previous = hc.page?.querySelector(".office-page");
  if (previous?.isConnected && previous.officePlace?.valid()) {
    const {valid, capture, value} = previous.officePlace;
    page.officePlace = {valid, value: capture ? capture() : value};
  }
  const choices = officeChoices();
  const go = async key => {
    if (key === current) return;
    const focus = () => {
      if (hc.mode !== "office" || hc.officeSection !== key || document.activeElement !== document.body) return;
      const root = hc.page?.querySelector(".office-page");
      const compact = root?.querySelector(".office-switch select");
      const target = compact?.getClientRects().length ? compact : root?.querySelector('.tab[aria-selected="true"]');
      target?.focus({preventScroll: true});
    };
    const moving = setScreen("office", {section: key});
    focus();
    await moving;
    focus();
  };
  const strip = tabs(choices, current, go, {label: "事業所の画面", controls: "office-content"});
  const select = pickList(choices);
  select.value = current;
  select.onchange = () => {
    const next = select.value;
    select.value = current;  // The current name stays put if a draft prevents navigation.
    return go(next);
  };
  const picker = el("label", null, "office-switch", el("span", "事業所"), select);
  const body = el("div", null, "office-content", {id: "office-content", role: "tabpanel",
    "aria-label": officeScreens.items[current].label}, ...nodes);
  page.append(strip, picker, body);
  return page;
}
function officeLoading(key) {
  const name = officeScreens.items[key].label;
  hcMain(officePage(key, el("p", `${name}を読み込んでいます…`, "state-note is-loading", {role: "status"})));
}
function officeReadProblem(key, options, current = null) {
  const {label: name, show} = officeScreens.items[key];
  hcMain(officePage(key, readProblem(`${name}を読み込めませんでした。`, null, () => show(options), current)));
}

function showOffice(options = {}) {
  hc.officeSection = officeSection(options.section);
  return officeScreens.items[hc.officeSection].show(options);
}
if (typeof hcScreens !== "undefined") {
  hcScreens.register("office", {label: "事業所", order: 80, navGroup: "office", show: options => showOffice(options), available: () => hc.enabled});
}
if (typeof hcNav !== "undefined") {
  hcNav.officeSection = (...args) => officeSection(...args);
}
