"use strict";
// システムのお知らせ。変更履歴は文字として並べるだけで、HTMLやリンクとして解釈しない。
const NEWS_OFFER_NOTES = {
  none: "新しい版の確認はまだ行われていません。",
  broken: "新しい版の確認結果を読み取れません。次の確認で作り直します。",
  stale: "新しい版の確認が3日以上行われていません。定期処理の稼働を確認してください。",
  moved: "前回の確認の後に版が変わりました。次の確認までお待ちください。",
};

// 行頭の対象者・操作名だけを強調する。本文や手引きの名前は常に文字として渡す。
function newsLine(tag, line) {
  const lead = /^\*\*([^*]+)\*\*(.*)$/.exec(line);
  if (!lead) return el(tag, line.replaceAll("**", ""));
  return el(tag, null, "", el("strong", lead[1]), lead[2].replaceAll("**", "") || null);
}

// 箇条書きの行だけをリストにし、続きの行は同じ項目へつなげる。
function newsText(text, releaseUrl) {
  const nodes = [];
  let list = null, last = null;
  // The existing full release link leads to these guides. Keep other URLs as plain text.
  const guide = /\[([^\[\]\n]{1,100})\]\((https:\/\/github\.com\/[\w.-]+\/[\w.-]+)\/blob\/(v\d+\.\d+\.\d+)\/(?:docs\/(?:guides|specs)\/[\w-]+|hermes_plugin\/README)\.md(?:#[\w-]+)?\)/g;
  for (const raw of text.split("\n")) {
    const line = raw.replace(guide, (source, label, repo, tag) =>
      releaseUrl === `${repo}/releases/tag/${tag}` ? `変更履歴の「${label}」` : source)
      .replaceAll("`", "");
    if (!line.trim()) {last = null; continue;}
    const bullet = /^- (.*)$/.exec(line);
    if (bullet) {
      if (!list) {list = el("ul"); nodes.push(list);}
      last = newsLine("li", bullet[1]);
      list.append(last);
    } else if (last || (list && /^\s/.test(line))) {
      const target = last || list.lastElementChild;
      target.append(`\n${line.trim().replaceAll("**", "")}`);
      last = target;
    } else {
      list = null;
      nodes.push(newsLine("p", line.trim()));
    }
  }
  return nodes;
}

function newsSection(title, versions, key, {many, heading, url}) {
  const filled = versions.filter(version => version[key]);
  if (!filled.length) return null;
  const box = el("section", null, `news-part news-${key}`, el(heading, title));
  for (const version of filled) {
    if (many) box.append(el("p", `v${version.version}`, "news-version"));
    box.append(...newsText(version[key], url?.endsWith("/releases/tag/v" + version.version) ? url : null));
    if (version.cut?.includes(key)) box.append(el("p", "長いため途中までです。続きは変更履歴の全文にあります。", "hc-quiet"));
  }
  return box;
}

function newsRelease(item, heading = "h5") {
  const versions = [...(item.versions || [])].reverse();
  const target = item.tag?.replace(/^v/, "");
  const missing = target && !versions.some(version => version.version === target);
  // A missing target can still have intermediate updates with steps to follow.
  const many = versions.length > 1 || Boolean(missing);
  const summaries = versions.filter(version => version.summary).map(version => {
    const lead = many ? `v${version.version}　` : "";
    const tail = version.cut?.includes("summary") ? "…（要約の続きは変更履歴の全文にあります）" : "";
    return el("p", lead + version.summary + tail, "news-summary");
  });
  if (missing) summaries.unshift(el("p", `v${target} の変更点を取得できませんでした。変更履歴の全文をご確認ください。`, "state-note"));
  const options = {many, heading, url: item.url};
  const before = item.kind === "updated" ? null : newsSection("更新前にご確認ください", versions, "before", options);
  return {summaries, before, changes: newsChanges(versions, options)};
}

// The office and developer pages use the same reader. The mandatory checks
// stay outside this disclosure. Don't build pages of history until requested.
function newsChanges(versions, options) {
  const {many} = options;
  const kinds = [["features", "新機能", "できるようになること"], ["improvements", "改善", "改善した点"],
    ["fixes", "修正", "直した不具合"], ["notes", "更新時の注意", "更新時の注意"]];
  const parts = kinds.filter(([key]) => versions.some(item => item[key]));
  const omitted = versions.filter(item => kinds.some(([key]) => !item[key] && item.cut?.includes(key)));
  if (!parts.length && !omitted.length) return null;
  const toggle = el("summary", "変更点と注意を読む");
  const details = el("details", null, "news-more", toggle);
  details.ontoggle = () => {
    if (!details.open) return;
    details.ontoggle = null;
    if (omitted.length) {
      const who = many ? omitted.map(item => "v" + item.version).join("、") + "の" : "";
      details.append(el("p", who + "変更点の一部を省略しました。変更履歴の全文で確認できます。", "state-note", {role: "status"}));
    }
    const sections = parts.map(([key, , title]) => [key, newsSection(title, versions, key, options)]);
    if (sections.length > 1) {
      const menu = el("div", null, "news-choices", {role: "group", "aria-label": "表示する変更点"});
      const buttons = [["all", "すべて"], ...parts].map(([key, name]) => {
        const button = el("button", name, "button secondary", {type: "button", "aria-pressed": String(key === "all")});
        button.onclick = () => {
          for (const choice of buttons) choice.setAttribute("aria-pressed", String(choice === button));
          for (const [kind, section] of sections) section.hidden = key !== "all" && kind !== key;
        };
        return button;
      });
      menu.append(...buttons);
      details.append(menu);
    }
    details.append(...sections.map(([, section]) => section));
    const back = el("button", "変更点の先頭へ", "button secondary", {type: "button"});
    const goTop = () => {
      toggle.focus({preventScroll: true});
      toggle.scrollIntoView({block: "start"});
    };
    back.onclick = goTop;
    const close = el("button", "変更点を閉じる", "button secondary news-close", {type: "button"});
    close.onclick = () => {details.open = false; goTop();};
    details.append(el("div", null, "news-end", back, close));
  };
  return details;
}

function newsBody(item) {
  const safeHttps = raw => {
    if (typeof raw !== "string") return null;
    const trimmed = raw.trim();
    if (!trimmed || trimmed.length > 2048 || /[\s\u0000-\u001f\u007f]/.test(trimmed)) return null;
    const match = /^https:\/\/[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+(?::(\d{1,5}))?(?:\/[^\s#?]*)?(?:\?[^\s#]*)?(?:#[^\s]*)?$/.exec(trimmed);
    if (!match) return null;
    if (match[1] !== undefined) {
      const port = Number(match[1]);
      if (!Number.isInteger(port) || port < 1 || port > 65535) return null;
    }
    return trimmed;
  };
  if (["policy_change", "usage_guide", "maintenance", "office_notice"].includes(item.kind)) {
    const nodes = [];
    if (item.status === "retracted") {
      const note = item.status_note
        ? `このお知らせは取り消されました（${item.status_note}）。`
        : "このお知らせは取り消されました。";
      nodes.push(el("p", note, "state-note"));
    } else if (item.status === "corrected") {
      const note = item.status_note
        ? `内容を訂正しました（${item.status_note}）。`
        : "内容を訂正しました。";
      nodes.push(el("p", note, "state-note"));
    }
    const dates = [];
    if (typeof item.effective_on === "string" && item.effective_on.trim()) {
      dates.push(`適用日: ${item.effective_on.trim()}`);
    }
    if (typeof item.expires_on === "string" && item.expires_on.trim()) {
      dates.push(`掲載終了: ${item.expires_on.trim()}`);
    }
    if (dates.length) nodes.push(el("p", dates.join("　"), "hc-quiet"));
    const bodyText = typeof item.body === "string" ? item.body : (typeof item.summary === "string" ? item.summary : "");
    for (const part of bodyText.split(/\n{2,}/)) {
      const trimmed = part.trim();
      if (trimmed) nodes.push(el("p", trimmed, "news-summary"));
    }
    const sourceHref = safeHttps(item.source_url || item.url);
    if (sourceHref) {
      const sourceTitle = typeof item.source_label === "string" && item.source_label.trim()
        ? `出典: ${item.source_label.trim()}` : `出典: ${sourceHref}`;
      nodes.push(el("p", null, "news-link", el("a", sourceTitle,
        null, {href: sourceHref, target: "_blank", rel: "noopener noreferrer"})));
    }
    return nodes;
  }
  const {summaries, before, changes} = ["available", "updated"].includes(item.kind)
    ? newsRelease(item) : {summaries: []};
  const nodes = [
    ...(summaries.length ? summaries : [el("p", item.summary, "news-summary")]),
    item.rolled_back ? el("p", "この版は、前回更新したあとに元へ戻した版です。", "news-returned") : null,
    before,
    changes,
  ];
  if (item.manage) nodes.push(el("p", null, "news-link", el("a", "更新の管理を開く", null, {href: "developer"})));
  const releaseHref = safeHttps(item.url);
  if (releaseHref) {
    nodes.push(el("p", null, "news-link", el("a", "変更履歴の全文（GitHub）",
      null, {href: releaseHref, target: "_blank", rel: "noopener noreferrer"})));
  }
  return nodes.filter(Boolean);
}

function newsEntry(item) {
  const statusChips = [];
  if (item.status === "corrected") statusChips.push(chip("訂正", "warn"));
  else if (item.status === "retracted") statusChips.push(chip("取消", "cancelled"));
  const attrs = {"data-kind": item.kind};
  if (item.status) attrs["data-status"] = item.status;
  const whenText = typeof item.published_on === "string" && item.published_on.trim()
    ? item.published_on.trim() : postTime(item.at);
  return el("article", null, "news-item", attrs,
    el("div", null, "news-head", el("h4", item.title), chip(item.label, item.tone),
      ...statusChips, el("time", whenText, "hc-quiet")),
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
