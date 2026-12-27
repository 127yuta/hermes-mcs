---
name: まちそい
description: 在宅医療・介護の多職種が患者の状態を理解し、安全かつ少ない手間で業務を進めるワークスペース。
colors:
  primary: "#006d63"
  primary-ink: "#00574f"
  primary-soft: "#d9f3eb"
  nav: "#102f3c"
  nav-hover: "#204855"
  nav-light: "#b9eedd"
  ink: "#142e3b"
  ink-secondary: "#364f5c"
  muted: "#526976"
  line: "#d9e3e5"
  line-strong: "#778992"
  bg: "#ffffff"
  bg-soft: "#f3f7f8"
  bg-hover: "#eaf2f4"
  focus: "#075fcc"
  focus-on-nav: "#f9d776"
  danger: "#a32d29"
  danger-soft: "#fff0ed"
  tone-ink: "#2c4b60"
  tone-bg: "#e6eff4"
  planned-ink: "#1b528b"
  planned-bg: "#e7f1ff"
  planned-line: "#b7cfee"
  done-ink: "#175b39"
  done-bg: "#e4f4e9"
  done-line: "#aed6c0"
  warn-ink: "#7a4500"
  warn-bg: "#fff1d6"
  warn-line: "#e8c484"
  info-ink: "#00594e"
  info-bg: "#ddf5ef"
  info-line: "#addcd3"
  muted-ink: "#445a67"
  muted-bg: "#edf2f4"
  muted-line: "#cedbdf"
  cancelled-ink: "#535c67"
  cancelled-bg: "#eef0f2"
  cancelled-line: "#d1d7de"
typography:
  body:
    fontFamily: '-apple-system, BlinkMacSystemFont, "Hiragino Sans", "Hiragino Kaku Gothic ProN", "Yu Gothic UI", "Yu Gothic", sans-serif'
    fontSize: "0.9375rem"
    lineHeight: 1.55
  title:
    fontSize: "1rem"
    lineHeight: 1.45
  label:
    fontSize: "0.8125rem"
    fontWeight: 600
    lineHeight: 1.5
  small:
    fontSize: "0.75rem"
  emphasis:
    fontSize: "1.125rem"
spacing:
  space-2: "2px"
  space-4: "4px"
  space-6: "6px"
  space-8: "8px"
  space-10: "10px"
  space-12: "12px"
  space-14: "14px"
  space-16: "16px"
  space-20: "20px"
  space-24: "24px"
  space-32: "32px"
rounded:
  base: "12px"
  sm: "7px"
  radius-4: "4px"
  radius-5: "5px"
  radius-6: "6px"
  radius-8: "8px"
  radius-pill: "999px"
components:
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.bg}"
    typography: "{typography.label}"
    rounded: "{rounded.sm}"
    padding: "6px 13px"
  button-primary-hover:
    backgroundColor: "{colors.primary-ink}"
  button-secondary:
    backgroundColor: "{colors.bg}"
    textColor: "{colors.ink-secondary}"
    typography: "{typography.label}"
    rounded: "{rounded.sm}"
    padding: "6px 13px"
  button-secondary-hover:
    backgroundColor: "{colors.bg-hover}"
  text-button:
    textColor: "{colors.primary}"
    typography: "{typography.label}"
    rounded: "{rounded.sm}"
    padding: "4px 6px"
  text-button-hover:
    backgroundColor: "{colors.primary-soft}"
---

# まちそい デザインシステム v1.3.1

2026-12-27 | v1.3.0 の配置・共通トークン・実画面検証の規則に、検索結果で同名の候補を見分ける規則を追加

## Overview

**北極星：一人の患者を中心に、地域の専門職が迷わず仕事を進められるワークスペース。**

現行デザインを基準に、落ち着いた濃紺・緑、無理のない情報密度、既存の画面構成・操作習慣を継承する。AIのモデルや流行のスタイルを理由に外観を変えない。業務画面は Impeccable の **Operate** モードに該当し、作業の理解・一貫性・読みやすさ・精確な状態を優先する。見栄えはその結果である。

### 六つの中核原則

