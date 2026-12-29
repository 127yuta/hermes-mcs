/** Read data pinned in the generator. Old tags supply neither markup nor executable assets. */
import {createHash} from "node:crypto";
import {readFileSync} from "node:fs";
import {posix} from "node:path";
import {Lexer, Parser} from "marked";
import {anchor, diagram, escape as e, GuideRenderer, imageLink, section} from "./article.mjs";
import {chapters} from "./book.mjs";

const load = name => JSON.parse(readFileSync(new URL(name, import.meta.url), "utf8"));
const publication = /^v(?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*)){2}$/;
const legacy = /^(?:README|docs\/(?:guides\/)?(?:USER_GUIDE|LOCAL_CHAT|EASY_SETUP))\.md$/;
const chapter = /^docs\/guides\/manual\/([a-z][a-z-]*)\.md$/;

const placement = new Map();
export const artwork = new Set();
for (const {path, file, width, height, tags, version} of load("artwork.json")) {
  if (!/^[0-9a-f]{64}\.(?:png|svg)$/.test(file) || !path.endsWith(file.slice(64))
      || ![width, height].every(n => Number.isSafeInteger(n) && n > 0 && n <= 8192)) {
    throw new Error("Invalid historical illustration");
  }
  artwork.add(file);
  for (const tag of tags) {
    if (!placement.has(tag)) placement.set(tag, new Map());
    const pages = placement.get(tag);
    if (pages.has(path)) throw new Error("Duplicate historical illustration");
    pages.set(path, {file, width, height, version});
  }
}

function illustration({file, width, height}, label, origin) {
  const link = imageLink("../../archive/images/" + file, label, label, width, height, origin);
  return `<span class="example past-example">${link}<span class="past-label">${e(label)}</span></span>`;
}

// The v1.5.1 release supplied the same synthetic v1.5.0 gallery as v1.5.0.
const captures = {
  "chat": "チャット", "timeline": "投稿の時系列", "checks": "確認事項", "source": "元の投稿",
  "today": "今日の予定と依頼", "today-phone": "スマホの「今日」", "patients": "患者一覧", "facilities": "施設一覧",
  "patient": "患者情報", "history": "処方履歴", "drug-search": "医薬品の検索", "prescription": "処方入力",
  "visits": "訪問予定", "visit-record": "訪問メモ", "message": "事業所内の連絡",
};

function boardGallery(images) {
  const examples = Object.entries(captures).map(([key, label]) => {
    const image = images.get("docs/screenshots/careboard/" + key + ".png");
    if (!image) throw new Error("Missing historical care board example");
    return illustration(image, label, "画面例 · v1.5.0");
  });
  const html = `<p>この版に付属する、v1.5.0のケアボードの画面です。人物や記録はすべて架空です。</p>
    <div class="gallery">${examples.join("")}</div>`;
  return {...section("ケアボードの画面例（15枚）", html, "board-gallery"), depth: 1, path: "gallery"};
}

function markdown({documents, lines}, oid) {
  const sequence = documents[oid];
  if (!/^[a-f0-9]{40}$/.test(oid) || !Array.isArray(sequence)) throw new Error("Missing archived document");
  const body = sequence.map(n => {
    if (!Number.isSafeInteger(n) || typeof lines[n] !== "string") throw new Error("Missing archived line");
    return lines[n];
  }).join("\n");
  // The Git blob ID is a provenance check, not an authorization mechanism.
  const blob = createHash("sha1").update(`blob ${Buffer.byteLength(body)}\0`).update(body).digest("hex");
  if (blob !== oid) throw new Error("Archived document differs from the published Git blob");
  return body;
}

