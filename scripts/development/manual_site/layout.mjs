import {escape as e, figure, pageLink, picture} from "./article.mjs";
import {chapters, extras, guides, pages, parts, screens, setupTitle, shortcuts} from "./book.mjs";

const number = n => String(n).padStart(2, "0");
const glyphs = {
  arrow: "M4 12h16m-6-6 6 6-6 6",
  back: "M20 12H4m6-6-6 6 6 6",
  next: "M9 5l7 7-7 7",
  search: "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0Zm-2 5 6 6",
  close: "M5 5l14 14M5 19 19 5",
  print: "M6 9V3h12v6m-12 8H3V9h18v8h-3M6 14h12v7H6zm11-2h1",
  screen: "M3 4h18v13H3zm9 13v3m-4 0h8",
  book: "M12 6C9 4 6 4 2 4v15c4 0 7 0 10 2 3-2 6-2 10-2V4c-4 0-7 0-10 2Zm0 0v15",
  copy: "M9 8h11v13H9zM15 5V3H4v13h2",
  list: "M10 5h10M10 12h10M10 19h10M3 5l1 1 2-2M3 12l1 1 2-2M3 19l1 1 2-2",
  external: "M14 4h6v6m0-6L10 14m1-9H4v15h15v-7",
  menu: "M4 6h16M4 12h16M4 18h16",
  change: "M4 10a8 8 0 1 1 2 8M4 4v6h6m2-3v5l3 2",
};

export function icon(name) {
  return `<svg width="20" height="20" viewBox="0 0 24 24" fill="none" aria-hidden="true" stroke="currentColor"
    stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${glyphs[name]}"/></svg>`;
}

const search = (style = "") => `<button class="search-trigger ${style}" aria-label="マニュアルを検索" data-search hidden>
  ${icon("search")}<span>マニュアルを検索</span><kbd>Ctrl K</kbd>
</button>`;

function nav(current) {
  const item = ({id, label}) =>
    `<a href="${pageLink(id)}"${current === id ? ' aria-current="page"' : ""}>${e(label)}</a>`;
  return `<nav aria-label="すべての章">
    <a class="nav-home" href="${pageLink()}">${icon("book")} マニュアルの目次</a>
    ${parts.map(([name]) => `<h2>${name}</h2>${chapters.filter(c => c.part === name).map(item).join("")}`).join("")}
    <h2>参考</h2>${item({id: "setup", label: setupTitle})}${extras.map(item).join("")}
  </nav>`;
}

function dialogs() {
  return `<dialog id="finder" aria-labelledby="search-title">
    <div class="panel-head"><h2 id="search-title">マニュアルを検索</h2>
      <button class="icon-button" data-close aria-label="検索を閉じる">${icon("close")}</button></div>
    <div class="field">${icon("search")}
      <input type="search" id="query" aria-label="検索語" autocomplete="off" autocapitalize="none"
        spellcheck="false" placeholder="例　${shortcuts.access}、${shortcuts.visits}" maxlength="100" autofocus>
    </div>
    <p id="search-status" role="status"></p><ul id="matches"></ul>
    <p class="privacy">検索語は送信・保存しません。個人情報は入力しないでください。</p>
  </dialog>
  <dialog id="viewer" aria-label="画面例を拡大">
    <div class="panel-head"><p id="caption"></p><button class="icon-button" data-close aria-label="拡大表示を閉じる">${icon("close")}</button></div>
    <div class="photo" tabindex="0" role="region" aria-label="拡大した画像をスクロール"></div>
  </dialog>`;
}