1. 主操作と副操作の階層を明確化し、ボタンを乱増しない。
2. 同じ意味は同じ位置・名称・挙動とし、患者・作業コンテキストを安全に維持する。
3. 情報の発見しやすさと短い業務導線を優先する。クリック数だけで判定しない。
4. 患者識別、安全情報、状態・変化・次の行動、業務情報、詳細・履歴の順で整理する。正本と既存語彙を変更しない。
5. 画面だけで理解・操作でき、必要なときに「？」で補足を開ける。
6. 不要な承認・確認・二重入力を増やさない。必要な人承認・権限・安全ゲート・監査を維持する。

**詳細UX設計：** [ux-contract.md](docs/specs/ux-contract.md)。情報配置、業務別仕様の作り方、操作契約、承認区分、実画面検証、PR受入基準、外部の一次資料を含む。既存の [AGENTS.md](AGENTS.md)、[SECURITY.md](SECURITY.md)、[AUTOMATION.md](docs/development/AUTOMATION.md)、[多患者UX設計](docs/roadmap/multi-patient-ux.md)、[表示語・状態の規則](docs/specs/local-chat-vocabulary.md) の非UI的条件と個別仕様を上書きしない。[既存の操作設計](docs/specs/interaction-model.md) はまちそい・帳票・通知・端末案内の横断契約として維持し、詳細UX設計はUIの判断・レビュー方法を補完する。

この文書のYAMLは共通部品の代表値（全ての個別CSSの列挙ではない）。基準コミット d4192f246587cdd5af48505ed0330442656d08c9 の [style.css](mcs/views/local_chat/style.css) から抽出しており、継承すべき規範とする。実装の値とずれた場合は理由を特定し、承認された変更で両者を同期する。画面別CSS、レスポンシブ・状態別の上書きまで一律に固定するものではない。v1.3では既存の数値を変えず共通寸法のトークンを追加する。外部デザインテーマ・依存ライブラリは導入しない。人の許可が必要な実行時挙動・安全ゲートを変更しない。

## Colors

濃紺のナビゲーションが現在地を分かりやすくし、緑のアクセントは選択と主要操作を支える。白・薄色の面と既存の境界色で情報を読みやすく分ける。

- Primary：緑 primary。主要操作や選択・リンクに限定する。全ボタンを強調しない。
- Navigation：nav、nav-hover、nav-light。全体の移動と現在地。
- Neutral：bg、bg-soft、ink、ink-secondary、muted、line。情報の階層とまとまり。lineは装飾的区切りに使い、白地で必要な入力枠・操作境界はline-strong等で識別させる。
- Semantic：danger、warn、planned、done、info、muted、cancelled。意味は [表示語・状態の規則](docs/specs/local-chat-vocabulary.md) に従い、語または形を併記する。未取得・取得失敗・判定中、0件、確定状態を同色かつ同語にしない。
- Focus：focus、focus-on-nav。既存の可視フォーカスを保つ。白や薄色の面では focus を使う。濃紺の上部バー（`.app-bar`）では `--focus` を focus-on-nav に切り替え、バーから開く白いパネルの中では focus に戻す。navに対するコントラストは focus が2.35:1、focus-on-nav が10.05:1（指定色からの計算）。

色による視覚的な優先度は必要な箇所に集中させる。通常文字4.5:1、大きな文字3:1、識別に必要なUI部品・状態3:1の適用条件に沿って、実際の隣接色とのコントラストを検証する。白地とlineは1.31:1、line-strongは3.63:1（不透明な指定色からの計算であり画面全体の適合試験ではない）。状態色と強調色を混同しない。現在のテーマを無根拠に置換したり、未実装のダークモードを必須化したりしない。

## Typography

端末の日本語システムフォント、既存の文字サイズ変数、tabular-nums の数値表示を継承する。見出し→主要内容→補助情報の優先度は文字の大きさ・太さ・色のコントラストで表す。

共通本文は --fs、--lh。h2は --fs-lg、h3は --fs。ラベル・ボタンは --fs-sm、補助表示は --fs-xs。--fs-xlは既存の大きめ表示に使用する。本文より小さな文字を重要な安全表示のために使わない。狭幅やiOS入力時の既存補正を維持する。印刷時の `.print-sheet` は --fs-xs から --fs-xl までを画面より大きい値に切り替える。

長い患者名、日本語文章、薬剤・用法・日時・単位が欠けないようにする。処方や数値の比較では単位と桁の揃いを優先。文字と背景のコントラスト、拡大、折返し、読み順を検証する。新しい見出し用フォントや装飾書体を追加すること自体は目的としない。

