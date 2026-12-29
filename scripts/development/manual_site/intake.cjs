// Both the browser copy and the guide links use this installation source.
const repository = "https://github.com/127yuta/machisoi";

// The build and the browser share this function. Read only the answers used for this purpose.
function composePrompt(answers, releaseTag = null) {
  if (!answers || typeof answers !== "object" || Array.isArray(answers)) {
    throw new TypeError("回答が必要です");
  }
  function choice(key, allowed) {
    const value = Object.getOwnPropertyDescriptor(answers, key)?.value;
    if (!allowed.includes(value)) throw new TypeError("回答を確認してください（" + key + "）");
    return value;
  }

  const purpose = choice("purpose", ["new", "resume", "update", "recovery", "unknown"]);
  const scope = purpose === "unknown" ? null : choice("scope", ["assist", "inspect"]);
  const fresh = purpose === "new";
  const mode = fresh ? choice("mode", ["standalone", "hermes"]) : null;
  const access = fresh ? choice("access", ["fixed", "local", "undecided"]) : null;
  const notice = fresh ? choice("notice", ["off", "slack"]) : null;

  // Plans, comparisons and recovery guidance all stay read-only, even with "assist".
  const inspect = scope === "inspect";
  const support = scope === "assist" && (purpose === "resume" || (fresh && access !== "undecided"));
  const goal = {
    new: "このMacにまちそいを初めて導入したいです。" + (inspect
      ? "今回は導入できる状態かどうかの点検だけをお願いします。"
      : access === "undecided"
        ? "今回は閲覧方法の違いと必要な準備の説明だけをお願いします。"
        : "新規と確認できた場合だけ、必要なソフトの準備から初期設定まで一段階ずつ支援してください。"),
    resume: "このMacでまちそいの初回導入が途中です。" + (inspect
      ? "どこまで済んだかの点検だけをお願いします。"
      : "初回の中断と確認できた場合だけ、未完の段階からの再開を支援してください。"),
    update: "このMacに導入済みのまちそいについて、" + (inspect
      ? "更新前の状態の点検だけをお願いします。"
      : "更新計画の説明だけをお願いします。現在の版と候補の版、変更点、停止時間、移行、退避、再起動、元に戻せる範囲を教えてください。"),
    recovery: "このMacでまちそいの更新が止まったようです。" + (inspect
      ? "中断した更新の点検だけをお願いします。"
      : "中断した更新を調べ、復旧手順の説明だけをお願いします。"),
    unknown: "このMacでまちそいの導入状況が分かりません。新規・初回の途中・導入済み・更新中・更新の中断のどれに当たるか、判別だけをお願いします。",
  }[purpose];

  function preferences() {
    const method = mode === "standalone"
      ? "MCS単独（standalone）を希望します。"
      : "指定先に導入済みのHermesと連携したいです。指定先で確認できない場合や再取得が必要な場合は止めてください。" +
        "Hermes自体の新規取得・再導入や、まちそい単独への切り替えはしないでください。" +
        "Python環境の再作成とプラグインの有効化には別途承認が必要です。";
    const viewing = {
      fixed: "事業所のTailscale内で固定URLを使い、職員としてログインしたいです。",
      local: "保存済みの記録をこのMacだけで閲覧します。固定URLも職員登録も不要です。収集には通信が必要で、既存の遠隔接続は解除しません。",
      undecided: "閲覧方法は未決です。このMacだけで保存済みの記録を読むか、職員としてTailscale内の固定URLを使うか迷っています。方式を指定する事前確認も保留してください。",
    }[access];
    const notifications = notice === "off"
      ? "外部チャット通知は追加しません。"
      : "Slack通知は手順の説明だけです。設定保存前の自動処理も含め、アプリやチャンネルの作成、権限付与、招待、設定、テスト送信・実送信はしないでください。";
    return [method, viewing, notifications].join("\n");
  }

  const limits = support
    ? "まず手元で閲覧を許された非機密の資料と情報だけを読み、操作の直前にも対象と状態を確かめてください。" +
      "導入の事前確認でも通信が発生します。影響を先に説明し、了承を得た範囲で進めてください。未承認の処理を伴う最初の操作の前で止めてください。"
    : "手元で閲覧を許された非機密の資料と情報の読み取りだけをお願いします。通信・取得・疎通確認・書き込み・設定変更・ログイン・収集・送信・導入・起動・更新・復旧・完了監視はせず、事前確認・計画・診断のコマンドも実行しないでください。";
  const authority = "既定値や回答、依頼文の表示・コピー・貼り付け、手順書の例は、通信・設定変更・起動・収集などの承認になりません。" +
    "既存の承認は今回の目的と範囲内でのみ使い、聞き直さないでください。";
  const origin = "参照先は " + repository + " の docs/guides/AGENT_START.md です。" +
    "対象のMacと恒久的な導入先を特定し、実際の版のコードと手順を照合してください。mainやマニュアルと同じ版とは限りません。" +
    "このMacを確認できなければ、別の環境で代行せず本人に安全な確認方法だけを案内してください。";
  const state = "設定・データ・専用Chromeの有無に加え、導入と更新の記録・実行状況を確認してください。" +
    "進行中なら割り込まず、" + (support ? "完了を待ってください。" : "その旨を報告して終えてください。") +
    "判別不能・依頼との不一致・記録の破損・保留があれば現状と次の候補だけを示してください。" +
    "既存の方式・設定・通知先・権限・接続と保留中の通知は維持してください。";

  const manualTag = releaseTag ? "（" + releaseTag + "）" : "";
  const details = {
    new: support && "まちそいの既存環境や途中の作業があれば複製・上書き・更新・再開はしないでください。" +
      "新規取得の承認があれば、職場の指定と正式公開を確認し、マニュアルの対象版" + manualTag + "のタグを指定してください。" +
      "マニュアルの例でソフトを取得したら、実際のタグを確認してください。タグがない場合や、職場の指定またはマニュアルと版が違う場合は止めてください。" +
      "一時フォルダからの導入は LOCAL_AGENT_INSTALL.md に従い、事前確認から導入まで「--mode " +
      mode + (access === "fixed" ? " --with-tailscale" : " --without-tailscale") + "」で統一してください。",
    resume: support
      ? "ソフトの準備中に止まった場合は、原因が解消し、並行実行も保留もなく、前回と同じ導入先・版・コマンド・引数を確認できたときだけ再開してください。" +
        "表示されたコマンドから元の引数を推測しないでください。準備済みなら再導入せず、未完の初期設定・ログイン・必要な職員登録だけを案内してください。"
      : "ソフト準備の中断、準備後の未設定、更新の中断を区別し、元の引数は推測しないでください。",
    update: "更新の適用・再導入・停止・再起動は対象ごとの承認が必要で、今回は行いません。",
    recovery: "state.applying が null でも更新中の印や移行の保留を確かめ、記録は消さないでください。" +
      "巻き戻し・移行再開・台帳復元・通知の再送・保留解除はせず、更新以外の不具合なら症状に応じた確認先を教えてください。",
  }[purpose];

  function connection() {
    const direct = "端末名とネットワークのDNS名が公開の証明書台帳に残ること、職員が全患者の記録を閲覧できること、編集権限の範囲を事前に説明してください。" +
      "Tailscaleが未導入なら本人が導入します。固定URLの有効化には管理者本人のアカウントでの接続と同意が必要です。管理者は本人専用の端末でパスキーを登録します。";
    if (access === "fixed") return direct;
    if (purpose !== "resume" || !support) return "";
    return "元の接続方法を維持してください。固定URLを使わない構成なら職員登録は不要です。\n" +
      "転送方式（Tailscale Serve）では、切り替えや再設定をしないでください。個人用なら本人の端末で、このMacと同じTailscaleアカウントを使います。" +
      "職員用で登録者がいなければ、最初の管理者が自分の端末で登録リンクを開く手順を案内してください。\n" +
      "直接接続（Tailscale専用HTTPS）で最初の管理者の登録が未完了の場合だけ、次の条件が加わります。" + direct;
  }

  const collection = "投稿と返信の収集・保存、添付の取得・保存、返信を含む自動既読化には、閲覧範囲にかかわらず収集対象全体の許可が必要です。";
  const effects = support
    ? "導入中にローカルAI・定期収集・復旧監視が個別に常駐登録・起動し、外部通知が再開することがあります。" +
      "専用ChromeでMCSにログインすると、共有アカウントの登録や確認を中断しても収集が始まることがあります。\n" +
      collection + "専用Chromeを開く前に、ログイン済みなら起動前に、薬局共有のMCSアカウントと施設を照合し、許可を確かめてください。" +
      "許可が一部に限られる場合や不明な場合は、ログインも起動もしないでください。\n" +
      "管理者権限が必要な操作、初期設定、ログイン、同意は本人が端末で行います。代行せず手順を案内してください。"
    : collection + "本人の操作は代行しないでください。";
  const privacy = "認証情報は本人が端末に入力します。秘密値・設定全文・投稿・個人情報をチャットやサイトに貼らず、本人にも貼らせないでください。" +
    "外部AIへの送信（施設責任者の確認が必要）、課金、人の承認が必要な操作は依頼に含めません。";
  const finish = "ソフトの準備、設定保存、MCSログイン、薬局共有アカウントの登録、" +
    (access === "fixed" ? "固定URLへの接続、職員認証、" : "") +
    "初回収集は別々に確認してください。前提と承認がそろった場合だけ、同じセッションで mcs setup postinstall の正常終了まで確認してください。";

  return [
    goal,
    fresh && preferences(),
    limits + "\n" + authority,
    origin + "\n" + state,
    details,
    connection(),
    effects + "\n" + privacy,
    fresh && support && finish,
    support
      ? "各段階の完了・未完了・未確認を分け、止めた場合は次に誰が何をすれば再開できるか教えてください。"
      : "確認できたこと、通信が必要な項目など未確認の点、次に誰が何を判断すればよいかを分けて教えてください。",
  ].filter(Boolean).join("\n\n");
}

if (typeof module !== "undefined") module.exports = {composePrompt, repository};