export function frame({id, title, lead, tag, indexKey}, contents) {
  const root = id ? "../" : "./";
  const link = dest => pageLink(dest, root);
  const tab = (dest, text) => `<a href="${link(dest)}"${id === dest ? ' aria-current="page"' : ""}>${text}</a>`;
  const edition = tag ? e(tag) : "開発版";
  return `<!doctype html>
<html lang="ja">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="description" content="${e(lead)}">
  <meta name="referrer" content="no-referrer">
  <title>${e(title)} | まちそい 利用者マニュアル</title>
  <link rel="icon" href="${root}mark.svg" type="image/svg+xml">
  <link rel="stylesheet" href="${root}styles.css">
  <script defer src="${root}index-data.js"></script>
  <script defer src="${root}main.js"></script>${id === "setup" ? '\n  <script defer src="../prompt.js"></script>' : ""}
</head>
<body data-root="${root}" data-index="${indexKey}" id="top" class="${id ? "reading" : "home"}">
<a class="skip" href="#content">本文へ移動</a>
<header class="mast">
  <div class="wrap">
    <a class="brand" href="${link()}"><img src="${root}mark.svg" width="38" height="38" alt="">
      <b>まちそい</b><span>利用者マニュアル</span></a>
    <nav aria-label="主なページ">${tab("", "目次")}${tab("setup", "インストール")}${tab("screens", "画面例")}${tab("updates", "変更点")}</nav>
    <span class="edition">${edition}</span>
    ${search("compact")}
  </div>
</header>
${contents}
<footer>
  <div class="wrap">
    <span>まちそい 利用者マニュアル · ${edition}</span>
    <span>画面例の人物・施設・記録はすべて架空です。</span>
    <a href="#top">ページの上へ ↑</a>
  </div>
</footer>
${dialogs()}
</body></html>
`;
}

// Keep the requested label intact and break at a natural Japanese phrase on narrow screens.
export const promptHeading = setupTitle.replace("のプロンプト", "の<wbr>プロンプト");

function installerLink(root) {
  return `<a class="generate" href="${pageLink("setup", root)}" aria-describedby="prompt-use">
    ${icon("list")}<span>${promptHeading}</span>${icon("arrow")}
  </a>
  <p class="prompt-use" id="prompt-use">Claude CodeやCodexに貼り付けて、まちそいのインストールを依頼できます。</p>`;
}

export function home(edition, dimensions) {
  const title = "まちそいの使い方";
  const lead = "最初の設定から、日々の連絡、訪問後の記録まで。画面を見ながら、順に試せます。";
  const link = id => pageLink(id, "./");
  return frame({id: "", title, lead, ...edition}, `<main id="content" tabindex="-1">
  <div class="cover"><div class="wrap cover-inner">
    <div class="intro">
      <h1>${title}</h1>
      <p>${lead}</p>
      ${search("large")}
      <nav class="quick" aria-label="よく使う手順">
        ${Object.entries(shortcuts).map(([id, name]) => `<a href="${link(id)}">${name}</a>`).join("")}
      </nav>
      ${installerLink("./")}
    </div>
    <figure class="showcase">
      ${picture("today", "まちそいの「今日」に訪問予定、依頼と担当が並ぶ", dimensions, true)}
      <figcaption>今日の予定と依頼 <a href="${link("screens")}">画面例と図解 ${icon("arrow")}</a></figcaption>
    </figure>
  </div></div>
  <div class="wrap directory">
    <div class="section-title">
      <h2>目的から探す</h2>
      <a class="begin" href="${link("practice")}">最初から読む ${icon("arrow")}</a>
    </div>
    <div class="parts">
    ${parts.map(([title, summary, links], i) => `<section>
      <div class="part-title"><span>${number(i + 1)}</span><h3>${title}</h3></div>
      <p>${summary}</p>
      <ul>${links.map(([id, label]) =>
        `<li><a href="${link(id)}">${label}${icon("next")}</a></li>`).join("")}
      </ul>
    </section>`).join("")}
    </div>
    <nav class="extras" aria-label="参考">
      ${extras.map(({id, label}, i) => `<a href="${link(id)}">${icon(["screen", "change", "book"][i])}
        ${label} ${icon("arrow")}</a>`).join("")}
    </nav>
  </div>
</main>`);
}

export function gallery(dimensions, articles) {
  const listed = new Set();
  let count = 0;
  const sections = articles.map(({id, label, sections}) => {
    const figures = [], diagrams = [], text = [];
    for (const part of sections) {
      const step = `${pageLink(id)}#${part.id}`;
      for (const title of part.diagrams) {
        count++;
        text.push(title);
        diagrams.push(`<a href="${step}"><span>図解</span>${e(title)}${icon("arrow")}</a>`);
      }
      for (const {name, alt} of part.examples) {
        if (screens[name][1] !== id || listed.has(name)) continue;
        listed.add(name);
        text.push(screens[name][0], alt);
        figures.push(figure(name, alt, dimensions, step));
      }
    }
    return {id, title: label, text: text.join(" "), html: `<div class="diagram-links">${diagrams.join("")}</div>
      <div class="gallery">${figures.join("")}</div>`};
  });
  if (listed.size !== Object.keys(screens).length) throw new Error("Missing screenshot in its chapter");
  return {title: "画面から探す", sections,
    lead: `画面例${listed.size}枚と図解${count}点を章ごとにまとめました。画像を選ぶと拡大し、画像の下の「手順へ」や図解の見出しを選ぶと、その操作の説明に移ります。`};
}

