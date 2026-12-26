import assert from "node:assert/strict";
import {cpSync, mkdtempSync, readFileSync, readdirSync, rmSync, symlinkSync, writeFileSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {test} from "node:test";
import {fileURLToPath} from "node:url";
import {runInNewContext} from "node:vm";
import {composePrompt} from "./intake.cjs";
import {escape, readChapter, updates} from "./article.mjs";
import {build, checkReferences, render} from "./build.mjs";

const root = fileURLToPath(new URL("../../../", import.meta.url));
const demo = "scripts/development/careboard_demo/cloudflare/site.json";
const index = "index.html";
const demoUrl = "https://machisoi-demo.phcs.workers.dev/";
const chapters = "practice prepare install access today chat patients handoff visits map prescriptions reports settings maintenance help".split(" ");
const files = render();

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
  assert.equal([...files.keys()].filter(key => key.endsWith(".png")).length, 50);
  assert.ok(![...files.keys()].some(key => /\.(md|py|jsonc|mjs|map)$|node_modules/.test(key)));
  assert.ok(files.get("practice/index.html").includes(`href="${demoUrl}"`));
  assert.match(files.get("_headers"), /default-src 'none'/);
  assert.match(files.get("_headers"), /form-action 'none'/);
  assert.match(files.get("404.html"), /href="\/"/);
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
  assert.equal(data.length, pages.size - 2);
  for (const entry of data) {
    const file = `${entry.id}/index.html`;
    assert.ok(entry.title && entry.lead && entry.sections.length, entry.id);
    for (const s of entry.sections) {
      assert.ok(s.text && s.title && pages.get(file).has(s.id), `${file}#${s.id}`);
    }
  }
});

test("every example and diagram links back to the section that explains it", () => {
  const gallery = files.get("screens/index.html");
  const seen = new Set();
  let diagrams = 0;
  for (const id of chapters) {
    const html = files.get(id + "/index.html");
    const group = gallery.split('<section aria-labelledby="' + id + '">')[1]?.split("</section>")[0];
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
  const manualIndex = [["today", "今日"], ["visit", "訪問"]]
    .map(([id, title]) => ({id, title, label: title, lead: "", sections: []}));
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
  writeFileSync(join(source, "CHANGELOG.md"), release);
  writeFileSync(join(source, "scripts/development/build.mjs"), "throw new Error('not a document')");
  const bundle = render({source, tag, commit});
  assert.deepEqual(JSON.parse(bundle.get("version.json")), {tag, commit});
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
  assert.deepEqual(menu, {access: "端末の登録", today: "今日の確認", visits: "訪問メモ", help: "困ったとき"});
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
    "https://github.com/127yuta/hermes-mcs/blob/main/file.md"]) {
    writeFileSync(log, release.replace("確認が済むまで待つ", line));
    assert.throws(() => render({source}), /Unexpected repository URL/, line);
  }
  const origin = "https://github.com/127yuta/hermes-mcs";
  const note = `入手先 (${origin}) と「${origin}.git」を確認。`;
  writeFileSync(log, release.replace("example.invalid/hidden", "github.com/example/page")
    .replace("技術メモは対象外", address).replace("確認が済むまで待つ", note));
  const clean = render({source});
  for (const page of ["updates/index.html", "index-data.js"]) {
    assert.ok(!clean.get(page).includes(address));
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
  const origin = "https://github.com/127yuta/hermes-mcs";
  for (const link of ["//github.com/127yuta/hermes-mcs", "github.com/127yuta/hermes-mcs",
    "raw.githubusercontent.com/example/file", origin + ".git/doc", origin + "-other",
    origin + ".gitx", origin + "?tab=readme", origin + "#notes"]) {
    assert.throws(() => checkReferences(link, "index-data.js"), /Unexpected repository URL/, link);
  }
  checkReferences(`(${origin}.git), ${origin}. 取得元は${origin}です。`, "index-data.js");
  checkReferences("originがgithub.com以外の導入先", "updates/index.html");
  checkReferences("https://notgithub.com/path https://github.com.example.invalid/path", "index-data.js");
});
