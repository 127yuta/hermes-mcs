import {createHash} from "node:crypto";
import {Lexer, Parser, Renderer} from "marked";
import {chapters, guides, screens} from "./book.mjs";

const replacements = {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"};
export function escape(text) {
  return text.replace(/[&<>"']/g, char => replacements[char]);
}

export function pageLink(id, prefix = "../") {
  return id ? `${prefix}${id}/index.html` : `${prefix}index.html`;
}

export function figure(name, alt, dimensions, prefix = "../") {
  const [caption, , version] = screens[name];
  const [width, height] = dimensions[name];
  const file = `${prefix}images/${name}.png`;
  return `<figure class="example${height > width ? " phone" : ""}">
  <a class="enlarge" href="${file}" aria-label="${escape(alt)}を拡大">
    <img src="${file}" alt="${escape(alt)}" width="${width}" height="${height}" decoding="async" loading="lazy">
    <span aria-hidden="true">＋ 拡大</span>
  </a>
  <figcaption>${escape(caption)} <small>画面例 · v${version}</small></figcaption>
</figure>`;
}

// Titles, introductions and alt text are displayed outside the Markdown renderer.
function plain(token) {
  const {text, tokens} = token;
  if (typeof text !== "string" || !text.trim() || !tokens?.length || tokens.some(t => t.type !== "text")) {
    throw new Error("Expected nonempty plain text");
  }
  return text;
}

class ManualRenderer extends Renderer {
  constructor(dimensions) {
    super();
    this.dimensions = dimensions;
    this.guides = new Set();
  }
  /** @returns {string} */
  html() { throw new Error("Raw HTML is not supported in the manual"); }
  heading({depth, tokens}) {
    if (depth !== 3) throw new Error("Unexpected nested heading");
    return `<h3>${this.parser.parseInline(tokens)}</h3>\n`;
  }
  table(token) {
    return `<div class="table-scroll" tabindex="0" role="region" aria-label="表を横にスクロール">${super.table(token)}</div>`;
  }
  /** @returns {string} */
  image() { throw new Error("A screenshot must be in its own paragraph"); }
  paragraph(token) {
    const [first] = token.tokens;
    if (first?.type !== "image" || token.tokens.length !== 1) return super.paragraph(token);
    const match = /^\.\.\/\.\.\/screenshots\/careboard\/([a-z-]+)\.png$/.exec(first.href);
    if (!match || !Object.hasOwn(screens, match[1]) || !first.text.trim()) {
      throw new Error("Use a listed screen example and provide alternative text");
    }
    return figure(match[1], plain(first), this.dimensions);
  }
  link({href, tokens}) {
    const text = this.parser.parseInline(tokens);
    const guide = /^\.\.\/([A-Z_]+)\.md$/.exec(href);
    if (guide && Object.hasOwn(guides, guide[1])) {
      this.guides.add(guide[1]);
      return `<a href="${pageLink("references")}#${guide[1]}">${text}<small>（資料案内）</small></a>`;
    }
    const to = chapters.find(({id}) => href === `${id}.md`);
    if (!to) throw new Error("Unrecognized manual link");
    return `<a href="${pageLink(to.id)}">${text}</a>`;
  }
}

function section(title, html, id) {
  // Index text only. Readers' searches never need to enter an address or a log.
  const text = html.replace(/<[^>]*>/g, " ")
    .replace(/&(?:amp|lt|gt|quot|#39);/g, entity =>
      ({"&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"', "&#39;": "'"})[entity])
    .replace(/\s+/g, " ").trim();
  return {id, title, html, text};
}

export function readChapter(markdown, dimensions) {
  const tokens = Lexer.lex(markdown).filter(t => t.type !== "space");
  const [title, lead, first] = tokens;
  if (title?.type !== "heading" || title.depth !== 1 || lead?.type !== "paragraph"
      || first?.type !== "heading" || first.depth !== 2) {
    throw new Error("Expected a title, a lead paragraph, then sections");
  }
  const sections = [];
  for (let start = 2; start < tokens.length;) {
    const heading = tokens[start];
    if (heading.type !== "heading" || heading.depth !== 2 || !heading.text.trim()) {
      throw new Error("Missing section heading");
    }
    let end = start + 1;
    while (end < tokens.length) {
      const next = tokens[end];
      if (next.type === "heading" && next.depth === 2) break;
      end++;
    }
    if (end === start + 1) throw new Error("Empty section");
    const renderer = new ManualRenderer(dimensions);
    const html = Parser.parse(tokens.slice(start + 1, end), {gfm: true, renderer});
    // Preserve destinations across insertions and reordering, including in open search results.
    const name = plain(heading);
    const id = "s-" + createHash("sha256").update(name.normalize("NFC")).digest("hex").slice(0, 16);
    if (sections.some(other => other.id === id)) throw new Error("Duplicate section title");
    sections.push({...section(name, html, id), guides: renderer.guides});
    start = end;
  }
  if (sections.length < 3 || sections.length > 7) throw new Error("Expected three to seven sections");
  return {title: plain(title), lead: plain(lead), sections};
}

// Only the release headline, short summary and instructions for users are in
// scope. Never copy technical notes, embedded HTML, remote images or their URLs.
class ReleaseRenderer extends ManualRenderer {
  link({tokens}) { return this.parser.parseInline(tokens); }
  image() { return ""; }
  paragraph(token) {
    const text = this.parser.parseInline(token.tokens);
    return text.trim() ? `<p>${text}</p>\n` : "";
  }
}

export function updates(changelog, tag) {
  const editions = [...changelog.matchAll(/^## \[(\d+\.\d+\.\d+)\](?:[ \t].*)?$/gm)];
  const chosen = tag ?? `v${editions[0]?.[1]}`;
  const matches = editions.filter(match => `v${match[1]}` === chosen);
  if (matches.length !== 1 || editions[0] !== matches[0]) {
    throw new Error("The newest CHANGELOG entry must uniquely match the selected edition");
  }
  const body = changelog.slice(editions[0].index + editions[0][0].length, editions[1]?.index).trim();
  const heading = /^\*\*(.+?)\*\*\r?\n/.exec(body);
  if (!heading || heading[1].length > 200 || [...heading[1]].length > 100) {
    throw new Error("Missing release headline or more than 100 characters");
  }
  const intro = body.split(/^### /m, 1)[0].slice(heading[0].length);
  const notes = body.split(/^### 更新時の注意[ \t]*\r?\n/m);
  if (notes.length !== 2) throw new Error("Missing or duplicate update instructions");
  const summary = Lexer.lex(intro).filter(t => t.type !== "space");
  const render = tokens => Parser.parse(tokens, {gfm: true, renderer: new ReleaseRenderer()});
  const opening = [];
  for (const t of summary) {
    if (t.type !== "paragraph" || !render([t]).trim()) break;
    opening.push(t);
  }
  const title = Lexer.lexInline(heading[1]).map(token => {
    if (token.type !== "text" && token.type !== "codespan") throw new Error("Expected plain text or inline code");
    return token.text;
  }).join("");
  if (!title.trim()) throw new Error("Empty release headline");
  const sections = [section(title, render(opening), "summary")];
  const warnings = summary.filter(t => t.type === "blockquote");
  if (warnings.length) sections.push(section("更新する前に", render(warnings), "before"));
  const instructions = notes[1].split(/^### /m, 1)[0];
  sections.push(section("更新時の注意", render(Lexer.lex(instructions)), "upgrade"));
  if (sections.some(item => !item.text)) throw new Error("Empty release section");
  return {
    release: chosen,
    title: `${chosen} の変更点`,
    lead: "この版の変更履歴から、主な変更と更新に関する注意を抜粋しています。お使いの版を確かめてからお読みください。",
    sections,
  };
}
