// What a visitor does with the demo. Every transport and browser runs exactly these actions.
import assert from "node:assert/strict";
import {refused} from "./http_check.mjs";

// The first release whose screen has each of these. A check of HEAD always includes them.
const since = {search: "v1.5.2", weekday: "v1.5.2", narrowNavigation: "v1.5.2", narrowLayout: "v1.5.2", mcsChat: "v1.5.3",
  practice: "v1.5.3", conversation: "v1.5.2", qrDraft: "v1.5.3"};
const number = tag => tag.slice(1).split(".").reduce((total, part) => total * 1000 + Number(part), 0);
export const shows = (feature, tag) => tag === "HEAD" || number(tag) >= number(since[feature]);

// The compact bar shows MCS. The visually hidden チャット can add a space to the accessible name.
export const chatLabels = release => shows("mcsChat", release)
  ? {button: /^MCS ?チャット$/, heading: "MCSチャット"}
  : {button: /^チャット$/, heading: "チャット"};

// Match the actual synthetic copy source, not just text beginning with "前回".
// HEAD may exercise either the old main or the newer release-branch UI.
export function previousDoOrigin(release, source, today, versionedMode = false) {
  const {issued_on: issued, version} = source ?? {};
  const day = new Date(issued + "T00:00:00Z");
  assert(typeof issued === "string" && /^\d{4}-\d{2}-\d{2}$/.test(issued)
    && Number.isFinite(day.getTime()) && day.toISOString().slice(0, 10) === issued, "invalid previous prescription date");
  assert(Number.isSafeInteger(version) && version > 0, "invalid previous prescription version");
  const asOf = new Date(today + "T00:00:00Z");
  assert(typeof today === "string" && /^\d{4}-\d{2}-\d{2}$/.test(today) && Number.isFinite(asOf.getTime())
    && asOf.toISOString().slice(0, 10) === today, "invalid check date");
  const year = day.getUTCFullYear(), label = (year === Number(today.slice(0, 4)) ? "" : year + "/")
    + (day.getUTCMonth() + 1) + "/" + day.getUTCDate() + "(" + "日月火水木金土"[day.getUTCDay()] + ")";
  const old = "前回 " + label + " から作成";
  const current = old + "（全行・第" + version + "版）";
  const forms = versionedMode || release !== "HEAD" && number(release) >= number("v1.5.4") ? [current]
    : release === "HEAD" ? [old, current] : [old];
  const escape = value => value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  // Unlike $, this also rejects a trailing newline or any appended text.
  return new RegExp("^(?:" + forms.map(escape).join("|") + ")(?![\\s\\S])");
}

// The browser operates on the demo's own isolated worker and its synthetic patient.
// Keep only the fields required to check the copy's identity and history.
async function demoPrescriptionHistory(page) {
  return page.evaluate(async () => {
    const reply = await fetch("api/hc/pharmacy/prescriptions?patient=1");
    if (!reply.ok) throw new Error("could not read demo prescription history");
    const {items} = await reply.json();
    return items.map(({prescription_id, patient_id, issued_on, version, copied_from, copy_origin, voided_at}) =>
      ({prescription_id, patient_id, issued_on, version, copied_from: copied_from ?? null,
        copy_origin: copy_origin ?? null, voided_at: voided_at ?? null}));
  });
}

export function checkPreviousDoSaved(before, after, release, hasVersionedLabel) {
  assert.equal(before.length, 3, "wrong number of source prescriptions");
  assert.equal(after.length, 4, "wrong number of saved prescriptions");
  const [source] = before, [created, ...unchanged] = after;
  assert(before.every(item => item.patient_id === 1) && created.patient_id === 1, "wrong demo prescription patient");
  const positive = value => Number.isSafeInteger(value) && value > 0;
  assert([...before, created].every(item => positive(item.prescription_id) && positive(item.version))
    && new Set(before.map(item => item.prescription_id)).size === before.length, "invalid demo prescription identity");
  assert.equal(created.version, 1, "the copied prescription is not a new edition");
  assert(!before.some(item => item.prescription_id === created.prescription_id), "the previous prescription was overwritten");
  assert.equal(created.copied_from, source.prescription_id, "incorrect previous prescription source");
  if (hasVersionedLabel || release !== "HEAD" && number(release) >= number("v1.5.3") || created.copy_origin !== null) {
    assert.equal(created.copy_origin?.kind, "previous_do", "incorrect previous prescription copy kind");
    assert.equal(created.copy_origin?.source_version, source.version, "incorrect previous prescription version");
  }
  assert.deepEqual(unchanged, before, "the previous prescriptions were changed");
}

const entered = {name: "見本 つばさ", phone: "000-0000-0000", memo: "見本の訪問メモ", clinic: "見本外来クリニック"};
export const contextOptions = {viewport: {width: 1366, height: 850}, locale: "ja-JP", timezoneId: "Asia/Tokyo", serviceWorkers: "block"};
const narrow = {width: 390, height: 844};
const startup = 95000;

/** The published name of a request, or null when the demo has no business making it. */
export function assetName(url, home, site) {
  if (!url.startsWith(home)) return null;
  const name = url.slice(home.length) || "index.html";
  return name === "version.json" || site.assets.has(name) || (name !== "_headers" && Object.hasOwn(site.version.files, name)) ? name : null;
}