## Layout

**タスクと意味の近さが配置を決める。** 基本の視線順：対象・現在地 → 安全と状態 → 次に必要なこと → 業務の情報 → 補助と履歴。

- 現行の画面レジストリと表示条件を維持する。通常の主ナビ候補は `chats / today / patients / collab / visits`、施設・事業所・職種画面は既存の追加導線と表示条件に従う（可視画面が5以下の場合はその可視画面を使用）。[homecare.js](mcs/views/local_chat/homecare.js) の `renderScreenNav()` が基準。[多患者UX設計](docs/roadmap/multi-patient-ux.md) は当時の設計履歴で、現行の実装より優先しない。
- 画面共通の位置は、ナビ/検索/通知/操作者、作業の見出し、範囲・絞り込み、主領域、対象固有の操作、結果・状態を識別できるようにする。画面に適さない枠を無理に追加しない。
- 同じ問いに答える項目は隣接させて別の問いとは間隔・見出し・境界で分ける。箱・カードを増やす前にグルーピングを見直す。
- 現行CSSの --gutter（基準14〜24px、699px以下8px、389px以下6px）、--control（基準36px、899px以下または粗いポインターで44px。処方入力 `.rx-workspace` は基準34px、同じ条件で44px、調剤ボード `.dispensing-board` は常に44px）、各画面のレイアウト変数と既存の小さな間隔を再利用する。4pxベースなど別のスケールへの一括改変は禁止。輪郭だけを整えるために情報密度を損なわない。
- 複数患者や処方の比較が必要な場合は一覧・表、患者単位の属性はラベルと値のまとまり、経過は時系列、単一の判断には詳細面を選ぶ。すべてを同じカードにしない。
- 主要なタスクへの直接導線は短くするが、患者の選択・比較や必要な承認を省かない。低頻度の情報のみ段階的に示し、重要な警告・識別・状態を隠さない。
- PCとスマホでは実際の業務、入力方法、密度を最適化する。既存の899px以下での下部ナビ切替、ドロワー、セーフエリア、入力ズーム対策を尊重する。狭幅で再配置しても視覚順とDOM・フォーカス順が矛盾しないようにする。
- 複数のタブにまたがる入力では、一時保存と復元の案内をタブ列と各パネルの外に置く。処方や訪問の工程タブは、処方の登録や訪問の実施を記録する操作と分ける。長い処方をページに分けても、患者と入力値を保ち、表示していないページの必須欄も検査する。フォーカスが移っても、指を置いてから離すまでにボタンが動かないようにする。タブを切り替えた直後の操作をタッチ、マウス、キーボードで確かめる。
- 処方入力のEnterは空行を増やさず、入力や確認が必要な次の欄へ進む。同じ剤に薬品を加えるにはShift+Enterか「＋ 薬品を追加」を使う。選んだ薬品の行にキー操作を示す。TabとShift+Tabで入力済みの欄にも移れるようにする。Escは候補や内訳を内側から一つずつ閉じ、元の操作に戻す。
- Impeccable の layout を参照し、変更前後の画面で読み順、近接、間隔の強弱、密度、狭幅、長文・空状態・拡大時の挙動を確認する。ぼかしによる視覚階層の確認は補助的な診断で、利用者の理解や患者安全の実証に置き換えない。

具体的な情報配置の手順と例は [ux-contract.md](docs/specs/ux-contract.md) §5・§6。

### デザイン体系の選択と配置の規則

構造の主参考は IBM Carbon の 2x Grid と Spacing とする。多職種の高密度な業務画面、一覧・詳細の比較、狭幅への再配置に適する。現行のまちそいの色・角丸・文字・操作体系と技術構成は変更しない。Carbonのコンポーネント、CSS、16カラムやブレークポイントの数値を強制導入しない。他の5体系も比較・評価に用いるが、別規格の値を混ぜない。比較と採用理由は [一次資料と体系選定](docs/specs/design-system-basis.md)。

