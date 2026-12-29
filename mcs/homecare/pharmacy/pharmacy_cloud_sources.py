"""クラウド用の入力は台帳の許可した列からだけ読み直す。"""
import re
import unicodedata

from mcs_util import positive
from snapshot_access import table_exists

_DASH = r"[-‐‑‒–—―−ーｰ﹣]"
_SEP_CLASS = r"[\s\-‐‑‒–—―−ーｰ﹣()（）.・/、，,:：_]"
_SEPARATORS = re.compile(_SEP_CLASS + r"+")
_DIGIT = r"[\d〇零一二三四五六七八九十百千万億兆壱弐参拾]"
# 数の途中から別の用途として読み始めない。許可した表現の外に数字が残れば依頼ごと断る。
_DAY = r"(?:0?[1-9]|[12][0-9]|3[01])"
_MONTH = r"(?:0?[1-9]|1[0-2])"
_DATE = rf"(?:(?:19|20)[0-9]{{2}}(?:[-/.]{_MONTH}[-/.]{_DAY}|(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01]))|{_MONTH}/{_DAY})"
_KANJI = (r"(?=[一二三四五六七八九十百千])(?:[二三四五六七八九]?千)?(?:[二三四五六七八九]?百)?"
          r"(?:[二三四五六七八九]?十)?[一二三四五六七八九]?")
_SMALL = rf"(?:[0-9]{{1,3}}(?:\.[0-9]{{1,3}})?|{_KANJI})"
_QUANTITY = rf"(?:[0-9]{{1,4}}(?:\.[0-9]{{1,3}})?|{_KANJI})"
# 4桁どうしの範囲は番号と見分けられない。
_RANGE = rf"(?:{_SMALL}\s*(?:{_DASH}|[~〜])\s*{_SMALL}(?![0-9])|{_QUANTITY})"
_UNIT = (r"(?:日(?!曜)|月(?!曜)|本(?!人)|[かカヵヶケ]月|回|錠|包|個|枚|時|分|週|年|歳|人|つ|割|倍|種|度"
         r"|mmHg|mg|μg|ml|kg|g|cm|%|°C)")
_BP = r"[1-9][0-9]{1,2}[/\-][1-9][0-9]{1,2}"
_DOSE = r"[0-9]-[0-9]-[0-9]"
_CLINICAL = re.compile(
    rf"血圧(?:は|:)?\s*{_BP}(?:\s*[、,]\s*(?:{_BP}|[1-9][0-9]{{1,2}}))*"
    rf"|(?:血糖値?|脈拍|心拍数|体温|体重)(?:は|:)?\s*{_RANGE}(?:\s*[、,]\s*{_RANGE})*"
    rf"|(?:朝|昼|夕|就寝前|毎食後|毎食前|残薬|用法|服用|内服)\s*{_DOSE}"
    rf"|{_DOSE}(?=\s*(?:錠|包|で(?:就寝前|内服|服用)))"
    rf"|(?<![0-9/:.\-])(?:{_DATE}|(?:[01]?[0-9]|2[0-3]):[0-5][0-9])(?!{_DIGIT}|[/:]|[.\-][0-9])"
    rf"|HbA1c(?:(?:は|:)?\s*{_RANGE})?|SpO2|{_RANGE}\s*{_UNIT}|[1一]番(?!{_DIGIT}|[地号館棟街町通目室])|一(?:緒|包化|部|般|定)|三食",
    re.IGNORECASE,
)
_ADDRESS = re.compile(rf"街区|[都道府県市区町村郡字棟館]|台(?={_DIGIT})|通り|マンション|アパート|ハイツ|コーポ|メゾン|ビル|団地|レジデンス")
# 町名や道の名前と同じ字を含む、服薬の記録でふつうに使う語。
_NOT_ADDRESS = re.compile(r"市販薬|[食尿気]道|都[合度]|区[別分]|(?:指示|処方|これまで|今まで|いつも|従来)の?通り")
_SENTENCE = re.compile(rf"[。\n][。\s]*+(?!{_DIGIT})")  # 数字で始まる次の文は、前の文の続きとして見る。
_PRIVATE_TEXT = re.compile(
    r"〒|住所|丁目|番地|号室|部屋|電話|携帯|連絡|緊急時|メール|@|内線|呼出|呼び出|入館|入構|入り口|入口|入る|入って|門から"
    r"|(?<![a-z])(?:tel|fax|pin|sms|line)(?![a-z])|ファックス|ファクス|ケータイ|スマホ(?!の?(?:アラーム|アプリ|タイマー))"
    r"|暗証|パスワード|鍵|カギ|かぎ|合鍵|解錠|開錠|施錠|キー(?:ボックス|BOX)|スペア|カードキー|テンキー|パスコード|(?<![ァ-ヴー])キー(?![ァ-ヴー])|入り方|入室|玄関|裏口|通用口|勝手口"
    r"|呼び鈴|インターホン|インターフォン|チャイム|ピンポン|ドアホン|ポスト|郵便受け|管理人|引き戸|番号で開|開け方"
    r"|(?:オート|スマート|ダイヤル|キー|ドア)ロック|(?<![ァ-ヴー])ロック(?![ァ-ヴー])",
    re.IGNORECASE,
)
_GENERIC = frozenset({
    "なし", "特になし", "とくになし", "無し", "特記事項なし", "不明", "未確認", "未登録",
    "未記入", "未設定", "該当なし", "不要", "あり", "有り", "同上", "同じ", "本人", "家族",
})
_PREF = re.compile(r"^.{2,3}[都道府県]")
_PREF_CITY = re.compile(r"^(?:.{2,3}[都道府県])?(?:[^市区町村郡]{1,8}[市区町村郡]){1,2}")
_TOWN = re.compile(r"^([^\d〇零一二三四五六七八九十百千\-‐‑‒–—―−ーｰ﹣]+)")


