/** Compare public instructions by their headings, independently of line number or layout. */
import {escape as e, pageLink, releaseEntries, releaseSummary, section, updates} from "./article.mjs";
import {editions, readGuide} from "./archive.mjs";

const past = (tag, root) => pageLink("archive/" + tag, root);
const day = item => `<time datetime="${item.day}">${item.day.replaceAll("-", ".")}</time>`;

function groups(items) {
  return Object.entries(Object.groupBy(items.toReversed(), item => item.tag.slice(0, item.tag.lastIndexOf("."))));
}

function directory(items, current) {
  const active = `<div class="current-edition"><strong>このマニュアル　${current}</strong>
    <a href="../index.html">目次</a><a href="../updates/index.html">変更点</a></div>`;
  const sections = groups(items).map(([line, editions]) => {
    const rows = editions.map(item => `<li>
      <div><a href="${past(item.tag, "../")}">${item.tag}</a> ${day(item)}</div>
      <p>${e(item.summary.sections[0].title)}</p>
      <div class="row-actions"><a href="${past(item.tag, "../")}" aria-label="${item.tag}のマニュアル">マニュアルを読む</a>
        <a href="${pageLink("updates/" + item.tag)}" aria-label="${item.tag}の変更点">変更点</a></div>
    </li>`);
    return section(`${line} 系（${rows.length}版）`, `<ul class="edition-list">${rows.join("")}</ul>`, line.replace(".", "-"));
  });
  return {
    title: "過去のマニュアル", sections, intro: active + switcher(items, current, null, "../"),
    lead: `これまでに公開した${items.length}版を新しい順に並べています。お使いの版を選ぶと、当時の手順を読めます。日付は日本時間です。`,
  };
}

function switcher(items, current, selected, root) {
  const versions = [[{tag: current}], ...groups(items).map(([, group]) => group)];
  const folder = selected ? "updates" : "archive";
  const label = selected ? "ほかの版の変更点" : "版番号からマニュアルを選ぶ";
  return `<details class="version-switch"><summary>${label}</summary>
    <div>${versions.map(group => `<div>${group.map(({tag}) => {
      const link = pageLink(tag === current ? (selected ? folder : "") : folder + "/" + tag, root);
      return `<a href="${link}"${tag === selected ? ' aria-current="page"' : ""}>${tag}</a>`;
    }).join("")}</div>`).join("")}</div></details>`;
}

function pair(title, before, after, id = "") {
  const item = (kind, row) => `<div class="${kind}"><dt><a href="${row.url}">${row.tag}の手順</a></dt>
    <dd>${row.text}</dd></div>`;
  return `<li><h3${id ? ` id="${id}" tabindex="-1"` : ""}>${e(title)}</h3><dl class="comparison">${item("was", before)}${item("now", after)}</dl></li>`;
}

// v1.5.2 reorganizes three guides into fifteen chapters. Use reviewed correspondences
// across this boundary rather than reporting every section as removed and added.
const transition = [
  ["スマホで連絡やタスクを作る", "チャット画面で複数の患者を読む",
    "チャットでは「…」を開き、連絡やタスクの追加を選びます。",
    "today", "自分の名前と今日の予定を確かめる",
    "上の「＋」から作成できます。職員名の左の「？」で、各アイコンの説明を開けます。"],
  ["関連する記録を探す", "投稿や添付を検索する",
    "患者の「MCS投稿」から、投稿や添付を検索します。",
    "chat", "言葉から投稿と関連する作業を探す",
    "上の虫眼鏡から「全体検索」を開くと、投稿に加えてタスクや連絡、処方もまとめて探せます。"],
  ["訪問ルートを見直す", "訪問順と帰着時刻を試算する",
    "訪問順と帰着時刻を試算し、含まれなかった訪問を確認します。",
    "map", "登録済みの予定で帰着までを試算する",
    "地図の横で試算に入らなかった理由を読み、位置や移動時間を見直して、もう一度試算します。"],
  ["処方を登録する", "患者情報と処方の登録",
    "患者の処方を登録します。更新前に登録した処方には、調剤の指図は作られません。",
    "prescriptions", "入力を中断するときと登録するとき",
    "新たに処方を登録すると調剤ボードに指図が1件できます。調剤しないときは指図を取り消し、理由を残します。"],
];

