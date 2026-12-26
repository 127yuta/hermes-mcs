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

export function imageLink(file, caption, alt, width, height, origin, cover = false) {
  const loading = cover ? 'fetchpriority="high"' : 'decoding="async" loading="lazy"';
  return `<a class="enlarge" href="${file}" data-caption="${escape(caption)}"
      aria-label="${escape(alt)}を拡大（${escape(origin)}）">
    <img src="${file}" alt="${escape(alt)}" width="${width}" height="${height}" ${loading}>
    <span aria-hidden="true"><small>${escape(origin)}</small><b>＋ 拡大</b></span>
  </a>`;
}

export function picture(name, alt, dimensions, cover = false) {
  const [caption, , version] = screens[name];
  const [width, height] = dimensions[name];
  const file = `${cover ? "." : ".."}/images/${name}.png`;
  return imageLink(file, caption, alt, width, height, `画面例 · v${version}`, cover);
}

export function figure(name, alt, dimensions, step = "") {
  const [width, height] = dimensions[name];
  const caption = escape(screens[name][0]);
  const label = step ? `<a class="read-step" href="${escape(step)}">${caption}<span>手順へ →</span></a>` : caption;
  return `<figure class="example${height > width ? " phone" : ""}">
    ${picture(name, alt, dimensions)}
    <figcaption>${label}</figcaption>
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

// The Markdown stays readable in the repository. A numbered list describes
// a sequence or timeline. An unordered list shows independent alternatives.
export function diagram(quote) {
  const blocks = quote.tokens.filter(t => t.type !== "space");
  const [heading, list] = blocks;
  const title = heading?.tokens?.[0];
  if (blocks.length !== 2 || heading?.type !== "paragraph" || heading.tokens.length !== 1
      || title?.type !== "strong" || !title.text.startsWith("図解　")
      || list?.type !== "list" || list.loose || (list.ordered && list.start !== 1)
      || list.items.length < 2 || list.items.length > 4) {
    throw new Error("Expected a diagram title and two to four items");
  }
  const name = plain(title).slice(3).trim();
  if (!name) throw new Error("Missing diagram title");
  const entries = list.items.map(item => {
    const [line] = item.tokens;
    const [label, body] = line.tokens ?? [];
    if (item.task || item.tokens.length !== 1 || line.type !== "text" || line.tokens?.length !== 2
        || label?.type !== "strong" || body?.type !== "text" || !body.text.trim() || body.text.includes("\n")) {
      throw new Error("Expected a bold diagram label and a plain description");
    }
    return [plain(label), body.text.trim()];
  });
  const timed = entries.every(([label]) => /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(label));
  const kind = !list.ordered ? "choices" : timed ? "timeline" : "flow";
  const tag = list.ordered ? "ol" : "ul";
  const rows = entries.map(([label, body], i) => {
    const number = kind === "flow" ? `<span class="step" aria-hidden="true">${i + 1}</span>` : "";
    return `<li>${number}<strong>${escape(label)}</strong><span>${escape(body)}</span></li>`;
  });
  return {name, html: `<figure class="diagram ${kind}">
    <figcaption><span>図解</span>${escape(name)}</figcaption>
    <${tag} role="list">${rows.join("")}</${tag}>
  </figure>\n`};
}

export class GuideRenderer extends Renderer {
  table(token) {
    return `<div class="table-scroll" tabindex="0" role="region" aria-label="表を横にスクロール">${super.table(token)}</div>`;
  }
}

class ManualRenderer extends GuideRenderer {
  constructor(dimensions) {
    super();
    this.dimensions = dimensions;
    this.guides = new Set();
    this.examples = [];
    this.diagrams = [];
  }
  /** @returns {string} */
  html() { throw new Error("Raw HTML is not supported in the manual"); }
  blockquote(token) {
    if (!this.dimensions || !token.text.startsWith("**図解")) return super.blockquote(token);
    const {name, html} = diagram(token);
    this.diagrams.push(name);
    return html;
  }
  heading({depth, tokens}) {
    if (depth !== 3) throw new Error("Unexpected nested heading");
    return `<h3>${this.parser.parseInline(tokens)}</h3>\n`;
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
    const name = match[1], alt = plain(first);
    this.examples.push({name, alt});
    return figure(name, alt, this.dimensions);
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

export function anchor(name) {
  return "s-" + createHash("sha256").update(name.normalize("NFC")).digest("hex").slice(0, 16);
}

export function section(title, html, id) {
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
    const id = anchor(name);
    if (sections.some(other => other.id === id)) throw new Error("Duplicate section title");
    const {guides, examples, diagrams} = renderer;
    sections.push({...section(name, html, id), guides, examples, diagrams});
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

export function releaseEntries(changelog) {
  const headings = [...changelog.matchAll(/^## \[(\d+\.\d+\.\d+)\](?:[ \t].*)?$/gm)];
  return headings.map((heading, i) => ({
    tag: "v" + heading[1],
    body: changelog.slice(heading.index + heading[0].length, headings[i + 1]?.index).trim(),
  }));
}

export function updates(changelog, tag) {
  const editions = releaseEntries(changelog);
  const chosen = tag ?? editions[0]?.tag;
  if (editions[0]?.tag !== chosen || editions.filter(e => e.tag === chosen).length !== 1) {
    throw new Error("The newest CHANGELOG entry must uniquely match the selected edition");
  }
  return releaseSummary(editions[0]);
}

export function releaseSummary({tag: chosen, body}) {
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
