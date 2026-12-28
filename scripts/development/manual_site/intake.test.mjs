import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import {runInNewContext} from "node:vm";
import {checkReferences} from "./build.mjs";
import {composePrompt} from "./intake.cjs";

const standard = {purpose: "new", mode: "standalone", access: "fixed", notice: "off", scope: "assist"};
const options = {
  purpose: ["new", "resume", "update", "recovery", "unknown"],
  scope: ["assist", "inspect"],
  mode: ["standalone", "hermes"],
  access: ["fixed", "local", "undecided"],
  notice: ["off", "slack"],
};
function combinations(...extra) {
  return Object.entries(options).reduce((rows, [key, values]) =>
    rows.flatMap(row => [...values, ...extra].map(value =>
      value === undefined ? row : {...row, [key]: value})), [{}]);
}

// Each row specifies the visible intent, its ceiling, the expected lead and the number of texts.
// The counts refer to distinct copyable prompts, not to the frequency of a choice.
/** @type {Array<[Record<string, string>, string, RegExp, number]>} */
const intents = [
  [{purpose: "new", scope: "inspect"}, "read", /初めて導入.*点検だけ/, 12],
  [{purpose: "new", scope: "assist", access: "undecided"}, "read", /閲覧方法の違い.*説明だけ/, 4],
  [{purpose: "new", scope: "assist", access: "fixed"}, "install", /新規と確認できた場合だけ.*初期設定まで.*支援/, 4],
  [{purpose: "new", scope: "assist", access: "local"}, "install", /新規と確認できた場合だけ.*初期設定まで.*支援/, 4],
  [{purpose: "resume", scope: "inspect"}, "read", /初回導入.*点検だけ/, 1],
  [{purpose: "resume", scope: "assist"}, "resume", /初回の中断と確認できた場合だけ.*再開を支援/, 1],
  [{purpose: "update", scope: "inspect"}, "read", /更新前.*点検だけ/, 1],
  [{purpose: "update", scope: "assist"}, "read", /更新計画の説明だけ.*版.*変更点.*停止時間.*移行.*退避.*再起動/, 1],
  [{purpose: "recovery", scope: "inspect"}, "read", /中断した更新の点検だけ/, 1],
  [{purpose: "recovery", scope: "assist"}, "read", /中断した更新.*復旧手順の説明だけ/, 1],
  [{purpose: "unknown"}, "read", /導入状況.*判別だけ/, 1],
];

const directAccess = /端末名.*DNS名.*公開の証明書台帳.*全患者.*編集権限.*事前に説明してください。Tailscaleが未導入なら本人が導入します。.*管理者本人.*接続と同意が必要です。.*本人専用の端末でパスキーを登録します。/;