def _compact(text):
    return _SEPARATORS.sub("", unicodedata.normalize("NFKC", text).casefold())


def _address_tokens(value):
    norm = unicodedata.normalize("NFKC", value).strip()
    tokens, towns = [], []
    for candidate in (norm, _PREF.sub("", norm).strip(), _PREF_CITY.sub("", norm).strip()):
        compact = _compact(candidate)
        if len(compact) >= 4 and compact not in _GENERIC and compact not in tokens:
            tokens.append(compact)
    rest = _PREF_CITY.sub("", norm).strip()
    if rest and (match := _TOWN.match(rest)):
        town = _compact(match.group(1))
        if len(town) >= 3 and town not in _GENERIC:
            towns.append(town)
    return tokens, towns


def _private_tokens(db, patient):
    """台帳の電話・郵便番号・住所・連絡先メモ・入り方メモから照合語を集める（氏名は含めない）。"""
    tokens, towns = set(), set()

    def add_number(value):
        if not value:
            return
        compact = _compact(value)
        digits = re.sub(r"\D", "", compact)
        if len(digits) >= 6 or (len(compact) >= 4 and compact not in _GENERIC and not compact.isdigit()):
            tokens.add(compact)

    def add_note(value):
        if not value:
            return
        compact = _compact(value)
        if len(compact) >= 4 and compact not in _GENERIC:
            tokens.add(compact)

    def add_address(value):
        if not value:
            return
        addr_tokens, addr_towns = _address_tokens(value)
        tokens.update(addr_tokens)
        towns.update(addr_towns)

    for row in db.execute(
            "SELECT phone,keyperson_phone,contact_phone,postal_code,address,contact_note,access_note "
            "FROM patients WHERE patient_id=?", (patient,)):
        for value in row[:4]:
            add_number(value)
        add_address(row[4])
        for value in row[5:]:
            add_note(value)
    for phone, note in db.execute("SELECT phone,note FROM patient_keypersons WHERE patient_id=?", (patient,)):
        add_number(phone)
        add_note(note)
    for row in db.execute(
            "SELECT o.phone,o.fax,o.address,o.note,c.phone,c.note,p.note FROM patient_organizations p "
            "JOIN organizations o USING(organization_id) LEFT JOIN organization_contacts c USING(organization_id) "
            "WHERE p.patient_id=?", (patient,)):
        add_number(row[0])
        add_number(row[1])
        add_address(row[2])
        add_note(row[3])
        add_number(row[4])
        add_note(row[5])
        add_note(row[6])
    for row in db.execute(
            "SELECT f.postal_code,f.address,c.phone,c.note FROM patient_residencies r "
            "JOIN facilities f USING(facility_id) LEFT JOIN facility_contacts c USING(facility_id) "
            "WHERE r.patient_id=?", (patient,)):
        add_number(row[0])
        add_address(row[1])
        add_number(row[2])
        add_note(row[3])
    if table_exists(db, "pharmacy_cooperation_patient_profiles"):
        for row in db.execute(
                "SELECT shared_address,shared_contact,emergency_contact,primary_doctor_after_hours,"
                "nursing_contact,caremanager_contact,other_professions_contact,visit_caution "
                "FROM pharmacy_cooperation_patient_profiles WHERE patient_id=?", (patient,)):
            add_address(row[0])
            for value in row[1:]:
                add_note(value)
    return tokens, towns


