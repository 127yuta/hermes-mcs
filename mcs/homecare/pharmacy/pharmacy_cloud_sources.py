"""クラウド用の入力は台帳の許可した列からだけ読み直す。"""
import re
import unicodedata

from mcs_util import positive
from snapshot_access import table_exists

_DASH = r"[-‐‑‒–—―−ーｰ﹣]"
_SEP_CLASS = r"[\s\-‐‑‒–—―−ーｰ﹣()（）.・/、，,:：_]"
_SEPARATORS = re.compile(_SEP_CLASS + r"+")
# 年月日のほか「12/24 14:00」の形も、つながると電話番号の桁数になるので先に外す。
_DATE = re.compile(
    r"(?<!\d)(?:19|20)\d{2}[-/.](?:0?[1-9]|1[0-2])[-/.](?:0?[1-9]|[12]\d|3[01])(?![\d\-‐‑‒–—―−ーｰ﹣])"
    r"|(?<![\d/:])(?:(?:0?[1-9]|1[0-2])/(?:0?[1-9]|[12]\d|3[01])|(?:[01]?\d|2[0-3]):[0-5]\d)(?![\d/:])")
_DIGIT = r"[0-9〇零一二三四五六七八九十百千]"
_NUM = _DIGIT + "+"
# 「便通1日1回」「普通2〜3錠」のように、すぐ後ろが日数・回数・用量の単位なら番地ではない。
_NOT_COUNT = (r"(?!(?:" + _DASH + r"|[~〜])?" + _DIGIT + r"|[日月](?!曜)|本(?!人)|[かカヵヶケ]月"
              r"|回|錠|包|個|枚|時|分|週|年|歳|人|つ|割|倍|種|度|mg|ml|g|%)")
_ADDR_HEAD = r"(?:[都道府県市区町村郡字通]|通り|マンション|アパート|ハイツ|コーポ|メゾン|ビル|団地|レジデンス)"
_ADDR_WORD = r"(?:住所|番地|丁目|市|区|町|村|郡|通り|マンション|アパート|ハイツ|コーポ|メゾン|ビル|団地|レジデンス)"
_PRIVATE_TEXT = re.compile(
    "(?:"
    + r"\d{7,}"
    + r"|(?:\+?81|0)\d{1,4}" + _SEP_CLASS + r"\d{1,4}" + _SEP_CLASS + r"\d{3,4}"
    + r"|〒\s*\d{3}" + _DASH + r"?\d{4}"
    + r"|(?:[〇零一二三四五六七八九]" + _SEP_CLASS + r"*){7,}"
    + r"|" + _NUM + r"(?:丁目|番地|番(?=" + _DIGIT + r")|号|室|街区)"
    + r"|" + _NUM + r"[のノ之]" + _NUM
    + r"|(?<![\d])[1-9]\d*" + _DASH + r"[1-9]\d*" + _DASH + r"[1-9]\d*" + _NOT_COUNT
    + r"|" + _ADDR_HEAD + r"\s*" + _NUM + r"(?:" + _DASH + _NUM + r")*" + _NOT_COUNT
    + r"|(?<![\d])[1-9]\d*" + _DASH + r"[1-9]\d*" + _NOT_COUNT + r".{0,8}" + _ADDR_WORD
    + r"|" + _ADDR_WORD + r".{0,8}(?<![\d])[1-9]\d*" + _DASH + r"[1-9]\d*" + _NOT_COUNT
    + r"|電話|携帯|連絡先|連絡方法|住所|番地|丁目|メール|@"
    + r"|(?<![a-z])(?:tel|fax|pin)(?![a-z])"
    + r"|暗証|パスワード|鍵|カギ|かぎ|合鍵|解錠|施錠|キーボックス|入り方|入室|玄関|裏口|通用口|勝手口"
    + r"|呼び鈴|インターホン|チャイム|ピンポン|ポスト|郵便受け|管理人室|番号で開|開け方"
    + r"|(?:オート|スマート|ダイヤル|キー|ドア)ロック|(?<![ァ-ヴー])ロック(?![ァ-ヴー])"
    + ")",
    re.IGNORECASE,
)
_PRIVATE_COMPACT = re.compile(r"\d{7,}|(?:\+?81|0)\d{8,}|[〇零一二三四五六七八九]{7,}")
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
    no_date = _DATE.sub(" ", norm)
    no_space = re.sub(r"\s+", "", no_date)
    compact = _compact(norm)
    compact_no_date = _compact(no_date)
    if (_PRIVATE_TEXT.search(no_date) or _PRIVATE_TEXT.search(no_space)
            or _PRIVATE_COMPACT.search(compact_no_date)):
        raise ValueError("invalid_fields")
    tokens, towns = _private_tokens(db, patient)
    if (any(token in compact for token in tokens)
            or any(re.search(re.escape(town) + _DIGIT, compact_no_date)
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
    """会話の下書きを1つでも採用した記録は渡さない。確定時にまとめた依頼の用途で決め、用途の分からない依頼も断る。"""
    return db.execute(
        "SELECT 1 FROM audit_events c,json_each(c.after_json,'$.inference_requests') used "
        "LEFT JOIN audit_events r ON r.event_id=used.value AND r.kind='inference.request' "
        "WHERE c.kind='visit_record.confirm' AND c.entity_id=? "
        "AND json_extract(r.after_json,'$.purpose') IS NOT 'pharmacy.visit_memo' LIMIT 1", (record,)).fetchone() is None


def report(db, patient, target):
    if not record_allowed(db, target):
        raise ValueError("invalid_fields")
    return read(db, patient, target, {k: ("pharmacy_visit_records", k) for k in ("guidance", "consultation", "points")})
