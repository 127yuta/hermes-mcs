// Page order is also the reading order for the back and forward links.
/** @type {Array<[string, string, Array<[string, string]>]>} */
export const parts = [
  ["はじめに", "環境を整え、職員が自分の端末で開けるようにします。", [
    ["practice", "体験版で練習する"],
    ["prepare", "導入の準備をする"],
    ["install", "Macに導入する"],
    ["access", "職員と端末を登録する"],
  ]],
  ["日々の確認", "出勤から引き継ぎまで、担当する患者の状況を確かめます。", [
    ["today", "今日の予定と依頼"],
    ["chat", "投稿・返信・添付を読む"],
    ["patients", "患者と施設を探す"],
    ["handoff", "担当を決めて引き継ぐ"],
  ]],
  ["訪問と記録", "訪問の順番を組み、記録を残して報告します。", [
    ["visits", "訪問の予定と記録"],
    ["map", "地図と訪問ルート"],
    ["prescriptions", "処方を入力する"],
    ["reports", "報告書を作る"],
  ]],
  ["設定と保守", "設定の変更、更新、いつもと違うときの確認に使います。", [
    ["settings", "通知と外部サービス"],
    ["maintenance", "更新とバックアップ"],
    ["help", "困ったときの対処"],
  ]],
];

export const shortcuts = {
  access: "端末の登録", today: "今日の確認", visits: "訪問メモ", help: "困ったとき",
};

export const chapters = parts.flatMap(([part, , links]) =>
  links.map(([id, label]) => ({id, label, part})));
export const setupTitle = "インストールするためのプロンプトを作る";
export const extras = [
  {id: "screens", label: "画面から探す"},
  {id: "updates", label: "この版の変更点"},
  {id: "references", label: "詳しい資料"},
];
export const pages = [...chapters, ...extras];

