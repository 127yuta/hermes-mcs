# 文書を探す

操作する方は目的から、開発する方は仕様・構成から選んでください。
各版の受入結果や当時の計画は[リリース記録](releases/README.md)にまとめています。
導入した版の変更点は[CHANGELOG](../CHANGELOG.md)、現在の操作条件は対応するガイドとコードで確認できます。

収集の異常は[収集エラーと未取得本文の診断](guides/COLLECTION_DIAGNOSTICS.md)、保存済み添付の点検は[添付の整合と再取得候補](guides/ATTACHMENT_RECOVERY.md)を参照してください。
失敗した解析ジョブは[失敗ジョブの調査と再試行](guides/FAILED_JOBS.md)、解析への投入の保留は[投入保留の確認と解除](guides/SEMANTIC_INTAKE_RECOVERY.md)で確かめます。

## 導入・利用・復旧

| 目的 | 読む文書 |
|---|---|
| 初めて使う・日常の操作を知る | [利用者マニュアル](guides/manual/README.md) · [インストールするためのプロンプトを作る](guides/manual/README.md#インストールするためのプロンプトを作る) · [初めての導入・更新](guides/EASY_SETUP.md) · [利用者ガイド](guides/USER_GUIDE.md) |
| 導入や接続を設定する | [詳細な導入手順](guides/INSTALLATION.md) · [MCS単独の導入と運用（推奨の構成）](guides/STANDALONE.md) · [LINE WORKS接続（非推奨・既存の接続向け）](guides/LINEWORKS.md) |
| AIエージェントに新規導入を依頼する | [エージェントの入口](guides/AGENT_START.md) · [新規導入の手順](guides/SETUP_AGENT.md) · [一時フォルダから導入する場合](guides/LOCAL_AGENT_INSTALL.md) |
| 導入・更新で必要な機能を1つずつ選ぶ | [Codex・Claude Codeと使う質問票](guides/SETUP_QUESTIONNAIRE.md) |
| 薬局のMacで訪問・処方を記録する | [まちそい](guides/LOCAL_CHAT.md) · [訪問時の録音と要約（準備中）](guides/HOMECARE_VISIT_AUDIO.md) · [まちそいの合成デモ](guides/HOMECARE_DEMO_SCREENS.md) · [職員の予定（訪問以外）](specs/homecare-staff-events.md) |
| 既存環境を更新・復旧する | [更新と中断時の復旧](guides/UPGRADE_AGENT.md) · [通知の個別復旧](guides/NOTIFICATION_RECOVERY.md) |
| バックアップや端末喪失に備える | [鍵の保管と復元](guides/BACKUP.md) · [事業継続計画と停止訓練](guides/BCP.md) |
| 外部AIの利用・対象・費用を設定する | [Jev・Anthropic・OpenAIの設定と利用状況](guides/CLOUD_LLM.md) |
| 医療情報システムとして法令・ガイドラインに対応する | [法令・ガイドライン対応](guides/COMPLIANCE.md) · [運用管理規程ひな形](guides/compliance/OPERATIONS_POLICY_TEMPLATE.md) |
| 実証先で導入前後の件数と聞き取りを行う | [実証先での流入計測と聞き取りの手順](guides/PILOT_MEASUREMENT.md) |

通知の個別復旧は、読取り専用の計画を確認してから対象を指定する管理者向けの手順です。通知の送信結果が不明な場合や復元の承認待ちは、診断だけで解除されません。

## 仕様・開発・保守

| 目的 | 読む文書 |
|---|---|
| コードの場所と検証方法を知る | [責務・依存・移植範囲](development/REPOSITORY_STRUCTURE.md) · [リポジトリ構成と開発リファレンス](development/DEVELOPMENT.md#構成) · [安全上の制約](../SECURITY.md) |
| まちそいのUI/UXを設計・改善し、検証する | [DESIGN.md](../DESIGN.md) · [UX設計契約と自己改善手順](specs/ux-contract.md) · [デザイン体系選定](specs/design-system-basis.md) · [フロントエンド設計Skill](development/frontend-design/SKILL.md) |
| 画面をまたぐ操作と改修の経緯を調べる | [共通の指針と版ごとの画面台帳](development/ui-ux/README.md) · [1.5.4の引き継ぎ](development/ui-ux/1.5.4-handoff.md) |
| 画面・通知・操作案内を設計し、合成データで試す | [まちそいと外部通知の設計方針](specs/interaction-model.md) |
| 患者情報の整理と表示を確認する | [患者背景の構造化契約](specs/patient-context.md) · [在宅薬局で扱う情報](specs/pharmacy-visit-information.md) · [介護・医療介入イベントの記録契約](specs/care-intervention-events.md) · [ローカル管理画面の語と状態](specs/local-chat-vocabulary.md) |
| 事業所の外へ送信するときの宛先確認や承認の条件を調べる | [外へ送る操作の共通契約](specs/outbound-send-contract.md) · [予定を外へ知らせる経路の決定](specs/outbound-route-decision.md) |
| MCSスタンプの操作と安全条件を確認する | [スタンプ管理の設定・責務・送信契約](specs/stamp-management.md) |
| 通知の添付と訪問前ノートの配信を確認する | [Discordの原文と添付の一括配信](specs/discord-file-groups.md) · [訪問前ノートの個別配信（LINE WORKS）](specs/private-previsit.md) |
| 医薬品マスターの配布と利用を確認する | [公式マスターの契約](specs/official-drug-master.md) · [照会・更新の手順](specs/DRUG_MASTER_WORKFLOWS.md) · [同梱原本](../resources/drug-master/README.md) |
| 更新・復旧・外部出力の境界を確認する | [ライフサイクル仕様](specs/lifecycle-spec.md) · [外部出力契約](specs/external-export-contract.md) |
| 推論版と全件再処理の条件を確認する | [推論エンジンv1.0のルールと再処理契約](specs/inference-engine-v1.md)（開発中・受入前） |
| 依頼の宛先の語彙と職種の正規化を調べる | [依頼の宛先の語彙](specs/request-addressee-vocabulary.md) |
| 推論の呼出し・保存・資源所有を調べる | [推論経路と処理結果の所有者](development/LLM_RUNTIME.md) · [在宅台帳の待ち時間の測定](development/HOMECARE_INFERENCE_MEASUREMENT.md) · [レーンと起動構成](../deployment/launchagents/README.md#3レーン構成) · [OCR・ローカル・クラウド処理の連動](specs/ocr-processing.md) |
| 抽出・意味解析を評価する | [意味解析の評価](specs/semantic-evaluation.md) · [封印候補の評価と昇格](specs/SEALED_CANDIDATE_EVALUATION.md) · [段階導入の記録](specs/semantic-facts-v2-rollout.md) · [評価基準と資産](../evaluation/README.md) · [人手ラベルの記入手順](../evaluation/annotation-guide.md) |
| GitHub で計画・ラベル・PR を管理する | [GitHub の使い方](development/GITHUB_WORKFLOW.md) |
| v1.5.3 の確認範囲と次に確かめることを知る | [実機・長期観測・回答待ち](roadmap/v1.5.3-remaining.md) · [変更記録に含まれる別の版の作業](roadmap/v1.5.3-related.md) |
| 版の開始前にコードを整備する | [版の開始前の整備](development/VERSION_MAINTENANCE.md) |
| homecare の基盤リファクタリングの順序を確認する | [基盤リファクタリングの依存関係](development/HOMECARE_REFACTOR_DEPENDENCIES.md) |
| 薬局の文書機能の現状と正本を確認する | [文書機能の棚卸し（A01）](development/PHARMACY_DOCUMENTS_INVENTORY_A01.md) |
| 職種共通の処理と薬局の機能を調べる | [端末の所属と職種モジュール](development/REPOSITORY_STRUCTURE.md#端末の所属と職種モジュール) · [4職種の Module 宣言の設計案と、契約に足りないもの](roadmap/occupation-module-designs.md)（設計案・未実装） |
| 職種の未来像とシステムの構想、機能群の提案とタスク分解を読む | [在宅医療に関わる職種の未来と、このシステムの構想](roadmap/care-professions-future-vision.md)（2026-12-23 の記録。前半は妄想と仮説、後半は提案で、どちらも計画ではない） |
| 職種横断の文書の種別・項目・版の契約を確認する | [在宅文書の種別・項目の共通契約](specs/homecare-document-contract.md) |
| 文書生成の用途の検証と根拠の固定・生成セッションの束縛を確認する | [在宅文書の用途別コンテキストと根拠参照の契約](specs/homecare-document-context.md) |
| 文書の下書きの保存と生成の流れを確認する | [在宅文書の下書きと生成パイプラインの契約](specs/homecare-document-pipeline.md) |
| 文書の候補の検査と共通の検証の分担を確認する | [在宅文書の共通検証と職種固有検証の契約](specs/homecare-document-checks.md) |
| 文書の確定・訂正と、出力・提供の記録を確認する | [在宅文書の確定・訂正・出力・提供の契約](specs/homecare-document-lifecycle.md) |
| 起動の形ごとに、できる操作と出力の宣言を確認する | [在宅台帳の権限の表](specs/homecare-permission-matrix.md) |
| 推論の候補を人がどう扱ったかの記録を確認する | [推論の候補の扱いを残す記録の契約](specs/homecare-document-feedback.md) |
| 薬局の訪問の報告書の項目・宛先・値の起こし方を確認する | [訪問の報告書の様式と作り手](specs/pharmacy-visit-report.md) |
| 訪問地図の資材の利用条件・通信先・試験表を確認する | [訪問地図の資材と通信先](specs/visit-map-materials.md) |
| 近くの事業所の公開名簿の利用条件を調べる | [近くの事業所の公開名簿の調査](roadmap/public-office-directories.md) |
| 薬局で処方に使う数量の決め方を確認する | [処方の入力と残薬の活用](specs/pharmacy-prescription-entry.md) |
| 処方箋とお薬手帳の読取条件、処方・調剤の変換条件を確認する | [JAHIS の読取と JP Core 変換](specs/pharmacy-jp-core.md) |
| 処方の合成例ごとに、期待値と実際の結果を比べる | [処方の72例で確かめたこと（1.5.4）](development/pharmacy-timeline-acceptance-1.5.4.md) |
| 処方を直したときに外用混合の原料を確かめる条件を調べる | [処方の訂正で外用混合の原料を照合する](specs/pharmacy-topical-recheck.md) |
| 薬と追加指示の対応や履歴の取得状態を確認する | [処方の表で薬と指示を照合する](specs/pharmacy-instruction-display.md) |
| リリースやREADMEを更新する | [変更記録の書き方](../changes/README.md) · [リリースノート規則](development/RELEASE_NOTES.md) · [README運用](development/README_MAINTENANCE.md) · [体験版とマニュアルの公開](development/RELEASE_SITES.md) |
| ローカルモデルの比較を実機で受け入れる | [Strata の比較の受入（検証表・手順・記入欄）](development/STRATA_ACCEPTANCE.md) · [比較の使い方](guides/INKLING_SWITCH.md) |
| 受入記録を報告する | [受入記録の報告様式](development/ACCEPTANCE_REPORT.md) |
| 実機へ配置する資産を調べる | [配備資産](../deployment/README.md) · [接続アダプター](../adapters/README.md) |
| 計画を調べる | 現在の計画の入口は [#926](https://github.com/127yuta/machisoi/issues/926) とラベル `roadmap` の issue（版の割当の正本は各 issue の版ラベル）。記録は [ロードマップ](ROADMAP.md) と [roadmap/](roadmap/) |

ロードマップは 2026-10-19 時点の調査の記録で、個別の計画は記載された基準版・日付での判断を保持します。実装・合成検証・公開・本番反映は別の状態です。受入票に公開や配備の完了証拠が含まれるとは限りません。

## 画面例と過去の記録

| 種類 | 置き場所 |
|---|---|
| 現在の画面説明 | [画面例](screenshots/) · [Slack画像の更新手順](screenshots/slack-gallery/README.md) · [LINE WORKS画像の更新手順](screenshots/lineworks-gallery/README.md) |
| 構成や処理の説明図 | [図](assets/diagrams/) · [HTML原稿とSVGの対応](assets/diagrams/README.md) |
| 版ごとの計画・受入・公開時の画像 | [リリース記録の索引](releases/README.md) |

`development/` は現行の開発手順、`releases/v版番号/` はその版の記録を置く場所です。

開発リファレンスの生成表は `scripts/development/update_readme.py` が作り、main への合流後に `main-sync` ワークフローが更新します（PR には含めません）。現行READMEの見直し記録は `development/readme-review.json` で管理します。生成表は手で編集しません。