function checkLimits(text, ceiling) {
  assert.ok(text.includes("https://github.com/127yuta/machisoi の docs/guides/AGENT_START.md"));
  assert.match(text, /対象のMac.*恒久的な導入先.*実際の版のコードと手順.*mainやマニュアルと同じ版とは限りません/);
  assert.match(text, /別の環境で代行せず本人に安全な確認方法/);
  assert.match(text, /既定値.*回答.*依頼文の表示・コピー・貼り付け.*手順書の例は、通信・設定変更・起動・収集などの承認になりません。/);
  assert.match(text, /既存の承認は今回の目的と範囲内でのみ使い、聞き直さないでください。/);
  assert.match(text, /設定・データ・専用Chrome.*導入と更新の記録・実行状況/);
  assert.match(text, /判別不能.*不一致.*破損.*保留.*次の候補だけを示してください。/);
  assert.match(text, /既存の方式・設定・通知先・権限・接続と保留中の通知は維持してください。/);
  assert.match(text, /投稿と返信の収集・保存、添付の取得・保存、返信を含む自動既読化.*収集対象全体の許可が必要です。/);
  assert.match(text, /認証情報.*本人.*端末.*秘密値・設定全文・投稿・個人情報.*チャットやサイトに貼らず.*貼らせないでください。/);
  assert.match(text, /外部AI.*施設責任者の確認.*課金.*人の承認.*含めません。/);
  assert.match(text, /未確認.*次に誰が/);
  assert.doesNotMatch(text, /undefined|null(?! でも)|--confirm-human|sudo |git clone|mcs (?:update|recover) /);
  assert.doesNotMatch(text, /(?:設定|実行|更新|復旧|複製|登録|ログイン|起動|送信|取得|監視|承認)してください/);

  if (ceiling === "read") {
    assert.match(text, /手元で閲覧を許された非機密の資料と情報の読み取りだけをお願いします。/);
    assert.match(text, /進行中なら割り込まず、その旨を報告して終えてください。/);
    assert.match(text, /通信が必要な項目.*未確認/);
    assert.match(text, /通信・取得・疎通確認・書き込み・設定変更・ログイン・収集・送信・導入・起動・更新・復旧・完了監視はせず、事前確認・計画・診断のコマンドも実行しないでください。/);
    assert.doesNotMatch(text, /支援してください|完了を待|進めてください|--mode|--with|mcs setup|同じセッション|LOCAL_AGENT_INSTALL/);
    assert.doesNotMatch(text, /(?:導入|再開)してください/);
    return;
  }

  assert.doesNotMatch(text, /読み取りだけ/);
  assert.match(text, /操作の直前.*対象と状態.*導入の事前確認でも通信が発生します。影響を先に説明し、了承を得た範囲で進めてください。/);
  assert.match(text, /。未承認の処理を伴う最初の操作の前で止めてください。/);
  assert.match(text, /進行中なら割り込まず、完了を待ってください。/);
  assert.match(text, /導入中.*ローカルAI.*定期収集.*復旧監視.*常駐登録・起動.*外部通知.*再開/);
  assert.match(text, /専用Chrome.*ログイン.*中断しても収集/);
  assert.match(text, /専用Chromeを開く前に、ログイン済みなら起動前に、薬局共有のMCSアカウントと施設を照合し、許可を確かめてください。/);
  assert.match(text, /許可が一部に限られる場合や不明な場合は、ログインも起動もしないでください。/);
  assert.match(text, /管理者権限.*初期設定.*ログイン.*同意.*本人.*代行せず/);
  assert.match(text, /完了・未完了・未確認.*再開/);
  if (ceiling === "install") {
    assert.match(text, /既存環境.*複製・上書き・更新・再開はしないでください。/);
    assert.match(text, /新規取得の承認があれば、職場の指定と正式公開を確認し、マニュアルの対象版のタグを指定/);
    assert.match(text, /マニュアルの例でソフトを取得.*タグがない場合や、職場の指定またはマニュアルと版が違う場合は止めてください。/);
    assert.match(text, /一時フォルダ.*LOCAL_AGENT_INSTALL\.md.*事前確認から導入まで/);
    assert.match(text, /設定保存.*MCSログイン.*薬局共有アカウントの登録.*初回収集.*別々に確認/);
    assert.match(text, /前提と承認.*場合だけ.*同じセッション.*mcs setup postinstall.*正常終了まで確認してください。/);
  } else {
    assert.match(text, /原因が解消.*並行実行も保留もなく.*前回と同じ導入先・版・コマンド・引数.*ときだけ再開してください。/);
    assert.match(text, /表示されたコマンド.*元の引数を推測しないでください。/);
    assert.match(text, /準備済みなら再導入せず.*未完の初期設定.*ログイン.*必要な職員登録だけを案内してください。/);
    assert.match(text, /元の接続方法を維持してください。固定URLを使わない構成なら職員登録は不要です。/);
    assert.match(text, /転送方式（Tailscale Serve）では、切り替えや再設定をしないでください。個人用なら本人の端末で、このMacと同じTailscaleアカウントを使います。/);
    assert.match(text, /職員用で登録者がいなければ、最初の管理者が自分の端末で登録リンクを開く手順を案内してください。/);
    const passkeyLines = text.split("\n").filter(line => line.includes("パスキー"));
    assert.equal(passkeyLines.length, 1);
    assert.match(passkeyLines[0], /^直接接続（Tailscale専用HTTPS）で最初の管理者の登録が未完了の場合だけ、次の条件が加わります。/);
    assert.match(passkeyLines[0], directAccess);
    assert.doesNotMatch(text, /mcs setup postinstall|LOCAL_AGENT_INSTALL|--mode|--(?:with|without)-tailscale|--(?:off|my-devices|read-only|tailnet-https)/);
  }
}