- 新規の構造は共通の開始線と終端を決め、同じ列の見出し・値・操作を揃える。グリッドは必要な面だけで使用し、一覧・詳細の分割は既存のCSS Grid/Flexとレイアウト変数を優先する。列数を先に決めず、情報とタスクを先に決める。
- 間隔は近接する項目 → グループ内 → グループ間 → 大領域、の順に段階をつける。親の gap・padding で関係を表現する。狭い画面では周辺余白を先に詰め、操作対象や重要文字を縮めない。
- レスポンシブは画面幅の実測と既存の境界に従う。899/900pxのナビ切替、699/700pxの余白切替、389/390pxの余白切替を両側で確認する。1199/1200pxで配置が変わる画面では、その両側も確認する。320pxから広幅まで重要情報の欠け・操作の遮蔽・ページ全体の横スクロールを防ぐ。専用表の横スクロールは見出し・対象を保持できる場合に限る。
- 視覚的階層は見出し、テキスト、色、近接、余白、共通の開始線で作る。情報を隠すためや単なる装飾目的の余白・カードは追加しない。

### トークンの正本と変更契約

実装の共通寸法の正本は `mcs/views/local_chat/style.css` の :root。画面別CSSは既存の変数と共通部品を参照する。

| 用途 | 共通変数 |
| --- | --- |
| 余白 | `--space-2`, `--space-4`, `--space-6`, `--space-8`, `--space-10`, `--space-12`, `--space-14`, `--space-16`, `--space-20`, `--space-24`, `--space-32`, `--gutter` |
| 角丸 | `--radius`(12px), `--radius-sm`(7px), `--radius-4`, `--radius-5`, `--radius-6`, `--radius-8`, `--radius-pill`(999px) |
| 文字 | `--type-12`(.75rem), `--type-13`(.8125rem), `--type-14`(.875rem), `--type-15`(.9375rem), `--type-16`(1rem), `--type-18`(1.125rem), `--type-22`(1.375rem), `--type-input-px`(16px), 既存の意味別 `--fs*` |
| 部品寸法 | `--size-24`, `--size-32`, `--size-34`, `--size-36`, `--size-40`, `--size-44`, `--size-48`, `--control`, `--button-pad-inline`(13px) |

数字付きのspace・size・radiusは既存のpx寸法を表す。画面別に任意の固定値を増やさない。既存の特殊値は既存用途のまま維持し、触るときに共通化の可否を検討する。可変寸法、比率、コンテンツに依存する列幅、地図、印刷、セーフエリア、CSS媒体条件は構造や端末に必要な根拠を持たせる。新しい共通寸法は正本に定義し、本書・根拠・影響・実画面検証を同時に更新する。独立した認証画面や開発者画面のCSSは同じ値への一括変換をせず、別途適合性を検証する。

## Elevation & Depth

現行の平面的な業務画面を基準にする。面色、境界、余白、見出しで情報を区別する。実際に前面へ出るドロワー、ポップオーバー、ダイアログなどの重なりを表現する場合のみ、既存コンポーネントの階層を使用する。選択や状態を示す内側の線（`box-shadow: inset`）は、前面への重なりを表す影と区別する。重なりの影は部品ごとに値を持ち、共通変数はまだない。新しい部品では、役割の近い既存部品の値を使う。影・グラデーション・カードの重ね造りを増やさず、判断・操作の邪魔をしない。重なりはフォーカス・タッチ・スクロールを妨げないことを確認する。

## Shapes

--radius 12px、--radius-sm 7pxを既存の用途に沿って継承する。ボタン、入力欄、各種パネルの形は機能を認識する手掛かりとする。状態ラベル、選択、タブなどに既存の形を使用。何でもピル形にしたり、同じ意味の操作を異なる形で表したりしない。アイコンの標準サイズ・線・共通シンボルの実装は基準コードを参照する。

## Components

共通部品の実装は [ui_kit.js](mcs/views/local_chat/ui_kit.js)、[style.css](mcs/views/local_chat/style.css) と関連画面CSS、[index.html](mcs/views/local_chat/index.html) を参照する。個別仕様とコードの条件に従い、共通部品を優先して再利用する。