function highlights(previous, current, root, mark) {
  const items = transition.map(([title, oldHeading, before, chapter, newHeading, after]) => {
    const left = previous.sections.find(s => s.path.endsWith("/LOCAL_CHAT.md") && s.title === oldHeading);
    const right = current.sections.find(s => s.chapter === chapter && s.title === newHeading);
    if (!left || !right) throw new Error("Missing edition comparison: " + title);
    const id = "compare-" + chapter;
    mark(right, id);
    return pair(title,
      {tag: previous.tag, url: left.url, text: before},
      {tag: current.tag, url: right.url, text: after}, id);
  });
  const gallery = root === "../" ? `<a class="examples-link" href="${pageLink("screens", root)}">画面例と図解で確認する →</a>` : "";
  return section("操作が変わったところ", `<ul class="highlights">${items.join("")}</ul>${gallery}`, "changes");
}

function excerpt(text, other) {
  const chars = Array.from(text), otherChars = Array.from(other);
  let start = 0, end = chars.length, right = otherChars.length;
  while (start < end && chars[start] === otherChars[start]) start++;
  while (end > start && right > start && chars[end - 1] === otherChars[right - 1]) { end--; right--; }
  const from = Math.max(0, start - 32), to = Math.min(end, start + 100);
  const run = (a, b) => e(chars.slice(a, b).join(""));
  const changed = to > start ? `<mark>${run(start, to)}</mark>` : "";
  return (from ? "…" : "") + run(from, start) + changed + run(to, Math.min(end + 32, start + 100))
    + (chars.length > Math.min(end + 32, start + 100) ? "…" : "");
}

function differences(previous, current, mark) {
  const source = items => new Map(items.map(s => [s.key, s]));
  const before = source(previous.sections), after = source(current.sections);
  const items = [];
  for (const key of new Set([...after.keys(), ...before.keys()])) {
    const left = before.get(key), right = after.get(key);
    if (left && right && left.text === right.text && left.title === right.title) continue;
    const id = "change-" + key;
    if (right) mark(right, id);
    if (left && right) {
      const side = (s, other, tag) => ({url: s.url, tag, text: excerpt(s.text, other.text) || "本文なし"});
      const title = left.title === right.title ? right.title : left.title + " → " + right.title;
      items.push(pair(title, side(left, right, previous.tag), side(right, left, current.tag), id));
    } else {
      const {title, url} = left ?? right;
      items.push(`<li id="${id}" tabindex="-1"><span>${left ? "旧版のみ" : "追加"}</span> <a href="${url}">${e(title)}</a></li>`);
    }
  }
  const html = items.length
    ? `<p>同じ見出しの本文を比べ、最初に変わった箇所の前後を抜き出しました。見出しの変更は「旧版のみ」と「追加」に分かれます。</p>
      <ul class="highlights">${items.join("")}</ul>`
    : "<p>前の版から利用者向けの手順に変更はありません。</p>";
  return section(`マニュアルの変更箇所（${items.length}件）`, html, "changes");
}

function changePage(previous, item, latest, switcherHtml, links) {
  const {tag, summary} = item;
  const root = latest ? "../" : "../../";
  const from = previous ? `${previous.tag} → ${tag}` : `${tag}　最初の正式版`;
  const sections = [...summary.sections];
  if (previous) {
    const highlights152 = tag === "v1.5.2" && previous.tag === "v1.5.1";
    const mark = (row, id) => {
      // Several subheadings can have one shared destination in the current book.
      if (!row.path.startsWith("docs/guides/manual/") || links.has(row.url)) return;
      const page = pageLink(latest ? "updates" : "updates/" + tag, root);
      links.set(row.url, {link: page + "#" + id, tag});
    };
    const change = highlights152 ? highlights(previous, item, root, mark) : differences(previous, item, mark);
    // Keep update warnings within reach even when many headings changed.
    sections.splice(highlights152 ? 1 : sections.length, 0, change);
  }
  const manual = latest ? pageLink("", root) : past(tag, root);
  return {...summary, sections, lead: previous ? "直前の正式版から変わった点と、更新時の注意を確認できます。" : "最初に公開した版の概要と注意事項です。",
    intro: `<div class="edition-bar"><strong>${from}</strong><a href="${manual}">${tag}のマニュアル</a></div>
      <nav aria-label="変更点の目次" class="update-nav">${previous ? '<a href="#changes">変更箇所へ</a>' : ""}
        <a href="#${sections.some(s => s.id === "before") ? "before" : "upgrade"}">更新時の注意へ</a>
      </nav>${switcherHtml}`};
}

