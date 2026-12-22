"use strict";
// システムのお知らせ。変更履歴は文字として並べるだけで、HTMLやリンクとして解釈しない。
const NEWS_OFFER_NOTES = {
  none: "新しい版の確認はまだ行われていません。",
  broken: "新しい版の確認結果を読み取れません。次の確認で作り直します。",
  stale: "新しい版の確認が3日以上行われていません。定期処理の稼働を確認してください。",
  moved: "前回の確認の後に版が変わりました。次の確認までお待ちください。",
};

// 箇条書きの行だけをリストにし、続きの行は同じ項目へつなげる。強調の記号は外す。
function newsText(text) {
  const nodes = [];
  let list = null, last = null;
  for (const raw of text.split("\n")) {
    const line = raw.replaceAll("**", "").replaceAll("`", "");
    if (!line.trim()) {last = null; continue;}
    const bullet = /^- (.*)$/.exec(line);
    if (bullet) {
      if (!list) {list = el("ul"); nodes.push(list);}
      last = el("li", bullet[1]);
      list.append(last);
    } else if (last || (list && /^\s/.test(line))) {
      const target = last || list.lastElementChild;
      target.append(`\n${line.trim()}`);
      last = target;
    } else {
      list = null;
      nodes.push(el("p", line.trim()));
    }
  }
  return nodes;
}

function newsSection(title, versions, key, {many = false, heading = "h5"} = {}) {
  const filled = versions.filter(version => version[key]);
  if (!filled.length) return null;
  const box = el("section", null, `news-part news-${key}`, el(heading, title));
  for (const version of filled) {
    if (many) box.append(el("p", `v${version.version}`, "news-version"));
    box.append(...newsText(version[key]));
    if (version.cut?.includes(key)) box.append(el("p", "長いため途中までです。続きは変更履歴の全文にあります。", "hc-quiet"));
  }
  return box;
}

function newsBody(item) {
  // The newest version first: it is the one being installed.
  const versions = [...(item.versions || [])].reverse(), many = versions.length > 1;
  const summaries = versions.filter(version => version.summary);
  const nodes = [
    ...(summaries.length ? summaries.map(version => el("p", (many ? `v${version.version}　` : "") + version.summary, "news-summary"))
      : [el("p", item.summary, "news-summary")]),
    item.rolled_back ? el("p", "この版は、前回更新したあとに元へ戻した版です。", "news-returned") : null,
    item.kind === "available" ? newsSection("更新前にご確認ください", versions, "before", {many}) : null,
  ];
  const details = el("details", null, "news-more", el("summary", "変更点と注意を読む"));
  const parts = [newsSection("できるようになること", versions, "features", {many}),
    newsSection("直した不具合", versions, "fixes", {many}), newsSection("更新時の注意", versions, "notes", {many})].filter(Boolean);
  if (parts.length) nodes.push((details.append(...parts), details));
  if (item.manage) nodes.push(el("p", null, "news-link", el("a", "更新の管理を開く", null, {href: "developer"})));
  nodes.push(el("p", null, "news-link", el("a", "変更履歴の全文（GitHub）",
    null, {href: item.url, target: "_blank", rel: "noopener noreferrer"})));
  return nodes.filter(Boolean);
}

function newsEntry(item) {
  return el("article", null, "news-item", {"data-kind": item.kind},
    el("div", null, "news-head", el("h4", item.title), chip(item.label, item.tone),
      el("time", postTime(item.at), "hc-quiet")),
    newsBody(item));
}

// True once every notice is on the screen; false when they or the update records could not be read, or the screen was left.
async function loadSystemNews(box, current) {
  box.replaceChildren(el("h3", "システムのお知らせ"), el("p", "お知らせを読み込んでいます…", "hc-quiet", {role: "status"}));
  let data;
  try {data = await api("ops/system.news");}
  catch (error) {
    if (current()) box.replaceChildren(el("h3", "システムのお知らせ"),
      readProblem("お知らせを読み込めませんでした。", error, () => loadSystemNews(box, current)));
    return false;
  }
  if (!current()) return false;
  const [first, ...rest] = data.items;
  const nodes = [el("h3", "システムのお知らせ")];
  if (data.offer === "current") nodes.push(el("p", `使用中の版は最新です（${postTime(data.checked_at)}に確認）。`, "hc-quiet"));
  else if (NEWS_OFFER_NOTES[data.offer]) nodes.push(el("p", NEWS_OFFER_NOTES[data.offer], "hc-quiet"));
  if (!data.readable) nodes.push(el("p", "更新の記録を読み取れません。過去のお知らせは表示していません。", "hc-quiet"));
  if (first) nodes.push(newsEntry(first));
  else if (data.readable) nodes.push(el("p", "お知らせはありません。", "hc-quiet"));
  if (rest.length) nodes.push(el("details", null, "news-older", el("summary", `以前のお知らせ（${rest.length}件）`), rest.map(newsEntry)));
  box.replaceChildren(...nodes);
  return data.readable === true;
}

// Whether the notices were shown: the notification that led here is marked read only then.
async function openSystemNews() {
  await setScreen("office", {section: "system"});
  const box = $("system-news");
  if (!box) return false;
  box.focus({preventScroll: true});
  box.scrollIntoView({block: "start"});
  return await box.newsShown === true;
}