// Each reviewed capture pairs a title and chapter with its source version and SHA-256.
// The reviewed set is documented in docs/screenshots/careboard/README.md.
export const screens = {
  "demo-start": ["体験版で練習したい操作を選ぶ", "practice", "1.5.2", "29c442506d7ecccd51beb00bc547c4ba0eeb890a0e70ee86509148a9d48adba6"],
  "demo-patient": ["架空の名前と電話番号を入力する", "practice", "1.5.2", "d4a154b22a0a038cc1eadb30edda48461185663dc2ab6c553b8419e6d0d98e7c"],
  "demo-result": ["登録した患者を全体検索で見つける", "practice", "1.5.2", "cb3bc108e36896bdf0565a53b8b369eb315acfe4332ece0fe2fee9f648e46808"],
  "demo-memo": ["訪問メモが保存されたか確かめる", "practice", "1.5.2", "3c40b6a7e4a84c1f4cd61717c1edd557d92fd5801deafc78f82aa6fd70395ca4"],
  "demo-reset": ["練習で入力した内容を消す", "practice", "1.5.2", "caf27bae4e2a026b12071f585f393ce0aa00a479820d8de6350db8d5283187ea"],
  "setup-request": ["Macの状況に合わせてインストール用のプロンプトを作る", "prepare", "1.5.2", "2bda893eee8e8e6ce5a779ad913de6909539250cf9ac0b5b4f3f846859ce37c9"],
  "system-overview": ["収集の進み具合と処理待ちを確かめる", "install", "1.5.2", "f16ca43359d9fd145e0b9201e1d84191ca3aba45c25866a74b2461caea08caf6"],
  "staff-list": ["職員を検索して重複登録を防ぐ", "access", "1.5.2", "384ec253af94b0cbed559ad76933b952a32b3caca7ad9e1029af7a2df9f81176"],
  "staff-check": ["登録する職員の資格と権限を確かめる", "access", "1.5.2", "92284fcb21b6a6c4554f1cc87f92ecef3e55970c842f4924fca24f4d71340188"],
  "login-code": ["個人端末で初回の登録コードを使う", "access", "1.5.2", "1aab767ffc9b98601e2c09921690fc845c6863a350c5d63ccccf02bdb95986fe"],
  "login-passkey": ["職員名を確認してパスキーを登録する", "access", "1.5.2", "af5e353068c375fab6a4b914a3d4086d3cb712926fcd857745972af309e968f6"],
  "login-shared": ["共用PCで職員ごとにログインする", "access", "1.5.2", "d4ec000ea7d824526644d7fb2b0d649bd2e924680858314bde89b2b76d67e7b7"],
  "login-personal": ["個人端末のログイン方法を選ぶ", "access", "1.5.2", "a0a92714cd4cfc4273da9e6382f5934a35b19fab0ba2b95a1842dcf30333a9d9"],
  today: ["今日の予定と担当", "today", "1.5.2", "5c3478d7f2fb4de3e3ca04b4a3f5abb56fd1a157b0fc2e26b8b645a1671e43cf"],
  "today-phone": ["スマートフォンの「今日」", "today", "1.5.2", "a4da4a976100e6b338bf680e8306eab40dc0afe7edb78c3cf3f7f4d1fecaf594"],
  "mobile-help": ["スマホ上部のアイコンの説明", "today", "1.5.2", "2cdf8ac74fb37e3c9847c3776f7d95f794b5d70fe63ff5d1a27adff7c788c744"],
  chat: ["患者ごとのチャット", "chat", "1.5.2", "f41f29ae8de431674cc2a959c7e1bd0015e3ca0d0591e8744c7ea68868241aca"],
  search: ["全体検索の結果", "chat", "1.5.2", "29f4f4b385c35095ffd5adb868f95b86c36f33898fe05116910fc65b0b143cb9"],
  timeline: ["同じ患者の経過を時系列で見る", "chat", "1.5.2", "ac2956e75f31aebdda417c3a43e805fed56a0735f3f49cefe40e722ce9bc409c"],
  checks: ["確認事項から投稿を探す", "chat", "1.5.2", "1f9ba38eb9c477af4efecbb50e0bbd26c8988945e16b34dadd9a2e8ab6dc629b"],
  patients: ["患者一覧で最近の変化を見る", "patients", "1.5.2", "72fb2d16f71e45bd99407c31ab666b07175f46231779883b1042c379992edc61"],
  facilities: ["施設ごとの入居者を確認する", "patients", "1.5.2", "19c8de4d0b958db2ebcbe56f5348cd4682b12dc35e676efe366d295c26e1ae40"],
  patient: ["患者情報と注意事項", "patients", "1.5.2", "a779560de75f19d5dc03ab18ae5190bd32ab00df88e31725232864a3b109a283"],
  source: ["投稿の原文を開く", "handoff", "1.5.2", "3eff0b1b3ef29bd40f447a5e5564918089157e83d6ffdc219521a5fe5a66aa72"],
  "mobile-create": ["スマホから連絡やタスクを作る", "handoff", "1.5.2", "8515ccb588c11bb1e8dceaacb09fe7ad1404959178439228e30fda33157ce769"],
  message: ["事業所内の連絡に返信する", "handoff", "1.5.2", "6f8d09f5be58a525aa6e323978382d219c0d5635ba568ff8ce27993307c8bda6"],
  "task-progress": ["残薬を確認するタスクに経過を残す", "handoff", "1.5.2", "601393590fd1a785c8275d102b891f0247c2a9e1b8c77fb34951ce9040abdb71"],
  "handoff-target": ["申し送りの共有先を確かめる", "handoff", "1.5.2", "df991814314d413326e706a3cae5cdd32b5db65436831b40768369db063a3ac9"],
  visits: ["職員別の訪問予定と空き時間", "visits", "1.5.2", "6952eae0999451f7f04208b91d5ca9c7c82ebab10f488fca15404a0947920410"],
  "visit-record": ["訪問メモを入力する", "visits", "1.5.2", "d397ea2b6d2f9a26cd77cb41a132dfe96394b9bbeab90dcec2b678675bb3d5bb"],
  "visit-confirmed": ["確定した訪問記録の内容を読む", "visits", "1.5.2", "eeceeea6c27527a7def810dcd3b4166fd2779476fda1713053a39a78b47a1022"],
  "map-visits": ["担当者ごとに訪問先を地図で見る", "map", "1.5.2", "6bd722495916df678942e223cf5331416af6cb76f099f9750bc9c76bc9c90e11"],
  "map-setup": ["地図を入手する範囲を決める", "map", "1.5.2", "e5d6d2c58a6ff42659564887ba8b5092b2f41831fbb46fe4542bf8fd4e7c2786"],
  "map-directory": ["スマホで台帳の患者と施設を探す", "map", "1.5.2", "4e7e35c3811c096aa3adedb5b4849f71c23d9fb47cdcc57bc5120f8a1df015f9"],
  "route-day": ["午前と午後の訪問ルートを見比べる", "map", "1.5.2", "7a6c32673792daaafc60b3d6a4be02aff97fbdb6bb9edc3de389c14c2ea97c94"],
  "route-stops": ["スマホで訪問時刻と帰着予定を読む", "map", "1.5.2", "0519148399cbea5ddc165d18a75563601aff99601024832f6f29f0a483f0b4e7"],
  "route-proposal": ["自動提案の担当と日付を指定する", "map", "1.5.2", "5dd34be0a7388aa931121d3653197b5fc78cf607a964eaae6c4d36fc7a76698c"],
  prescription: ["処方の入力と用量の内訳", "prescriptions", "1.5.2", "e8596e4a7ac4bc8be8b953d44d21879ef02724920d2b605840d6e36226eb1e14"],
  "drug-search": ["医薬品名で検索する", "prescriptions", "1.5.2", "12de655f6be217cf031040224aca7ae3ddafd1a66b432f1ca92f945709bd8a66"],
  history: ["過去の処方と用量を見る", "prescriptions", "1.5.2", "d23b9509156ea681efcd82bd92bb672388d80f0c2bf2bdb8fdf8976ba3e08515"],
  "report-status": ["報告を渡した記録を宛先ごとに読む", "reports", "1.5.2", "603919960052cdb78cac81c5fb6da65c8e23dc75b0e852325845626a521e2d29"],
  "report-review": ["従来の様式で下書きを作る前の確認", "reports", "1.5.2", "dfbed734b733c1a47b3b1473733e21a80d469bce942a50c276779ddc6b4c909d"],
  "report-selected": ["介護保険で宛先が2件選ばれた例", "reports", "1.5.2", "d4329f60036852f971b5b6059e6551c28dbeb8f69227a59e9620b4d10673a3d1"],
  "report-missing": ["保険の別も関係機関も未登録の例", "reports", "1.5.2", "e94914888da3e3397da675f7789ad4b775b5957f82afe5b90ac58f31688ac4c1"],
  "report-delivery": ["実際に渡した方法と日付を記録する", "reports", "1.5.2", "b658f2c261105339719cc5c492f6c7df7fe32c96b310f19a83b8eef153e84600"],
  "operator-menu": ["スマホで職員名から設定を開く", "settings", "1.5.2", "d65da17ad8aaa6cc913b617bf476d578651f28c44dcea1095096db9484782f1e"],
  "notification-settings": ["当番中の担当外通知と静音時間を確認する", "settings", "1.5.2", "bfef1e9ab2eeaf08a7dea4791e85a398a014d0b428e47471796ff10f8de1b340"],
  "backup-status": ["収集台帳と在宅台帳の写しを確認する", "maintenance", "1.5.2", "81fc2efbe9f3340123b19a693fae3412fb125d10c80dcfe9800654658d2e5257"],
  "update-time": ["更新する時刻と了承した人を確かめる", "maintenance", "1.5.2", "eb5d1c8e7bbfb969e8e40381cef7376ff0da2dc51bd22a6be8862addd53aadbf"],
  "device-help": ["管理者が紛失した端末の確認手順を開く", "help", "1.5.2", "80ca21c9a34e032d51175ef8b599cad2c0e5e93cc77f1e639c9210a3199936ec"],
};

// Link each guide back to the steps that use it.
export const guides = {
  EASY_SETUP: "初めての導入と更新",
  LOCAL_CHAT: "まちそいの操作ガイド",
  SETTINGS: "運用設定の確認と切替",
  COLLECTION_DIAGNOSTICS: "収集状態の見方",
  BACKUP: "バックアップと復元",
  CLOUD_LLM: "外部AIの利用と設定",
  UPGRADE_AGENT: "導入済みの端末の更新と復旧",
  INSTALLATION: "詳しい導入条件",
  NOTIFICATION_RECOVERY: "通知の配送結果と復旧",
  BCP: "業務を続けるための備えと訓練",
};