export function references(articles) {
  const sections = Object.entries(guides).map(([id, title]) => {
    const links = articles.flatMap(page => page.sections
      .filter(part => part.guides.has(id))
      .map(part => ({url: `${pageLink(page.id)}#${part.id}`, title: part.title})));
    const text = `${id}.md`;
    const items = links.map(link => `<li><a href="${link.url}">${e(link.title)}</a></li>`);
    return {id, title, text, html: `<p>詳しい手順が必要なときは、事業所の管理担当者に
      <code>${text}</code> を見せてもらってください。</p>${items.length ? `<ul>${items.join("")}</ul>` : ""}`};
  });
  return {title: "詳しい資料", sections,
    lead: "資料名と、マニュアル内の関連する手順をまとめています。"};
}

function pager(id) {
  const index = pages.findIndex(page => page.id === id);
  return `<nav class="pager" aria-label="前後のページ">
    ${[-1, 1].map(step => {
      const nearby = pages[index + step];
      const text = nearby?.label ?? "マニュアルの目次";
      const arrow = icon(step < 0 ? "back" : "arrow");
      return `<a href="${pageLink(nearby?.id)}">
        <small>${step < 0 ? "前へ" : "次へ"}</small>
        <span>${step < 0 ? arrow : ""}${e(text)}${step > 0 ? arrow : ""}</span>
      </a>`;
    }).join("")}
  </nav>`;
}

export function article(page, edition, demo) {
  const {id, title, part, lead, sections} = page;
  // A bookmark or search result can cross a release while this page loads.
  const version = page.release ? `<small>${e(page.release)}</small> ` : "";
  const position = chapters.findIndex(chapter => chapter.id === id);
  const contents = `<ol>${sections.map(({id, title}) =>
    `<li><a href="#${id}">${e(title)}</a></li>`).join("")}</ol>`;
  const intro = id === "practice" ? `<div class="trial">
    <a href="${demo}" rel="noreferrer">体験版を開く ${icon("external")}</a>
    <p>架空の情報だけを入力してください。${edition.tag ? "" : "公開前は画面例で練習できます。"}</p>
  </div>` : "";
  return frame({...page, ...edition}, `<div class="wrap grid">
  <aside class="shelf">${nav(id)}</aside>
  <main id="content" tabindex="-1">
    <div class="breadcrumb"><a href="../index.html">目次</a>${icon("next")}${part || "参考"}
      ${part ? `<span>${number(position + 1)} / ${chapters.length}</span>` : ""}
      <button data-print hidden>${icon("print")}印刷</button>
    </div>
    <article>
      <h1>${e(title)}</h1>
      <p class="lead">${e(lead)}</p>
      ${intro}
      ${["install", "prepare", "maintenance"].includes(id)
        ? installerLink("../") : ""}
      <p class="reselect" hidden>リンク先の手順が変わりました。このページの目次から選び直してください。</p>
      <details class="local-menu"><summary>${icon("menu")} このページの内容</summary>${contents}</details>
      <div class="prose">
        ${sections.map(section => `<section aria-labelledby="${section.id}">
          <h2 id="${section.id}" tabindex="-1">${version}${e(section.title)}</h2>
          ${section.html}
        </section>`).join("\n")}
      </div>
    </article>
    ${pager(id)}
  </main>
  <nav class="outline" aria-label="このページの内容"><h2>このページの内容</h2>${contents}</nav>
</div>`);
}

export function notFound() {
  // The failing request may be nested arbitrarily deep.
  return `<!doctype html><html lang="ja"><head><meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>ページが見つかりません | まちそい</title><link rel="stylesheet" href="/styles.css">
</head><body><main class="wrap missing"><h1>ページが見つかりません</h1>
  <p>ページの場所が変わった可能性があります。</p><a href="/">まちそい 利用者マニュアルの目次へ</a>
</main></body></html>`;
}