function historical(item, folder, older, newer, current) {
  const dest = other => pageLink(other === current ? (folder === "archive" ? "" : "updates") : folder + "/" + other, "../../");
  return {
    id: folder + "/" + item.tag, past: item.tag, part: folder === "archive" ? "過去のマニュアル" : "過去の変更点",
    previous: older && {url: dest(older.tag), tag: older.tag},
    next: {url: dest(newer.tag), tag: newer.tag},
  };
}

function guide(item) {
  const {tag, sections, commit} = item;
  const note = sections[0].path === "README.md" ? "この版には独立した利用者ガイドがないため、当時のREADMEを収録しています。" : "";
  const books = sections.filter(s => s.depth === 1);
  const tabs = books.map(s => `<a href="#${s.id}">${e(s.title)}</a>`);
  return {
    title: tag + " のマニュアル", sections,
    lead: `${note}公開当時の手順です。今の画面や導入方法とは異なる場合があります。`,
    intro: `<div class="edition-bar">${day(item)}<a href="${pageLink("updates/" + tag, "../../")}">${tag}の変更点</a>
      <a href="../../index.html">現在のマニュアル</a></div>
      <p class="source-note">掲載を確認できない画像は説明文のみです。外部リンクと旧配布先は省略しています。原稿の版 <code>${commit.slice(0, 9)}</code></p>
      ${books.length > 1 ? `<nav class="book-links" aria-label="収録したガイド">${tabs.join("")}</nav>` : ""}`,
  };
}

function historyLinks(item, root) {
  return {...item, sections: item.sections.map(s => ({
    ...s, key: s.id, url: past(item.tag, root) + "#" + s.id,
    chapter: s.path.split("/").pop().replace(/\.md$/, ""),
  }))};
}

// A new edition may reorder chapters. Compare its original words using the same parser as
// the archive, but link to the section IDs in the live book (including for subheadings).
export function currentTopics(articles) {
  const paths = Object.fromEntries(articles.map(({id, body}) => [`docs/guides/manual/${id}.md`, body]));
  const byChapter = new Map(articles.map(page => [page.id, page.sections]));
  let url;
  return readGuide(paths).map(s => {
    const chapter = s.path.split("/").pop().slice(0, -3);
    if (s.depth === 1) url = pageLink(chapter);
    if (s.depth === 2) {
      const target = byChapter.get(chapter).find(t => t.title.normalize("NFC") === s.title);
      if (!target) throw new Error("Missing section in current guide");
      url = pageLink(chapter) + "#" + target.id;
    }
    return {...s, key: s.id, chapter, url};
  });
}

export function history(changelog, tag, articles) {
  const summary = updates(changelog, tag);
  const entries = releaseEntries(changelog).slice(1).reverse();
  if (entries.length !== editions.length || entries.some((entry, i) => entry.tag !== editions[i].tag)) {
    throw new Error("Archived editions do not match CHANGELOG. Refresh the public guides before release.");
  }
  const current = summary.release;
  const items = editions.map((item, i) => ({...item, summary: releaseSummary(entries[i])}));
  const versions = items.map(item => item.tag).reverse();
  const pastPages = [], comparisons = new Map();
  for (const [i, item] of items.entries()) {
    const previous = items[i - 1], next = items[i + 1] ?? {tag: current};
    const meta = folder => ({...historical(item, folder, previous, next, current), versions});
    pastPages.push({...meta("archive"), ...guide(item)});
    const changes = changePage(previous && historyLinks(previous, "../../"), historyLinks(item, "../../"), false,
      switcher(items, current, item.tag, "../../"), comparisons);
    pastPages.push({...meta("updates"), ...changes});
  }
  const now = {tag: current, summary, sections: currentTopics(articles)};
  const latest = changePage(historyLinks(items.at(-1), "../"), now, true, switcher(items, current, current, "../"), comparisons);
  return {pastPages, archive: directory(items, current), updates: latest, comparisons};
}
