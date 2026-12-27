// Page order is also the reading order for the back and forward links.
/** @type {Array<[string, string, Array<[string, string]>]>} */
export const parts = [
  ["はじめに", "環境を整え、職員が自分の端末で開けるようにします。", [
    ["digest", "使い方ダイジェスト"],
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
    ["errors", "エラーコード集"],
  ]],
];

export const shortcuts = {
  errors: "エラーコード集", access: "端末の登録", today: "今日の確認", visits: "訪問メモ", help: "困ったとき",
};

export const chapters = parts.flatMap(([part, , links]) =>
  links.map(([id, label]) => ({id, label, part})));
export const setupTitle = "インストールするためのプロンプトを作る";
export const extras = [
  {id: "screens", label: "画面から探す"},
  {id: "archive", label: "過去のマニュアル"},
  {id: "updates", label: "変更点"},
  {id: "references", label: "詳しい資料"},
];
export const pages = [...chapters, ...extras];

// Each reviewed capture pairs a title and chapter with its source version and SHA-256.
// The reviewed set is documented in docs/screenshots/careboard/README.md.
export {default as screens} from "./screens.json" with {type: "json"};

export const repository = "https://github.com/127yuta/hermes-mcs";
export const guideLink = (id, commit) => `${repository}/blob/${commit ?? "main"}/docs/guides/${id}.md`;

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