/** Watch every page of the context, which may use any of these releases. Never keep addresses, text or input. */
export function observe(context, home, ...sites) {
  const errors = [], roles = [];
  let interrupted = false;
  context.setDefaultTimeout(15000);
  context.on("weberror", event => errors.push("page error " + (event.error()?.name ?? "unknown")));
  context.on("console", message => {
    if (message.type() === "error" && /Content Security Policy/i.test(message.text())) errors.push("content security policy");
  });
  context.on("dialog", dialog => {
    errors.push("browser dialog " + dialog.type());
    dialog.accept().catch(() => {});
  });
  context.on("request", request => {
    // Object URLs are made and read inside the page.
    if (/^(?:blob|data):/.test(request.url())) return;
    const site = sites.find(site => assetName(request.url(), home, site) !== null);
    if (request.method() !== "GET" || !site) errors.push("unexpected request");
    else roles.push(site.role(assetName(request.url(), home, site)));
  });
  context.on("response", response => { interrupted ||= refused(response.status()); });
  context.on("requestfailed", request => {
    const reason = request.failure()?.errorText ?? "";
    const own = sites.some(site => assetName(request.url(), home, site) !== null);
    interrupted ||= own && !/abort|cancel|ERR_BLOCKED_BY_/i.test(reason);
  });
  return {errors, requests: role => roles.filter(item => item === role).length, get interrupted() { return interrupted; }};
}

// Name the action in a failure. Playwright's own report would repeat selectors and typed values.
async function step(name, work) {
  try {
    return await work();
  } catch (error) {
    error.step ??= name;
    throw error;
  }
}

export function explain(error) {
  const reason = String(error?.message ?? error).split("\n", 1)[0].replace(/https?:\/\/\S+/g, "(URL)");
  const line = /\/([\w.]+\.mjs:\d+)/.exec(String(error?.stack).split("\n").filter(row => /^\s+at /.test(row))
    .find(row => !row.includes("node_modules") && !row.includes("node:")) ?? "")?.[1];
  const values = [error?.actual, error?.expected];
  const compared = values.every(value => typeof value === "number") ? ` (${values[0]}、期待 ${values[1]})` : "";
  return [error?.step, reason + compared, line].filter(Boolean).join(" / ");
}

