"""導入前の準備と導入後の操作を、設定や台帳を参照せずに案内する。"""
import sys

from cli_args import print_guidance


_COMMON_BEFORE = {
    "start": ("初回の準備", """1台のMacに登録できるのは1テナントです。
現在のテナント種別は「{tenant_label}」のみです。
登録後はテナント種別・事業所・共有MCSアカウントを変更できません。

1. 共有MCSのログインIDを確認し、ソフトの取得先で動作条件を調べます。同じテナントでMacを交換する場合は、初期設定の前にバックアップからの引き継ぎを確認してください。
  sh scripts/mcs install --preflight
2. 新規導入ではMCS単独を選びます。質問票で選んだ導入オプションを事前確認と導入の両方に付けます。
  sh scripts/mcs install
3. 質問票で初期設定を後回しにした場合は、回答のまとめにある mcs setup init --sections の行をそのまま実行します。手元にない場合は mcs setup survey install を開き、設定内容を選び直します。
   それ以外は、通常なら1、詳細まで確認するなら2、必要な機能に絞るなら3を選びます。再開には次を使います。
  mcs setup
4. IDを照合して保存し、専用Chromeで同じアカウントにログインします。
5. 訪問台帳を編集する場合は固定URLと職員登録の案内に進みます。
  mcs setup guide accounts"""),
    "accounts": ("職員と端末", """このMacだけで閲覧するなら職員登録を省けます。台帳の編集には書き込みができる固定URLと本人の認証が必要です。

1. 設定の保存後に中断した場合は、配信元のMacで再開します。
  mcs setup accounts
2. 固定URLを後から追加するには職場のTailscaleに接続します。証明書台帳に端末名とDNS名が公開されます。同意する場合だけ有効にします。
  mcs setup accounts --local-staff
3. 最初の管理者は自分の端末で氏名とパスキーを登録します。ほかの職員は職員登録と端末の承認を管理者に依頼し、本人がパスキーを登録します。
4. 固定URLで自分の職員名を確認します。登録用リンクは共有しません。
  mcs setup remote --url"""),
    "visits": ("訪問と名簿", """訪問予定はまちそいで登録します。職員として固定URLにログインします。

1. 「患者」で氏名と患者IDを照合し、「患者情報」で訪問先を確認します。
2. 「訪問・業務」で同じ日の予定を調べ、「訪問を予定する」から日時と担当を確認して登録します。一覧で「予定」を確かめます。

MCSの参加メンバーの名簿（日次取得）
1. 初回も更新時も未指定ならオンです。明示したオフは維持します。変更するには次を実行して3を選び、参加メンバーの取得に進みます。
  mcs setup
2. 「事業所」から「他職種一覧」を開き、取得状況を確認します。未取得と参加者0人は区別します。"""),
}

