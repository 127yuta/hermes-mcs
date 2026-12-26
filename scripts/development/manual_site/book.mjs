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
// The phone shot predates the desktop one. See docs/screenshots/careboard/README.md.
export const screens = {
  today: ["今日の予定と担当", "today", "1.5.2", "a91200bd168bb908a861f7a76869f9020bc95cade020705f2a357a0b02322285"],
  "today-phone": ["スマートフォンの「今日」", "today", "1.5.0", "179791caf760053458706a2f1ae2a83e536d512612d96349ff7b0d32b78b44c5"],
  chat: ["患者ごとのチャット", "chat", "1.5.2", "c32a8ee1b1bc4abdbf64394a7ca83959d9e554833dd4992219201561d5b892d4"],
  search: ["全体検索の結果", "chat", "1.5.2", "edb7251223bde253debac7a1b540f9232ed6a1b230a37626c71d8dd3ec7aa778"],
  timeline: ["同じ患者の経過を時系列で見る", "chat", "1.5.0", "a7af94edf7f64a07d3681913e8de0138e622bd8343d80d7b0f0328483728a1e8"],
  checks: ["確認事項から投稿を探す", "chat", "1.5.0", "36a79dd51484a8528a63e5961003311c75db231e8ea93f16f9597390d9ded40b"],
  source: ["投稿の原文を開く", "chat", "1.5.0", "5adab84d12e9ad5d9f0fa77aca066657bec74bac88ec8b47c6a6d2f19a55f04d"],
  patients: ["患者一覧で最近の変化を見る", "patients", "1.5.0", "f646910407ec9dd7530cc075e67cd31c2506b005b31329427e65bf01edc512ed"],
  facilities: ["施設ごとの入居者を確認する", "patients", "1.5.0", "b03aa0b1e811393f8cd224ce76e48ed164c8be26fd51d59386241040713df1d6"],
  patient: ["患者情報と注意事項", "patients", "1.5.0", "fe07d311bd4f0b515964c6e6f1ca0e430d422bf77d6c57918a8af744a88373ca"],
  message: ["事業所内の連絡に返信する", "handoff", "1.5.2", "19124272c905980e6fc4ca0f5895ac0a7e2f2e4ea58fa94d2fdce294dc941e99"],
  visits: ["職員別の訪問予定と空き時間", "visits", "1.5.2", "f915eabe815643d2b9439b882839d106e2934a9a4974f2ec115aacb7a286e5a8"],
  "visit-record": ["訪問メモを入力する", "visits", "1.5.0", "23eb6dee892569d491b3ad68fce750edbda95ac851ab12426c32c3b763145888"],
  prescription: ["処方日と薬品を入力する", "prescriptions", "1.5.0", "0a21b9002b2f4da5d1b9224f1713933f580fc120cc059c26a9e84bdad01b3379"],
  "drug-search": ["医薬品名で検索する", "prescriptions", "1.5.0", "24480c14b4b9ebef67aa3b32edee86917f3679b44a8fa2c981a00ac4b22a8131"],
  history: ["過去の処方と用量を見る", "prescriptions", "1.5.0", "6ac25cd3dc62bcb437bccb2b64c8f2b8a9b73e963e418754efacb8b31547de2f"],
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