/** `release` decides which screens to expect when a test version carries another label. */
export function board(page, version, release = version.tag) {
  const today = new Intl.DateTimeFormat("sv-SE", {timeZone: "Asia/Tokyo"}).format(new Date());
  const button = name => page.getByRole("button", {name, exact: true}).first();
  const visible = text => page.getByText(text, {exact: true}).filter({visible: true}).first();
  const fits = () => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth);
  const help = () => page.locator("#demo-help").click();
  const entries = page.locator("[data-register-section=prescriptions]:visible .rx-history .rx-origin");
  const memo = page.getByRole("textbox", {name: /の訪問メモ/});

  async function ready() {
    await page.locator("#demo-open, #demo-retry").filter({visible: true}).first().waitFor({timeout: startup});
    assert(await page.locator("#demo-open").isVisible(), "startup failed");
    assert((await page.title()).includes(version.tag), "wrong title");
    assert(await fits(), "the start screen is wider than the window");
    const admission = page.locator("[data-path=admission]");
    if (shows("practice", release)) {
      assert(await admission.isVisible(), "the admission review is missing");
    } else if (await admission.count()) {
      assert(await admission.isHidden(), "the older release cannot decide on stays");
      await page.locator("#demo-omitted").filter({hasText: "入院の候補を確認する"}).waitFor();
    }
    const conversation = page.locator("[data-path=conversation]");
    if (shows("conversation", release) && (shows("practice", release) || await conversation.count())) {
      assert(await conversation.isVisible(), "the visit conversation practice is missing");
    } else if (await conversation.count()) {
      assert(await conversation.isHidden(), "the older release has no conversation review");
      await page.locator("#demo-omitted").filter({hasText: /訪問の会話を文字で読む機能|会話から訪問記録の下書きを作る機能/}).waitFor();
    }
  }
  async function openPrescriptions(count) {
    await page.locator("[data-path=rx]").click();
    await prescriptions(count);
  }
  async function prescriptions(count) {
    await entries.nth(count - 1).waitFor();
    assert.equal(await entries.count(), count, "wrong number of prescriptions");
    assert.match(await entries.first().innerText(), /みほん在宅クリニック/);
  }
  async function fillPatient() {
    await page.locator("[data-path=patient]").click();
    await page.locator("input[name=name]:visible").fill(entered.name);
    await page.locator("input[name=phone]:visible").fill(entered.phone);
  }
  async function registerPatient() {
    await fillPatient();
    await button("登録").click();
    await page.getByText("登録しました。", {exact: true}).first().waitFor();
    await visible("患者ID 101").waitFor();
  }
  async function searchPatient() {
    await button("全体検索").click();
    const search = page.getByRole("dialog", {name: "全体検索"});
    await search.getByRole("searchbox", {name: "全体検索のキーワード"}).fill(entered.name);
    await search.locator(".search-hit").filter({hasText: entered.name}).first().waitFor();
    await button("全体検索を閉じる").click();
  }
  async function addPrescription() {
    await openPrescriptions(3);
    const before = await demoPrescriptionHistory(page);
    assert.equal(before.length, 3, "wrong number of source prescriptions");
    assert(before.every(item => item.patient_id === 1 && !item.voided_at), "unexpected demo prescription history");
    const source = before[0];
    await page.getByRole("button", {name: /処方を受け付ける/}).click();
    const linesTab = page.getByRole("tab", {name: "処方内容"});
    const receptionTab = page.getByRole("tab", {name: "受付・処方元"});
    if (await linesTab.count()) await linesTab.click();
    const medicine = page.getByPlaceholder("薬品名・規格", {exact: true}).first();
    await medicine.fill("見本");
    await page.getByRole("listbox", {name: "薬剤の候補"}).getByRole("option").nth(7).waitFor();
    await medicine.fill("");
    if (await receptionTab.count()) await receptionTab.click();
    const previousDo = page.getByRole("button", {name: /前回Do/}).first();
    // HEAD can use either UI, but an explicit full-copy button promises the new edition label.
    const versionedMode = await previousDo.getByText("前回Do（全行）", {exact: true}).count() > 0;
    const originLabel = previousDoOrigin(release, source, today, versionedMode);
    await previousDo.click();
    // Copying checks the patient and prescription asynchronously. An edit during that read cancels the copy.
    const origin = page.locator(".rx-origin-note").filter({hasText: originLabel});
    await origin.waitFor({state: "attached"});
    const copiedLabel = await origin.textContent();
    assert.match(copiedLabel, originLabel, "incorrect previous prescription origin label");
    if (await linesTab.count()) await linesTab.click();
    assert((await medicine.inputValue()).trim(), "previous prescription was not copied");
    if (await receptionTab.count()) await receptionTab.click();
    await page.getByLabel("処方日（必須）").first().fill(today);
    // Older releases use the visible button text as the accessible name.
    await button(/^(登録前に確認|登録内容を確認して登録|登録)$/).click();
    await button("処方を登録").click();
    await prescriptions(4);
    checkPreviousDoSaved(before, await demoPrescriptionHistory(page), release, copiedLabel.includes("（全行・第"));
  }
  // The visit screen is used on a phone. Come back to it through the start screen each time.
  async function openMemo(expected) {
    await page.locator("[data-path=visit]").click();
    await page.getByRole("button", {name: /09:30/}).first().click();
    await visible("訪問・業務").click();
    // Newer screens carry the selected visit into the tab and already expand its memo.
    const visit = page.locator("button.hc-toggle:visible").filter({hasText: "09:30"}).first();
    await visit.waitFor();
    if (await visit.getAttribute("aria-expanded") !== "true") await visit.click();
    await memo.waitFor();
    assert((await memo.inputValue()) === expected, "the visit memo is not the expected one");
  }
  async function saveMemo() {
    await page.setViewportSize(narrow);
    await help();
    await ready();
    await openMemo("");
    await memo.fill(entered.memo);
    await button("メモを保存").click();
    await visible("保存済み").waitFor();
    assert(await fits(), "the visit screen is wider than the phone");
    await help();
    await openMemo(entered.memo);
    await page.setViewportSize(contextOptions.viewport);
  }
  async function reviewColleague() {
    await button("MCSの所属から選ぶ").click();
    const candidate = id => page.locator(`.professional-picker button[aria-label*="MCS送信者ID ${id}"]`);
    await candidate(102).waitFor();
    await candidate(101).click();
    const dialog = page.locator("dialog[open]");
    const details = await dialog.innerText();
    assert.match(details, /デモ 花子（患者ID 1）/);
    assert.match(details, /合成デモ事業所/);
    assert.match(details, /MCS送信者ID\s+101\b/);
    await dialog.getByRole("button", {name: "戻る", exact: true}).click();
    await candidate(101).waitFor();
    await candidate(102).waitFor();
  }
  async function recordReceipt() {
    const details = page.locator(".rx-estimate-source[open]").filter({has: page.locator('[name="channel"]')});
    const dialog = page.locator("dialog[open]");
    await button("受取を記録").click();
    await details.locator('[name="channel"]').selectOption({label: "FAX"});
    const clinic = details.locator('[name="institution"]');
    await clinic.fill(entered.clinic);
    const submit = details.getByRole("button", {name: "受取を記録", exact: true}).last();
    await submit.click();
    await dialog.getByRole("button", {name: "戻る", exact: true}).click();
    assert.equal(await clinic.inputValue(), entered.clinic, "returning from the preview lost the clinic");
    assert.equal(await button("受取を取り消す").count(), 0, "preview saved the receipt");
    await submit.click();
    await dialog.getByRole("button", {name: "受取を記録", exact: true}).click();
    await button("受取を取り消す").waitFor();
  }
  // A previous release can run inside the new shell. A previously deployed
  // site can still have the original three shortcuts and no guide.
  async function practice() {
    const control = id => page.locator("#demo-" + id);
    if (!shows("practice", release) && !await control("course").isVisible()) return;
    await page.setViewportSize(narrow);
    const advance = async (action, index, fromFocus = false) => {
      if (fromFocus) {
        assert(await control(action).evaluate(node => node === document.activeElement),
          "lost keyboard focus before step " + index);
        await page.keyboard.press("Enter");
      } else await control(action).press("Enter");
      await control("hint").filter({hasText: index + " / 5"}).waitFor();
      assert(await fits(), "the guide is wider than the phone");
    };
    const source = page.locator("#detail .post").filter({hasText: "次の訪問で朝の薬の残り"}).first();
    const openPost = async () => {
      await advance("course", 1);
      await source.waitFor();
      assert(await control("next").evaluate(node => node === document.activeElement), "lost keyboard focus on the first step");
    };
    const resumePost = async () => {
      await page.locator("#demo-help:focus").waitFor();
      await page.keyboard.press("Enter");
      await control("course").filter({hasText: "再開する（1 / 5）"}).waitFor();
      await openPost();
    };
    await openPost();
    await page.keyboard.press("Escape");
    await control("guide").waitFor({state: "hidden"});
    await resumePost();
    // WebKit on macOS uses Option-Tab to include buttons in keyboard navigation.
    const macWebKit = process.platform === "darwin" && page.context().browser()?.browserType().name() === "webkit";
    await page.keyboard.press(macWebKit ? "Alt+Tab" : "Tab");
    assert(await control("pause").evaluate(node => node === document.activeElement), "cannot reach the pause button");
    await page.keyboard.press("Enter");
    await control("guide").waitFor({state: "hidden"});
    if (await page.locator('#detail[aria-modal="true"]').count()) {
      await page.locator("#close-detail:focus").waitFor();
      await page.keyboard.press("Escape");
    }
    await resumePost();
    await page.locator("#detail button").filter({hasText: "添付・記録の状態"}).first().click();
    await page.locator("#message-info").waitFor({state: "hidden"});
    assert(await control("guide").isVisible(), "folding the post details stopped the guide");
    await source.getByText("原文", {exact: true}).click();
    await source.getByText(/次の訪問で残薬の確認をお願いします/).waitFor();
    await advance("next", 2);
    await visible("お薬カレンダーは食卓の横。").waitFor();
    await control("pause").press("Enter");
    await control("guide").waitFor({state: "hidden"});
    await help();
    await advance("course", 2);
    await advance("prev", 1);
    await source.waitFor();
    await advance("next", 2, true);
    await advance("next", 3, true);
    await prescriptions(3);
    await advance("next", 4, true);
    await page.locator(".day-entries .day-planned-target").filter({hasText: "デモ 花子"}).first().waitFor();
    await advance("next", 5, true);
    assert(await control("next").evaluate(node => node === document.activeElement), "cannot finish the guide by keyboard");
    await memo.fill(entered.memo);
    await control("pause").click();
    await help();
    await advance("course", 5);
    assert.equal(await memo.inputValue(), entered.memo, "resuming the guide replaced the unsaved memo");
    const visit = page.locator("button.hc-toggle:visible").filter({hasText: "09:30"}).first();
    for (const reopen of [true, false]) {
      await visit.click();
      await control("guide").waitFor({state: "hidden"});
      if (reopen) await visit.click();
      await help();
      await advance("course", 5);
      assert.equal(await memo.inputValue(), entered.memo, "toggling the visit lost the unsaved memo");
    }
    await control("prev").click();
    await visible("未保存の入力があります").waitFor();
    await page.getByRole("button", {name: "戻る", exact: true}).last().click();
    await control("hint").filter({hasText: "5 / 5"}).waitFor();
    await control("next").click();
    await control("guide").waitFor({state: "hidden"});
    await help();
    await control("course").filter({hasText: "訪問の流れを試す"}).waitFor();
    await control("open").click();
    assert.equal(await memo.inputValue(), entered.memo, "leaving the guide lost the memo");
    await button("メモを保存").click();
    await visible("保存済み").waitFor();
    const open = async path => {
      await help();
      await page.locator(`[data-path="${path}"]`).click();
    };
    await open("tasks");
    await visible("残薬を確認する").waitFor();
    await button("着手する").click();
    await button("未着手へ戻す").waitFor();
    await open("messages");
    await visible("朝の薬が何錠残っているか、訪問後にここへ返信してください。").waitFor();
    await button("返信を送信").waitFor();
    await open("team");
    await reviewColleague();
    await open("receipt");
    await recordReceipt();
    await open("memo");
    await memo.waitFor();
    assert.equal(await memo.inputValue(), entered.memo, "the guide opened another visit");
    await open("receipt");
    await page.getByText(/FAX・未入力/).first().waitFor();
    await page.getByText(entered.clinic, {exact: false}).first().waitFor();
    assert.equal(await page.getByRole("button", {name: "受取を取り消す", exact: true}).count(), 1);
    await page.setViewportSize(contextOptions.viewport);
  }
  // Enter and leave with the start screen open. Each action stays in this tab's synthetic visit.
  async function reviewConversation(mode) {
    if (!shows("conversation", release) || !await page.locator("[data-path=conversation]").count()) return;
    const panel = page.locator("#demo-conversation[open]");
    const open = async () => {
      await page.locator("[data-path=conversation]").click();
      await panel.waitFor();
    };
    const close = async () => {
      await panel.getByRole("button", {name: "閉じる", exact: true}).click();
      await panel.waitFor({state: "detached"});
      await help();
    };
    const item = key => panel.locator(`[data-field="${key}"]`);
    const saved = key => panel.locator(`[data-saved="${key}"]`);
    const choose = (key, name) => item(key).getByRole("button", {name, exact: true}).click();
    const add = key => choose(key, "この欄に入れる");
    const revoke = async () => {
      await panel.locator(".demo-consent summary").click();
      await panel.getByRole("button", {name: "見本の同意を取り消す"}).click();
      await panel.getByText(/同意を取り消しました/).waitFor();
    };
    await open();
    if (mode === "changed") {
      await panel.getByText(/訪問や処方などが見本と変わりました/).waitFor();
      assert.equal(await panel.locator(".visit-transcript, [data-field], [data-saved]").count(), 0);
      return close();
    }
    await item("leftover").waitFor();
    await panel.getByText("文字起こしの見本（音声なし）", {exact: true}).waitFor();
    await panel.getByText(/デモ 花子（患者ID 1）/).waitFor();
    await panel.getByText(/録音やAI処理は行いません/).waitFor();
    assert.equal(await panel.locator("[data-field]").count(), 11);
    assert.equal(await panel.locator("[data-field]").filter({hasText: "4錠"}).count(), 0);
    const submit = panel.getByRole("button", {name: "選んだ内容を確認済みにする"});
    assert(await submit.isDisabled(), "the review must start without a decision");
    await choose("leftover", "元の発言");
    await panel.locator(".transcript-segment:focus .transcript-focus").filter({hasText: "5錠"}).waitFor();
    await panel.locator(".transcript-segment").filter({hasText: "4錠"}).waitFor();
    await panel.locator(".transcript-mark.is-drug").filter({hasText: "見本錠"}).first().waitFor();
    assert.equal(await panel.locator(".transcript-play").count(), 0);
    await panel.getByRole("button", {name: "欄に戻る"}).click();
    await add("leftover");
    await item("leftover").locator("textarea").fill("閉じたら破棄する合成の文");
    await page.keyboard.press("Escape");
    await panel.waitFor({state: "detached"});
    await help();
    await open();
    await item("leftover").waitFor();
    assert(await submit.isDisabled() && !await item("leftover").locator("textarea").inputValue());
    await add("adherence");
    if (mode === "revoke") {
      await revoke();
    } else {
      await item("storage").getByRole("button", {name: "この候補を見送る"}).press("Enter");
      await item("storage").locator('[role="status"]:focus').filter({hasText: "見送り"}).waitFor();
      await add("leftover");
      await item("leftover").locator("textarea").fill("朝の薬が5錠残っています。");
      // A complete original line plus another line is still an edit.
      await add("condition_change");
      const condition = item("condition_change").locator("textarea");
      await condition.fill(await condition.inputValue() + "\n今週の様子を確認しました。");
      await item("condition_change").getByText("訂正して採用", {exact: true}).waitFor();
      await submit.click();
      await saved("adherence").filter({hasText: "朝の薬は毎日飲んでいます。"}).waitFor();
      await saved("condition_change").filter({hasText: "訂正して採用"}).waitFor();
      await saved("leftover").filter({hasText: "朝の薬が5錠残っています。"}).waitFor();
      await saved("storage").filter({hasText: "見送り"}).waitFor();
      assert.equal(await saved("storage").locator("p").count(), 0);
      assert.equal(await panel.locator("[data-saved]").count(), 4);
      await revoke();
    }
    await close();
    await open();
    await panel.getByText(/同意を取り消しました/).waitFor();
    await panel.locator(".transcript-segment").nth(11).waitFor();
    assert.equal(await panel.locator("[data-field], textarea, .transcript-play").count(), 0);
    assert(await submit.isHidden());
    assert.equal(await panel.locator("[data-saved]").count(), mode === "revoke" ? 0 : 4);
    if (mode !== "revoke") await saved("leftover").filter({hasText: "朝の薬が5錠残っています。"}).waitFor();
    assert(await fits() && await panel.evaluate(node => node.scrollWidth <= node.clientWidth));
    await close();
  }
  async function reviewAdmission(adopt) {
    if (!shows("practice", release)) return;
    await help();
    const open = page.locator("[data-path=admission]");
    await open.click();
    const candidate = page.locator(".suggestion-row").filter({hasText: "テスト さくら（患者ID 3）"});
    await candidate.locator(".suggestion-source summary").click();
    await candidate.getByText(/テストさくらさんは入院中です。入院日は確認中です。/).waitFor();
    await button(adopt ? "変更内容を確認" : "不採用の理由を選ぶ").click();
    const dialog = page.locator("dialog[open]");
    if (adopt) {
      const date = dialog.locator("input[type=date]");
      assert.equal(await date.inputValue(), "", "the post does not specify a start date");
      await date.fill(today);
      await button("採用して記録に反映").click();
    } else {
      await dialog.locator("select").selectOption("incorrect");
      await button("不採用を記録").click();
    }
    await dialog.waitFor({state: "hidden"});
    await page.getByText(adopt ? /採用して記録に反映しました/ : /不採用を記録しました/).first().waitFor();
    await help();
    await open.click();
    await page.locator(".suggestion-page").getByText(/に確認待ちはありません/).waitFor();
    assert.equal(await candidate.count(), 0, "a decided admission was offered again");
  }
  async function movedSource() {
    if (!shows("practice", release)) return;
    // Change the fixture in the second tab only, through the board's own versioned writes.
    const assigned = await page.evaluate(async () => {
      const pin = ({patient, history}) => ({patient: patient.patient_id, expected_patient_version: patient.version,
        expected_history: history[0]?.link_id || 0});
      const read = patient => api("hc/patient", {patient});
      await hcPost("unlink", {...pin(await read(1)), project: 101, expected_projects: [101]});
      const room = await api("hc/linked", {project: 101, preview: 1});
      await hcPost("link", {...pin(await read(4)), project: 101, expected_room: room.revision});
      return (await read(4)).mcs.project_id;
    });
    assert.equal(assigned, 101);
    for (const path of ["messages", "tasks"]) {
      await help();
      await page.locator(`[data-path="${path}"]`).click();
      await page.locator("#demo-notice-text").filter({hasText: "患者と元のMCS投稿の対応を確認できません"}).waitFor();
      assert.equal(await page.getByRole("button", {name: /元のMCS投稿 #7/}).count(), 0);
      await page.locator("#demo-notice-close").click();
    }
  }
  async function showMap() {
    await page.locator("[data-path=visit]").click();
    const panel = page.locator(".visit-map-panel:visible").first();
    await panel.locator("summary").first().click();
    // The first use fetches the roads before the screen gets its answer.
    await panel.locator(".map-target").first().waitFor({timeout: 60000});
    await panel.locator("select[name=staff]").selectOption({index: 0});
    await panel.locator("select[name=population]").selectOption("patients");
    await panel.locator(".map-target").nth(72).waitFor();
    await panel.locator(".map-status").filter({hasText: /73地点\s+位置確認済み 73/}).waitFor();
    const map = panel.locator(".map-drawing:visible");
    await map.getByText(/OpenStreetMap contributors/).first().waitFor();
    await map.getByText(/地図を読み込んでいます/).waitFor({state: "hidden"});
    const edition = shows("weekday", release) ? new Intl.DateTimeFormat("ja-JP", {
      year: "numeric", month: "long", day: "numeric", weekday: "short", timeZone: "UTC",
    }).format(new Date(version.map.edition)) : version.map.edition;
    assert((await map.locator(".map-credit").getByText(/^Geofabrik/).innerText()) === `Geofabrik · ${edition} 配布`, "wrong map credit");
    assert.doesNotMatch(await map.innerText(), /取得できません|背景道路なし|背景の線はありません/, "the map has no roads");
    await panel.locator("summary").first().click();
  }
  // Leave requests, one of them a registration, unanswered at the moment of the reset.
  async function resetWhileWaiting() {
    await help();
    await fillPatient();
    const register = await button("登録").elementHandle();
    await page.locator("#demo-reset").evaluate(reset => reset.click());
    await Promise.all([page.waitForEvent("load", {timeout: startup}), register.evaluate(register => {
      for (let i = 0; i < 8; i++) fetch("api/session").catch(() => {});
      register.click();
      document.querySelector("#demo-confirm button[value=reset]").click();
    })]);
  }
  async function reset() {
    await page.locator("#demo-reset").click();
    await Promise.all([page.waitForEvent("load", {timeout: startup}), button("初期化する").click({timeout: startup})]);
  }
  /** The start screen must be open. It is open again afterwards. */
  async function isInitial() {
    await openPrescriptions(3);
    await patients(100);
    await page.setViewportSize(narrow);
    await help();
    await openMemo("");
    await page.setViewportSize(contextOptions.viewport);
    await help();
  }
  async function patients(count) {
    const people = await page.evaluate(async () => (await (await fetch("api/hc/patients?directory=1")).json()).items.length);
    assert.equal(people, count, "wrong number of patients");
  }
  async function enlargedHeader() {
    const previous = await page.evaluate(() => {
      const style = document.documentElement.style;
      const before = style.fontSize;
      style.fontSize = "200%";
      return before;
    });
    try {
      await page.setViewportSize({width: 320, height: 640});
      const actions = page.locator("#demo-help, #demo-reset");
      assert.equal(await actions.count(), 2);
      assert(await actions.evaluateAll(items => items.every(item =>
        item.scrollWidth <= item.clientWidth && item.getBoundingClientRect().right <= innerWidth
      )), "demo instructions and reset must each fit their own control at 200%");

      await page.setViewportSize({width: 844, height: 390});
      const trigger = page.locator("#hc-bar-help .help-trigger");
      const note = page.locator("#hc-bar-help .help-bubble");
      await trigger.click();
      await note.getByText("全体検索", {exact: true}).waitFor();
      await note.getByText("操作者と設定", {exact: true}).waitFor();
      // Closing via Escape alone would miss a panel covering its trigger.
      await trigger.click();
      await note.waitFor({state: "hidden"});
    } finally {
      await page.evaluate(value => { document.documentElement.style.fontSize = value; }, previous);
      await page.setViewportSize(narrow);
    }
  }
  async function chatColumns() {
    // At 1200px the review pane first sits beside both columns.
    await page.setViewportSize({width: 1200, height: 850});
    const deck = page.locator("#timeline"), feed = deck.locator(".chat-feed");
    await feed.locator(".chat-patient").first().click();
    await deck.locator(".chat-review-open:visible").first().click();
    const close = page.locator("#close-detail");
    await close.waitFor();
    assert(await deck.evaluate(el => el.scrollWidth <= el.clientWidth + 1), "the add action pushes part of the feed out of view");
    await close.click();
    await close.waitFor({state: "hidden"});
    const width = () => feed.evaluate(el => el.getBoundingClientRect().width);
    const start = await width();
    await feed.locator(".chat-col-grip").press("ArrowLeft");
    assert(Math.abs(await width() - start + 24) < 1, "the left arrow must narrow the column by one step");
    await page.setViewportSize(narrow);
  }
  async function narrowLayout() {
    await page.setViewportSize(narrow);
    try {
      const nav = page.getByRole("navigation", {name: "主な画面"});
      // Document width checks real horizontal overflow without counting clip-path: inset(50%) visually hidden headers.
      const checkFits = async label => {
        assert(await fits(), `${label} is wider than the phone`);
      };
      const chat = chatLabels(release);
      await nav.getByRole("button", {name: chat.button}).click();
      await page.getByRole("heading", {name: chat.heading, exact: true}).waitFor();
      await checkFits("chats");
      await chatColumns();
      await checkFits("chats after resizing");

      await nav.getByRole("button", {name: /^患者/}).click();
      await page.getByRole("heading", {name: "患者一覧", exact: true}).waitFor();
      await checkFits("patients");
      await enlargedHeader();

      await help();
      await openPrescriptions(3);
      await checkFits("prescriptions");
      // A click would first scroll the control into view and hide this regression.
      await page.waitForFunction(() => {
        const label = document.querySelector(".demo-privacy");
        const controls = [label, document.getElementById("demo-help"), document.getElementById("demo-reset")];
        return controls.every(control => {
          const box = control.getBoundingClientRect();
          const hit = document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
          return box.top >= 0 && box.bottom <= innerHeight && control.contains(hit);
        });
      });
      await help();
      await page.keyboard.press("Escape");
      await page.locator("#demo-welcome").waitFor({state: "hidden"});
      await prescriptions(3);

      await nav.getByRole("button", {name: /^訪問/}).click();
      await page.getByRole("button", {name: /09:30/}).first().waitFor();
      await checkFits("visits");

      await nav.locator(".nav-other > summary").click();
      const coop = nav.getByRole("button", {name: "在宅協力", exact: true});
      if (!(await coop.isVisible())) {
        await nav.locator(".nav-group").filter({hasText: "訪問・在宅連携"}).locator(":scope > summary").click();
      }
      await coop.click();
      await page.getByRole("heading", {name: "在宅協力薬局", exact: true}).waitFor();
      await page.getByRole("tab", {name: "精算・報告", exact: true}).click();
      await page.getByRole("table", {name: "月次精算"}).waitFor();
      await checkFits("cooperation settlement");
    } finally {
      await page.setViewportSize(contextOptions.viewport);
    }
  }
  async function narrowNavigation() {
    await page.setViewportSize({width: 280, height: 640});
    const nav = page.getByRole("navigation", {name: "主な画面"});
    const primary = nav.locator(":scope > button, :scope > .nav-other > summary");
    assert.equal(await primary.count(), 6, "wrong number of main buttons");
    // A fixed navigation bar can clip its last control without widening the document.
    assert(await primary.evaluateAll(items => items.every(item => {
      const rect = item.getBoundingClientRect();
      return rect.left >= 0 && rect.right <= innerWidth && rect.width >= 44 && rect.height >= 44;
    })), "a main button does not fit or is too small to tap");
    await nav.locator(".nav-other > summary").click();
    await nav.locator(".nav-other-list").waitFor({state: "visible"});
    await page.keyboard.press("Escape");
    await nav.locator(".nav-other-list").waitFor({state: "hidden"});
    await page.setViewportSize(contextOptions.viewport);
  }
  async function refusal() {
    const status = await page.evaluate(async () => (await fetch("api/ops/statistics")).status);
    assert.equal(status, 403, "a closed operation was answered");
    await page.locator("#demo-notice[data-kind=unavailable]").waitFor();
    await page.locator("#demo-notice-close").click();
  }
  const actions = {ready, help, practice, reviewAdmission, reviewConversation, movedSource, prescriptions, openPrescriptions, registerPatient, searchPatient,
    addPrescription, saveMemo,
    showMap, reset, resetWhileWaiting, isInitial, narrowLayout, narrowNavigation, refusal, cancelReset: async () => {
      await page.locator("#demo-reset").click();
      await button("キャンセル").click();
    }};
  return Object.fromEntries(Object.entries(actions).map(([name, work]) => [name, (...args) => step(name, () => work(...args))]));
}

/** Nothing a visitor entered may stay on the device. Only the verified, public files may. */
export async function storage(page, ...sites) {
  const state = await page.evaluate(async markers => {
    const kept = [];
    for (const name of await caches.keys()) {
      const cache = await caches.open(name);
      for (const request of await cache.keys()) {
        const bytes = await (await cache.match(request)).arrayBuffer();
        const digest = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)), n => n.toString(16).padStart(2, "0"));
        kept.push({cache: name, url: request.url, sha256: digest.join("")});
      }
    }
    const texts = [localStorage, sessionStorage].flatMap(area => Object.entries({...area}).flat());
    texts.push(document.cookie, location.href, name);
    return {kept, databases: (await indexedDB.databases()).length,
      marked: texts.some(text => markers.some(marker => text.includes(marker) || text.includes(encodeURIComponent(marker))))};
  }, Object.values(entered));
  assert(!state.marked, "entered text stayed in the browser");
  assert.equal(state.databases, 0, "an unexpected browser database");
  assert.equal((await page.context().cookies()).length, 0, "an unexpected cookie");
  return state.kept.map(({cache, url, sha256}) => {
    const match = sites.map(site => {
      const name = Object.keys(site.manifest.assets).find(name => url.endsWith("/" + name));
      return name ? site.manifest.assets[name] : null;
    }).find(Boolean) ?? {};
    const {role, sha256: digest} = match;
    assert(cache === "careboard-assets-1" && ["seed", "map"].includes(role) && digest === sha256, "an unexpected saved file");
    return role;
  }).sort();
}