_COMMON_AFTER = {
    "notify": ("外部通知", """まちそいだけで使う場合、外部通知の設定は不要です。

1. 通知する場合はSlackなどでアプリと送り先を準備し、患者情報を閲覧できる人を確認します。
2. 次の操作で3を選び、外部通知の送り先と接続を設定します。患者情報と運用通知の送り先を保存前に照合します。
  mcs setup
3. 常駐処理の状態を調べ、意図した送り先で受信を確認します。
  mcs doctor --probe services"""),
    "local": ("MacのAI・OCR", """導入時にこのMac用のAIモデルとサーバーを準備します。後から接続先やモデルを変えるには次の操作で3を選びます。
  mcs setup
このMacのAIに接続できるか調べます。
  mcs doctor --probe llm

添付の画像・PDFの文字読み取り（OCR）
1. 追加のOCRを導入します。導入時の --with-yomitoku は非商用専用です。利用条件を先に確認してください。
2. 初期設定ではオフです。次の操作で3を選び、文字読み取りを有効にして実行ファイルの場所を確認します。
  mcs setup"""),
    "cloud": ("外部AI", """外部AIは任意です。外部通知とは別に、投稿や患者情報が外部へ送信され、費用がかかる場合があります。

1. 利用前に、送信してよい情報と対象範囲を確認します。Anthropic・OpenAIの利用先と費用上限を調べます。
  mcs cloud-llm providers
  mcs cloud-llm budget
2. Jevを使う場合は次の操作で3を選び、意味解析の対象と利用上限も確認します。
  mcs setup
3. キーと送信条件がそろうと送信が始まる場合があります。保存前に送信先を照合し、キーは非表示の入力欄に入れます。
  mcs setup api-keys"""),
    "backup": ("バックアップ", """暗号化した外部バックアップには別の設定が必要です。

1. 管理担当者が保存先、保持数、実行時刻、復旧用の鍵の保管方法を決め、ほかの人に見られない端末で設定します。
  mcs setup backup
2. 鍵の準備と保管を確認し、定期実行の変更予定を確認します。
  mcs setup services --dry-run
3. 投稿の収集など、バックアップ以外の常駐サービスも起動する場合があります。起動の承認を得るまでは手順2で止めます。承認後に定期実行に反映します。
  mcs setup services
4. 設定の保存だけでは完了しません。初回の実行結果を確認し、復旧できるか別の環境で確かめます。"""),
    "check": ("診断と保守", """導入後や再起動後は、導入したユーザーでMacにログインします。

1. 設定と動作条件、問題がある場合の対処方法を確認します。
  mcs setup check
2. 稼働状況を診断します。未確認の項目は正常と判断せず、必要に応じて常駐処理や収集の記録を調べます。
  mcs doctor
  mcs doctor --probe services
  mcs doctor --probe data
3. 処理が進んでいるか確認します。
  mcs doctor pipelines
4. 更新後は現在の版と更新履歴を確認します。
  mcs update status"""),
}


def _topics():
    """The common topics, with the installation occupation's own topics between operations and external connections."""
    import homecare_catalog
    module = homecare_catalog.installation_module()
    tenant_label = homecare_catalog.installation_label()
    before = {
        key: (title, steps.format(tenant_label=tenant_label) if key == "start" else steps)
        for key, (title, steps) in _COMMON_BEFORE.items()
    }
    occupation = {} if module is None else dict(module.setup_topics)
    return {**before, **occupation, **_COMMON_AFTER}


def _guide(args) -> int:
    topics = _topics()
    if args.section is None:
        rows = ["導入と使い方の案内（設定は変わりません）"]
        for number, (key, (title, _)) in enumerate(topics.items(), 1):
            rows.append(f"{number} mcs setup guide {key:<8}  {title}")
        rows.extend(("", "職種固有の操作は、その職種の案内にあります。",
                     "案内は番号でも開けます。", "  mcs setup guide 1",
                     "機能を1つずつ選ぶ質問票", "  mcs setup survey install", "  mcs setup survey update",
                     "機能別の設定は次を実行し、3を選びます。", "  mcs setup"))
        print_guidance("\n".join(rows))
        return 0

    for number, (key, (title, steps)) in enumerate(topics.items(), 1):
        if args.section in (key, str(number)):
            print_guidance(f"{number} {title}\n\n{steps}\n\n案内の一覧\n  mcs setup guide")
            return 0
    print("一覧の番号か英字を指定してください。\n  mcs setup guide", file=sys.stderr)
    return 2


def add_parser(sub) -> None:
    """Register the read-only setup guide beside the configuration commands."""
    parser = sub.add_parser("guide", help="導入前の準備と機能別の使い方を案内します",
                            description="項目を省くと一覧が出ます。\n設定は変わりません。",
                            epilog="例\n  mcs setup guide 1\n  mcs setup guide start")
    parser._positionals.title = "任意の指定"
    parser.add_argument("section", nargs="?", metavar="項目", help="一覧の番号または英字の項目名")
    parser.set_defaults(fn=_guide, yes=True)
