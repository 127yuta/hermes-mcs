// Static chapters and links work on their own, including from a local folder.
(() => {
  "use strict";
  const all = selector => document.querySelectorAll(selector);
  const one = selector => document.querySelector(selector);
  const finder = one("#finder");
  const viewer = one("#viewer");
  const input = one("#query");
  const list = one("#matches");
  const status = one("#search-status");
  const {root, scope} = document.body.dataset;
  const menu = one(".navigation-menu");
  if (menu) {
    document.addEventListener("click", event => {
      if (menu.open && (!menu.contains(event.target) || event.target.closest("a"))) menu.open = false;
    });
    document.addEventListener("keydown", event => {
      if (event.key !== "Escape" || !menu.open) return;
      menu.open = false;
      menu.querySelector("summary").focus();
    });
    document.addEventListener("focusin", event => {
      if (menu.open && !menu.contains(event.target)) menu.open = false;
    });
  }

  function normalize(text) {
    return text.normalize("NFKC").toLowerCase().replace(/[ァ-ヶ]/g,
      ch => String.fromCharCode(ch.charCodeAt(0) - 0x60));
  }

  function entries(page) {
    // Search terms are already split on spaces. Match multiword names written as one word, too.
    const title = normalize(page.label + " " + page.title).replace(/\s+/g, "");
    return [{id: "", title: page.title, text: page.lead}, ...page.sections].map(section => ({
      url: scope ? (section.id ? "#" + section.id : "#content")
        : root + page.id + "/index.html" + (section.id ? "#" + section.id : ""),
      label: page.label,
      shortcut: section.id ? "" : normalize(page.shortcut ?? ""),
      text: section.text,
      title: section.title,
      keys: [normalize(section.title), title, normalize(section.text)],
    }));
  }

  function rank(row, terms) {
    if (terms.length === 1 && row.shortcut === terms[0]) return 10;
    let score = 0;
    for (const term of terms) {
      const index = row.keys.findIndex(key => key.includes(term));
      if (index === -1) return 0;
      score += [9, 5, 2][index];
    }
    return score;
  }

  function resultLink(row) {
    const item = document.createElement("li");
    const link = document.createElement("a");
    const heading = document.createElement("b");
    const detail = document.createElement("small");
    const excerpt = document.createElement("span");
    link.href = row.url;
    heading.textContent = row.title;
    detail.textContent = row.label;
    excerpt.textContent = row.text.slice(0, 110);
    link.append(detail, heading, excerpt);
    link.addEventListener("click", () => finder.close());
    item.append(link);
    return item;
  }

  const matchingIndex = "manualIndexKey" in window && window.manualIndexKey === document.body.dataset.index;
  // Only index the edition being read. Historical pages do not load the current guide's index.
  function searchRows() {
    if (scope) {
      const sections = Array.from(all(".prose > section"), item => {
        const {id, textContent: title} = item.firstElementChild;
        const text = item.textContent.trimStart().slice(title.length).trim().replace(/\s+/g, " ");
        return {id, title, text};
      });
      return entries({label: scope, title: one("h1").textContent, lead: one(".lead").textContent, sections});
    }
    return matchingIndex && "manualIndex" in window && Array.isArray(window.manualIndex)
      ? window.manualIndex.flatMap(entries) : [];
  }
  const rows = searchRows();
  function find() {
    const terms = normalize(input.value).trim().split(/\s+/).filter(Boolean);
    if (!terms.length) {
      status.textContent = "言葉を空白で区切ると、両方を含む手順を探せます。";
      list.replaceChildren();
      return;
    }
    const results = rows.map(row => ({row, score: rank(row, terms)}))
      .filter(hit => hit.score).sort((a, b) => b.score - a.score);
    status.textContent = results.length
      ? `${results.length}件の手順が見つかりました`
      : "一致する手順がありません。短い言葉や画面にある名前でお試しください。";
    list.replaceChildren(...results.map(hit => resultLink(hit.row)));
    list.scrollTop = 0;
  }

  let composing = false;
  function openSearch() {
    if (menu) menu.open = false;
    composing = false;
    input.value = "";
    find();
    finder.showModal();
    input.focus();
  }

  if (rows.length && typeof finder.showModal === "function") {
    for (const button of all("[data-search]")) {
      button.hidden = false;
      button.addEventListener("click", openSearch);
    }
    if (/mac/i.test(navigator.platform)) {
      for (const key of all(".search-trigger kbd")) key.textContent = "⌘ K";
    }
    document.addEventListener("keydown", event => {
      if (event.key.toLowerCase() === "k" && !one("dialog[open]") && (event.metaKey || event.ctrlKey)
          && !event.altKey && !event.isComposing && !event.repeat) {
        event.preventDefault();
        openSearch();
      }
    });
    input.addEventListener("compositionstart", () => { composing = true; });
    input.addEventListener("compositionend", () => {
      composing = false;
      find();
    });
    input.addEventListener("input", event => {
      if (!composing && !event.isComposing) find();
    });
    input.addEventListener("keydown", event => {
      if (composing || event.isComposing || event.keyCode === 229) return;
      if (event.key === "Escape") {
        event.preventDefault();
        finder.close();
      }
      if (event.key === "Enter") list.querySelector("a")?.click();
      if (event.key === "ArrowDown") list.querySelector("a")?.focus();
    });
    finder.addEventListener("close", () => {
      if (finder.open) return;
      input.value = "";
      list.replaceChildren();
    });
  }

  for (const button of all("[data-close]")) {
    button.addEventListener("click", () => button.closest("dialog").close());
  }
  for (const dialog of [viewer, finder]) {
    dialog.addEventListener("click", event => {
      if (event.target === dialog) {
        const rect = dialog.getBoundingClientRect();
        if (event.clientX < rect.left || event.clientX > rect.right ||
            event.clientY < rect.top || event.clientY > rect.bottom) dialog.close();
      }
    });
  }

  if (typeof viewer.showModal === "function") {
    for (const link of all(".enlarge")) {
      link.addEventListener("click", event => {
        if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        const image = link.querySelector("img").cloneNode();
        image.loading = "eager";
        one("#caption").textContent = link.dataset.caption || image.alt;
        const photo = one(".photo");
        photo.replaceChildren(image);
        viewer.showModal();
        // Pointer activation in WebKit can leave the focus on the article instead.
        viewer.addEventListener("close", () => {
          if (!viewer.open && !finder.open) link.focus({preventScroll: true});
        }, {once: true});
        photo.scrollTo(0, 0);
      });
    }
  }

  const print = one("[data-print]");
  if (print) {
    print.hidden = false;
    const loadImages = () => Array.from(all(".example img"), image => {
      image.loading = "eager";
      return image;
    });
    window.addEventListener("beforeprint", loadImages);
    print.addEventListener("click", async () => {
      print.disabled = true;
      try {
        await Promise.allSettled(loadImages().map(image => image.decode()));
        window.print();
      } finally {
        print.disabled = false;
      }
    });
  }

  const outline = [...all(".outline a")];
  if (outline.length) {
    const headings = outline.map(link => document.getElementById(link.hash.slice(1)));
    let active;
    function trackSection() {
      let index = headings.findLastIndex(node => node.getBoundingClientRect().top < 135);
      if (window.scrollY + window.innerHeight >= document.documentElement.scrollHeight - 2) {
        const target = outline.findIndex(link => link.hash === location.hash);
        index = target >= 0 && headings[target].getBoundingClientRect().top >= 0 ? target : headings.length - 1;
      }
      if (active === index) return;
      outline[active]?.removeAttribute("aria-current");
      active = index;
      outline[active]?.setAttribute("aria-current", "location");
    }
    window.addEventListener("scroll", trackSection, {passive: true});
    window.addEventListener("resize", trackSection);
    function followLink() {
      const notice = one(".reselect");
      const stale = /^#s(?:\d+|-[0-9a-f]+)$/.test(location.hash)
        && !document.getElementById(location.hash.slice(1));
      if (notice) notice.hidden = !stale;
      if (notice && stale) {
        one(".local-menu").open = true;
        notice.scrollIntoView({block: "center"});
      }
      trackSection();
    }
    window.addEventListener("hashchange", followLink);
    followLink();
    const current = one(".shelf [aria-current]");
    const shelf = one(".shelf");
    if (current && current.offsetTop > shelf.clientHeight - 100) {
      shelf.scrollTop = current.offsetTop - shelf.clientHeight / 2;
    }
  }
})();
