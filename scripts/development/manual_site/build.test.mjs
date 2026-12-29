import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import {cpSync, mkdtempSync, readFileSync, readdirSync, rmSync, symlinkSync, writeFileSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {test} from "node:test";
import {fileURLToPath} from "node:url";
import {runInNewContext} from "node:vm";
import {composePrompt} from "./intake.cjs";
import {escape, readChapter, updates} from "./article.mjs";
import {build, checkReferences, render} from "./build.mjs";
import {editions, readEditions, readGuide} from "./archive.mjs";

const root = fileURLToPath(new URL("../../../", import.meta.url));
const demo = "scripts/development/careboard_demo/cloudflare/site.json";
const index = "index.html";
const demoUrl = "https://machisoi-demo.phcs.workers.dev/";
const origin = "https://github.com/127yuta/machisoi";
const oldOrigins = ["https://github.com/127yuta/hermes-mcs", "https://github.com/yusuketakuma/hermes-mcs"];
const chapters = "digest practice prepare install access today chat patients handoff visits map prescriptions reports settings maintenance help errors".split(" ");
const files = render();
const log = readFileSync(join(root, "CHANGELOG.md"), "utf8");
const [current, ...older] = [...log.matchAll(/^## \[(\d+\.\d+\.\d+)\]/gm)].map(m => "v" + m[1]);
const tags = older.toReversed();
const originalTags = [30, 3, 2, 7, 4, 2].flatMap((count, n) => Array.from({length: count}, (_, p) => `v1.${n}.${p}`));
const originals = JSON.parse(readFileSync(new URL("artwork.json", import.meta.url))).filter(row =>
  row.tags.some(tag => originalTags.includes(tag)));

function workspace(t) {
  const dir = mkdtempSync(join(tmpdir(), "manual-build-"));
  t.after(() => rmSync(dir, {recursive: true, force: true}));
  return dir;
}

function edition(t) {
  const source = workspace(t);
  for (const path of [demo, "docs/guides/manual", "CHANGELOG.md"]) {
    cpSync(join(root, path), join(source, path), {recursive: true});
  }
  for (const file of files.keys()) {
    if (!file.startsWith("images/")) continue;
    const path = file.replace(/^images\//, "docs/screenshots/careboard/");
    cpSync(join(root, path), join(source, path));
  }
  return source;
}

function search(bundle) {
  const data = bundle.get("index-data.js");
  const match = /^window\.manualIndexKey = "([a-f0-9]{64})";\nwindow\.manualIndex = (.+);\n$/.exec(data);
  assert.ok(match);
  assert.ok(!data.includes("<"));
  for (const [name, page] of bundle) {
    if (name.endsWith("index.html")) assert.ok(page.includes(`data-index="${match[1]}"`), name);
  }
  return JSON.parse(match[2]);
}

test("the local handbook has no release identity and exposes only the selected public assets", () => {
  assert.deepEqual(JSON.parse(files.get("version.json")), {tag: null, commit: null});
  assert.match(files.get(index), /開発版/);
  const plates = readdirSync(new URL("artwork", import.meta.url)).filter(name => name.endsWith(".png"));
  assert.equal([...files.keys()].filter(key => key.endsWith(".png")).length, 50 + plates.length);
  assert.equal([...files.keys()].filter(key => key.startsWith("images/") && key.endsWith(".png")).length, 50);
  assert.ok(![...files.keys()].some(key => /\.(md|py|jsonc|mjs|map)$|node_modules/.test(key)));
  assert.ok(files.get("practice/index.html").includes(`href="${demoUrl}"`));
  assert.match(files.get("_headers"), /default-src 'none'/);
  assert.match(files.get("_headers"), /form-action 'none'/);
  assert.match(files.get("404.html"), /href="\/"/);
});

test("digest leads the handbook and troubleshooting codes work without a client script", () => {
  const home = files.get(index);
  assert.ok(home.indexOf('href="./digest/index.html"') < home.indexOf('class="search-trigger large"'));
  assert.equal(search(files)[0].id, "digest");
  assert.match(files.get("digest/index.html"), /class="prose"[\s\S]*href="..\/errors\/index.html"/);
  const errors = search(files).find(page => page.id === "errors");
  for (const code of ["window_stalled", "run_lock_not_acquired", "restore_beyond_journal_horizon"]) {
    assert.ok(errors.sections.some(section => section.text.includes(code)));
    assert.ok(files.get("errors/index.html").includes(`<code>${code}</code>`));
  }
  const link = origin + "/blob/main/docs/guides/UPGRADE_AGENT.md";
  assert.ok(files.get("references/index.html").includes(`href="${link}"`));
  for (const path of [link + "?extra", link.replace("UPGRADE_AGENT", "OTHER"), link.replace("main", "other")]) {
    assert.throws(() => checkReferences(path, "references/index.html"), /Unexpected repository/);
  }
  assert.throws(() => checkReferences(link, "index-data.js"), /Unexpected repository/);
});

test("cloud failures and sign-in errors lead to the corresponding troubleshooting steps", () => {
  const {sections} = search(files).find(page => page.id === "errors");
  const cloud = sections.find(section => section.text.includes("payment_required"));
  assert.ok(cloud);
  for (const term of ["402", "429", "支払いの確認が必要", "認証で停止", "料金の確認が必要",
    "一時停止", "手動送信停止", "継続先あり", "Jev"]) {
    assert.ok(cloud.text.includes(term), term);
  }
  const login = sections.find(section => section.text.includes("auth_required"));
  assert.ok(login.text.includes("収集") && login.text.includes("在宅台帳"));
  const html = files.get("errors/index.html").split(`<section aria-labelledby="${cloud.id}">`)[1].split("</section>")[0];
  const payment = html.split("<li>").find(item => item.includes("<code>402</code>")).split("</li>")[0];
  assert.ok(payment.includes("Jev") && payment.includes('href="../references/index.html#CLOUD_LLM"'));
  assert.match(cloud.text, /復元後.*再開前.*利用明細/);
  assert.match(cloud.text, /Jevが止まっても.*Anthropic.*OpenAI.*続く/);
});

test("every chapter, section and screenshot is reachable offline", () => {
  const pages = new Map();
  for (const [file, html] of files) {
    if (!file.endsWith(".html")) continue;
    const ids = [...html.matchAll(/\sid="([^"]+)"/g)].map(match => match[1]);
    assert.equal(new Set(ids).size, ids.length, `duplicate id in ${file}`);
    assert.equal(html.match(/<h1[ >]/g)?.length, 1, file);
    assert.match(html, /<html lang="ja">/);
    pages.set(file, new Set(ids));
  }
  const linked = new Set();
  for (const [file] of pages) {
    const page = files.get(file);
    const base = new URL(file, "https://offline.invalid/manual/");
    for (const [, kind, link] of page.matchAll(/\s(href|src)="([^"]+)"/g)) {
      if (kind === "href" && link === demoUrl && file === "practice/index.html") continue;
      if (file === "references/index.html" && kind === "href" && link.startsWith("https://github.com/")) {
        assert.match(link, /^https:\/\/github\.com\/127yuta\/machisoi\/blob\/main\/docs\/guides\/[A-Z_]+\.md$/);
        assert.ok(readFileSync(join(root, link.split("/main/")[1]), "utf8").length);
        continue;
      }
      const target = new URL(link, base);
      assert.equal(target.origin, base.origin, link);
      if (file !== "404.html") assert.ok(target.pathname.startsWith("/manual/"), link);
      const path = target.pathname.replace(/^\/(?:manual\/)?/, "") || index;
      assert.ok(files.has(path), `${file} → ${link}`);
      if (target.hash) assert.ok(pages.get(path)?.has(target.hash.slice(1)), `${file} → ${link}`);
      linked.add(path);
    }
  }
  for (const file of files.keys()) {
    if (!["_headers", "404.html", "version.json"].includes(file)) assert.ok(linked.has(file), file);
  }
  for (const id of chapters) assert.ok(files.get(index).includes(`${id}/index.html`), id);
  const data = search(files);
  assert.equal(new Set(data.map(p => p.id)).size, data.length);
  const historical = [...pages.keys()].filter(k => /^(archive|updates)\/v[\d.]+\/index\.html$/.test(k));
  assert.equal(historical.length, 2 * tags.length);
  assert.equal(data.length + historical.length, pages.size - 2);
  assert.ok(data.every(entry => !historical.includes(`${entry.id}/index.html`)));
  for (const entry of data) {
    const file = `${entry.id}/index.html`;
    assert.ok(entry.title && entry.lead && entry.sections.length, entry.id);
    for (const s of entry.sections) {
      assert.ok(s.text && s.title && pages.get(file).has(s.id), `${file}#${s.id}`);
    }
  }
});

test("the separate archive and change menus list exactly the formal editions, without current search results in old pages", () => {
  const catalog = files.get("archive/index.html");
  const notes = files.get("updates/index.html");
  assert.deepEqual(tags.slice(0, originalTags.length), originalTags);
  assert.deepEqual(editions.map(row => row.tag), tags);
  const indexLinks = (page, folder) => [...page.split('<details class="version-switch">')[1].split("</details>")[0]
    .matchAll(new RegExp('href="\\.\\./' + folder + '/(v[\\d.]+)/index\\.html"', "g"))].map(link => link[1]);
  for (const page of [files.get(index), files.get("today/index.html"), files.get("setup/index.html")]) {
    assert.match(page, /archive\/index\.html">過去のマニュアル/);
    assert.match(page, /updates\/index\.html">変更点/);
  }
  assert.deepEqual(indexLinks(catalog, "archive"), tags.toReversed());
  assert.deepEqual(indexLinks(notes, "updates"), tags.toReversed());
  assert.equal(catalog.match(/<time datetime="/g).length, tags.length);
  assert.match(catalog, /2026\.09\.22/);
  assert.match(catalog, /v1\.5\.1のマニュアル/);
  assert.equal((catalog.match(/のマニュアル">マニュアルを読む/g) ?? []).length, tags.length);
  let allTopics = 0;
  for (const [n, tag] of tags.entries()) {
    const guide = files.get(`archive/${tag}/index.html`), changes = files.get(`updates/${tag}/index.html`);
    for (const page of [guide, changes]) {
      assert.ok(page.includes(`data-scope="${tag}"`));
      assert.ok(!page.includes("index-data.js"));
      assert.ok(page.includes(`過去版 ${tag}`));
      assert.doesNotMatch(page, /(?:src|href)="(?:https?:|\/\/|javascript:|data:)/i);
    }
    assert.equal(guide.includes("当時のREADME"), n < 7);
    assert.ok(guide.includes(`href="../../updates/${tag}/index.html"`));
    assert.ok(changes.includes(`href="../../archive/${tag}/index.html"`));
    assert.ok(changes.includes(n ? tags[n - 1] + " → " + tag : "最初の正式版"));
    assert.equal(changes.includes('id="changes"'), n > 0);
    assert.ok(!changes.includes("版番号からマニュアルを選ぶ"));
    assert.equal(guide.match(/<section aria-labelledby=/g).length, editions[n].sections.length);
    if (n < originalTags.length) allTopics += editions[n].sections.length;
  }
  assert.equal(allTopics, 2075);
  assert.doesNotMatch(files.get("index-data.js"), /当時のREADME|当時の配布先|過去版 v1\.0\.0/);
  assert.match(files.get("archive/v1.0.0/index.html"), /導入方法/);
  assert.match(files.get("archive/v1.5.1/index.html"), /ケアボードで訪問台帳を使う/);
  assert.doesNotMatch(files.get("archive/v1.5.1/index.html"), /職員名の左の「？」|v1\.5\.2 での変更点を見る/);
});

test("missing or extra editions cannot silently change which two publications are compared", t => {
  const source = edition(t);
  const dest = join(source, "CHANGELOG.md");
  for (const log of [release, releaseWithBooks.replace("## [1.5.1]", "## [1.5.0]"), releaseWithBooks + "\n## [1.0.0]\n"]) {
    writeFileSync(dest, log);
    assert.throws(() => render({source}), /Archived editions/);
  }
});

test("the original illustration set is pinned by edition and digital image, including early caption-only examples", () => {
  const media = [...files.keys()].filter(k => k.startsWith("archive/images/"));
  const legacy = new Set(originals.map(x => x.file));
  assert.equal(legacy.size, 89);
  for (const path of legacy) assert.ok(files.has("archive/images/" + path));
  assert.deepEqual(media.map(path => path.slice(15)).sort(), readdirSync(new URL("artwork", import.meta.url)).sort());
  assert.equal(media.filter(k => k.endsWith(".svg")).length, 62);
  for (const file of media) {
    const digest = createHash("sha256").update(files.get(file)).digest("hex");
    assert.equal(file.slice(15, -4), digest);
  }
  const oldest = files.get("archive/v1.0.0/index.html");
  assert.match(oldest, /画像の説明/);
  for (const tag of ["v1.0.0", "v1.0.1", "v1.0.2"]) {
    assert.doesNotMatch(files.get(`archive/${tag}/index.html`), /archive\/images\//);
  }
  const latest = files.get("archive/v1.5.1/index.html");
  assert.equal(latest.match(/<img src=".*?archive\/images\//g).length, 28);
  assert.equal(latest.match(/<small>画面例 · v1\.5\.0<\/small>/g).length, 15);
  assert.doesNotMatch(latest, /<img [^>]*?src="(?:\.\.\/){1,2}images\//);
});

test("the four revised operations have links in both directions, including the old chapter", () => {
  const archived = current !== "v1.5.2";
  const path = archived ? "updates/v1.5.2/index.html" : "updates/index.html";
  const parent = archived ? "../../" : "../";
  const page = files.get(path);
  assert.ok(page.includes("v1.5.1 → v1.5.2"));
  if (archived) {
    const book = files.get("archive/v1.5.2/index.html");
    assert.match(book, /git clone --branch v1\.5\.2 〈当時の配布先は省略〉 ~\/hermes-mcs/);
    assert.equal((book.match(/class="diagram /g) ?? []).length, 19);
    assert.equal(new Set([...book.matchAll(/<img src="(\.\.\/\.\.\/archive\/images\/[^"]+)"/g)].map(m => m[1])).size, 50);
    assert.doesNotMatch(page, /class="examples-link"/);
  }
  for (const name of ["chat", "today", "prescriptions", "map"]) {
    const compare = "compare-" + name;
    const pair = page.split(`<h3 id="${compare}"`)[1]?.split("</dl>")[0];
    assert.ok(pair, name);
    assert.ok(pair.includes(`href="${parent}archive/v1.5.1/index.html#local-chat-s-`));
    const href = pair.match(/class="now"><dt><a href="([^"]+)"/)[1];
    const [link, id] = href.split("#");
    const handbook = archived ? "archive/v1.5.2/index.html" : `${name}/index.html`;
    assert.equal(link, parent + handbook);
    const section = files.get(handbook).split(`aria-labelledby="${id}"`)[1]?.split("</section>")[0];
    assert.ok(section.includes(`href="${parent}${path}#${compare}"`));
  }
  const pastChanges = files.get("updates/v1.5.1/index.html");
  assert.match(pastChanges, /<mark>[^<]+<\/mark>/);
  assert.match(pastChanges, /class="was"><dt><a href="\.\.\/\.\.\/archive\/v1\.5\.0\/index.html#/);
  assert.match(pastChanges, /class="now"><dt><a href="\.\.\/\.\.\/archive\/v1\.5\.1\/index.html#/);
  assert.ok([...files.values()].some(text => typeof text === "string" && text.includes("前の版から利用者向けの手順に変更はありません")));
});

test("archive volumes switch at a validated tag and retain the Git checks in the following editions", () => {
  const source = text => {
    const oid = createHash("sha1").update(`blob ${Buffer.byteLength(text)}\0`).update(text).digest("hex");
    return {oid, lines: [text], documents: {[oid]: [0]}};
  };
  const early = source("# Initial\n\n## 初期版\n\n旧手順");
  const later = source("# Revised\n\n## 次の版\n\n新手順");
  const catalog = [early, later, later].map(({oid}, index) => ({
    id: index + 1, tag: "v2.0." + index, published: "2026-12-25T12:00:00Z", commit: "f".repeat(40),
    documents: {"docs/guides/USER_GUIDE.md": oid},
  }));
  catalog[1].startsVolume = true;
  const names = [];
  const books = readEditions(catalog, early, file => { names.push(file); return later; });
  assert.deepEqual(names, ["passages-v2.0.1.json"]);
  assert.deepEqual(books.map(book => book.sections.at(-1).title), ["初期版", "次の版", "次の版"]);
  assert.throws(() => readEditions(catalog, early, () => ({...later, lines: ["changed"]})), /Git blob/);
  for (const invalid of [{startsVolume: "yes"}, {tag: "../untrusted"}]) {
    assert.throws(() => readEditions([catalog[0], {...catalog[1], ...invalid}], early,
      () => assert.fail("invalid file name was read")), /Invalid archived/);
  }
});

test("the comparison hides both distribution names without changing the installation steps", () => {
  const sample = url => readGuide({"docs/guides/manual/install.md":
    "# 導入\n\n    git clone --branch v1.5.2 " + url + ".git ~/hermes-mcs"})[0];
  const current = sample(origin);
  assert.match(current.text, /git clone --branch v1\.5\.2 〈当時の配布先は省略〉 ~\/hermes-mcs/);
  for (const previous of oldOrigins) assert.deepEqual(sample(previous), current);
  for (const other of [origin + "-other", "https://github.com/example/hermes-mcs"]) {
    assert.ok(sample(other).text.includes(other + ".git"));
  }
  assert.ok(files.get("install/index.html").includes(origin + ".git ~/hermes-mcs"));
});

test("archive sources are immutable data and an edition cannot run markup or use another edition's links", () => {
  const words = "# 昔の操作\n\n## 確認\n\n[同じ章](#確認) と [資料](https://example.invalid/only-there) ![例](https://example.invalid/art.png)";
  const id = createHash("sha1").update(`blob ${Buffer.byteLength(words)}\0`).update(words).digest("hex");
  const catalog = [{tag: "v2.0.1", published: "2026-10-04T17:00:00Z", commit: "e".repeat(40), id: 22,
    documents: {"docs/guides/USER_GUIDE.md": id}}];
  const source = {documents: {[id]: [0]}, lines: [words]};
  const [copy] = readEditions(catalog, source);
  assert.equal(copy.day, "2026-10-05");
  assert.ok(copy.sections[1].html.includes(`href="#${copy.sections[1].id}"`));
  assert.doesNotMatch(copy.sections[1].html, /example\.invalid/);
  assert.throws(() => readEditions(catalog, {...source, lines: [words + " "]}), /Git blob/);
  assert.throws(() => readEditions(catalog, {...source, lines: []}), /Missing archived/);
  assert.throws(() => readEditions([...catalog, ...catalog], source), /Invalid archived/);
  assert.throws(() => readEditions([{...catalog[0], documents: {"../hidden.md": id}}], source), /archived path/);
  assert.throws(() => readGuide({"README.md": "# 見出し\n\n<script>throw Error()</script>"}), /markup/);
});

test("every example and diagram links back to the section that explains it", () => {
  const gallery = files.get("screens/index.html");
  const seen = new Set();
  let diagrams = 0;
  for (const id of chapters) {
    const html = files.get(id + "/index.html");
    const group = gallery.split('<section aria-labelledby="' + id + '">')[1]?.split("</section>")[0];
    if (["digest", "errors"].includes(id)) {
      assert.equal(group, undefined);
      continue;
    }
    assert.ok(group, id);
    const examples = [...group.matchAll(/<figure class="example[^"]*">([\s\S]*?)<\/figure>/g)];
    const links = [...group.matchAll(/<a href="([^"]+)"><span>図解<\/span>([^<]+)<svg/g)];
    assert.ok(examples.length && links.length, id);
    function section(href) {
      const [path, anchor] = href.split("#");
      assert.equal(path, "../" + id + "/index.html");
      assert.match(anchor, /^s-[a-f0-9]{16}$/);
      return html.split('<section aria-labelledby="' + anchor + '">')[1].split("</section>")[0];
    }
    for (const [, figure] of examples) {
      const [, src, alt] = /<img src="([^"]+)" alt="([^"]+)"/.exec(figure);
      const [, href] = /class="read-step" href="([^"]+)"/.exec(figure);
      assert.ok(section(href).includes('src="' + src + '" alt="' + alt + '"'), src);
      assert.ok(!seen.has(src), src);
      seen.add(src);
    }
    assert.equal(links.length, html.match(/<figure class="diagram /g).length, id);
    for (const [, href, title] of links) {
      assert.ok(section(href).includes("<figcaption><span>図解</span>" + title + "</figcaption>"), title);
      diagrams++;
    }
  }
  assert.equal(seen.size, 50);
  assert.equal(diagrams, 19);
  assert.match(gallery, /画面例50枚と図解19点/);
  assert.match(files.get("map/index.html"), /class="diagram timeline"/);
  assert.match(files.get("map/index.html"), /class="diagram flow"/);
  assert.match(files.get("reports/index.html"), /class="diagram choices"/);
  const map = search(files).find(entry => entry.id === "map");
  assert.ok(map.sections.some(s => s.text.includes("10:45") && s.text.includes("11時のまま")));
});

test("a diagram keeps every plain label and description and rejects unsupported content", () => {
  const parse = text => readChapter("# 見出し\n\n導入\n\n## 一\n\n" + text + "\n\n## 二\n\n次\n\n## 三\n\n最後", {});
  const quote = "> **図解　A & B**\n>\n> 1. **始める** 用意する。\n> 2. **読む** 確認する。";
  const section = parse(quote).sections[0];
  assert.match(section.html, /<span>図解<\/span>A &amp; B<\/figcaption>/);
  assert.match(section.text, /始める 用意する。.*読む 確認する。/);
  assert.match(parse("> 引用").sections[0].html, /<blockquote>/);
  for (const bad of [
    quote.split("\n> 2.")[0], quote + "\n>\n> 補足", quote.replace("A & B", " "),
    quote.replace("A & B", "<i>図</i>"), quote.replace("1. ", "3. "),
    quote.replace("**始める**", "始める"), quote.replace("読む", "[読む](map.md)"),
    quote.replace("用意する。", "<i>準備</i>"), quote.replace("用意する。", "[外部](https://example.invalid/)"),
    quote.replace("確認する。", "![](非掲載.png)"), quote.replace("確認する。", "確認\n>    補足"),
    quote.replace("確認する。", ""), quote.replace("1. ", "1. [ ] "),
    quote + "\n> 3. **三** 三\n> 4. **四** 四\n> 5. **五** 五",
  ]) assert.throws(() => parse(bad), Error, bad);
});

test("a reviewed screenshot must occur in its designated chapter", t => {
  const source = edition(t);
  const path = join(source, "docs/guides/manual/maintenance.md");
  const text = readFileSync(path, "utf8");
  writeFileSync(path, text.replace(/^!\[.*\/update-time\.png\)$/m, ""));
  assert.throws(() => render({source}), /Missing screenshot in its chapter/);
});

test("closing a zoomed screenshot returns focus to its own link without scrolling", () => {
  const viewer = Object.assign(new EventTarget(), {showModal() { this.open = true; }});
  const photo = {replaceChildren(image) { this.image = image; }, scrollTo() {}};
  const nodes = {"#finder": new EventTarget(), "#viewer": viewer, ".photo": photo, "#caption": {}};
  const focused = [];
  const links = ["一覧", "比較"].map(caption => Object.assign(new EventTarget(), {
    dataset: {caption},
    querySelector() { return {cloneNode: () => ({alt: caption + "の例"})}; },
    focus(options) { focused.push([caption, options.preventScroll]); },
  }));
  const document = {
    body: {dataset: {root: "../"}},
    querySelector: key => nodes[key],
    querySelectorAll: key => key === ".enlarge" ? links : [],
  };
  runInNewContext(files.get("main.js"), {document, window: {}});
  for (const link of links) {
    const click = new Event("click", {cancelable: true});
    link.dispatchEvent(click);
    assert.ok(click.defaultPrevented && viewer.open);
    assert.equal(nodes["#caption"].textContent, link.dataset.caption);
    assert.equal(photo.image.alt, link.dataset.caption + "の例");
    assert.equal(photo.image.loading, "eager");
    viewer.open = false;
    viewer.dispatchEvent(new Event("close"));
  }
  assert.deepEqual(focused, [["一覧", true], ["比較", true]]);
});

test("manual search leaves IME keys alone and resets interrupted composition on reopen", () => {
  let followed;
  class Element extends EventTarget {
    href = "";
    append(...children) { this.children = children; }
    focus() { document.activeElement = this; }
    click() { followed = this.href; this.dispatchEvent(new Event("click")); }
  }
  const input = Object.assign(new Element(), {value: ""});
  const finder = Object.assign(new EventTarget(), {
    open: false,
    showModal() { this.open = true; },
    close() { this.open = false; },
  });
  const matches = {
    first: null,
    replaceChildren(...items) { this.first = items[0]?.children[0]; },
    querySelector(selector) { return selector === "a" ? this.first : null; },
  };
  const nodes = {
    "#finder": finder, "#viewer": new Element(), "#query": input, "#matches": matches, "#search-status": {},
  };
  const document = Object.assign(new EventTarget(), {
    activeElement: null,
    body: {dataset: {root: "./", index: "test"}},
    querySelector: selector => nodes[selector], querySelectorAll: () => [], createElement: () => new Element(),
  });
  const manualIndex = [
    {id: "today", title: "今日", label: "今日", lead: "", sections: []},
    {id: "visit", title: "訪問", label: "訪問", lead: "", sections: []},
    ...search(files).filter(row => row.id === "prepare" || row.id === "setup"),
  ];
  runInNewContext(files.get("main.js"), {document, navigator: {}, window: {manualIndexKey: "test", manualIndex}});
  function press(target, key, props = {}) {
    const event = Object.assign(new Event("keydown", {cancelable: true}), {key, ...props});
    target.dispatchEvent(event);
    return event.defaultPrevented;
  }
  function type(value) {
    input.value = value;
    input.dispatchEvent(new Event("input"));
  }

  press(document, "k", {ctrlKey: true});
  type("今日");
  input.dispatchEvent(new Event("compositionstart"));
  type("訪問");
  assert.equal(matches.first?.href, "./today/index.html");
  press(input, "Enter");
  assert.equal(followed, undefined);
  press(input, "ArrowDown");
  assert.equal(press(input, "Escape"), false);
  assert.equal(document.activeElement, input);
  input.dispatchEvent(new Event("compositionend"));
  press(input, "Enter", {keyCode: 229});
  press(input, "Enter", {isComposing: true});
  assert.equal(followed, undefined);
  assert.ok(finder.open);
  press(input, "Enter");
  assert.equal(followed, "./visit/index.html");
  assert.ok(!finder.open);

  press(document, "k", {metaKey: true});
  assert.ok(finder.open);
  input.dispatchEvent(new Event("compositionstart"));
  finder.close(); // Reopen before close fires, without a compositionend event.
  press(document, "k", {ctrlKey: true});
  type("今日");
  finder.dispatchEvent(new Event("close"));
  assert.equal(matches.first?.href, "./today/index.html");
  assert.equal(press(input, "Escape"), true);
  assert.ok(!finder.open);

  press(document, "k", {metaKey: true});
  for (const value of ["Codex", "Claude Code", "claudecode", "Ｃｏｄｅｘ", "プロンプト"]) {
    type(value);
    assert.equal(matches.first?.href, "./setup/index.html", value);
  }
});

test("the questionnaire is linked, offline and restricted to its matching setup page", () => {
  const path = "setup/index.html";
  const page = files.get(path);
  const script = files.get("prompt.js");
  const example = composePrompt({purpose: "new", mode: "standalone", access: "fixed", notice: "off", scope: "assist"});
  const revision = /data-revision="([a-f0-9]{64})"/.exec(page)?.[1];
  assert.ok(revision && script.includes(revision));
  assert.ok(page.includes(`>${escape(example)}</div>`));
  const form = /<form[^>]* hidden>([\s\S]+?)<\/form>/.exec(page)?.[0];
  assert.ok(form);
  assert.match(page, /<button[^>]*class="copy" hidden>/);
  assert.equal(form.match(/<fieldset /g)?.length, 5);
  assert.equal(form.match(/<input /g)?.length, 14);
  assert.equal(form.match(/<input type="radio"[^>]* checked>/g)?.length, 5);
  assert.doesNotMatch(form, /<textarea|<form[^>]+action=|<input (?!type="radio")/);
  for (const [file, text] of files) {
    if (file.endsWith(".html")) assert.equal(text.includes("prompt.js"), file === path, file);
  }
  const title = "インストールするためのプロンプトを作る";
  assert.equal(page.match(/<h1>(.*?)<\/h1>/)[1].replace("<wbr>", ""), title);
  assert.match(page, /<p class="lead">[^<]*Claude CodeやCodex[^<]*インストール[^<]*プロンプト/);
  assert.match(page, /<p class="use">[^<]*全文[^<]*Claude CodeやCodex[^<]*貼り付け/);
  const entry = search(files).find(row => row.id === "setup");
  assert.equal(entry.title, title);
  assert.ok(["Claude Code", "Codex"].every(name => entry.lead.includes(name)));
  for (const id of ["", "install/", "prepare/", "maintenance/"]) {
    const article = files.get(id + index);
    assert.match(article, /class="generate" href="(?:\.{1,2}\/)?setup\/index\.html" aria-describedby="prompt-use"/);
    assert.equal(article.match(/class="generate"[^>]*>[\s\S]*?<span>(.*?)<\/span>/)[1].replace("<wbr>", ""), title);
    assert.match(article, /id="prompt-use">[^<]*Claude CodeやCodex[^<]*貼り付け[^<]*インストール/);
  }
  // Old HTML may outlive the script after a release. No controls may be activated.
  let inspected = false;
  class Element { dataset = {revision: "old"}; }
  runInNewContext(script, {HTMLElement: Element, document: {querySelector(selector) {
    assert.equal(selector, ".worksheet");
    inspected = true;
    return new Element();
  }}});
  assert.ok(inspected);
});

test("a release uses that edition's chapters and changelog while its programs stay outside the build", t => {
  const source = edition(t);
  const tag = "v9.8.7";
  const commit = "7".repeat(40);
  const file = join(source, "docs/guides/manual/today.md");
  writeFileSync(file, readFileSync(file, "utf8").replace(/^# .+/, "# 版別の見出し"));
  writeFileSync(join(source, "CHANGELOG.md"), releaseWithBooks);
  writeFileSync(join(source, "scripts/development/build.mjs"), "throw new Error('not a document')");
  const bundle = render({source, tag, commit});
  assert.deepEqual(JSON.parse(bundle.get("version.json")), {tag, commit});
  const reference = bundle.get("references/index.html");
  assert.ok(reference.includes(`${origin}/blob/${commit}/docs/guides/NOTIFICATION_RECOVERY.md`));
  assert.ok(reference.includes(`${origin}/blob/${commit}/docs/guides/CLOUD_LLM.md`));
  assert.ok(!reference.includes("/blob/main/"));
  const setup = bundle.get("setup/index.html");
  assert.ok(setup.includes("マニュアルの対象版（" + tag + "）のタグ"));
  assert.ok(bundle.get("prompt.js").includes(JSON.stringify(tag)));
  const revision = page => /data-revision="([a-f0-9]{64})"/.exec(page)[1];
  assert.notEqual(revision(setup), revision(files.get("setup/index.html")));
  assert.ok(bundle.get("prompt.js").includes(revision(setup)));
  assert.match(bundle.get("today/index.html"), /<h1>版別の見出し<\/h1>/);
  assert.equal(search(bundle).find(p => p.id === "today").title, "版別の見出し");
  assert.match(bundle.get(index), /v9\.8\.7/);
  const changes = bundle.get("updates/index.html");
  for (const id of ["summary", "before", "upgrade"]) {
    assert.ok(changes.includes(`<h2 id="${id}" tabindex="-1"><small>${tag}</small> `));
  }
  assert.doesNotMatch(bundle.get(index), /開発版/);
  assert.ok(!files.get("today/index.html").includes("版別の見出し"));
  assert.deepEqual(bundle, render({source, tag, commit}));
});

const release = `## [Unreleased]

未発表のお知らせ

## [9.8.7] — 2026-01-12

**予定の確認**

当日の予定です。

> 更新前の注意です。

### 詳しい変更

技術メモは対象外

### 更新時の注意

- [再開方法](https://example.invalid/hidden)を確認
- 確認が済むまで待つ

### 開発者向け

別の技術メモ

## [9.8.6]

**ひとつ前**

前の版です。
`;

// A synthetic head must include the complete prior catalog, as a release build would.
const releaseWithBooks = release.split("## [9.8.6]")[0] + log.slice(log.indexOf(`## [${tags.at(-1).slice(1)}]`));

test("change summaries retain notices, not older editions, links or technical sections", () => {
  const page = updates(release, "v9.8.7");
  assert.deepEqual(page.sections.map(s => s.id), ["summary", "before", "upgrade"]);
  assert.match(page.sections[0].text, /当日の予定です/);
  assert.match(page.sections[1].text, /更新前の注意です/);
  assert.match(page.sections[2].text, /再開方法を確認.*確認が済むまで待つ/);
  assert.doesNotMatch(JSON.stringify(page), /未発表|技術メモ|前の版|example\.invalid/);
  assert.deepEqual(page, updates(release.replaceAll("\n", "\r\n"), null));
  assert.throws(() => updates(release, "v9.8.6"), /newest/);
  assert.throws(() => updates(release + release, "v9.8.7"), /uniquely/);
  assert.throws(() => updates(release.replace("更新時の注意", "別の見出し"), null), /instructions/);
  assert.throws(() => updates(release.replace("予定の確認", "題<!-- 内部の注釈 -->"), null), /plain text/);
  assert.throws(() => updates("## [9.8.7]\n要約なし", "v9.8.7"), /headline/);
  assert.throws(() => updates(release.replace("更新時の注意", "更新時の注意\n\n### 更新時の注意"), null));
  assert.throws(() => updates(release.replace("更新時の注意", "更新時の注意\n\n### 参考"), null));
});

test("figures cannot erase instructions or publish image destinations", () => {
  const image = "![非掲載](https://example.invalid/figure)";
  const changed = release.replace("当日の予定です。", `予定です。${image}補足。\n\n[${image}](https://example.invalid/)\n\n後続の資料`)
    .replace("を確認", `を確認 ${image} 次に照合`);
  const page = updates(changed, null);
  assert.match(page.sections[0].text, /予定です。補足。/);
  assert.match(page.sections[2].text, /再開方法を確認 次に照合.*確認が済むまで待つ/);
  assert.doesNotMatch(JSON.stringify(page), /非掲載|後続の資料|example\.invalid/);
});

test("only plain titles and introductory text can enter the published index", () => {
  const source = "# 題名\n\n前置き\n\n## 最初\n\n手順\n\n## 次\n\n本文\n\n## 結び\n\n最後";
  for (const field of ["題名", "前置き", "最初"]) {
    for (const text of ["", "仮<!-- 注記 -->", "[別](https://example.invalid/)", "![仮](a.png)"]) {
      assert.throws(() => readChapter(source.replace(field, text), {}), Error, `${field}: ${text}`);
    }
  }
  const code = readChapter(source.replace("本文", '`update.mode="off" && tool`'), {});
  assert.equal(code.sections[1].text, 'update.mode="off" && tool');
  const manual = search(files);
  const help = manual.find(page => page.id === "help");
  const loss = help.sections.find(s => s.title.includes("端末の紛失"));
  assert.ok(loss);
  const directory = files.get("references/index.html").split('id="LOCAL_CHAT"')[1].split("</section>")[0];
  assert.ok(directory.includes(`href="../help/index.html#${loss.id}"`));
});

test("invalid edition, missing or unexpected input stops the build", t => {
  const tag = "v9.8.7", commit = "a".repeat(40);
  for (const input of [{tag}, {commit}, {tag: "v1.0.0-beta", commit}, {tag, commit: "abc"},
    {tag: "v01.0.0", commit}, {tag: [tag], commit}]) {
    assert.throws(() => render(input), /stable version/);
  }
  const source = edition(t);
  const site = join(source, demo);
  writeFileSync(site, '{"worker":"machisoi-demo","url":"https://elsewhere.invalid/"}');
  assert.throws(() => render({source}), /demo address/);
  cpSync(join(root, demo), site);
  const path = join(source, "docs/screenshots/careboard/today.png");
  const image = readFileSync(path);
  cpSync(join(root, "docs/screenshots/careboard/visits.png"), path);
  assert.throws(() => render({source}), /Invalid screenshot: today/);
  for (const length of [24, image.length - 12, image.length - 1]) {
    writeFileSync(path, image.subarray(0, length));
    assert.throws(() => render({source}), /Invalid screenshot/);
  }
  image[image.length - 20] ^= 1;
  writeFileSync(path, image);
  assert.throws(() => render({source}), /Invalid screenshot/);
  writeFileSync(path, "a text file");
  assert.throws(() => render({source}), /Invalid screenshot/);
  rmSync(path);
  symlinkSync(join(root, "docs/screenshots/careboard/today.png"), path);
  assert.throws(() => render({source}), /regular input/);
  rmSync(path);
  assert.throws(() => render({source}), /ENOENT/);
});

test("chapter links, figures and structure have to fit the static handbook", () => {
  const chapter = text => readChapter(`# 見出し\n\n導入\n\n## 一\n\n${text}\n\n## 二\n\n次\n\n## 三\n\n最後`, {});
  for (const example of [
    "[外部](https://example.invalid/)", "[別の章](unknown.md)", "[対象外](../OTHER.md)",
    "<!-- non-public notes -->", "<p>HTML</p>", "## 空", "#### 飛び越し",
    "![](../../screenshots/careboard/chat.png)", "![画像](../outside.png)",
    "行内 ![写真](../../screenshots/careboard/chat.png)",
  ]) assert.throws(() => chapter(example), Error, example);
  assert.throws(() => readChapter("## 導入", {}), /title/);
  const html = chapter("[次へ](help.md)と[設定](../SETTINGS.md)").sections[0].html;
  assert.match(html, /href="\.\.\/help\/index\.html"/);
  assert.match(html, /href="\.\.\/references\/index\.html#SETTINGS"/);
});

test("builds have to use a fresh destination and leave old content alone", t => {
  const parent = workspace(t);
  const out = join(parent, "site");
  assert.equal(build({out}), files.size);
  assert.ok(readdirSync(out).includes(index));
  assert.equal(readFileSync(join(out, index), "utf8"), files.get(index));
  writeFileSync(join(out, "unrelated"), "keep");
  assert.throws(() => build({out}), /EEXIST/);
  assert.equal(readFileSync(join(out, "unrelated"), "utf8"), "keep");
});

test("the generated questionnaire updates the copy target and rejects stale answers", async () => {
  // Use the field names and default answers in the published markup.
  const html = files.get("setup/index.html");
  const result = html.slice(html.indexOf('<section id="result"'));
  assert.match(result, /id="standard"[^>]*>[^<]*固定URL[^<]*全文をコピー/);
  assert.ok(result.indexOf('id="copied"') < result.indexOf('id="prompt"'));
  const choices = Object.fromEntries([...html.matchAll(/<input type="radio" name="(\w+)" value="(\w+)" checked>/g)]
    .map(([, key, value]) => [key, value]));
  const groups = Object.keys(choices).map(name => ({name: name + "-group", disabled: false}));
  const active = () => groups.filter(g => !g.disabled).map(g => g.name.slice(0, -6));
  const copied = [];
  const events = {};
  class Control {
    textContent = "";
    hidden = false;
    dataset = {revision: /data-revision="(\w+)"/.exec(html)[1]};
    setAttribute(key) { this[key] = true; }
    removeAttribute(key) { this[key] = false; }
    toggleAttribute(key, on) { this[key] = on; }
    hasAttribute(key) { return !!this[key]; }
    addEventListener(key, fn) { events[key] = fn; }
    querySelector(selector) {
      const name = /input\[name=(\w+)\]/.exec(selector)?.[1];
      return name ? {getAttribute: () => choices[name]} : elements[selector] ?? new Control();
    }
    querySelectorAll(selector) { return selector === "fieldset" ? groups : []; }
  }
  const output = new Control();
  const elements = {"#prompt": output, "#copied": new Control(), "#standard": new Control(), ".use": new Control()};
  const document = {querySelector: () => new Control()};
  const clipboard = {writeText: async text => { copied.push(text); }};
  // Older browsers can read form data without implementing Object.hasOwn.
  const boot = FormData => runInNewContext(`delete Object.hasOwn;\n${files.get("prompt.js")}`, {
    document, window: new Control(), HTMLElement: Control, HTMLButtonElement: Control,
    FormData, navigator: {clipboard},
  });
  output.textContent = composePrompt(choices);
  for (const unavailable of [undefined, class {}, class { constructor() { throw Error("Unavailable"); } }]) {
    boot(unavailable);
    assert.equal(output.textContent, composePrompt(choices));
    assert.ok(!elements["#standard"].hidden);
    assert.deepEqual(Object.keys(events), []);
  }
  boot(class { *[Symbol.iterator]() { for (const key of active()) yield [key, choices[key]]; } });
  assert.equal(elements["#standard"].hidden, true);
  for (const [purpose, count] of [["new", 5], ["update", 2], ["unknown", 1], ["new", 5]]) {
    choices.purpose = purpose;
    events.change();
    assert.equal(active().length, count);
    assert.equal(output.textContent, composePrompt(choices));
    await events.click();
    assert.equal(copied.at(-1), output.textContent);
  }
  choices.purpose = "resume"; // browser restored the radio before firing an event
  await events.click();
  assert.equal(copied.length, 4);
  assert.match(elements["#copied"].textContent, /もう一度コピー/);
  assert.equal(output.textContent, composePrompt(choices));
  await events.click();
  assert.equal(copied[4], output.textContent);
  choices.purpose = "";
  await events.click();
  assert.equal(output.textContent, "");
  assert.equal(copied.length, 5);
  assert.deepEqual(active(), ["purpose"]);
  assert.ok(output.hidden && elements[".use"].hidden);

  choices.purpose = "new";
  events.beforeprint();
  assert.ok(!output.hidden && !elements[".use"].hidden);
  assert.equal(output.textContent, composePrompt(choices));
  // Browser restoration may arrive without a change event while the write is pending.
  for (const next of ["update", "recovery", ""]) {
    let finish;
    clipboard.writeText = text => new Promise((resolve, reject) => {
      copied.push(text);
      finish = next === "update" ? resolve : () => reject(Error("Clipboard unavailable"));
    });
    const pending = events.click();
    assert.equal(copied.at(-1), composePrompt(choices));
    choices.purpose = next;
    finish();
    await pending;
    assert.equal(output.textContent, next ? composePrompt(choices) : "");
    assert.equal(elements[".use"].hidden, !next);
    assert.equal(output.hidden, !next);
    if (next) assert.match(elements["#copied"].textContent, /もう一度コピー/);
    else assert.equal(elements["#copied"].textContent, "");
  }
  assert.equal(copied.length, 8);
});

test("section links survive reordering and reject duplicate names, including Unicode variants", () => {
  function named(titles) {
    const markdown = "# 例\n\n概要\n\n" + titles.map(name => `## ${name}\n\n手順`).join("\n\n");
    return readChapter(markdown, {}).sections.map(s => s.id);
  }
  const ids = named(["準備", "端末の登録", "ヘルプ"]);
  assert.ok(ids.every(id => /^s-[a-f0-9]{16}$/.test(id)));
  assert.deepEqual(named(["端末の登録", "ヘルプ", "準備"]), [ids[1], ids[2], ids[0]]);
  assert.throws(() => named(["準備", "ガ", "カ\u3099"]), /Duplicate section/);
  const quick = [...files.get(index).matchAll(/<a href="\.\/([a-z]+)\/index\.html">([^<]+)<\/a>/g)];
  const menu = Object.fromEntries(search(files).filter(p => p.shortcut).map(p => [p.id, p.shortcut]));
  assert.deepEqual(menu, {errors: "エラーコード集", access: "端末の登録", today: "今日の確認", visits: "訪問メモ", help: "困ったとき"});
  for (const [id, name] of Object.entries(menu)) {
    assert.ok(quick.some(([, target, label]) => id === target && name === label), name);
  }
});

test("public excerpts keep inline code and count Unicode characters like the release writer", () => {
  const entry = title => updates(release.replace("予定の確認", title), null).sections[0].title;
  assert.equal(entry("設定で `check` を選択"), "設定で check を選択");
  assert.equal(entry("🔖".repeat(100)), "🔖".repeat(100));
  assert.throws(() => entry("🔖".repeat(101)), /headline/);
  assert.throws(() => entry("[別資料](https://example.invalid/)"), /plain text/);
});

test("repository addresses stay out of public summaries, code, image labels and search data", t => {
  const source = edition(t);
  const log = join(source, "CHANGELOG.md");
  const address = "https://github.com/example/only-for-editors";
  for (const line of [address, "`" + address + "`", "https://raw.githubusercontent.com/example/page",
    "資料は www.github.com/example/manual です。", "`www.github.com/example/manual`", "github.com/example/manual",
    origin + "/blob/main/file.md", ...oldOrigins]) {
    writeFileSync(log, releaseWithBooks.replace("確認が済むまで待つ", line));
    assert.throws(() => render({source}), /Unexpected repository URL/, line);
  }
  const note = `入手先 (${origin}) と「${origin}.git」を確認。`;
  const publicNote = releaseWithBooks.replace("確認が済むまで待つ", note);
  writeFileSync(log, publicNote);
  const baseline = render({source});
  writeFileSync(log, publicNote.replace("example.invalid/hidden", "github.com/example/page")
    .replace("技術メモは対象外", address));
  const clean = render({source});
  for (const page of ["updates/index.html", "index-data.js"]) {
    assert.equal(clean.get(page), baseline.get(page), page);
    assert.doesNotMatch(clean.get(page), /only-for-editors/);
    assert.ok(clean.get(page).includes(note));
  }
  const article = join(source, "docs/guides/manual/help.md");
  const chapter = readFileSync(article, "utf8");
  for (const label of [address, "github.com/example/manual"]) {
    writeFileSync(article, chapter + `\n\n![例 ${label}](../../screenshots/careboard/chat.png)\n`);
    assert.throws(() => render({source}), /Unexpected repository URL/, label);
  }
});

test("only the exact installation origin is allowed on repository hosts", () => {
  for (const link of ["//github.com/127yuta/machisoi", "github.com/127yuta/machisoi",
    ...oldOrigins, ...oldOrigins.map(url => url + ".git"),
    "raw.githubusercontent.com/example/file", origin + ".git/doc", origin + "-other",
    origin + ".gitx", origin + "?tab=readme", origin + "#notes"]) {
    assert.throws(() => checkReferences(link, "index-data.js"), /Unexpected repository URL/, link);
  }
  for (const previous of oldOrigins) {
    assert.throws(() => checkReferences(previous + "/blob/main/docs/guides/UPGRADE_AGENT.md",
      "references/index.html"), /Unexpected repository URL/);
  }
  checkReferences(`(${origin}.git), ${origin}. 取得元は${origin}です。`, "index-data.js");
  checkReferences("originがgithub.com以外の導入先", "updates/index.html");
  checkReferences("https://notgithub.com/path https://github.com.example.invalid/path", "index-data.js");
});
