"""薬局モジュールのシステム設定の宣言（形は homecare_settings の説明どおり）。registry を持たない薬局の処理も直接読む。"""

DOCUMENT_FORM = "pharmacy.report.document_form"

SETTINGS = {
    DOCUMENT_FORM: {
        "label": "訪問の報告書に新しい様式を使う", "type": "bool", "default": False,
        "description": "有効にすると「報告を作る」が新しい様式に替わります。保存済みの報告は引き続き閲覧・確定でき、提供を記録できます。変更後は画面を再読み込みしてください。",
        "admin_only": True, "implemented": True, "reload": True,
    },
    "pharmacy.inference.visit_conversation": {
        "label": "訪問会話の下書きを作る", "type": "bool", "default": False, "clinical": True,
        "security_sensitive": True, "resident_required": True, "admin_only": True, "implemented": False,
    },
    "pharmacy.report_shorten.enabled": {
        "label": "ケアマネジャーへの報告の文を短くする", "type": "bool", "default": False, "clinical": True,
        "description": "承認済みの評価と合格基準がそろうと、確定した訪問記録の文を選べます。",
        "security_sensitive": True, "resident_required": True, "admin_only": True, "implemented": True,
    },
    "pharmacy.visit_memo.cloud": {
        "label": "訪問メモの振り分けにクラウドを使う", "type": "bool", "default": False, "clinical": True,
        "security_sensitive": True, "resident_required": True, "admin_only": True, "implemented": True,
    },
    "pharmacy.report_shorten.cloud": {
        "label": "報告の短縮にクラウドを使う", "type": "bool", "default": False, "clinical": True,
        "security_sensitive": True, "resident_required": True, "admin_only": True, "implemented": True,
    },
    "pharmacy.visit_memo.enabled": {
        "label": "訪問メモの振り分け", "type": "bool", "default": False, "clinical": True,
        "description": "承認済みの評価と合格基準がそろうと、保存した訪問メモから文を選べます。",
        "security_sensitive": True, "resident_required": True, "admin_only": True, "implemented": True,
    },
    "pharmacy.spacing.six_days_for_all": {
        "label": "全員に「6日以上あける」規則を当てる", "type": "bool", "default": False, "clinical": True,
        "security_sensitive": False, "resident_required": False, "admin_only": True,
        "implemented": True,
    },
    "pharmacy.audit.allow_same_person_exception": {
        "label": "同一者監査の例外運用を許す", "type": "bool", "default": False, "clinical": True,
        "security_sensitive": True, "resident_required": True, "admin_only": True,
        "implemented": True,
    },
    "pharmacy.audit.exception_reason_required": {
        "label": "同一者例外で理由を必須にする", "type": "bool", "default": True, "clinical": True,
        "security_sensitive": True, "resident_required": True, "admin_only": True,
        "implemented": True,
    },
    "pharmacy.plan.require_before_first_visit": {
        "label": "初回訪問の確定に計画・指示・同意を必須にする", "type": "bool", "default": True, "clinical": True,
        "security_sensitive": True, "resident_required": True, "admin_only": True,
        "implemented": False,
    },
    "pharmacy.plan.block_review_overdue": {
        "label": "見直し期限切れで継続訪問の確定を止める", "type": "bool", "default": False, "clinical": True,
        "description": "確定を止めるのは初回訪問の前だけのため、既定は警告のみです",
        "security_sensitive": True, "resident_required": True, "admin_only": True,
        "implemented": False,
    },
    "pharmacy.report.footer_note": {
        "label": "報告書に出す事業所の固定文言", "type": "str", "default": "", "max_length": 500,
        "multiline": True,
        "description": "医師・ケアマネジャー向け報告書の末尾に出す固定文言（空欄なら非表示）",
        "admin_only": True, "implemented": True,
    },
    "pharmacy.filing.filed": {
        "label": "訪問薬剤管理の届出済み", "type": "bool", "default": False,
        "description": "届出の書類そのものは保存しない。事実だけを記録する",
        "admin_only": True, "implemented": True,
    },
    "pharmacy.filing.filed_on": {
        "label": "届出の年月日", "type": "str", "default": "", "max_length": 10, "format": "date",
        "description": "YYYY-MM-DD 形式で入力（未登録は空欄）",
        "admin_only": True, "implemented": True,
    },
    "pharmacy.filing.destination": {
        "label": "届出先", "type": "str", "default": "", "max_length": 120,
        "admin_only": True, "implemented": True,
    },
    "pharmacy.filing.reviewed_on": {
        "label": "届出の変更・更新を確かめた日", "type": "str", "default": "", "max_length": 10, "format": "date",
        "description": "YYYY-MM-DD 形式で入力（未登録は空欄）",
        "admin_only": True, "implemented": True,
    },
    "pharmacy.cooperation.default_backup_pharmacy_name": {
        "label": "既定の協力薬局名", "type": "str", "default": "", "max_length": 100,
        "description": "在宅薬学総合体制の協力薬局として既定で用いる薬局名",
        "admin_only": True, "implemented": True,
    },
    # #1429: 実機で読めることを確かめてから管理者が有効にする。手入力の処方登録には関わらない。
    "pharmacy.read.enabled": {
        "label": "お薬手帳のコードから処方の入力を始める", "type": "bool", "default": False, "clinical": True,
        "description": "有効にすると、撮ったコードの内容を処方の入力の初期値に出します。登録は人が確かめてから行います",
        "admin_only": True, "implemented": False,
    },
    "pharmacy.read.institution_code": {
        "label": "事業所の医療機関等コード（10桁）", "type": "str", "default": "", "max_length": 10,
        "description": "都道府県番号2桁・点数表番号1桁・薬局コード7桁。コードの調剤した薬局と合うものだけを処方にできます",
        "admin_only": True, "implemented": False,
    },
    "pharmacy.delivery.default_confirmation_required": {
        "label": "配達の受領確認を必須にする", "type": "bool", "default": True, "clinical": True,
        "admin_only": True, "implemented": False,
    },
}
