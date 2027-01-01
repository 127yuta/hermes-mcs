# 処方の72例で確かめたこと（1.5.4）

#1735 で使う合成例の一覧。**72例・83通りは正解表の件数**で、製品の試験件数や合格数は表していない。日付は原則として2027年。記録の日時と指示が効く日時は分けて読む。

| 確認したいこと | 見るところ |
| --- | --- |
| もとの処方、対象薬、変えてはいけない薬、期待値 | [A〜D](../../tests/fixtures/rx_timeline_cases_a_d.json)・[E〜H](../../tests/fixtures/rx_timeline_cases_e_h.json)・[I〜L](../../tests/fixtures/rx_timeline_cases_i_l.json) |
| 並べ替えや、残薬・途中変更・臨時処方の組合せ | [固定例と派生例](#固定例と派生例) |
| 登録直前の中断や応答が届かなかった場合 | [中断と再送](#中断と再送) |
| 事務と薬剤師を分けて、どこまで確かめたか | [職員を分けた確認](#職員を分けた確認) |
| 頓用の分指定、非交付の記録、実機などの未測定の条件 | [提供範囲と未測定の条件](#提供範囲と未測定の条件) |

「対象」は正解表の経路。「実行した範囲」は一時DBと合成入力、または計算関数だけで照合した部分を示す。[職員を分けた確認](#職員を分けた確認)は別の表にまとめた。この文書に書いていない経路・職種・組合せは未測定。試算だけの例では保存や再読までを確かめていない。前回Doには前回処方を複製する経路を含む。定期分に絞る操作は別に記す。両QRは処方せんQRと電子お薬手帳QRを指す。

「根拠版」は合成例を確認したコミットの先頭10桁。リンクは対応する試験ファイルを開く。差が出た場合は「担当」のIssueで扱い、経路間の食い違いは #1735 でも追う。

## 職員を分けた確認

合成の職員で、事務と薬剤師の操作を分けた。確かめ方は2つある。どちらも画面は操作していない。

- **直接API**: 職員の情報を渡して公開APIの関数を呼ぶ。HTTPは通さない。
- **要求処理**: 通信ソケットを開かず、常駐画面のHTTPの要求処理に合成のCookieとCSRFを渡す。

| 例 | 確かめ方 | 確かめたこと | この確認に含まないこと | 根拠版 |
| --- | --- | --- | --- | --- |
| A01 | 要求処理 | 事務が前回を受け付け、薬剤師が期間を確定する。今回は事務が受け付け、薬剤師が読み直す。前回Doは12薬すべて1月4〜31日で、後から患者既定が届いても前回の包装を保つ。患者既定は事務が適用を明示した場合だけ11薬が包外になる。手入力は「定期（前回の続き）」を選ぶと前回の包装を提案し、選ばない通常の入力では包装を付けない。 | 画面の操作、処方せんQR。 | [393ab40b15](../../tests/homecare/test_pharmacy_staff_regular_a.py) |
| A02〜A04・A06 | 要求処理 | 前回Doと手入力の「定期（前回の続き）」では、根拠のある行だけに開始日が入る。A02はBが1月8日、Zが1月4日で、Aは空欄。A03は1月4日。A04とA06は空欄。前回Doでは、A04の空白3日と選択肢、A06の参考日が事務と薬剤師に同じく返る。通常の手入力には開始日の提案がない。A03の手入力では、薬剤師が前回の期間を訂正すると事務の古い登録要求を拒否する。「定期（前回の続き）」の試算は、A02のAとA04の2薬に参考日との差3日を返し、日付の選択肢は返さない。A06では、前回の未確定に加え、訂正で確定が外れたときも両経路で確認した。古い提案では登録できず、再試算で参考日だけを示す。登録して読み直しても開始日は空欄。 | 手入力の差の画面表示、画面の操作、処方せんQR、交付の記録。前回DoのA02の差の値。 | [393ab40b15](../../tests/homecare/test_pharmacy_staff_regular_a.py)、[1c95f12d7e](../../tests/homecare/test_pharmacy_staff_regular_a.py)、[7c590f5518](../../tests/homecare/test_pharmacy_staff_regular_a.py) |
| A05 | 要求処理 | 事務は夕からの開始を確認待ちで登録する。薬剤師が確認して訂正すると、Aは55回。Aだけを14日に直すと、試算でも登録後の再読でもAは27回、Zは28回。事務の確認と訂正は拒否される。 | 画面の操作、処方せんQR、薬ごとの初回時点の入力欄。 | [393ab40b15](../../tests/homecare/test_pharmacy_staff_regular_a.py)、[7c590f5518](../../tests/homecare/test_pharmacy_staff_regular_a.py) |
| B01〜B06 | 直接API | 事務と薬剤師それぞれが使える残薬・残り日数の操作と、担当範囲外の拒否。 | HTTPの要求処理。数量と日付の照合はBの表の試験が受け持つ。 | [e90e409843](../../tests/homecare/test_pharmacy_staff_supply_b.py) |
| B01 | 要求処理 | 事務が実測5錠を登録し、本人申告の7錠はメモに残す。同じ訪問に申告の行を足す操作は両職種とも拒否。差の2錠を事務が使用する操作も拒否し、使用記録は0件。事務は誤登録として削除できる。担当範囲外の登録・読取り・削除は拒否。 | 薬剤師による使用と削除、前回Do、訂正。 | [2330066d21](../../tests/homecare/test_pharmacy_supply_staff_requests.py) |
| B02・B03 | 要求処理 | 事務が残り7日分を記録し、薬剤師が確認して日付を調整する（事務の確認と調整は拒否）。次回日は計算値の2月1日に対し、確認後はB02が2月8日（当日分を含む）と9日（除く）、B03が2月8日（前回分だけ）と1月11日（手元全部）。事務が数え直すと確認は失効する。保存した調整は残り、根拠が取り下げられたと示す。薬剤師が確認し直すと、調整の根拠が現在の数え直しと違うと示す。調整を取り消しても、古い根拠の要求は拒否。 | 前回Do。 | [2330066d21](../../tests/homecare/test_pharmacy_supply_staff_requests.py) |
| B04 | 要求処理 | 事務が7錠を4錠に数え直す（別の行と、同じ行の訂正）。数え直し前の画面からの薬剤師の試算と使用は拒否。薬剤師が新しい記録から3錠を使用し、残りは1錠。 | 計数時刻の記録。 | [2330066d21](../../tests/homecare/test_pharmacy_supply_staff_requests.py) |
| B05 | 要求処理 | 事務が1袋の保管場所を居室から食堂へ移し、記録は1件のまま。同じ訪問の別の行は両職種とも拒否。移動前の画面からの訂正も拒否。 | 別の訪問で同じ現物を重複登録した場合。 | [2330066d21](../../tests/homecare/test_pharmacy_supply_staff_requests.py) |
| B06 | 要求処理 | 単位なしの登録は両職種とも拒否。事務が単位を錠と申告した想定で3錠を登録する。日数からの換算は薬剤師でも拒否。数量1錠を明示する操作は薬剤師が使用でき、残りは2錠。事務の使用は拒否。 | 電子お薬手帳QR。単位の申告は正解表にない条件。 | [2330066d21](../../tests/homecare/test_pharmacy_supply_staff_requests.py) |
| C03・C04・L03 | 要求処理 | 事務が原本と手元の数を登録する。期間の確定、照会の送付と反映、手帳の対応付け、残薬の使用は薬剤師が行う。 | QR画像の解読（合成の読取り結果に差し替え）。 | [6e0cde4f1a](../../tests/homecare/test_pharmacy_staff_reconciliation_c.py) |
| C06 | 要求処理 | 使用中は回収できない。薬剤師が残薬の使用を取り消した後、事務が回収する。再使用、再取消、再回収はできず、両職種が残り0と経緯を読み直せる。 | 薬剤師が回収できるか、ロット、画面の操作。処方は内部APIで準備。 | [c84b2cfabb](../../tests/homecare/test_pharmacy_staff_requests_c06_l06.py) |
| F01〜F06 | 要求処理 | 入退院と生活の変化で、事務の記録と薬剤師の判断を分けた。交代前の画面と担当範囲外の書込みも拒否。 | 画面の表示と操作。 | [6e71353937](../../tests/homecare/test_pharmacy_staff_transitions_f.py) |
| H01・H02・H04 | 要求処理 | 事務が処方せんQRを読み取って登録し、備考を訂正する。薬剤師が訂正の前後を読み直す。H01は28日で、前回の記録に手順は付かず、照会・残薬確認・使用の記録は0件。H02は一致なら今回14日、矛盾なら事務と薬剤師の両方で下書きがない。H04は上限3回で、今回の回数は空欄。事務の期間確定は拒否。 | QR画像の解読（合成の読取り結果に差し替え）、画面の操作。 | [d74bdffcba](../../tests/homecare/test_pharmacy_staff_refill_h.py) |
| H03 | 要求処理 | 日数が空欄なら、事務も薬剤師も確認と登録ができず、台帳は変わらない。事務が28日を手入力すると確認と登録ができる。元の指示は空欄のままで、期間は未確定。 | 薬剤師の判断の記録、QR画像の解読、画面の操作。 | [d74bdffcba](../../tests/homecare/test_pharmacy_staff_refill_h.py)、[3d2d01a94f](../../tests/homecare/test_pharmacy_staff_refill_h.py) |
| H05 | 要求処理 | 別受付の指定がない登録は拒否。事務が別受付を指定して登録し、薬剤師が2件を別の記録として読み直す。別紙かどうかを製品や薬剤師が判断した記録ではない。 | 電子お薬手帳QR、QR画像の解読、画面の操作。 | [d74bdffcba](../../tests/homecare/test_pharmacy_staff_refill_h.py) |
| H06 | 要求処理 | 事務が手入力で登録し、期間の確定は薬剤師が行う。分納の指図と配送作業は事務が作る。配送完了2件と取消1件でも期間は1本で、次は2月1日の見込み。配送作業への数量の指定は拒否。 | 訪問の作成（非HTTPで準備）、画面の操作。7錠と21錠の交付実績。 | [d74bdffcba](../../tests/homecare/test_pharmacy_staff_refill_h.py) |
| I04 | 要求処理 | 旧規格の残薬は新規格に使えない。同じ規格でも事務の使用は拒否し、薬剤師は使用できる。 | 処方せんQRの経路。 | [c077c66bb1](../../tests/homecare/test_pharmacy_staff_packet_i_l.py) |
| L01 | 要求処理 | 期間の確定は事務を拒否し、薬剤師が行う。旧包の現物は訪問担当の薬剤師が記録し、見直しは薬剤師だけが読める。 | 固定例の全24遷移の再実施。 | [c077c66bb1](../../tests/homecare/test_pharmacy_staff_packet_i_l.py) |
| L04の派生 | 要求処理 | 事務が取り消した処方を復元する。両職種の古い訂正と前回Doを拒否し、復元後の指図の番号と種類を保つ。事務が新版を確認し直すと複製できる。 | 正解表の訂正から取消までの職員別確認、薬剤師による取消と復元、復元後の調剤工程と期間確定。 | [cb26799ff8](../../tests/homecare/test_pharmacy_staff_restore_l04.py) |
| L06 | 要求処理 | 事務が手入力で登録し、薬剤師が期間を確定した後、事務が登録要求を2回再送。いずれも版の競合（409）で書き込みは0件。 | 同じ版への再送、両QRと訂正の職員別確認、実際の通信の途絶。 | [c84b2cfabb](../../tests/homecare/test_pharmacy_staff_requests_c06_l06.py) |
| K01〜K06 | 要求処理 | 事務の転記と薬剤師の確認を分けた。古い確認を持ち越した保存と、担当範囲外の操作は拒否。 | 処方せんQR・電子お薬手帳QRと、年表の比較表示（K05の比較不能など）。 | [c9c6c627b7](../../tests/homecare/test_pharmacy_staff_injection_k.py) |
| 麻薬PCA・加工の薬剤師確認 | 直接API | 通常起動を模した呼出しでは、新しい確認を保存できない。ログインした薬剤師を模した呼出しでは保存できる。 | 実際の起動とログイン、HTTPの要求処理。 | [f0980e9de0](../../tests/homecare/test_pharmacy_instruction_confirmation_level.py) |
| #1793 の混在処方（72例の外） | 要求処理 | 事務も20薬中19薬の開始日案を受け取り、未確定のまま登録できる。臨時の薬の扱いと期間の確定は薬剤師が行う。 | 画面の表示と操作。 | [29077abb09](../../tests/homecare/test_pharmacy_staff_mixed_registration.py) |

## A　定期処方と開始日

事務と薬剤師を分けた結果は[職員を分けた確認](#職員を分けた確認)にまとめた。A02とA04の参考日との差は、次の表のとおり経路を分けて読む。差はAPIの応答の値を照合したもので、画面は操作していない。現行の画面コードには、手入力の差を表示する処理がない（コードの照合）。画面の追加はこの確認の対象外。

| 例と経路 | APIが返す参考日との差 | 確かめ方と職種 | 不足・範囲外 | 根拠版 |
| --- | --- | --- | --- | --- |
| A02の前回Do | Aは3日。 | 直接API／薬剤師 | 職員を分けた試験では差の値を照合していない。 | [fb09e9e1c1](../../tests/homecare/test_pharmacy_regular_timeline_a.py) |
| A04の前回Do | 2薬とも3日。日付の選択肢も返る。 | 直接API／薬剤師。要求処理／事務・薬剤師 | 画面の表示と操作。 | [fb09e9e1c1](../../tests/homecare/test_pharmacy_regular_timeline_a.py)、[393ab40b15](../../tests/homecare/test_pharmacy_staff_regular_a.py) |
| A02の手入力「定期（前回の続き）」 | Aだけ3日。BとZには返らない。選択肢はない。 | 要求処理／事務・薬剤師 | 画面の表示と操作。 | [1c95f12d7e](../../tests/homecare/test_pharmacy_staff_regular_a.py) |
| A04の手入力「定期（前回の続き）」 | 2薬とも3日。選択肢はない。 | 要求処理／事務・薬剤師。直接API／薬剤師（同じ日付の別の合成2薬） | 画面の表示と操作。 | [1c95f12d7e](../../tests/homecare/test_pharmacy_staff_regular_a.py)、[1c95f12d7e](../../tests/homecare/test_pharmacy_manual_reference_gap.py) |
| 手入力で差を返さない条件 | 翌日の処方日、期間の入力・消去・手修正、前回が未確定、前回にない薬を含む剤、紙由来や別の版の前回、照合した読取りの経路。 | 直接API／薬剤師 | 紙由来・別の版・読取りの3条件は、内部関数を差し替えた合成。 | [1c95f12d7e](../../tests/homecare/test_pharmacy_manual_reference_gap.py) |

| ID | 期待値の要点 | 対象 | 実行した範囲と職種 | 実際の結果と制約 | 根拠版 | 担当 |
| --- | --- | --- | --- | --- | --- | --- |
| A01 | 前回と同じ12薬は包装を指定し直さない | 前回Do・手入力 | 前回Doの試算／薬剤師。要求処理の前回Do・手入力／事務・薬剤師 | 12薬すべて1月4〜31日。11薬を一包化し、Zを別包にした。患者既定の適用は試算では未測定。要求処理では、事務が適用を明示した場合だけ反映した。 | [fb09e9e1c1](../../tests/homecare/test_pharmacy_regular_timeline_a.py)、[393ab40b15](../../tests/homecare/test_pharmacy_staff_regular_a.py) | #1747 |
| A02 | 確定した終了日が12月31日と1月7日なら、開始日は1月1日と8日 | 前回Do・手入力 | 前回Doの試算／薬剤師。要求処理の前回Do・手入力／事務・薬剤師 | Aは処方日が1月1日より後なので確認待ち。Bは1月8日、Zは1月4日。Aの参考日との差3日は、前回Doと手入力の「定期（前回の続き）」のAPI試算で返る。手入力の差は画面に表示しない。 | [fb09e9e1c1](../../tests/homecare/test_pharmacy_regular_timeline_a.py)、[393ab40b15](../../tests/homecare/test_pharmacy_staff_regular_a.py)、[1c95f12d7e](../../tests/homecare/test_pharmacy_staff_regular_a.py) | #1749 |
| A03 | 前倒し交付でも根拠のある翌日を維持 | 前回Do・処方せんQR・手入力 | 前回Doの試算・関数／薬剤師。要求処理の前回Do・手入力／事務・薬剤師 | 前倒しでも開始は1月4日。交付日を変えた対照は関数のみ。 | [fb09e9e1c1](../../tests/homecare/test_pharmacy_regular_timeline_a.py)、[393ab40b15](../../tests/homecare/test_pharmacy_staff_regular_a.py) | #1749 |
| A04 | 遅い処方日は空白を表示 | 前回Do・処方せんQR・手入力 | 前回Doの試算／薬剤師。要求処理の前回Do・手入力／事務・薬剤師 | 空白は3日。自動で埋めず、前回終了の翌日（1月4日）からの開始か、日付の指定を選べる。手入力では開始日が空欄。「定期（前回の続き）」のAPI試算は差3日を返すが、選択肢は返さず、画面にも表示しない。 | [fb09e9e1c1](../../tests/homecare/test_pharmacy_regular_timeline_a.py)、[393ab40b15](../../tests/homecare/test_pharmacy_staff_regular_a.py)、[1c95f12d7e](../../tests/homecare/test_pharmacy_staff_regular_a.py)、[1c95f12d7e](../../tests/homecare/test_pharmacy_manual_reference_gap.py) | #1749 |
| A05 | 当日夕からは朝へ拡張しない | 手入力・処方せんQR・訂正 | 手入力・訂正の試算／薬剤師。要求処理の手入力・訂正／事務・薬剤師 | 1月4日夕から1月31日夕まで55回。薬剤師がAだけを14日に直すと、試算と保存後の再読でAは27回、Zは28回。事務の訂正を拒否。 | [fb09e9e1c1](../../tests/homecare/test_pharmacy_regular_timeline_a.py)、[393ab40b15](../../tests/homecare/test_pharmacy_staff_regular_a.py)、[7c590f5518](../../tests/homecare/test_pharmacy_staff_regular_a.py) | #1751 |
| A06 | 前回期間未確定は参考だけ | 前回Do・手入力・訂正 | 前回Do・訂正／薬剤師。要求処理の前回Do・手入力・訂正／事務・薬剤師 | 確定時は開始日を提案。未確定のままの場合も、訂正で確定が外れた場合も、参考日だけを返す。訂正前の提案では登録できず、再試算して登録した開始日は空欄。 | [fb09e9e1c1](../../tests/homecare/test_pharmacy_regular_timeline_a.py)、[393ab40b15](../../tests/homecare/test_pharmacy_staff_regular_a.py)、[7c590f5518](../../tests/homecare/test_pharmacy_staff_regular_a.py) | #1768 |

## B　手元の数量と期間

事務と薬剤師を分けた結果は[職員を分けた確認](#職員を分けた確認)にまとめた。

| ID | 期待値の要点 | 対象 | 実行した範囲と職種 | 実際の結果と制約 | 根拠版 | 担当 |
| --- | --- | --- | --- | --- | --- | --- |
| B01 | 本人申告と実測の相違を併記 | 手入力・前回Do・訂正 | 手入力／薬剤師。要求処理／事務・薬剤師 | 実測5とメモの申告7を合算せず、同じ訪問の重複を拒否。申告数量の専用欄はない。 | [3f18ce62d7](../../tests/homecare/test_pharmacy_supply_timeline_b.py)、[2330066d21](../../tests/homecare/test_pharmacy_supply_staff_requests.py) | #1759 |
| B02 | 当日分を含む／含まないで予測だけ変化 | 手入力・前回Do | 手入力・再計数／薬剤師。要求処理／事務・薬剤師 | 当日分込みの7日分は1月10日まで、全体は2月7日まで。当日分を除くと各翌日。処方元ごとに照合した。 | [3f18ce62d7](../../tests/homecare/test_pharmacy_supply_timeline_b.py)、[2330066d21](../../tests/homecare/test_pharmacy_supply_staff_requests.py) | #1759 |
| B03 | 前回分だけ／手元全部を区別 | 手入力・前回Do | 手入力・再計数／薬剤師。要求処理／事務・薬剤師 | 前回分だけなら2月7日、手元全部なら1月10日まで。未確認の残数に基づく調整は拒否。薬剤師が日付を直接指定する調整は別に扱う。 | [3f18ce62d7](../../tests/homecare/test_pharmacy_supply_timeline_b.py)、[2330066d21](../../tests/homecare/test_pharmacy_supply_staff_requests.py) | #1759 |
| B04 | 訪問後に再計数したら旧数を使わない | 手入力・訂正 | 手入力・訂正（再計数）／薬剤師。要求処理／事務・薬剤師 | 同日7から4に数え直し、3使用後の残りは1。同日2回目の訪問で別の行に記録した場合も、元の残数は使えない。計数時刻の記録はない。 | [3f18ce62d7](../../tests/homecare/test_pharmacy_supply_timeline_b.py)、[2330066d21](../../tests/homecare/test_pharmacy_supply_staff_requests.py) | #1759 |
| B05 | 複数保管場所の同一現物を重複集計しない | 手入力・訂正 | 手入力・訂正／薬剤師。要求処理／事務・薬剤師 | 同じ行で保管場所を訂正しても1袋。同じ訪問で別の行にも登録する要求は拒否。別の訪問で同じ現物を重複登録した場合は未確認。 | [3f18ce62d7](../../tests/homecare/test_pharmacy_supply_timeline_b.py)、[2330066d21](../../tests/homecare/test_pharmacy_supply_staff_requests.py) | #1759 |
| B06 | 持参薬の規格・単位不明は未対応 | 手入力・電子お薬手帳QR | 手入力／薬剤師。要求処理／事務・薬剤師 | 単位なしは拒否。薬名だけが一致する残薬では、日数から使用量を換算する操作を拒否。残りは5錠のまま。[使用する数量を明示する操作](../../tests/homecare/test_pharmacy_residual_uses.py)は別の扱いで、使用と取消ができる。 | [3f18ce62d7](../../tests/homecare/test_pharmacy_supply_timeline_b.py)、[2330066d21](../../tests/homecare/test_pharmacy_supply_staff_requests.py) | #1759 |

## C　照会と残薬の調整

| ID | 期待値の要点 | 対象 | 実行した範囲と職種 | 実際の結果と制約 | 根拠版 | 担当 |
| --- | --- | --- | --- | --- | --- | --- |
| C01 | 未照会の調整希望で日数不変 | 手入力・前回Do・処方せんQR | 手入力・照会／薬剤師 | 下書きでも送付後でも全薬28日。未回答1件で反映なし。 | [eb857a0885](../../tests/homecare/test_pharmacy_inquiry_timeline_c.py) | #1762 |
| C02 | 照会後Aだけ21日・B28日は原RPを記録して分離 | 手入力・処方せんQR・訂正 | 手入力・照会・訂正／薬剤師 | Aだけ21日に分離し、元の剤1を保持。BとZは28日。Zは剤番号だけ2から3へ変更。 | [eb857a0885](../../tests/homecare/test_pharmacy_inquiry_timeline_c.py) | #1765 |
| C03 | 処方28日・手元7日・今回交付21日を保持 | 手入力・処方せんQR・訂正 | 手入力・電子お薬手帳QR照合・関数／薬剤師 | 処方28日、手元7日、交付21日を別々に照合し、1月4日から31日まで28日を維持。交付日数は試験で明示した値。 | [e976354770](../../tests/homecare/test_pharmacy_residual_reconciliation.py)、[e976354770](../../tests/homecare/test_pharmacy_carryover.py) | #1762 |
| C04 | 同じ7日を再加算／再減算しない | 手入力・処方せんQR・訂正 | 手入力・電子お薬手帳QR照合・関数／薬剤師 | 使用後の再読でも28日。7日分の再加算・再減算なし。根拠が重なると該当薬の次回開始日だけ保留。 | [e976354770](../../tests/homecare/test_pharmacy_residual_reconciliation.py)、[e976354770](../../tests/homecare/test_pharmacy_carryover.py) | #1762 |
| C05 | 全量手元で前回非交付なら今回欠落を確認 | 前回Do・処方せんQR・電子お薬手帳QR | 関数・手入力・前回Do／薬剤師 | 対照用の元処方と非交付記録を渡すと関数は候補1件。製品は今回の記載なしと判定し、非交付の理由は取得しない。 | [459e76f6a6](../../tests/homecare/test_pharmacy_omission_timeline_cl.py) | #1766 |
| C06 | 使用取消・回収で根拠を更新 | 手入力・訂正 | 手入力・取消／薬剤師。要求処理の使用・取消・回収／薬剤師・事務 | 7錠の使用を取り消すと使用量は0錠。事務が回収した後は再使用、再取消、再回収を拒否。ロットは未確認。 | [eb857a0885](../../tests/homecare/test_pharmacy_inquiry_timeline_c.py)、[c84b2cfabb](../../tests/homecare/test_pharmacy_staff_requests_c06_l06.py) | #1759 |

## D　薬ごとの変更

| ID | 期待値の要点 | 対象 | 実行した範囲と職種 | 実際の結果と制約 | 根拠版 | 担当 |
| --- | --- | --- | --- | --- | --- | --- |
| D01 | 朝のみ減量で夕の独立群を維持 | 前回Do・手入力・訂正 | 前回処方の複製／薬剤師 | 朝だけ2錠から1錠。夕の量、別包と期間候補は不変。 | [62e972036d](../../tests/homecare/test_pharmacy_change_timeline_d.py) | #1764 |
| D02 | 同規格の増量は旧量を採用しない | 前回Do・手入力・訂正 | 前回処方の複製／薬剤師 | 増量後の2錠を登録。旧1錠の期間・包装は継がず、旧版を保持。 | [62e972036d](../../tests/homecare/test_pharmacy_change_timeline_d.py) | #1764 |
| D03 | 朝から夕へ変更なら旧時点に入れない | 前回Do・処方せんQR・訂正 | 前回処方の複製／薬剤師 | 朝から夕へ変更。変更後に朝の候補は残らない。 | [62e972036d](../../tests/homecare/test_pharmacy_change_timeline_d.py) | #1764 |
| D04 | 規格変更後は残数を換算しない | 前回Do・手入力・電子お薬手帳QR | 手入力／薬剤師 | 旧規格の6錠を新規格の薬に使う操作を拒否。残り6錠。 | [62e972036d](../../tests/homecare/test_pharmacy_change_timeline_d.py) | #1764 |
| D05 | 後発品変更は薬品名だけで結ばない | 前回Do・処方せんQR・電子お薬手帳QR | 手入力／薬剤師 | 同名別コードの総量変更と追加の関連付けを拒否。未確認なら別行。 | [62e972036d](../../tests/homecare/test_pharmacy_change_timeline_d.py) | #1764 |
| D06 | 中止後の同名再処方は開始根拠を確認 | 前回Do・手入力 | 手入力・前回の訂正／薬剤師 | 中止した旧1行目は対象外。旧包の理由を保持し、開始日は自動採用せず。明示再開は未測定。 | [62e972036d](../../tests/homecare/test_pharmacy_change_timeline_d.py) | #1760 |

## E　臨時処方と期間限定の変更

| ID | 期待値の要点 | 対象 | 実行した範囲と職種 | 実際の結果と制約 | 根拠版 | 担当 |
| --- | --- | --- | --- | --- | --- | --- |
| E01 | 定期内の短期追加は次回Doから除外 | 前回Do・手入力 | 手入力・定期候補の照合／薬剤師 | 元の2行を保持し、定期候補は1行。短期追加の行だけ除外。 | [e976354770](../../tests/homecare/test_pharmacy_medication_changes.py) | #1748 |
| E02 | 臨時の別薬で定期の起点不変 | 前回Do・手入力 | 手入力・定期候補の照合／薬剤師 | 直近の臨時処方を1件飛ばし、元の定期処方を提示。直近の処方自体は臨時のまま。 | [e976354770](../../tests/homecare/test_pharmacy_medication_changes.py) | #1748 |
| E03 | 同一薬上乗せは別指示を維持 | 手入力・処方せんQR・訂正 | 手入力・訂正（直接API）／薬剤師 | 1月6〜8日の朝は旧1と追加2を併記。9日の朝は旧指示。夕への追加なし。終了日を7日から8日に訂正して行を入れ替えても、旧版は7日まで。 | [e976354770](../../tests/homecare/test_pharmacy_medication_changes.py)、[311630beb6](../../tests/homecare/test_pharmacy_temporary_corrections.py) | #1760 |
| E04 | 変更後総量は加算しない | 手入力・処方せんQR・訂正 | 手入力・訂正（直接API）／薬剤師 | 1月6〜8日の朝は新しい総量2だけ。9日の朝は旧指示。終了日を7日から8日に訂正して行を入れ替えても、旧版は7日まで。 | [e976354770](../../tests/homecare/test_pharmacy_medication_changes.py)、[311630beb6](../../tests/homecare/test_pharmacy_temporary_corrections.py) | #1760 |
| E05 | 期間限定置換の終了で旧指示を復活させない | 手入力・処方せんQR・訂正 | 手入力・訂正（直接API）／薬剤師 | 1月6〜8日の朝は置換後の2だけ。9日の朝は確認待ちで定期候補から外れた。終了日を7日から8日に訂正して行を入れ替えても、旧版は7日まで。 | [e976354770](../../tests/homecare/test_pharmacy_medication_changes.py)、[311630beb6](../../tests/homecare/test_pharmacy_temporary_corrections.py) | #1760 |
| E06 | つなぎと次回定期が重なれば該当薬を保留 | 前回Do・手入力・訂正 | 手入力・定期候補の照合・訂正（直接API）／薬剤師 | 1月4・5日はつなぎと重なる薬だけ除外。6日は2薬とも定期候補。終了日を3日に訂正すると4日に両薬が候補に戻る。古い訂正と複製は版の競合で書き込み0件。 | [e976354770](../../tests/homecare/test_pharmacy_medication_changes.py)、[311630beb6](../../tests/homecare/test_pharmacy_temporary_corrections.py) | #1760 |

E03〜E05では、正解表の増量（1から2、臨時3日）と、量を減らした派生例（2から1、28日）を分けた。いずれも、元の判断を撤回せずに終了日を差し替える試算と保存を拒否した。事務の操作と両QRはこの試験に含まない。

中止と再開の派生例（[42889e8462](../../tests/homecare/test_pharmacy_medication_changes.py)）では、薬剤師が直接APIで再開を先に記録した。中止と再開が同じ1月9日なら定期候補から外れ、中止を撤回すると再開が有効になった。照会の回答の訂正、再開日の訂正、前回の行の並べ替えも確認した。旧版は元の行を指し、新版は参照先を選び直すまで該当薬を候補に戻さない。

## F　入退院と生活の変化

| ID | 期待値の要点 | 対象 | 実行した範囲と職種 | 実際の結果と制約 | 根拠版 | 担当 |
| --- | --- | --- | --- | --- | --- | --- |
| F01 | 入院中の持参薬は使用未確定 | 手入力・電子お薬手帳QR | 手入力／薬剤師 | 退院日が未定の間は対象外の薬も範囲不明で保留。退院の記録後は対象薬だけ保留。残薬の使用記録は0件。 | [e976354770](../../tests/homecare/test_pharmacy_care_transitions.py) | #1763 |
| F02 | 退院予定日は実退院日と区別 | 手入力・前回Do | 手入力／薬剤師 | 退院予定の変更・取消を識別。実際の退院は後から届いた1月9日の記録に限った。 | [e976354770](../../tests/homecare/test_pharmacy_care_transitions.py) | #1763 |
| F03 | 退院時変更と残包を照合 | 手入力・処方せんQR・電子お薬手帳QR | 手入力／薬剤師 | 退院時の変更と施設の朝のセット記録を分け、現物確認は保留。取消後は古い記録を外した。 | [e976354770](../../tests/homecare/test_pharmacy_care_transitions.py) | #1763 |
| F04 | 術前休止は再開指示を待つ | 前回Do・手入力・訂正 | 手入力／薬剤師 | 術前の朝の休止を確認待ちとし、再開日は付けなかった。ほかの薬に影響なし。 | [e976354770](../../tests/homecare/test_pharmacy_care_transitions.py) | #1763 |
| F05 | 施設移動・外泊は服薬中断と断定しない | 手入力・電子お薬手帳QR | 手入力／薬剤師 | 施設移動や外泊を中断扱いにせず、使用記録を作らなかった。 | [e976354770](../../tests/homecare/test_pharmacy_care_transitions.py) | #1763 |
| F06 | 同日別科・重複成分は別の根拠で保持 | 手入力・処方せんQR・電子お薬手帳QR | 手入力／薬剤師 | 同日・同じ薬品コードでも、処方元が異なる記録を分けて確認を求めた。後発品のコード違いは未確認。 | [e976354770](../../tests/homecare/test_pharmacy_care_transitions.py) | #1761 |

## G　服用する日と時点

| ID | 期待値の要点 | 対象 | 実行した範囲と職種 | 実際の結果と制約 | 根拠版 | 担当 |
| --- | --- | --- | --- | --- | --- | --- |
| G01 | 隔日と奇数日は年越しで区別 | 手入力・処方せんQR・電子お薬手帳QR | 手入力・年表／薬剤師 | 隔日は12月31日、1月2日と4日。奇数日は日付を列挙すれば3回。文章だけでは保留。 | [4e0249fae4](../../tests/homecare/test_pharmacy_calendar_timeline_g.py) | #1727 |
| G02 | 週1回の曜日を保つ | 手入力・前回Do・訂正 | 手入力・試算／薬剤師 | 1月4日、11日、18日の3回。 | [4e0249fae4](../../tests/homecare/test_pharmacy_calendar_timeline_g.py) | #1758 |
| G03 | 透析日と非透析日を一律配布しない | 手入力・前回Do・処方せんQR | 手入力・試算／薬剤師 | 透析日を文章だけで指定すると保留。日付を列挙するとAとBは各2回。 | [4e0249fae4](../../tests/homecare/test_pharmacy_calendar_timeline_g.py) | #1736 |
| G04 | 連続投与後の休薬を延長しない | 前回Do・手入力・処方せんQR | 手入力・試算／薬剤師 | 1月4〜6日の3回。休薬中は予定を増やさない。 | [4e0249fae4](../../tests/homecare/test_pharmacy_calendar_timeline_g.py) | #1736 |
| G05 | 漸増・漸減は段階境界を維持 | 手入力・処方せんQR・電子お薬手帳QR・訂正 | 手入力・年表／薬剤師 | 3回の予定で順に1錠、2錠、1錠。 | [4e0249fae4](../../tests/homecare/test_pharmacy_calendar_timeline_g.py) | #1727 |
| G06 | 交互用量・不均等は欠けた時点を補わない | 手入力・処方せんQR・電子お薬手帳QR・訂正 | 手入力・年表／薬剤師 | 時点のないAと回数が合わないBは保留。Aの朝を指定すると4回。 | [4e0249fae4](../../tests/homecare/test_pharmacy_calendar_timeline_g.py) | #1742 |

## H　処方せんの分割と配送

事務と薬剤師を分けた結果は[職員を分けた確認](#職員を分けた確認)にまとめた。

| ID | 期待値の要点 | 対象 | 実行した範囲と職種 | 実際の結果と制約 | 根拠版 | 担当 |
| --- | --- | --- | --- | --- | --- | --- |
| H01 | 処方せんQRの62は手順だけ | 処方せんQR | 処方せんQR・訂正／事務。要求処理の処方せんQR・訂正／事務・薬剤師 | 照会と減数の情報提供を区別。28日を保ち、照会・残薬確認・使用の記録は各0件。 | [0b5858bf75](../../tests/homecare/test_pharmacy_fill_timeline_h.py)、[d74bdffcba](../../tests/homecare/test_pharmacy_staff_refill_h.py) | #1762 |
| H02 | 63と102が一致したときだけ今回分を使う | 処方せんQR・訂正 | 処方せんQR・訂正／事務。要求処理の処方せんQR・訂正／事務・薬剤師 | 全42日のうち今回14日、3回中1回目。記載が矛盾すれば下書きなし。別処方のZは不変。 | [0b5858bf75](../../tests/homecare/test_pharmacy_fill_timeline_h.py)、[d74bdffcba](../../tests/homecare/test_pharmacy_staff_refill_h.py) | #1761 |
| H03 | 81に分割の指示だけがあり、今回の量がなければ空欄 | 処方せんQR | 処方せんQR／事務。要求処理の処方せんQR／事務・薬剤師 | 今回分の指示がないと日数は空欄で、空欄のままでは登録不可。別処方のZは不変。同じ原本の2剤はともに保留。事務が28日を手入力すると、原指示の日数は空欄のまま、保存値と `paper.registered` は28日、`review` は真、期間は未確定。薬剤師の判断は記録していない。 | [0b5858bf75](../../tests/homecare/test_pharmacy_fill_timeline_h.py)、[d74bdffcba](../../tests/homecare/test_pharmacy_staff_refill_h.py)、[3d2d01a94f](../../tests/homecare/test_pharmacy_staff_refill_h.py) | #1761 |
| H04 | 64から今回回数を推定しない | 処方せんQR | 処方せんQR・訂正／事務。要求処理の処方せんQR・訂正／事務・薬剤師 | 上限3回、今回の回数は空欄。28日を維持。 | [0b5858bf75](../../tests/homecare/test_pharmacy_fill_timeline_h.py)、[d74bdffcba](../../tests/homecare/test_pharmacy_staff_refill_h.py) | #1761 |
| H05 | 通常とリフィルの同日別紙を区別 | 処方せんQR・電子お薬手帳QR | 処方せんQR・訂正／事務。要求処理の処方せんQR・訂正／事務・薬剤師 | 別受付の明示前は登録不可。明示後は通常とリフィルを2件の別原本として再読。電子お薬手帳QRは未確認。 | [0b5858bf75](../../tests/homecare/test_pharmacy_fill_timeline_h.py)、[d74bdffcba](../../tests/homecare/test_pharmacy_staff_refill_h.py) | #1761 |
| H06 | 分納・一部配送は新しい服用期間を作らない | 手入力・訂正 | 手入力・配送／薬剤師。要求処理の手入力・配送／事務・薬剤師 | 配送完了2件、予定取消1件。1月4〜31日の28回を維持し、次は2月1日の見込み。7錠と21錠の交付実績を保存する欄はない。 | [375d850d97](../../tests/homecare/test_pharmacy_fill_timeline_h.py)、[d74bdffcba](../../tests/homecare/test_pharmacy_staff_refill_h.py) | #1761 |

## I　包装と調製

| ID | 期待値の要点 | 対象 | 実行した範囲と職種 | 実際の結果と制約 | 根拠版 | 担当 |
| --- | --- | --- | --- | --- | --- | --- |
| I01 | 一包化の一薬のみ途中中止は同包群を再確認 | 手入力・前回Do・訂正 | 手入力・前回Do・訂正／薬剤師 | 分包開始後、1月7日以降の朝25回でAを中止し同包のBだけ要確認。Zは不変。 | [dd8a3cc219](../../tests/homecare/test_pharmacy_packet_timeline_i.py) | #1767 |
| I02 | 朝だけ粉砕・夕別包は時点別 | 前回Do・手入力・訂正 | 手入力・訂正／薬剤師 | 朝の粉砕で確認が必要な1行だけ保留。確認後に解除し、夕の別包は維持。 | [356db5712f](../../tests/homecare/test_pharmacy_preparation_timeline_i.py) | #1722 |
| I03 | 今回だけの包外は通常設定にしない | 前回Do・手入力 | 手入力・前回Do／薬剤師 | 本人の希望で今回は包外。次回の案は一包化で、既定の変更は0件。朝夕の表示も包外と確認。 | [356db5712f](../../tests/homecare/test_pharmacy_preparation_timeline_i.py)、[e6377ddf90](../../tests/homecare/test_pharmacy_next_regular_disclosure.py) | #1753 |
| I04 | 半錠と規格違いの錠数を同一視しない | 前回Do・手入力・処方せんQR | 手入力・前回Do・処方せんQR／薬剤師 | 旧規格の残薬1.5錠を新規格に使う操作を拒否。残りは1.5錠のまま。Zは不変。 | [9fcc3cd416](../../tests/homecare/test_pharmacy_residual_timeline_i04.py) | #1764 |
| I05 | 散剤混合の原料と製剤量を区別 | 手入力・処方せんQR・電子お薬手帳QR・訂正 | 手入力・訂正／薬剤師 | 原料は計0.9g。仕上がり量を消すと前回処方の0.9gと比較できない。指示の矛盾とは判定しない。ほかの通知は未確認。 | [356db5712f](../../tests/homecare/test_pharmacy_preparation_timeline_i.py) | #1725 |
| I06 | 再分包後も旧包の回収を推定しない | 手入力・訂正 | 訂正／薬剤師・関数 | 再分包を薬の変更としては登録できなかった。再分包だけでは回収と再セットは未確認。新旧ロットの保存は未測定。 | [dd8a3cc219](../../tests/homecare/test_pharmacy_packet_timeline_i.py) | #1767 |

## J　頓用・外用・湯薬

| ID | 期待値の要点 | 対象 | 実行した範囲と職種 | 実際の結果と制約 | 根拠版 | 担当 |
| --- | --- | --- | --- | --- | --- | --- |
| J01 | 同成分の定期と頓用を別表示 | 手入力・前回Do・処方せんQR | 開始日判定・手入力／事務 | 定期のAだけ1月4日開始。頓用の開始日は空欄。 | [475f9bd6c1](../../tests/homecare/test_pharmacy_regimen_timeline_j.py) | #1768 |
| J02 | 症状別の頓用は回数と間隔を区別 | 手入力・処方せんQR・訂正 | 手入力・訂正／事務 | 既定では90分の新規保存を拒否。試験で有効にして保存後、無効に戻しても90分と3時間を保持。 | [ee9756f077](../../tests/homecare/test_pharmacy_regimen_timeline_j.py) | #1733 |
| J03 | 貼付剤の交換と除去を区別 | 手入力・処方せんQR・訂正 | 手入力・訂正／薬剤師 | 貼付1枚と部位、備考を保持。年表は1月4日の1点。貼付・除去・交換の時点を別々に記録する欄はない。 | [6d7f3de15e](../../tests/homecare/test_pharmacy_topical_timeline_j.py) | #1722 |
| J04 | 点眼左右を勝手に共通化しない | 手入力・処方せんQR・電子お薬手帳QR・訂正 | 手入力・訂正／事務 | 左は昼、右は夕。左右を別に保存。 | [475f9bd6c1](../../tests/homecare/test_pharmacy_regimen_timeline_j.py) | #1718 |
| J05 | 軟膏混合は部位と容器を維持 | 手入力・処方せんQR・電子お薬手帳QR・訂正 | 手入力・訂正／薬剤師 | 容器1個、30g、部位を保持。原料10gと20gを10gと25gに訂正。混合指示を送らずに薬の量だけ直す要求は拒否。古い指示を添える場合はこの試験の対象外。 | [6d7f3de15e](../../tests/homecare/test_pharmacy_topical_timeline_j.py) | #1725 |
| J06 | 浸煎薬・湯薬は原単位と日数の意味を確認 | 手入力・処方せんQR・電子お薬手帳QR | 電子お薬手帳QR／事務 | 7包を日数に直さず、薬と単位を選択した後で登録。 | [475f9bd6c1](../../tests/homecare/test_pharmacy_regimen_timeline_j.py) | #1730 |

## K　注射と持続投与

| ID | 期待値の要点 | 対象 | 実行した範囲と職種 | 実際の結果と制約 | 根拠版 | 担当 |
| --- | --- | --- | --- | --- | --- | --- |
| K01 | 自己注射の数量から投与日を作らない | 手入力・処方せんQR・電子お薬手帳QR | 手入力・年表／薬剤師 | 自己注射2本から次回日を出さない。内服28日分を加えたときだけ2月1日。 | [29d0abcd75](../../tests/homecare/test_pharmacy_injection_timeline_k.py) | #1728 |
| K02 | 混注の希釈液だけ変更でも調製全体を確認 | 手入力・処方せんQR・訂正 | 手入力・指図／薬剤師 | 希釈液だけ変更し、主薬の量を保持。着手済みの旧指図での続行は拒否。 | [5485a4eaa4](../../tests/homecare/test_pharmacy_pca_confirmation.py) | #1728 |
| K03 | 持続皮下注の流量変更は適用日時で区切る | 手入力・訂正 | 手入力・訂正／薬剤師 | 流量1から2への変更で、適用日時と記録日時を区別。 | [5485a4eaa4](../../tests/homecare/test_pharmacy_pca_confirmation.py) | #1729 |
| K04 | PCAと別のレスキューは合算しない | 手入力・処方せんQR・電子お薬手帳QR | 手入力（3処方を比較）／薬剤師 | 頓用1錠から2錠の変更は3行目だけ。追加投与0.5mLから1mLの変更は1、2行目だけ。 | [29d0abcd75](../../tests/homecare/test_pharmacy_injection_timeline_k.py) | #1729 |
| K05 | 体重欠落は比較不能 | 手入力・訂正 | 手入力・訂正／薬剤師 | 体重50kgの記載を外すと基礎流量を比較できない。体重の補完なし。 | [29d0abcd75](../../tests/homecare/test_pharmacy_injection_timeline_k.py) | #1717 |
| K06 | 機器交換・経路変更で確認を持ち越さない | 手入力・訂正 | 手入力・訂正／薬剤師 | 機器・経路を変え、古い確認のまま訂正すると拒否。根拠を更新すると保存できた。 | [5485a4eaa4](../../tests/homecare/test_pharmacy_pca_confirmation.py) | #1729 |

## L　複数の条件が重なる処方

| ID | 期待値の要点 | 対象 | 実行した範囲と職種 | 実際の結果と制約 | 根拠版 | 担当 |
| --- | --- | --- | --- | --- | --- | --- |
| L01 | 残薬＋夕から変更＋臨時を同一処方にする | 手入力・前回Do・処方せんQR・電子お薬手帳QR・訂正 | 前回Do・訂正／薬剤師 | 8通りで並べ替え、訂正、再読。Aは28日、Bは1月4日夕に置換、Cは臨時3日、Dは28日。旧処方の服用期間は1月3日まで。 | [ffa50ab9cf](../../tests/homecare/test_pharmacy_fixed_timeline_l01.py) | #1764 |
| L02 | 直前回だけ残薬調整、今回も欠落を検出 | 前回Do・処方せんQR・手入力 | 関数・手入力・前回Do・定期／薬剤師 | 非交付記録を渡した関数は候補1件。実際の保存は3経路ともZだけ。前回版にAがなく、理由は表示できない。 | [459e76f6a6](../../tests/homecare/test_pharmacy_omission_timeline_cl.py) | #1766 |
| L03 | 照会後に電子お薬手帳QRが届いても原処方を保持 | 処方せんQR・電子お薬手帳QR・訂正 | 原本登録・電子お薬手帳QR・訂正／薬剤師 | 原本28日、照会後21日、手帳28日を区別。もう一方は28日を維持。交付は未確認。 | [5ab7cb7084](../../tests/homecare/test_pharmacy_residual_timeline_l03.py) | #1730 |
| L04 | 訂正・取消後の旧画面を再照合 | 前回Do・訂正 | 訂正・取消・前回Do／薬剤師。派生例は要求処理／事務・薬剤師 | 訂正で版2、取消で版3。旧版での訂正と前回Doを拒否し、記録は不変。別の処方で、事務が取消後に復元した場合も旧版を拒否。 | [eddfa9a3e3](../../tests/homecare/test_pharmacy_stale_timeline_l.py)、[cb26799ff8](../../tests/homecare/test_pharmacy_staff_restore_l04.py) | #1764 |
| L05 | 途中で患者を替えても案を混ぜない | 前回Do・処方せんQR・手入力 | 手入力・両QR・前回Do／薬剤師 | 同名の別患者の情報で登録を拒否。正しい患者では登録できた。画面の遅延応答は未測定。 | [eddfa9a3e3](../../tests/homecare/test_pharmacy_stale_timeline_l.py) | #1720 |
| L06 | 二重送信・応答消失で登録件数不変 | 手入力・処方せんQR・電子お薬手帳QR・訂正 | 処方せんQR・訂正／薬剤師。要求処理の手入力／事務・薬剤師 | 初回に処方・原本・指図各1件。同じキーで2回再送しても書込0件。メモ訂正の再送は版競合、訂正は1回だけ。手入力では期間確定後の再送2回を拒否。 | [c4dbfb9d65](../../tests/homecare/test_pharmacy_registration_timeline_l06.py)、[c84b2cfabb](../../tests/homecare/test_pharmacy_staff_requests_c06_l06.py) | #1735 |

## 固定例と派生例

| 区分 | 実行した条件 | 実際の結果と未確認の点 | 根拠版 |
| --- | --- | --- | --- |
| L01 固定 | 薬剤師が前回から複製。現物あり・回収済み、同剤・別剤、同包・独立の8通りで、並べ替え・訂正・再読の計24遷移 | Aは1日1錠で7錠を使用し、期間は28日のまま。21日分は交付案。Bは1月4日夕から置換、Cは3日、Dは28日。版番号は正解表の2→3→3に対し、登録2→並べ替え3→訂正4→再読4。回収済みの4通りは回収を保存する欄がなく、回収の判定は未確認。 | [ffa50ab9cf](../../tests/homecare/test_pharmacy_fixed_timeline_l01.py) |
| L01 旧包の対照 | 旧処方の服用期間は固定例で1月3日まで、延長例で1月10日まで。固定例と延長例のうち、現物がある各4通りだけ1月6日まで記録。固定例の回収済み4通りには現物記録なし。 | 固定例では見直し行は試験の対象外。期間を延ばして現物を記録した4通りでは、1月5・6日朝の対象はB。同包ならAは同包薬に限り、回収は不明。 | [ffa50ab9cf](../../tests/homecare/test_pharmacy_fixed_timeline_l01.py) |
| L01 から条件を変えた例 | 残薬・途中変更・臨時の有無8通りを、同包と独立でそれぞれ照合 | Aは1月1〜28日。1日2錠で手持ち7日分は14錠。途中変更がある場合、Bは1月10日夕から2月6日まで。見直す旧包は1月11〜14日朝の4回分。別に、旧包を夕にセットした1例では1月10〜14日夕の5回分が対象。1回1包を確認した場合だけ5包の候補。Cがある場合は臨時3日。Dは1月15〜28日。開始日が異なる行を同じ剤で一括採用せず、日数の異なるCを同じ剤に保存しなかった。 | [fb46ad9667](../../tests/homecare/test_pharmacy_mixed_residual_registration.py) |
| L01に独立の薬を重ねる | 薬剤師が公開APIの関数で、頓用・外用の混合・自己注射を1つずつ重ねた3通り。Bを夕から置換し、Aの残薬7日分を使い、臨時Cを加える。 | 重ねた薬は、剤番号と開始日（期間確定のため処方日にした）のほかは前回のまま。変更の差分と印はBとCだけ。注記だけの訂正では期間の確定を保つ。事務、HTTPの要求処理、画面、QR、3種の同時併用は未確認。 | [3a04b9164d](../../tests/homecare/test_pharmacy_staff_l_mixed_changes.py) |
| L02に独立の薬を重ねる | 薬剤師が公開APIの関数で、直前版からAを外した次の回に、同じ3種を1つずつ重ねた3通り。 | Aは自動で戻らず、重ねた薬の保存項目は前回と同じ。定期候補で選べるのはZだけで、重ねた薬は要確認。非交付候補のAは、記録を渡した計算関数だけで確認した。事務、HTTPの要求処理、画面、QR、3種の同時併用は未確認。 | [3a04b9164d](../../tests/homecare/test_pharmacy_staff_l_mixed_changes.py) |
| #1793 の混在処方 | 定期候補、同じ登録要求の再送、指図の特定、旧版の照合 | 同じ記号でも #1793 の薬や日数は固定例と異なる。前回処方の版と薬の並び順で参照先を確かめた。日数の訂正ではBを14日に変更し、Dは28日を維持。前回にだけFがあるこの例は72例に含めない。 | [7382ceddea](../../tests/homecare/test_pharmacy_mixed_registration.py) |

## 中断と再送

| 経路 | 実際の結果 | 根拠版 |
| --- | --- | --- |
| 手帳の後着と前回Do | 薬剤師の確認後、保存前に中止・再計数・患者や権限の変更があれば、古い要求での書き込みは0件。登録後の同じ要求の再送では使用記録が増えなかった。登録後に別処方から中止した場合の次回候補は別途確認が必要。 | [f41e689944](../../tests/homecare/test_pharmacy_evidence_retry.py) |
| 照会の回答を一部反映し、応答を受け取れずに再送 | 回答の影響を受けた薬だけを保留。再表示で期間は未確定。無関係な薬の開始日は変わらなかった。 | [15f5e7c4a0](../../tests/homecare/test_pharmacy_partial_inquiry_retry.py) |
| 処方せんQRから登録し、電子お薬手帳QRと照合 | 原本の2薬は各28日。照会後の訂正では21日と28日を保存し、旧版への手帳の対応は再照合が必要になった。前回Doの再送後も回答は一部反映のまま。 | [c27ec18163](../../tests/homecare/test_pharmacy_paper_inquiry_retry.py) |

## 提供範囲と未測定の条件

- #1732 の分単位の保存・比較と #1733 の表示に対応。分指定の新規入力は[既定で無効](../../mcs/homecare/pharmacy/pharmacy_instructions.py)。J02は合成試験内でだけ分指定を有効にして保存した。無効に戻した後も90分と3時間をそれぞれ保持し、未対応の画面からの上書きを拒否した。
- #1856 の接続前は、C05・L02の元の処方と明示的な非交付記録を計算関数に渡し、非交付候補を確認した。実際の処方に薬がないだけでは、非交付や再開を決めない。手帳の調剤日と処方量から交付実績を補わない。
- GとJの一部では、担当範囲外からの参照を拒否することも確かめた。全72例にわたる薬剤師と事務の比較は未実施。[職員を分けた確認](#職員を分けた確認)にある例も、表に書いた操作だけが対象。
- [職員を分けた確認](#職員を分けた確認)では、通信ソケット、TLS、接続元の確認、パスキー、画面、実端末を通していない。実データも使っていない。
- この文書の確認では、画面操作の回数、職員が順番を入れ替えて試す比較、操作時間の中央値と90パーセンタイルを測っていない。実機での読取は #1620 と #1630 で扱う。版全体のCIも未実施。合成の処理時間から職員の所要時間を推定しない。


## 追加した合成試験（CI未実行）

次の試験は上表の実測数に加えていない。いずれも一時DBを使い、通信ソケットは開かない。

- [C05・L02](../../tests/homecare/test_pharmacy_omission_timeline_cl.py)では、今回の処方を保存した後に前回の非交付記録を追加する。前回の処方にAが載っている場合と、訂正で外れた場合の両方で、Aの確認候補と今回のZの処方行を区別する。C05の11月9日の元処方は補った条件である。
- [混在20薬](../../tests/homecare/test_pharmacy_staff_mixed_registration.py)では、登録の応答消失と訂正を経て、事務と薬剤師がFの非交付候補と次回の定期候補を照合する。[L06](../../tests/homecare/test_pharmacy_staff_requests_c06_l06.py)では、登録後に応答本文の送信を失敗させ、薬剤師の期間確定の前後で同じ要求を再送する。
- [E01〜E06](../../tests/homecare/test_pharmacy_regular_history.py)では、事務と薬剤師のセッションで定期候補の行を読み、E03〜E05は開始日と終了翌日の朝と夕も照合する。