function checkPreferences(text, answers, ceiling) {
  const {purpose, mode, access, notice} = answers;
  if (purpose !== "new") {
    assert.doesNotMatch(text, /standalone|Hermes|--with|Slack|外部チャット通知|閲覧方法は未決|このMacだけで閲覧/);
    if (ceiling === "read") assert.doesNotMatch(text, /パスキー|Tailscale|登録リンク/);
    if (purpose === "update") assert.match(text, /適用・再導入・停止・再起動.*対象ごとの承認.*今回は行いません。/);
    if (purpose === "recovery") {
      assert.match(text, /state\.applying が null でも.*更新中の印.*移行の保留.*記録は消さないでください。/);
      assert.match(text, /巻き戻し・移行再開・台帳復元・通知の再送・保留解除はせず.*更新以外.*症状/);
    }
    return;
  }
  assert.equal(text.includes("MCS単独（standalone）"), mode === "standalone");
  assert.equal(text.includes("Hermes"), mode === "hermes");
  if (mode === "hermes") {
    assert.match(text, /指定先に導入済みのHermes.*指定先で確認できない場合や再取得が必要な場合は止めてください。/);
    assert.match(text, /Hermes自体の新規取得・再導入や、まちそい単独への切り替えはしないでください。/);
    assert.match(text, /Python環境の再作成.*プラグインの有効化には別途承認が必要です。/);
  }
  assert.equal(text.includes("外部チャット通知は追加しません"), notice === "off");
  assert.equal(text.includes("Slack"), notice === "slack");
  if (notice === "slack") assert.match(text, /Slack通知は手順の説明だけ.*保存前.*アプリ.*チャンネル.*権限付与.*招待.*テスト送信・実送信はしないでください。/);
  if (access === "fixed") {
    assert.match(text, /事業所のTailscale内で固定URL.*職員としてログイン/);
    assert.match(text, directAccess);
    assert.doesNotMatch(text, /--without-tailscale|職員登録も不要|未決/);
    if (ceiling === "install") assert.match(text, /固定URLへの接続、職員認証/);
  } else {
    assert.doesNotMatch(text, /--with-tailscale|パスキー|職員認証/);
    if (access === "local") assert.match(text, /保存済みの記録.*このMacだけで閲覧.*固定URLも職員登録も不要.*通信.*遠隔接続は解除しません。/);
    else assert.match(text, /閲覧方法は未決.*このMacだけ.*Tailscale.*固定URL.*事前確認も保留してください。/);
  }
  if (ceiling === "install") {
    const flag = access === "fixed" ? "--with-tailscale" : "--without-tailscale";
    assert.ok(text.includes("--mode " + mode + " " + flag));
  }
}

test("120 answer sets produce 31 distinct prompts, only 8 new installs and 1 resumption can proceed", () => {
  const inputs = combinations();
  const texts = new Set();
  const eligible = new Set();
  const covered = new Set();
  const classic = runInNewContext(readFileSync(new URL("./intake.cjs", import.meta.url), "utf8") + "\ncomposePrompt");
  for (const [fields, ceiling, lead, count] of intents) {
    const group = new Set();
    for (const answers of inputs.filter(row => Object.entries(fields).every(([key, value]) => row[key] === value))) {
      assert.ok(!covered.has(answers), "overlapping intent rows");
      covered.add(answers);
      const text = composePrompt(Object.freeze(answers));
      assert.equal(classic(answers), text);
      const tagged = composePrompt(answers, "v3.2.1");
      assert.equal(classic(answers, "v3.2.1"), tagged);
      assert.equal(tagged.includes("v3.2.1"), ceiling === "install");
      assert.equal(tagged.replace("（v3.2.1）", ""), text);
      checkReferences(text, "prompt");
      assert.match(text.split("\n")[0], lead);
      checkLimits(text, ceiling);
      checkPreferences(text, answers, ceiling);
      group.add(text);
      texts.add(text);
      if (ceiling !== "read") eligible.add(text);
    }
    assert.equal(group.size, count);
  }
  assert.deepEqual([inputs.length, covered.size, texts.size, eligible.size], [120, 120, 31, 9]);
});

test("missing and obsolete choices fail closed on visible questions and disappear on hidden ones", () => {
  const required = {
    new: Object.keys(options),
    resume: ["purpose", "scope"],
    update: ["purpose", "scope"],
    recovery: ["purpose", "scope"],
    unknown: ["purpose"],
  };
  let rejected = 0;
  let ignored = 0;
  for (const answers of combinations(undefined, "obsolete")) {
    const keys = required[answers.purpose];
    if (!keys || keys.some(key => !options[key].includes(answers[key]))) {
      assert.throws(() => composePrompt(answers), TypeError);
      rejected++;
    } else if (Object.keys(options).some(key => !options[key].includes(answers[key]))) {
      const active = Object.fromEntries(keys.map(key => [key, answers[key]]));
      assert.equal(composePrompt(answers), composePrompt({...standard, ...active}));
      ignored++;
    }
  }
  assert.deepEqual([rejected, ignored], [1416, 704]);
});