async function checkQrDraft(page) {
  const qr = page.locator("#demo-qr");
  const card = qr.locator(".demo-qr-card").first();
  const choose = name => card.getByRole("button", {name, exact: true}).click();
  const save = qr.getByRole("button", {name: "選んだ内容を確認済みにする"});
  const make = qr.getByRole("button", {name: "採用した事実で体験版ドラフトを作成"});
  const preview = qr.locator(".demo-qr-preview-text");
  await page.locator("[data-path=qr]").click();
  await choose("採用");
  await save.click();
  await make.click();
  await preview.waitFor();
  await choose("見送り");
  assert(await preview.isHidden() && await make.isHidden(), "the draft still includes a rejected choice");
  await choose("訂正");
  const edit = text => card.locator("textarea").fill(text);
  assert(await save.isDisabled(), "choosing to edit should not adopt the original");
  await edit("   ");
  assert(await save.isDisabled(), "a blank correction must not silently reject a candidate");
  await card.getByText("訂正中", {exact: true}).waitFor();
  const revised = "見本の訂正した内容";
  await edit(revised);
  await save.click();
  await make.click();
  await preview.filter({hasText: revised}).waitFor();
  const original = page.viewportSize();
  await page.setViewportSize({...narrow, width: 320});
  assert(await qr.locator(".demo-qr-content").evaluate(node => node.scrollWidth <= node.clientWidth),
    "the document selector pushed the QR review past the phone width");
  await qr.getByLabel("体験版ドラフトの種類").selectOption("pharmacy.plan");
  assert(await preview.isHidden(), "a report is still visible after switching to the care plan");
  await make.click();
  await preview.filter({hasText: "計画書ドラフト"}).filter({hasText: revised}).waitFor();
  await page.setViewportSize(original);
  await edit("見本の再訂正");
  assert(await preview.isHidden() && await make.isHidden(), "editing the text left the previous draft available");
  await qr.getByRole("button", {name: "閉じる", exact: true}).click();
  await qr.waitFor({state: "detached"});
  await page.locator("#demo-help").click();
  await page.locator("[data-path=qr]").click();
  await preview.filter({hasText: "計画書ドラフト"}).waitFor();
  assert.equal(await card.locator("textarea").inputValue(), revised, "the unsaved edit replaced a reviewed fact");
  await qr.getByRole("button", {name: "閉じる", exact: true}).click();
  await qr.waitFor({state: "detached"});
}

