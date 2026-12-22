const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
function el(tag, text, cls, ...rest) {
  const node = {tagName: tag, cls, children: text == null ? [] : [String(text)], attrs: {},
    append(...nodes) { for (const item of nodes.flat(9)) if (item != null) this.children.push(item); },
    replaceChildren(...nodes) { this.children = []; this.append(...nodes); },
    get lastElementChild() { return this.children.filter(child => child.tagName).at(-1); }};
  for (const item of rest.flat(9)) {
    if (item == null) continue;
    if (typeof item === "object" && item.tagName === undefined) Object.assign(node.attrs, item);
    else node.append(item);
  }
  return node;
}
const text = node => typeof node === "string" ? node : node.children.map(text).join("|");
const all = (node, tag) => typeof node === "string" ? [] :
  [...(node.tagName === tag ? [node] : []), ...node.children.flatMap(child => all(child, tag))];
let answer;
const context = {el, chip: label => el("span", label), postTime: at => `t${at}`,
  readProblem: (label, error, retry) => el("p", label, null, {retry}), api: async () => {
    if (answer instanceof Error) throw answer;
    return answer;
  }};
vm.runInNewContext(fs.readFileSync("mcs/views/local_chat/system_news.js", "utf8"), context);
const version = (name, extra) => ({version: name, summary: "", before: "", features: "", fixes: "", notes: "", cut: [], ...extra});
const item = extra => ({kind: "available", label: "新しい版", tone: "", at: 1, title: "合成", summary: "定型文",
  url: "https://example.invalid/r", versions: [], ...extra});
const show = async data => {
  const box = el("section");
  answer = data;
  await context.loadSystemNews(box, () => true);
  return box;
};
(async () => {
  const markup = "<img src=x onerror=alert(1)>";
  const box = await show({offer: "available", readable: true, items: [
    item({versions: [version("1.6.0", {before: "- 古い版の確認"}),
      version("1.6.1", {summary: markup, before: "- **強調** の確認\n  続き", notes: "本文\n- 注意", cut: ["notes"]})]}),
    item({kind: "updated", title: "以前"})]});
  assert.ok(text(box).includes(markup) && !all(box, "img").length);      // shown as text, never as markup
  const before = all(box, "section").find(node => node.cls === "news-part news-before");
  assert.ok(text(before).includes("古い版の確認") && text(before).includes("強調 の確認|\n続き"));
  const [more, older] = all(box, "details");
  assert.ok(!all(more, "section").includes(before));                     // the check before updating is never folded
  assert.match(text(more), /本文.*注意.*途中まで/s);
  assert.match(text(older), /以前のお知らせ（1件）/);
  assert.deepEqual([...new Set(all(box, "a").map(node => node.attrs.href))], ["https://example.invalid/r"]);
  assert.match(text(await show({offer: "current", checked_at: 5, readable: true, items: []})), /最新です（t5.*お知らせはありません/s);
  assert.match(text(await show({offer: "stale", readable: false, items: []})), /3日以上.*読み取れません/s);
  const bare = await show({offer: "available", readable: true, items: [item({})]});
  assert.match(text(bare), /定型文/);
  assert.equal(all(bare, "details").length, 0);
  assert.match(text(await show(new Error())), /読み込めませんでした/);
})().catch(error => { console.error(error); process.exitCode = 1; });