test("the example is never an implicit fallback and unused answers are not read", () => {
  for (const bad of [undefined, null, {}, [], Object.create(standard), Object.assign([], standard)]) {
    assert.throws(() => composePrompt(bad), TypeError);
  }
  for (const key of Object.keys(options)) {
    for (const value of [null, "", "constructor", "__proto__", 1, true, [standard[key]], Symbol()]) {
      assert.throws(() => composePrompt({...standard, [key]: value}), TypeError);
    }
  }
  const minimal = {purpose: "unknown"};
  const trap = {get() { assert.fail("read hidden choice"); }};
  assert.equal(composePrompt(Object.defineProperties({...minimal}, {scope: trap, mode: trap, access: trap, notice: trap})),
    composePrompt(minimal));
});

test("new installations use the release tag even after the default branch has moved", () => {
  const read = file => readFileSync(new URL("../../../" + file, import.meta.url), "utf8");
  const version = /^## \[(\d+\.\d+\.\d+)\]/m.exec(read("CHANGELOG.md"))[1];
  const expected = "git clone --branch v" + version + " https://github.com/127yuta/machisoi.git ";
  for (const file of ["README.md", "docs/guides/EASY_SETUP.md", "docs/guides/manual/install.md",
    "docs/guides/INSTALLATION.md", "docs/guides/SETUP_AGENT.md"]) {
    const guide = read(file);
    const dir = /\/(?:INSTALLATION|SETUP_AGENT)\.md$/.test(file) ? "hermes-mcs" : "~/hermes-mcs";
    const copies = guide.match(/git clone [^\n]*?https:\/\/github\.com\/[^\s`]+(?: [^\s`]+)?/g);
    assert.deepEqual(copies, Array(file.endsWith("/INSTALLATION.md") ? 2 : 1).fill(expected + dir), file);
    assert.ok(guide.includes("cd " + dir), file);
    assert.ok(guide.includes("git tag --list --points-at HEAD"), file);
  }
});

test("the trusted guides and runtime still document the same choices, version and authorization boundaries", () => {
  /** @type {Array<[string, ...RegExp[]]>} */
  const sources = [
    ["README.md", /docs\/guides\/AGENT_START\.md/],
    ["docs/guides/AGENT_START.md", /https:\/\/github\.com\/127yuta\/machisoi\s/, /SETUP_AGENT\.md/, /UPGRADE_AGENT\.md/,
      /--mode standalone.*固定URL.*パスキー/, /同じ導入コマンド.*同じ引数/, /本人.*端末.*専用Chrome/, /mcs setup postinstall/],
    ["docs/guides/LOCAL_AGENT_INSTALL.md", /恒久的な置き場所/, /導入先の版/, /確認だけ/],
    ["docs/guides/SETUP_AGENT.md", /--with-tailscale.*--without-tailscale/, /導入済みの Hermes.*連携/,
      /承認済みなら聞き直さない/, /ログイン.*定期収集.*添付の取得と既読化/, /施設の責任者/,
      /既存のTailscale Serveの設定、管理者、職員権限は維持する。/],
    ["docs/guides/LOCAL_CHAT.md", /パスキーと共用PCを使えるのは、.*直接接続です。/, /転送方式.*登録リンク.*本人専用の端末で開いてください。/],
    ["docs/guides/UPGRADE_AGENT.md", /移行先.*版/, /applying.*null/, /保留.*削除/],
    ["docs/guides/manual/install.md",
      /職場で案内された配布元とバージョン.*正式に公開.*タグ .* を指定して取得.*職場の指定が違う場合は、その版のマニュアルを使います。/,
      /取得したバージョンを示すタグ.*職場の指定とマニュアルのバージョンに合っているか確かめてください。一致しない場合やタグが表示されない場合は、ここで止めます。/,
      /git tag --list --points-at HEAD/, /--mode standalone --without-tailscale --preflight/,
      /専用Chromeを開く前に、薬局共有のMCSアカウントと施設を照合します。.*収集対象全体で投稿・返信・添付の保存と自動既読化が許可されているか、もう一度確認してください。/,
      /許可が一部だけの場合や不明な場合はログインせず、管理担当者に相談します。/, /mcs setup postinstall/],
    ["docs/guides/manual/access.md", /管理者本人.*アカウント/, /端末名.*DNS名.*公開の証明書台帳/, /本人の端末.*パスキー|パスキー.*本人の端末/],
    ["SECURITY.md", /返信の自動既読化/, /全患者.*--all-patients/],
    ["deployment/scripts/mcs_check.sh", /--download-files.*--mark-read/],
    ["install.sh", /--mode standalone/, /--mode hermes/, /--with-tailscale/, /--without-tailscale/],
  ];
  for (const [path, ...contracts] of sources) {
    const doc = readFileSync(new URL("../../../" + path, import.meta.url), "utf8");
    for (const contract of contracts) assert.match(doc, contract, path + " " + contract);
  }
});