/**
 * The start screen must be ready. `reset` can wrap the restart, for example to time it.
 * `requests` counts the requests of a role; leave it out when the map may have been opened before.
 */
export async function exercise(page, {site, home, reset = work => work(), requests}) {
  const {version} = site, context = page.context(), demo = board(page, version);
  const mapWaits = when => { if (requests) assert.equal(requests("map"), 0, "the map was fetched " + when); };
  // The original board tells its other tabs about unread messages. Demo tabs have separate data.
  const listener = await context.newPage();
  await listener.goto(new URL("NOTICE.txt", home).href);
  await listener.evaluate(() => {
    globalThis.heard = 0;
    globalThis.channels = ["mcs-notifications", "mcs-resident"].map(name => {
      const channel = new BroadcastChannel(name);
      channel.onmessage = () => { globalThis.heard++; };
      return channel;
    });
  });

  await demo.ready();
  if (shows("qrDraft", version.tag)) {
    await checkQrDraft(page);
    await demo.help();
  }
  await demo.registerPatient();
  if (shows("search", version.tag)) await demo.searchPatient();
  await demo.help();
  await demo.reviewConversation("revoke");
  await demo.addPrescription();
  await demo.cancelReset();
  await demo.prescriptions(4);
  if (shows("conversation", version.tag)) {
    await demo.help();
    await demo.reviewConversation("changed");
    await page.locator("#demo-open").click();
  }
  await demo.refusal();
  await demo.saveMemo();
  await demo.reviewAdmission(false);
  await step("保存の範囲", () => storage(page, site));

  await step("別のタブ", async () => {
    const other = await context.newPage(), second = board(other, version);
    await other.goto(home, {timeout: startup});
    await second.ready();
    await second.isInitial();
    await other.setViewportSize(narrow);
    await second.reviewConversation("save");
    await other.setViewportSize(contextOptions.viewport);
    await second.practice();
    await second.reviewAdmission(true);
    await second.movedSource();
    await step("案内後の保存の範囲", () => storage(other, site));
    await other.close();
    await demo.help();
    await demo.openPrescriptions(4);
  });

  await reset(demo.resetWhileWaiting);
  await demo.ready();
  await demo.isInitial();
  mapWaits("before it was opened");
  await demo.showMap();
  if (requests) assert(requests("map") > 0, "the map request was not seen");
  if (shows("narrowLayout", version.tag)) await demo.narrowLayout();
  if (shows("narrowNavigation", version.tag)) await demo.narrowNavigation();
  const kept = await step("保存の範囲", () => storage(page, site));
  assert.deepEqual(kept, ["map", "seed"], "the public files were not saved");

  assert.equal(await listener.evaluate(() => globalThis.heard), 0, "one tab told another about its data");
  await listener.close();
}
