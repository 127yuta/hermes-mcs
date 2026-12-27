import {escape as e, pageLink} from "./article.mjs";
import {setupTitle} from "./book.mjs";
import {frame, icon, promptHeading} from "./layout.mjs";
import {composePrompt} from "./intake.cjs";

const defaults = {purpose: "new", mode: "standalone", access: "fixed", notice: "off", scope: "assist"};
const questions = [
  ["purpose", "このMacの状況は？", [
    ["new", "初めて導入する"],
    ["resume", "初回の導入を途中から再開する"],
    ["update", "導入済みのまちそいを更新したい"],
    ["recovery", "更新が途中で止まった"],
    ["unknown", "わからないので状況を調べたい"],
  ]],
  ["mode", "どの方式で使いますか？", [
    ["standalone", "まちそい単独（Hermesを使わない）", "初めての方におすすめです。"],
    ["hermes", "今あるHermesと連携する", "すでにHermesを使っている方向けです。"],
  ]],
  ["access", "記録をどう使いますか？", [
    ["fixed", "職員として固定URLを使う", "このMacやスマートフォンから、Tailscaleと本人のパスキーで開きます。"],
    ["local", "このMacで保存済みの記録を読むだけ", "ほかの端末からは開きません。"],
    ["undecided", "まだ決めていない", "使い方の違いを聞いてから選びます。"],
  ]],
  ["notice", "外部チャットへの通知は？", [
    ["off", "外部チャット通知を追加しない"],
    ["slack", "Slackの準備について説明を受ける", "アプリの作成や送信は依頼しません。"],
  ]],
  ["scope", "どこまで依頼しますか？", [
    ["assist", "初期設定までの導入を手伝ってもらう"],
    ["inspect", "手元で状況を確認するだけ", "通信や設定変更は依頼しません。"],
  ]],
];

function question([name, title, choices]) {
  const answers = choices.map(([value, label, hint]) => {
    const checked = defaults[name] === value ? " checked" : "";
    return `<label><input type="radio" name="${name}" value="${value}"${checked}>
        <span><b>${e(label)}</b>${hint ? `<small>${e(hint)}</small>` : ""}</span></label>`;
  });
  return `<fieldset name="${name}-group"><legend>${e(title)}</legend>${answers.join("")}</fieldset>`;
}

export const setup = {
  id: "setup", label: "Claude Code・Codexでインストール", title: setupTitle,
  lead: "Macの状況と希望を選ぶと、Claude CodeやCodexにまちそいのインストールを依頼するプロンプトができます。",
  sections: [
    {id: "questions", title: "導入方法を選ぶ",
      text: "新規導入、初期設定の再開、更新や復旧。まちそい単独とHermes、固定URL、Slack、点検だけの場合。"},
    {id: "result", title: "依頼文をコピーする",
      text: "選んだ内容を確認し、プロンプトをコピーして対象のMacのClaude CodeやCodexに貼り付けます。"},
  ],
};

export function survey(edition, revision) {
  const prompt = composePrompt(defaults, edition.tag);
  return frame({...setup, ...edition}, `<main class="wrap survey" id="content" tabindex="-1">
  <div class="breadcrumb"><a href="${pageLink()}">目次</a>${icon("next")}はじめに</div>
  <h1>${promptHeading}</h1>
  <p class="lead">${setup.lead} このページからAIへの送信やMacへの導入は行いません。</p>
  <div class="worksheet" data-revision="${revision}">
    <div id="questions">
      <form autocomplete="off" aria-label="導入方法のアンケート" hidden>
        <div class="survey-nav"><h2>導入方法を選ぶ</h2><a href="#result">依頼文を見る ↓</a></div>
        ${questions.map(question).join("\n        ")}
        <div class="survey-nav"><button type="reset">最初の選択に戻す</button>
          <a href="#result">依頼文を見る ↓</a></div>
      </form>
      <p class="aside-link">手順を自分で確かめる場合は、<a href="${pageLink("prepare")}">導入の準備</a>、
        <a href="${pageLink("install")}">Macへの導入</a>、<a href="${pageLink("maintenance")}">更新とバックアップ</a>をご覧ください。</p>
    </div>
    <section id="result" tabindex="-1" aria-labelledby="output-title">
      <div class="survey-nav">
        <h2 id="output-title">AIへの依頼文</h2>
        <button type="button" class="copy" hidden>${icon("copy")} 依頼文をコピー</button>
      </div>
      <p id="standard">これは新規導入で、まちそい単独・固定URLを使い、外部チャット通知を追加しない場合の例文です。すべて当てはまるときだけ、注意事項を含む依頼文の全文をコピーしてください。条件が違う場合は、<a href="${pageLink("prepare")}">導入の準備</a>から手順を確認してください。</p>
      <p id="copied" role="status"></p>
      <p id="choice" role="status"></p>
      <div id="prompt" tabindex="0" role="region" aria-label="依頼文の全文">${e(prompt)}</div>
      <p class="use">内容を確認し、依頼文の全文をコピーして、対象のMacで使うClaude CodeやCodexに貼り付けてください。パスワードや個人情報は追加しないでください。</p>
      <a class="back-form" href="#questions" hidden>選択を見直す ↑</a>
    </section>
  </div>
</main>`);
}