// Author markup is never passed through. Old destinations and captures can be obsolete.
// Local links can only target headings present in this same edition.
class Reader extends GuideRenderer {
  constructor(path, docs, images) {
    super();
    this.path = path;
    this.docs = docs;
    this.images = images;
  }
  blockquote(token) {
    if (chapter.test(this.path) && token.text.startsWith("**図解")) return diagram(token).html;
    return super.blockquote(token);
  }
  html({raw}) {
    const value = raw.trim();
    const label = /^<details>\s*<summary>([^<>]+)<\/summary>$/.exec(value);
    if (label) return `<p><strong>${e(label[1])}</strong></p>\n`;
    if (/^(?:<!--[\s\S]*-->|<\/details>|<a (?:name|id)="[^"]+">|<\/a>)$/.test(value)) return "";
    if (value === "<name>") return e(value);
    throw new Error("Unknown markup in archived guide");
  }
  link({href, tokens}) {
    const label = this.parser.parseInline(tokens);
    const match = /^([\w./-]+\.md)?(?:#([^#]+))?$/.exec(href);
    if (!match) return label;
    const path = match[1] ? posix.join(posix.dirname(this.path), match[1]) : this.path;
    const target = this.docs.get(path);
    const id = target?.anchors.get(decodeURIComponent(match[2] ?? "").normalize("NFC"));
    return id ? `<a href="#${id}">${label}</a>` : label;
  }
  image({text, href}) {
    const label = text || "当時の画面例";
    if (!this.images) return e(label);
    const image = this.images.get(posix.join(posix.dirname(this.path), href));
    if (image) return illustration(image, label, image.version ? "画面例 · v" + image.version : "当時の資料");
    if (chapter.test(this.path)) throw new Error("Missing illustration from the archived manual");
    return `<span class="past-caption">画像の説明　${e(label)}</span>`;
  }
}

function outline(path, body) {
  const key = posix.basename(path, ".md").toLowerCase().replaceAll("_", "-");
  // Compare both editions without repointing an old command or exposing a partial URL.
  const source = /https:\/\/github\.com\/(?:yusuketakuma\/hermes-mcs|127yuta\/(?:hermes-mcs|machisoi))(?:\.git)?(?:\/[\w./-]+)?(?![\w./:%?#@=+~-])/g;
  const safe = body.replace(source, "〈当時の配布先は省略〉");
  const tokens = Lexer.lex(safe).filter(t => t.type !== "space");
  const anchors = new Map([["", key]]);
  if (tokens[0]?.type !== "heading" || tokens[0].depth !== 1) throw new Error("Missing archived title");
  const topics = [];
  for (const token of tokens) {
    if (token.type !== "heading") {
      topics.at(-1).body.push(token);
      continue;
    }
    const title = token.text.replaceAll("`", "").normalize("NFC");
    const base = title.toLowerCase().replace(/[^\p{L}\p{M}\p{N}\s_-]/gu, "").replace(/\s/g, "-");
    let slug = base, n = 0;
    while (anchors.has(slug)) slug = base + "-" + (++n);
    const id = !topics.length ? key : key + "-" + anchor(slug);
    anchors.set(slug, id);
    topics.push({id, title, depth: token.depth, body: []});
  }
  return {anchors, topics};
}

export function readGuide(paths, images) {
  const docs = new Map();
  for (const [path, source] of Object.entries(paths)) {
    if (!legacy.test(path) && !chapter.test(path)) throw new Error("Unexpected archived path");
    docs.set(path, outline(path, source));
  }
  if (!docs.size) throw new Error("Missing archived guides");
  const order = path => chapters.findIndex(c => path === `docs/guides/manual/${c.id}.md`);
  return [...docs.keys()].sort((a, b) => order(a) - order(b)).flatMap(path => {
    const renderer = new Reader(path, docs, images);
    const words = new Reader(path, docs);
    return docs.get(path).topics.map(({id, depth, title, body}) => {
      const html = Parser.parse(body, {gfm: true, renderer});
      // Captions and controls vary by publication policy. Only compare the words in the source.
      const textOnly = html.includes("past-") ? Parser.parse(body, {gfm: true, renderer: words}) : html;
      return {...section(title, textOnly, id), html, depth, path};
    });
  });
}

export function readEditions(catalog, texts, readVolume = load) {
  const ids = new Set(), tags = new Set();
  return catalog.map(({tag, commit, published, id, documents, startsVolume}) => {
    if (!publication.test(tag) || !/^[a-f0-9]{40}$/.test(commit) || !Number.isSafeInteger(id) || id < 1
        || tags.has(tag) || ids.has(id) || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/.test(published)) {
      throw new Error("Invalid archived release");
    }
    if (startsVolume !== undefined) {
      if (startsVolume !== true || !tags.size) throw new Error("Invalid archived volume");
      texts = readVolume(`passages-${tag}.json`);
    }
    tags.add(tag);
    ids.add(id);
    // GitHub timestamps are UTC. Display the day of publication in Japan even on an overseas builder.
    const day = new Date(Date.parse(published) + 9 * 3600000).toISOString().slice(0, 10);
    const images = placement.get(tag) ?? new Map();
    const paths = Object.fromEntries(Object.entries(documents).map(([p, oid]) => [p, markdown(texts, oid)]));
    const sections = readGuide(paths, images);
    if (tag === "v1.5.0" || tag === "v1.5.1") sections.push(boardGallery(images));
    return {tag, day, commit, sections};
  });
}

export const editions = readEditions(load("editions.json"), load("passages.json"));