def _check_text(db, patient, value):
    norm = unicodedata.normalize("NFKC", value)
    compact = _compact(norm)
    no_space = re.sub(r"\s+", "", norm)
    if _PRIVATE_TEXT.search(norm) or _PRIVATE_TEXT.search(no_space):
        raise ValueError("invalid_fields")
    for sentence in _SENTENCE.split(_NOT_ADDRESS.sub("・", norm)):
        if _ADDRESS.search(re.sub(r"\s+", "", sentence)) and re.search(_DIGIT, sentence):
            raise ValueError("invalid_fields")
    if any(char.isnumeric() for char in _CLINICAL.sub(" ", norm)):
        raise ValueError("invalid_fields")
    tokens, towns = _private_tokens(db, patient)
    if (any(token in compact for token in tokens)
            or any(re.search(re.escape(town) + _DIGIT, compact)
                   for town in towns)):
        raise ValueError("invalid_fields")


def prescription_allowed(db, patient, prescription):
    """A copied row inherits every ancestor's transfer restrictions, even after edits."""
    seen = set()
    while positive(prescription) and prescription not in seen:
        seen.add(prescription)
        row = db.execute("SELECT entry_method,copied_from FROM pharmacy_prescriptions "
                         "WHERE patient_id=? AND prescription_id=?", (patient, prescription)).fetchone()
        if row is None:
            return False
        method, prescription = row
        if method in ("manual", "read"):
            return prescription is None
        if method != "copy":
            return False
    return False


def read(db, patient, target, columns):
    """Only bundled collectors supply column identities. No caller-provided values or SQL."""
    result = {}
    for key, (table, column) in columns.items():
        if (table, column) == ("visit_memos", "body"):
            row = db.execute("SELECT body FROM visit_memos WHERE memo_id=? AND patient_id=?",
                             (target, patient)).fetchone()
        elif table == "pharmacy_visit_records" and column in ("guidance", "consultation", "points"):
            row = db.execute(f"SELECT {column} FROM pharmacy_visit_records WHERE record_id=? AND patient_id=? "
                             "AND status='confirmed'", (target, patient)).fetchone()
        elif (table, column) == ("pharmacy_prescriptions", "issued_on") and prescription_allowed(db, patient, target):
            row = db.execute("SELECT issued_on FROM pharmacy_prescriptions WHERE prescription_id=? AND patient_id=?",
                             (target, patient)).fetchone()
        else:
            raise ValueError("invalid_fields")
        if row is None:
            raise ValueError("not_found")
        result[key] = row[0] or ""
        if table != "pharmacy_prescriptions":
            _check_text(db, patient, result[key])
    return result


def memo(db, patient, target):
    return read(db, patient, target, {"memo": ("visit_memos", "body")})


def record_allowed(db, record):
    """会話の候補を一度でも欄に入れた記録や会話由来の聞き取り・編集由来を持つ記録は渡さない。"""
    import pharmacy_transcript_sources as transcript_sources

    if db.execute(
        "SELECT 1 FROM audit_events c,json_each(c.after_json,'$.inference_requests') used "
        "LEFT JOIN audit_events r ON r.event_id=used.value AND r.kind='inference.request' "
        "WHERE c.kind='visit_record.confirm' AND c.entity_id=? "
        "AND json_extract(r.after_json,'$.purpose') IS NOT 'pharmacy.visit_memo' LIMIT 1", (record,)).fetchone() is not None:
        return False
    return not transcript_sources.record_has_transcript_provenance(db, record)


def report(db, patient, target):
    if not record_allowed(db, target):
        raise ValueError("invalid_fields")
    from pharmacy_hearing_evidence import report_fields
    import pharmacy_transcript_sources as transcript_sources

    fields = read(db, patient, target, {k: ("pharmacy_visit_records", k) for k in ("guidance", "consultation", "points")})
    safe = report_fields(db, target, fields)
    checked = transcript_sources.filter_for_cloud_or_share(db, target, safe, destination="cloud_shorten")
    if not checked["allowed"] or checked["excluded_count"]:
        raise ValueError("invalid_fields")
    safe = checked["fields"]
    for field, value in safe.items():
        if value != fields[field]:
            _check_text(db, patient, value)
    return safe