| 部品 | 使用規則 |
| --- | --- |
| 主操作・副操作・テキスト操作 | 単一作業領域で主操作は原則1つ。主操作と副操作の強調度を区別。対象、結果、無効理由を明確にする |
| リンク | 移動や原文・根拠参照。書込みや確定などの操作はボタンを使う |
| 共通行・一覧・表 | 規則的な列、明確な見出し、同じ項目の整列、単位・時点・状態。患者の取り違えを防止。行固有の操作は行または詳細内 |
| タブ・ナビ | 同レベルの情報・作業面を切替。同じ機能の並びと名称を保つ。深すぎるネストや文脈不明の「その他」に重要業務を入れない |
| 検索・フィルター | 対象範囲、検索条件、結果と件数、解除操作を近くに示す。復帰時は安全な範囲で保持 |
| 詳細・ドロワー | 一覧の選択との対応を明示。対象の識別、閉じる、戻った位置、非同期更新を検証 |
| ヘルプ | actionHelp() を基に、？は必要な箇所にのみ。説明を開くことを通常操作の前提にしない。重要安全情報は常時/必要時明示 |
| フォーム | 永続ラベル、必須・任意、単位、結果・エラー、回復。不要な再入力や無駄な承認をなくす |
| 状態・通知・ダイアログ | 既存状態語、更新結果と次の操作、危険度に応じた割込み。不要な確認は追加しない。既存安全ゲートは維持する |

同名の施設や関係機関を選び分けられるように、検索結果と移動先の見出しには、取得済みの施設IDや事業所IDを表示し、読み上げ名にも含める。検索対象に含まれないIDは一致箇所として強調しない。

既存の `boardTools()` による絞り込みの開閉、`bindDebouncedSearch()` による日本語IME変換中の検索抑制、`actionHelp()` を再利用する。現在の通信と保存状態に合わせて正本の挙動を保つ。

[WAI-ARIA Authoring Practices](https://www.w3.org/WAI/ARIA/apg/patterns/)を操作セマンティクスの参考にし、ネイティブHTMLが適していれば優先。色・WCAG 2.2 AAの検証目標、44pxの製品目標と24px基本要件の区別は詳細契約を参照。動きは意味のある結果・状態・位置の把握を助けるものだけとし、低速・中断・reduced motionへの対応を確認する。

## Do's and Don'ts

- DO: 現行UIの進化、既存トークン・部品・語彙の利用、変更前後の比較、利用者の最短業務、誤操作防止を優先する。
- DO: UIの設計・実装・レビューを始める前に本書と詳細契約を読み、該当する既存の画面仕様・状態語・安全ゲートも確認する。AGENTS.mdに沿って設計規則を読み、実装から確認できた学びは許可範囲内で段階的に反映する。具体的な検証・自己改善手順は詳細契約§12。
- DO: すべてのUI提案で [ux-contract.md](docs/specs/ux-contract.md) に照らして、問題・対象者・現在地・次の行動・安全境界・検証方法を明記する。
- DO: Impeccableを使用する。既存画面の shape（計画）、critique（UX診断）、audit（実装品質）、layout（配置）、distill（不要な複雑さの整理）、clarify（説明）、harden（例外・復旧）、adapt（端末）、polish（最終検証）から対象に必要なものを選ぶ。手順・安全な利用条件は [ux-contract.md](docs/specs/ux-contract.md) §13。
- DO: [フロントエンド設計Skill](docs/development/frontend-design/SKILL.md) を毎回使用する。変更前後を実際にレンダリングし、合成データだけでスクリーンショットと操作を比較する。揃え方・余白・階層・モバイル・アクセシビリティ・患者安全を確認し、範囲内の問題は修正して再検証する。
- DO: `python3 scripts/development/check_design_tokens.py --base <変更前SHA>` を実行し、新規の任意固定寸法を検出する。CIでは自動実行されないため、変更する人が実行して結果をPRに書く。静的検査だけでは視覚検証にならない。実画面を取得できない場合は未検証として報告し、画面検証済みとしない。
- DON'T: 全面的リデザイン、グローバルナビの無根拠な追加、複数の競合する主ボタン、カードの乱増、色や動きの装飾、同じ機能の別実装、単なるクリック数目標による情報の過密化。
- DON'T: 未取得を「なし」と表現する、患者の同定・承認・確定を見た目だけで判断する、安全な正本や人承認を省く、不可逆操作を無断で発生させる、機微情報を公開する。
- DON'T: Impeccableツール出力・レビューの点数・自動検査の合格を単独の品質保証にする。未実行・未検証は明示し、患者データを使わない合成例で検証する。

本書はデザインシステムとして、詳細契約はUI/UX判断として用いる。所有者は2026-12-25に継続的自己改善を許可した。既存実装の検証結果に基づき、成果が確認できた改善を関連PRで文書へ反映する。リポジトリ操作・安全ゲート・外部操作の承認範囲を広げるものではない。
