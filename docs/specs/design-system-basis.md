# デザイン体系の比較と採用根拠

2026-12-25確認。対象はケアボードの在宅医療・介護向けブラウザー業務画面。薬剤師、医師、訪問看護師などがPCで複数患者の情報を比較し、訪問時にはスマートフォンで情報を確認する。現行コードはHTML/CSS/JavaScript、既存のUI kit、ローカルサーバーであり、特定の外部UIライブラリへの変更を要件としない。

| 公式資料 | 配置・間隔・適応の有用な原則 | 採用判断 |
| --- | --- | --- |
| [Apple HIG Layout](https://developer.apple.com/design/human-interface-guidelines/layout) | 読み順、揃え、関連情報の配置、可変文字サイズ、セーフエリア、compact/regularな利用可能空間 | iPhoneの操作性・読みやすさに補助利用。ネイティブ外観は移植しない |
| [Material 3 grids and spacing](https://m3.material.io/m3/pages/grids-spacing)、[Spacing](https://m3.material.io/m3/pages/spacing)、[Android adaptive window size classes](https://developer.android.com/develop/adaptive-apps/guides/use-window-size-classes) | 8dp基準と小刻みの間隔、幅によるpane再構成。compact <600、medium 600–839、expanded 840–1199、large 1200–1599、extra large 1600+ dp | 狭幅の一覧・詳細再構成の発想を参照。テーマ・dpの閾値は移植しない |
| [Microsoft Fluent 2 Layout](https://fluent2.microsoft.design/layout) | 4px基準に小さな例外、12列、固定・可変・混合配置、揃えと関係性で階層。幅320/480/640/1024/1366/1920px | デスクトップ業務・間隔の一貫性を補助参照。別スケールを追加しない |
| [IBM Carbon 2x Grid](https://www.carbondesignsystem.com/building-blocks/foundations/2x-grid/overview)、[Spacing](https://www.carbondesignsystem.com/building-blocks/foundations/spacing/overview) | 8px基準、4/8/16列、320/672/1056/1312/1584pxの境界、2〜160pxの段階。共通開始線、固定・可変・混合、近接に応じた情報密度 | **構造の第一参考**。高密度表・多面業務・患者情報比較に適する。製品の色・部品・値をコピーしない |
| [Atlassian Spacing](https://atlassian.design/foundations/spacing)、[Grid](https://atlassian.design/foundations/grid) | 8px基準、2/4/6などの小さな余白、メイン領域の2/6/12列への適応とナビ領域の分離 | 多画面で一貫した共通部品の設計に有用。独自の列構成は導入しない |
| [Ant Design Layout](https://ant.design/docs/spec/layout/)、[Grid](https://ant.design/components/grid/) | 24列、8px基準、可変列と固定間隔、揃え、レスポンシブな列配置 | 管理画面に適するが外部React部品の追加と24列の全面変更を必要としない |

選定は現行の業務・技術に対する設計判断であり、六者の比較ベンチマークではない。Materialの現行ウェブ資料は検索索引で対象項目を確認し、適応幅は公式Android資料で照合した。各規格の数値は比較用であり実装トークンではない。Carbonの構造原則と現行製品の視覚言語を組み合わせる。製品内で数値を一意に管理するため、実装の正本は `mcs/views/local_chat/style.css`、適用契約は [DESIGN.md](../../DESIGN.md)。既存の異なる寸法は根拠なく一括変更しない。既存の操作・安全契約、Impeccableのレビュー、WCAG 2.2を維持する。
