"""薬局モジュールのシステム設定の宣言（形は homecare_settings の説明どおり）。registry を持たない薬局の処理も直接読む。"""

DOCUMENT_FORM = "pharmacy.report.document_form"
CONTACT_DOC_KIND = "pharmacy.emergency_contact_doc"
CONTACT_DOC_VERSION_KEY = "pharmacy.contact_doc.template_version"
CONTACT_DOC_METHODS = ("hand", "bag", "mail", "other")
# 連絡先文書で事業所と協力薬局を識別する名称、連絡先、注意事項の変更で版を進める。
CONTACT_DOC_TRIGGERS = (
    "core.office.name",
    "core.office.phone",
    "pharmacy.contact_doc.office_phone",
    "pharmacy.contact_doc.emergency_notes",
    "pharmacy.cooperation.default_backup_pharmacy_name",
    "pharmacy.cooperation.default_backup_pharmacy_address",
    "pharmacy.cooperation.default_backup_pharmacy_phone",
)

SETTINGS = {
    DOCUMENT_FORM: {
        "topic": "報告書",
        "label": "訪問の報告書に新しい様式を使う", "type": "bool", "default": False,
        "description": "患者の「報告書」で次に作る下書きに、宛先ごとに本文を編集できる様式を使います。保存済みの報告は元の様式のまま閲覧・確定でき、提供も記録できます。設定の変更後は画面を更新してください。",
        "admin_only": True, "implemented": True, "reload": True,
    },
    "pharmacy.hearing_organize.enabled": {
        "topic": "記録・報告の支援",
        "label": "聞き取りを見出しで整理する", "type": "bool", "default": False, "clinical": True,
        "description": "評価の承認後、整理に使えると指定した聞き取りだけをこのMacで処理します。手動での選択と原文の確認はいつでもできます。",
        "security_sensitive": True, "resident_required": True, "admin_only": True, "implemented": True,
    },
    "pharmacy.brief_digest.enabled": {
        "topic": "記録・報告の支援",
        "label": "訪問前に同じ投稿の引用をまとめる", "type": "bool", "default": False, "clinical": True,
        "description": "評価の承認後、翌日・翌々日の個人宅への訪問に向けて、このMacで同じ引用を照合します。元の一覧もそのまま読めます。",
        "security_sensitive": True, "resident_required": True, "admin_only": True, "implemented": True,
    },
    "pharmacy.inference.visit_conversation": {
        "topic": "記録・報告の支援",
        "label": "訪問会話の下書きを作る", "type": "bool", "default": False, "clinical": True,
        "description": "承認済みの評価と合格基準がそろうと、文字にした訪問の会話から訪問記録の下書きを作れます。",
        "security_sensitive": True, "resident_required": True, "admin_only": True, "implemented": True,
    },
    "pharmacy.hearing.transcript_reuse_enabled": {
        "label": "訪問会話の発言を聞き取り出典として再利用する", "type": "bool", "default": False, "clinical": True,
        "topic": "記録・報告の支援",
        "description": "外部推論・共有からの除外検証が通った会話由来の聞き取りだけを、導入先のMac内での再利用対象にします。",
        "security_sensitive": True, "resident_required": True, "admin_only": True, "implemented": True,
    },
    "pharmacy.transcript_candidates.enabled": {
        "label": "訪問会話から確認候補（約束・質問・申告の違い）を抽出する", "type": "bool", "default": False, "clinical": True,
        "topic": "記録・報告の支援",
        "description": "承認済みの独立評価と合格基準がそろうと、文字にした訪問会話から確認候補の補助を使えます。無効でも規則ベース候補と手動選択で作業できます。",
        "security_sensitive": True, "resident_required": True, "admin_only": True, "implemented": True,
    },
    "pharmacy.report_shorten.enabled": {
        "topic": "記録・報告の支援",
        "label": "ケアマネジャーへの報告の文を短くする", "type": "bool", "default": False, "clinical": True,
        "description": "承認済みの評価と合格基準がそろうと、確定した訪問記録の文を選べます。",
        "security_sensitive": True, "resident_required": True, "admin_only": True, "implemented": True,
    },
    "pharmacy.visit_memo.cloud": {
        "topic": "記録・報告の支援",
        "label": "訪問メモの振り分けにクラウドを使う", "type": "bool", "default": False, "clinical": True,
        "security_sensitive": True, "resident_required": True, "admin_only": True, "implemented": True,
    },
    "pharmacy.report_shorten.cloud": {
        "topic": "記録・報告の支援",
        "label": "報告の短縮にクラウドを使う", "type": "bool", "default": False, "clinical": True,
        "security_sensitive": True, "resident_required": True, "admin_only": True, "implemented": True,
    },
    "pharmacy.visit_memo.enabled": {
        "topic": "記録・報告の支援",
        "label": "訪問メモの振り分け", "type": "bool", "default": False, "clinical": True,
        "description": "承認済みの評価と合格基準がそろうと、保存した訪問メモから文を選べます。",
        "security_sensitive": True, "resident_required": True, "admin_only": True, "implemented": True,
    },
    "pharmacy.spacing.six_days_for_all": {
        "topic": "訪問の間隔と計画",
        "label": "全員に「6日以上あける」規則を当てる", "type": "bool", "default": False, "clinical": True,
        "security_sensitive": False, "resident_required": False, "admin_only": True,
        "implemented": True,
    },
    "pharmacy.audit.allow_same_person_exception": {
        "topic": "処方・調剤・配達",
        "label": "同一者監査の例外運用を許す", "type": "bool", "default": False, "clinical": True,
        "security_sensitive": True, "resident_required": True, "admin_only": True,
        "implemented": True,
    },
    "pharmacy.plan.require_before_first_visit": {
        "topic": "訪問の間隔と計画",
        "label": "初回訪問の確定に計画・指示・同意を必須にする", "type": "bool", "default": True, "clinical": True,
        "security_sensitive": True, "resident_required": True, "admin_only": True,
        "implemented": False,
    },
    "pharmacy.plan.block_review_overdue": {
        "topic": "訪問の間隔と計画",
        "label": "見直し期限切れで継続訪問の確定を止める", "type": "bool", "default": False, "clinical": True,
        "description": "確定を止めるのは初回訪問の前だけのため、既定は警告のみです",
        "security_sensitive": True, "resident_required": True, "admin_only": True,
        "implemented": False,
    },
    # #627: 処方の入力が少ない事業所で一斉に出ないよう、規則ごとに管理者が有効にする。
    "pharmacy.notices.rx_overdue": {
        "topic": "処方のお知らせ",
        "label": "見込み日を過ぎて処方の記録がない患者を知らせる", "type": "bool", "default": False,
        "description": "見込み日から猶予の日数を過ぎても次の処方の記録が見つからないとき、「今日」のお知らせに出します。施設の入居者は対象外です",
        "admin_only": True, "implemented": True,
    },
    "pharmacy.notices.rx_grace_days": {
        "topic": "処方のお知らせ",
        "label": "処方の見込み日からの猶予（日）", "type": "int", "default": 1, "min": 1, "max": 14,
        "description": "猶予の翌日からお知らせに出します。猶予から14日を過ぎた患者は、お知らせではなく人数で示します",
        "admin_only": True, "implemented": True,
    },
    "pharmacy.notices.runout_before_visit": {
        "topic": "処方のお知らせ",
        "label": "次の訪問より前に薬が切れる見込みの患者を知らせる", "type": "bool", "default": False,
        "description": "薬が切れる見込みの日が次の訪問・配薬の予定日より前のとき、「今日」のお知らせに出します。施設の入居者は対象外です",
        "admin_only": True, "implemented": True,
    },
    "pharmacy.notices.rx_without_visit": {
        "topic": "処方のお知らせ",
        "label": "処方のあとの訪問の予定がない患者を知らせる", "type": "bool", "default": False,
        "description": "処方の交付日以降に訪問・配薬の予定や実施の記録が見つからないとき、「今日」のお知らせに出します。同じ患者の「次の訪問が決まっていない」とは1件にまとめます。施設の入居者は対象外です",
        "admin_only": True, "implemented": True,
    },
    "pharmacy.report.footer_note": {
        "topic": "報告書",
        "label": "報告書に出す事業所の固定文言", "type": "str", "default": "", "max_length": 500,
        "multiline": True,
        "description": "医師・ケアマネジャー向け報告書の末尾に出す固定文言（空欄なら非表示）",
        "admin_only": True, "implemented": True,
    },
    "pharmacy.filing.filed": {
        "topic": "訪問薬剤管理の届出",
        "label": "訪問薬剤管理の届出済み", "type": "bool", "default": False,
        "description": "届出の書類そのものは保存しない。事実だけを記録する",
        "admin_only": True, "implemented": True,
    },
    "pharmacy.filing.filed_on": {
        "topic": "訪問薬剤管理の届出",
        "label": "届出の年月日", "type": "str", "default": "", "max_length": 10, "format": "date",
        "description": "YYYY-MM-DD 形式で入力（未登録は空欄）",
        "admin_only": True, "implemented": True,
    },
    "pharmacy.filing.destination": {
        "topic": "訪問薬剤管理の届出",
        "label": "届出先", "type": "str", "default": "", "max_length": 120,
        "admin_only": True, "implemented": True,
    },
    "pharmacy.filing.reviewed_on": {
        "topic": "訪問薬剤管理の届出",
        "label": "届出の変更・更新を確かめた日", "type": "str", "default": "", "max_length": 10, "format": "date",
        "description": "YYYY-MM-DD 形式で入力（未登録は空欄）",
        "admin_only": True, "implemented": True,
    },
    "pharmacy.cooperation.default_backup_pharmacy_name": {
        "topic": "協力薬局と連絡先",
        "label": "既定の協力薬局名", "type": "str", "default": "", "max_length": 100,
        "description": "在宅薬学総合体制の協力薬局として既定で用いる薬局名。変更すると連絡先文書の版が進みます",
        "admin_only": True, "implemented": True,
    },
    "pharmacy.cooperation.default_backup_pharmacy_address": {
        "topic": "協力薬局と連絡先",
        "label": "既定の協力薬局の所在地", "type": "str", "default": "", "max_length": 200,
        "description": "患者へ渡す連絡先文書に記載する協力薬局の所在地。変更すると連絡先文書の版が進みます",
        "admin_only": True, "implemented": True,
    },
    "pharmacy.cooperation.default_backup_pharmacy_phone": {
        "topic": "協力薬局と連絡先",
        "label": "既定の協力薬局の連絡先電話番号", "type": "str", "default": "", "max_length": 30,
        "description": "協力薬局の事業所の電話番号（個人の電話番号は載せません）。変更すると連絡先文書の版が進みます",
        "admin_only": True, "implemented": True,
    },
    "pharmacy.contact_doc.office_phone": {
        "topic": "協力薬局と連絡先",
        "label": "緊急時の連絡先電話番号（事業所）", "type": "str", "default": "", "max_length": 30,
        "description": "患者・家族へ渡す文書に記載する事業所の連絡先番号（空欄時は事業所の電話番号を使います。個人の電話番号は載せません）",
        "admin_only": True, "implemented": True,
    },
    "pharmacy.contact_doc.emergency_notes": {
        "topic": "協力薬局と連絡先",
        "label": "緊急時の注意事項（文書記載用）", "type": "str", "default": "", "max_length": 1000,
        "multiline": True,
        "description": "患者・家族へ渡す連絡先文書に載せる緊急時の注意事項。変更すると連絡先文書の版が進みます",
        "admin_only": True, "implemented": True,
    },
    CONTACT_DOC_VERSION_KEY: {
        "topic": "協力薬局と連絡先",
        "label": "連絡先文書の版番号", "type": "int", "default": 1, "min": 1, "max": 100000,
        "description": "事業所・協力薬局の名称や連絡先、注意事項を変更すると自動で版が進み、旧版を渡した患者が渡し直しの候補になります。"
                       "手動でも版を進められますが、元には戻せません。上限の100000に達すると、版が進む設定の変更は保存できません。",
        "admin_only": True, "implemented": True,
    },
    # #1429: 実機で読めることを確かめてから管理者が有効にする。手入力の処方登録には関わらない。
    "pharmacy.read.enabled": {
        "topic": "処方・調剤・配達",
        "label": "処方せんQR・電子お薬手帳QRから処方の入力を始める", "type": "bool", "default": False, "clinical": True,
        "description": "有効にすると、撮ったコードの内容を処方の入力欄に入れます。登録は手入力と同じ確認画面で行います",
        "admin_only": True, "implemented": True,
    },
    "pharmacy.read.institution_code": {
        "topic": "処方・調剤・配達",
        "label": "事業所の医療機関等コード（10桁）", "type": "str", "default": "", "max_length": 10,
        "description": "都道府県番号2桁・点数表番号1桁・薬局コード7桁。電子お薬手帳QRは、調剤した薬局がこの番号と合うものだけを使えます",
        "admin_only": True, "implemented": True,
    },
    "pharmacy.delivery.default_confirmation_required": {
        "topic": "処方・調剤・配達",
        "label": "配達の受領確認を必須にする", "type": "bool", "default": True, "clinical": True,
        "admin_only": True, "implemented": False,
    },
}
