/** Render a self-contained handbook. Nothing in the supplied edition is executed. */
import {createHash} from "node:crypto";
import {lstatSync, mkdirSync, readFileSync, writeFileSync} from "node:fs";
import {dirname, join, resolve} from "node:path";
import {fileURLToPath} from "node:url";
import {parseArgs} from "node:util";
import {chapters, guideLink, guides, pages, repository, screens, shortcuts} from "./book.mjs";
import {readChapter} from "./article.mjs";
import {artwork} from "./archive.mjs";
import {history} from "./revisions.mjs";
import {setup, survey} from "./survey.mjs";
import {home, article, gallery, references, notFound} from "./layout.mjs";

const script = fileURLToPath(import.meta.url);
const here = dirname(script);
const project = resolve(here, "../../..");
const read = path => readFileSync(join(here, path), "utf8");
const MiB = 1024 ** 2;

function input(root, name, maxBytes) {
  let path = root;
  for (const part of name.split("/")) {
    path = join(path, part);
    if (lstatSync(path).isSymbolicLink()) throw new Error(`Not a regular input: ${name}`);
  }
  const stat = lstatSync(path);
  if (!stat.isFile() || !stat.size || stat.size > maxBytes) throw new Error(`Invalid input: ${name}`);
  return readFileSync(path);
}

function demoAddress(source) {
  const path = "scripts/development/careboard_demo/cloudflare/site.json";
  const {url, worker} = JSON.parse(input(source, path, 2048).toString("utf8"));
  if (worker !== "machisoi-demo" || url !== `https://${worker}.phcs.workers.dev/`) {
    throw new Error("Unexpected demo address");
  }
  return url;
}

function screenshots(source, files) {
  const sizes = {};
  for (const name of Object.keys(screens)) {
    const png = input(source, `docs/screenshots/careboard/${name}.png`, 10 * MiB);
    // A different, well-formed PNG could show a different operation or version.
    if (createHash("sha256").update(png).digest("hex") !== screens[name][3]) {
      throw new Error(`Invalid screenshot: ${name}`);
    }
    sizes[name] = [png.readUInt32BE(16), png.readUInt32BE(20)];
    if (sizes[name].some(n => n < 1 || n > 8192)) throw new Error(`Invalid image size: ${name}`);
    files.set(`images/${name}.png`, png);
  }
  // Archive artwork belongs to the reviewed generator, never to the release supplied by --source.
  for (const file of artwork) {
    const image = input(here, "artwork/" + file, 10 * MiB);
    if (createHash("sha256").update(image).digest("hex") !== file.slice(0, 64)) {
      throw new Error("Unverified archive image");
    }
    files.set("archive/images/" + file, image);
  }
  return sizes;
}

function loadChapter(source, id, sizes) {
  const name = `docs/guides/manual/${id}.md`;
  try {
    const body = input(source, name, MiB).toString("utf8");
    return {...readChapter(body, sizes), body};
  } catch (error) {
    throw new Error(`${name}: ${error.message}`);
  }
}

// Only the generated references page can link to the approved guides for this edition.
export function checkReferences(text, page, commit = null) {
  const allowed = new Set([repository, `${repository}.git`]);
  if (page === "references/index.html") {
    for (const id of Object.keys(guides)) allowed.add(guideLink(id, commit));
  }
  // A printed host may lack a scheme. Match whole hostnames, including subdomains.
  const links = /(?<![\w./-])(?:(?:https?:)?\/\/)?(?:[\w-]+\.)*github(?:usercontent)?\.com(?![\w-]|\.[\w-])[\w./:%?#@=+~-]*/gi;
  for (const [raw] of text.matchAll(links)) {
    if (!raw.includes("/")) continue; // A hostname on its own can describe an origin setting.
    // Brackets and Japanese prose end the address. A final period can end a sentence.
    const link = raw.replace(/\.$/, "");
    if (!allowed.has(link)) {
      throw new Error(`Unexpected repository URL in ${page}`);
    }
  }
}

export function render({source = project, tag = null, commit = null} = {}) {
  if (tag !== null || commit !== null) {
    if (typeof tag !== "string" || typeof commit !== "string"
        || !/^v(?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*)){2}$/.test(tag) || !/^[a-f0-9]{40}$/.test(commit)) {
      throw new Error("Supply both a stable version and its full commit ID");
    }
  }
  const files = new Map();
  const demo = demoAddress(source);
  const sizes = screenshots(source, files);
  const articles = chapters.map(page => ({...page, ...loadChapter(source, page.id, sizes)}));
  const {pastPages, archive, updates, comparisons} = history(input(source, "CHANGELOG.md", 50 * MiB).toString("utf8"), tag, articles);
  const supplement = {
    screens: gallery(sizes, articles),
    archive, updates,
    references: references(articles, commit),
  };
  const all = pages.map(page => articles.find(article => article.id === page.id)
    ?? {...page, ...supplement[page.id]});
  const index = JSON.stringify([...all, setup].map(({id, label, title, lead, sections}) => ({
    id, label, title, lead, shortcut: shortcuts[id],
    sections: sections.map(({id, title, text}) => ({id, title, text})),
  }))).replaceAll("<", "\\u003c");
  const indexKey = createHash("sha256").update(index).digest("hex");
  const edition = {tag, indexKey};
  files.set("index-data.js", `window.manualIndexKey = "${indexKey}";\nwindow.manualIndex = ${index};\n`);
  files.set("index.html", home(edition, sizes));
  files.set("404.html", notFound());
  for (const page of [...all, ...pastPages]) {
    files.set(`${page.id}/index.html`, article(page, edition, demo, comparisons));
  }
  // A local file can load a classic script without a server. A stale script
  // leaves the server-rendered example alone if the questionnaire changed.
  const client = [read("intake.cjs"), read("survey.js"),
    `const makePrompt = answers => composePrompt(answers, ${JSON.stringify(tag)});`].join("\n");
  const revision = createHash("sha256").update(client).update(read("survey.mjs")).digest("hex");
  files.set("prompt.js", `(() => {\n"use strict";\n${client}\nactivateSurvey(makePrompt, "${revision}");\n})();\n`);
  files.set("setup/index.html", survey(edition, revision));
  files.set("version.json", JSON.stringify({tag, commit}) + "\n");
  files.set("mark.svg", read("../careboard_demo/demo.svg"));
  for (const asset of ["styles.css", "main.js", "_headers"]) files.set(asset, read(asset));
  for (const [name, content] of files) {
    if (typeof content === "string" && /\.(?:html|js)$/.test(name)) checkReferences(content, name, commit);
  }
  return files;
}

export function build({out, ...options}) {
  const files = render(options);
  // A fresh directory prevents unrelated or obsolete files being published.
  mkdirSync(out);
  for (const [name, data] of files) {
    const file = join(out, name);
    mkdirSync(dirname(file), {recursive: true});
    writeFileSync(file, data, {flag: "wx"});
  }
  return files.size;
}

if (resolve(process.argv[1] ?? "") === script) {
  const string = /** @type {const} */ ({type: "string", multiple: false});
  const {values} = parseArgs({options: {source: string, out: string, tag: string, commit: string}});
  const out = resolve(values.out ?? join(here, "site"));
  const count = build({...values, out});
  console.log(`${count} files · ${values.tag ?? "開発版"} · ${join(out, "index.html")}`);
}
