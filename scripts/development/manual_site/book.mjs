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
export const extras = [
  {id: "screens", label: "画面から探す"},
  {id: "updates", label: "この版の変更点"},
  {id: "references", label: "詳しい資料"},
];
export const pages = [...chapters, ...extras];

// Each reviewed capture pairs a title and chapter with its source version and SHA-256.
// The reviewed set is documented in docs/screenshots/careboard/README.md.
export const screens = {
  today: ["今日の予定と担当", "today", "1.5.2", "5c3478d7f2fb4de3e3ca04b4a3f5abb56fd1a157b0fc2e26b8b645a1671e43cf"],
  "today-phone": ["スマートフォンの「今日」", "today", "1.5.2", "a4da4a976100e6b338bf680e8306eab40dc0afe7edb78c3cf3f7f4d1fecaf594"],
  "mobile-help": ["スマホ上部のアイコンの説明", "today", "1.5.2", "2cdf8ac74fb37e3c9847c3776f7d95f794b5d70fe63ff5d1a27adff7c788c744"],
  chat: ["患者ごとのチャット", "chat", "1.5.2", "f41f29ae8de431674cc2a959c7e1bd0015e3ca0d0591e8744c7ea68868241aca"],
  search: ["全体検索の結果", "chat", "1.5.2", "29f4f4b385c35095ffd5adb868f95b86c36f33898fe05116910fc65b0b143cb9"],
  timeline: ["同じ患者の経過を時系列で見る", "chat", "1.5.2", "ac2956e75f31aebdda417c3a43e805fed56a0735f3f49cefe40e722ce9bc409c"],
  checks: ["確認事項から投稿を探す", "chat", "1.5.2", "1f9ba38eb9c477af4efecbb50e0bbd26c8988945e16b34dadd9a2e8ab6dc629b"],
  source: ["投稿の原文を開く", "chat", "1.5.2", "3eff0b1b3ef29bd40f447a5e5564918089157e83d6ffdc219521a5fe5a66aa72"],
  patients: ["患者一覧で最近の変化を見る", "patients", "1.5.2", "72fb2d16f71e45bd99407c31ab666b07175f46231779883b1042c379992edc61"],
  facilities: ["施設ごとの入居者を確認する", "patients", "1.5.2", "19c8de4d0b958db2ebcbe56f5348cd4682b12dc35e676efe366d295c26e1ae40"],
  patient: ["患者情報と注意事項", "patients", "1.5.2", "a779560de75f19d5dc03ab18ae5190bd32ab00df88e31725232864a3b109a283"],
  "mobile-create": ["スマホから連絡やタスクを作る", "handoff", "1.5.2", "8515ccb588c11bb1e8dceaacb09fe7ad1404959178439228e30fda33157ce769"],
  message: ["事業所内の連絡に返信する", "handoff", "1.5.2", "6f8d09f5be58a525aa6e323978382d219c0d5635ba568ff8ce27993307c8bda6"],
  visits: ["職員別の訪問予定と空き時間", "visits", "1.5.2", "6952eae0999451f7f04208b91d5ca9c7c82ebab10f488fca15404a0947920410"],
  "visit-record": ["訪問メモを入力する", "visits", "1.5.2", "d397ea2b6d2f9a26cd77cb41a132dfe96394b9bbeab90dcec2b678675bb3d5bb"],
  prescription: ["処方の入力と用量の内訳", "prescriptions", "1.5.2", "e8596e4a7ac4bc8be8b953d44d21879ef02724920d2b605840d6e36226eb1e14"],
  "drug-search": ["医薬品名で検索する", "prescriptions", "1.5.2", "12de655f6be217cf031040224aca7ae3ddafd1a66b432f1ca92f945709bd8a66"],
  history: ["過去の処方と用量を見る", "prescriptions", "1.5.2", "d23b9509156ea681efcd82bd92bb672388d80f0c2bf2bdb8fdf8976ba3e08515"],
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
