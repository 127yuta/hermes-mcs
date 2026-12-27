const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
function el(tag, text, cls, ...rest) {
  const node = {tagName: tag, cls, children: text == null ? [] : [String(text)], attrs: {},
    setAttribute(name, value) { this.attrs[name] = value; },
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
process.exitCode = 1;
(async () => {
  const markup = "<img src=x onerror=alert(1)>";
  const box = await show({offer: "available", readable: true, items: [
    item({versions: [version("1.6.0", {before: "- 古い版の確認"}),
      version("1.6.1", {summary: markup, before: "- **強調** の確認\n  続き", notes: "本文\n- 注意", cut: ["notes"]})]}),
    item({kind: "updated", title: "以前"})]});
  assert.ok(text(box).includes(markup) && !all(box, "img").length);      // shown as text, never as markup
  const before = all(box, "section").find(node => node.cls === "news-part news-before");
  assert.ok(text(before).includes("古い版の確認") && text(before).includes("強調| の確認|\n続き"));
  assert.deepEqual(all(before, "strong").map(text), ["強調"]);
  const reader = el("section", null, "", context.newsText([
    "**更新の条件**", "- **MCS単独**では `--target-standalone` が必要です。", "- **変更点**",
    "  詳細を確認", "- 途中の**印**は文字だけ", "- **閉じていない", "- **" + markup + "**は例です",
  ].join("\n")));
  assert.deepEqual(all(reader, "strong").map(text), ["更新の条件", "MCS単独", "変更点", markup]);
  assert.equal(all(reader, "img").length, 0);
  assert.deepEqual(all(reader, "li").map(text), ["MCS単独|では --target-standalone が必要です。", "変更点|\n詳細を確認",
    "途中の印は文字だけ", "閉じていない", markup + "|は例です"]);
  const [more, older] = all(box, "details");
  assert.equal(all(more, "section").length, 0);
  more.open = true;
  more.ontoggle();
  assert.ok(!all(more, "section").includes(before));                     // the check before updating is never folded
  assert.match(text(more), /本文.*注意.*途中まで/s);
  assert.match(text(older), /以前のお知らせ（1件）/);
  assert.deepEqual([...new Set(all(box, "a").map(node => node.attrs.href))], ["https://example.invalid/r"]);
  const repo = "https://github.com/fixture/demo", url = repo + "/releases/tag/v1.5.2";
  const guide = "[更新の手引き](" + repo + "/blob/v1.5.2/docs/guides/UPGRADE_AGENT.md)";
  const plan = guide.replace("の手引き]", "計画]").replace(".md)", ".md#update-plan)");
  const review = "[候補の再評価と承認](" + repo + "/blob/v1.5.2/docs/specs/SEALED_CANDIDATE_EVALUATION.md)";
  const query = plan.replace("#update-plan", "?other=1"), unknown = review.replace("docs/specs", "misc");
  const foreign = guide.replace("/demo/", "/other/"), earlier = guide.replace("v1.5.2", "v1.5.1");
  const notice = await show({offer: "available", readable: true, items: [item({url, versions: [
    version("1.5.1", {notes: guide}), version("1.5.2", {before: "- " + guide + "に沿って更新\n- " + plan + "を確認",
      notes: [guide, review, foreign, earlier, query, unknown, "[外部](https://example.invalid/)"].join("\n")}),
  ]})]});
  assert.ok(text(notice).includes("変更履歴の「更新の手引き」に沿って更新"));
  assert.ok(text(notice).includes("変更履歴の「更新計画」を確認"));
  assert.ok(!text(notice).includes(plan));
  const release = all(notice, "details")[0];
  release.open = true;
  release.ontoggle();
  assert.ok(text(release).includes("変更履歴の「更新の手引き」"));
  assert.ok(text(release).includes("変更履歴の「候補の再評価と承認」"));
  assert.ok(!text(release).includes(review));
  for (const kept of [guide, foreign, earlier, query, unknown, "https://example.invalid/"]) assert.ok(text(release).includes(kept));
  assert.deepEqual(all(notice, "a").map(node => node.attrs.href), [url]);
  assert.match(text(await show({offer: "current", checked_at: 5, readable: true, items: []})), /最新です（t5.*お知らせはありません/s);
  assert.match(text(await show({offer: "stale", readable: false, items: []})), /3日以上.*読み取れません/s);
  const bare = await show({offer: "available", readable: true, items: [item({})]});
  assert.match(text(bare), /定型文/);
  assert.equal(all(bare, "details").length, 0);
  const skipped = await show({offer: "available", readable: true, items: [item({versions: [
    version("1.5.4", {cut: ["features", "fixes"], notes: "古い版の注意"}),
    version("1.5.5", {features: "機能の例", fixes: "不具合の例", improvements: "改善の例",
      summary: "合成の短い要約", cut: ["summary", "improvements"], notes: "新しい版の注意", before: "先に読む確認"}),
  ]})]});
  const changes = all(skipped, "details")[0];
  assert.match(text(skipped), /要約の続き.*先に読む確認/s);
  assert.ok(!text(changes).includes("改善の例"));
  changes.open = true;
  changes.ontoggle();
  assert.equal(changes.ontoggle, null);
  assert.match(text(changes), /v1\.5\.4の変更点の一部を省略/);
  assert.match(text(changes), /改善の例.*途中まで.*新しい版の注意.*古い版の注意/s);
  const parts = all(changes, "section"), buttons = all(changes, "button");
  assert.equal(parts.length, 4);
  assert.ok(buttons.every(button => button.attrs.type === "button"));
  for (const [label, key] of [["改善", "improvements"], ["更新時の注意", "notes"], ["すべて", null]]) {
    const chosen = buttons.find(button => text(button) === label);
    chosen.onclick();
    assert.deepEqual(buttons.filter(button => button.attrs["aria-pressed"] === "true"), [chosen]);
    assert.deepEqual(parts.filter(part => !part.hidden), key ? parts.filter(part => part.cls.endsWith("news-" + key)) : parts);
    assert.ok(text(skipped).includes("先に読む確認"));
  }
  const {changes: onlyCut} = context.newsRelease(item({versions: [version("1.5.2", {cut: ["fixes"]})]}));
  onlyCut.open = true;
  onlyCut.ontoggle();
  assert.match(text(onlyCut), /変更点の一部を省略/);
  assert.equal(all(onlyCut, "section").length, 0);
  const incomplete = await show({offer: "available", readable: true, items: [item({
    tag: "v1.5.4", versions: [version("1.5.3", {summary: "途中の版の要約", before: "途中の版の確認"})],
  })]});
  assert.match(text(incomplete), /v1\.5\.4 の変更点を取得できません.*v1\.5\.3　途中の版の要約.*v1\.5\.3.*途中の版の確認/s);
  assert.match(text(await show(new Error())), /読み込めませんでした/);

  // The notification is marked read from this answer: not before the notices are read, and not when they were not.
  for (const file of ["office_screens.js", "office_status.js"]) {
    vm.runInContext(fs.readFileSync("mcs/views/local_chat/" + file, "utf8"), context);
  }
  let live, reply, page;
  Object.assign(context, {hcScreen: () => () => live, closeDetail() {}, markPatient() {}, shell: {heading() {}},
    officeLoading() {}, officePage: (_, news) => news, systemDetails: () => [], localAIAllowed: () => false,
    hcMain(news) { page = Object.assign(news, {focus() {}, scrollIntoView() {}}); },
    setScreen: () => context.showOfficeSystem(), $: () => page,
    api: kind => kind === "ops/system.status" ? {} : new Promise((resolve, reject) => { reply = {resolve, reject}; })});
  const opening = async (data, {left = false} = {}) => {
    let result = "pending";
    live = true;
    const opened = context.openSystemNews().then(value => { result = value; });
    await new Promise(done => setImmediate(done));
    assert.equal(result, "pending", "the notices are still being read");
    live = !left;
    if (data instanceof Error) reply.reject(data);
    else reply.resolve(data);
    await opened;
    return result;
  };
  assert.equal(await opening({offer: "available", readable: true, items: [item({})]}), true);
  assert.equal(await opening({offer: "current", readable: true, items: []}), true);
  assert.equal(await opening({offer: "stale", readable: false, items: []}), false);
  // A new version is listed even then, but the past notice that was opened may be one of those left out.
  assert.equal(await opening({offer: "available", readable: false, items: [item({})]}), false);
  assert.equal(await opening(new Error()), false);
  assert.equal(await opening({offer: "available", readable: true, items: [item({})]}, {left: true}), false);
})().then(() => { process.exitCode = 0; }, error => { console.error(error); });
