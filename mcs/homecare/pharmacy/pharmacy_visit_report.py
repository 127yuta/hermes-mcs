"""訪問の報告書（pharmacy.visit_report）の様式と作り手（#1416・#1107）。

確定した訪問記録・その訪問の処方・保険の別から、医師あてとケアマネジャーあての報告書の値を規則だけで起こす。推論は使わない。
保存・生成・確定・訂正・提供の記録は文書基盤（homecare_documents・homecare_document_pipeline・
homecare_document_lifecycle）がそのまま行う。旧い様式の報告（pharmacy_reports）には触れない。
規則の正本は docs/specs/pharmacy-visit-report.md。
"""
import hashlib
import json
from dataclasses import dataclass

import homecare_settings
import pharmacy_copy as copying
import pharmacy_coverages as coverages
import pharmacy_directions as directions
import pharmacy_prescriptions as prescriptions
import pharmacy_records_reports as records_reports
import pharmacy_settings
import pharmacy_sources as sources
from homecare_document_context import ContextError, EvidenceReader, EvidenceSource, Observation
from homecare_document_contract import Confirmation, Field, Schema
from homecare_document_pipeline import Drafter
from homecare_store import Conflict

KIND = "pharmacy.visit_report"
NO_LEFTOVER = "残薬なし"
INSURANCE_UNKNOWN = "未登録"
TITLES = {"medical": "在宅患者訪問薬剤管理指導 報告書", "care": "居宅療養管理指導 報告書", None: "訪問の報告書"}
# 処方の1行の上限。調剤の指示の1グループは、60行の処方の薬の名前をすべて挙げ得る。
PRESCRIPTION_LINE_LIMIT = 12_000


def _canonical_digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                          .encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ContentReader(EvidenceReader):
    """書面に写す内容だけで変化を見る根拠の読み手。read(db, row_id) は (患者, 日付, 内容) か None を返す。

    版の番号は書面に関わらない保存（集金の記録や服用期間の確定）でも進むので、版は固定し、内容の digest を
    確認状態として比べる。内容は台帳に保存しない。"""
    code: str
    read: object

    def observe(self, db, row_id, *, allowed=None):
        found = self.read(db, row_id)
        if found is None:
            return None
        patient_id, day, content = found
        return Observation(patient_id, 1, _canonical_digest(content), day)


def _visit_day(db, visit_id):
    """訪問の日付と、取り消したかどうか。予定から実施済みへ変わっただけでは変わらない。"""
    row = db.execute("SELECT patient_id,visit_date,status FROM visits WHERE visit_id=?", (visit_id,)).fetchone()
    if row is None:
        return None
    return row["patient_id"], row["visit_date"], [row["visit_date"], row["status"] == "cancelled"]


# 書面に写す処方の行の列。服用期間（開始日・終了日）は書面に出さないので入れない。
_CONTENT_LINE_FIELDS = tuple(field for field in prescriptions.LINE_FIELDS if field not in ("started_on", "ended_on"))


def _prescription_content(db, prescription_id):
    """処方の保存されている列のうち、書面に関わるもの（処方日・処方元・定期と臨時の別・取消し・薬の行・調剤の指示）。

    画面や書面の組立ての文面は入れない。文面の書き換えで確定済みの報告が「変わった」にならないようにする。
    メモと服用期間の確定は入れない。"""
    row = db.execute("SELECT patient_id,issued_on,source_id,prescription_kind,voided_at,institution,department,"
                     "prescriber FROM pharmacy_prescriptions WHERE prescription_id=?", (prescription_id,)).fetchone()
    if row is None:
        return None

    def rows(sql):
        return [list(found) for found in db.execute(sql, (prescription_id,))]

    content = {
        "head": [row["issued_on"], row["source_id"], row["prescription_kind"], row["voided_at"] is not None,
                 row["institution"], row["department"], row["prescriber"]],
        "lines": rows(f"SELECT {','.join(_CONTENT_LINE_FIELDS)} FROM pharmacy_prescription_lines "
                      "WHERE prescription_id=? ORDER BY position"),
        "groups": rows("SELECT group_no,kind,label,timings,note FROM pharmacy_prescription_prep_groups "
                       "WHERE prescription_id=? ORDER BY group_no"),
        "members": rows("SELECT group_no,position FROM pharmacy_prescription_prep_members WHERE prescription_id=? "
                        "ORDER BY group_no,position"),
        "mixes": rows("SELECT mix_no,rp_no,ratio_text,note FROM pharmacy_prescription_mixes WHERE prescription_id=? "
                      "ORDER BY mix_no")}
    return row["patient_id"], row["issued_on"], content


def _visit_purpose(db, visit_id):
    """訪問の目的・一言と、緊急の訪問の依頼の日と内容。"""
    row = db.execute("SELECT patient_id,visit_date,purposes,purpose_note,request_on,request_note FROM visits "
                     "WHERE visit_id=?", (visit_id,)).fetchone()
    if row is None:
        return None
    return row["patient_id"], row["visit_date"], [json.loads(row["purposes"]), row["purpose_note"], row["request_on"],
                                                  row["request_note"]]


VISIT_DAY = ContentReader("pharmacy.visit_day", _visit_day)
PRESCRIPTION = ContentReader("pharmacy.prescription", _prescription_content)
VISIT_PURPOSE = ContentReader("pharmacy.visit_purpose", _visit_purpose)
VISIT_RECORD = EvidenceSource("pharmacy.visit_record", "pharmacy_visit_records", "record_id", "patient_id",
                              status="status")
COVERAGE = EvidenceSource("pharmacy.coverage", "pharmacy_patient_coverages", "coverage_id", "patient_id")

# 訪問記録の欄のうち、報告書へそのまま写すもの（書面の並び）。上限は記録の列の上限。
RECORD_ITEMS = ("consultation", "leftover", "adherence", "storage", "support", "condition_change", "concurrent",
                "guidance", "patient_specific", "interactions", "points")
_LIMITS = records_reports.TEXT_LIMITS


def _record_field(item):
    limit = _LIMITS[item] + (len(NO_LEFTOVER) + 1 if item == "leftover" else 0)
    return Field(item, "multiline", required=item == "patient_specific", max_length=limit)


FIELDS = (Field("title", "text", max_length=100), Field("visit_date", "date"), Field("insurance", "text", max_length=100),
          Field("purposes", "lines", max_length=100), Field("purpose_note", "text", required=False, max_length=100),
          Field("request_on", "date", required=False), Field("request_note", "multiline", required=False, max_length=200),
          _record_field("consultation"),
          Field("prescription_changes", "lines", required=False, max_length=PRESCRIPTION_LINE_LIMIT),
          Field("prescription_list", "lines", required=False, max_length=PRESCRIPTION_LINE_LIMIT),
          # 規則が選んだ処方のうち、薬剤師が書面から外す処方の番号。既定は何も外さない。
          Field("prescription_excluded", "lines", required=False, max_length=20, generation="manual"),
          *(_record_field(item) for item in RECORD_ITEMS if item != "consultation"))
# ケアマネジャーあても医師あてと同じ内容にする（所有者の決定 2026-12-24）。宛先で違うのは、後で足す先頭の連絡の欄だけ。
PHYSICIAN_ITEMS = tuple(f.item for f in FIELDS)
CAREMANAGER_ITEMS = PHYSICIAN_ITEMS
SCHEMA = Schema(KIND, 1, "rule", FIELDS, confirmation=Confirmation("pharmacy.pharmacist"), subjects=("encounter",),
                audiences={"physician": PHYSICIAN_ITEMS, "caremanager": CAREMANAGER_ITEMS})

LABELS = {"title": "題", "visit_date": "訪問日", "insurance": "保険の別", "consultation": "主訴・相談",
          "prescription_changes": "処方の変更", "prescription_list": "処方の内容", "prescription_excluded": "載せない処方",
          "purposes": "訪問の目的", "purpose_note": "目的の補足", "request_on": "依頼の日", "request_note": "依頼の内容",
          "leftover": "残薬の状況", "adherence": "服用の状況", "storage": "保管の状況", "support": "服薬支援の措置",
          "condition_change": "体調の変化", "concurrent": "併用薬・併診", "guidance": "指導の内容",
          "patient_specific": "患者個別の確認結果", "interactions": "重複・相互作用の確認", "points": "今後の留意点"}


def _allowed(reading, items):
    return tuple(item for item in items if item in reading.items)


def _visit(db, reading):
    """報告する訪問。実施済みで、確定した訪問記録があること。"""
    if reading.visit_id is None:
        raise ContextError("unsupported_context", f"{KIND}: 訪問の文書")
    visit = db.execute("SELECT visit_id,visit_date,status FROM visits WHERE visit_id=?", (reading.visit_id,)).fetchone()
    if visit["status"] != "done":
        raise Conflict("visit_not_done")
    record = db.execute("SELECT * FROM pharmacy_visit_records WHERE visit_id=? AND patient_id=?",
                        (reading.visit_id, reading.patient_id)).fetchone()
    if record is None or record["status"] != "confirmed":
        raise Conflict("not_confirmed")
    return visit, record


def visit_prescriptions(db, patient_id, visit_date):
    """その訪問の処方の選び方。取り消した処方は選ばない。

    前の訪問の日（この訪問日より前で、確定した訪問記録がある直近の実施済みの訪問日）より後で、この訪問日までに
    出た処方をすべて選ぶ（処方元が複数でも、臨時でも）。それが無いか前の訪問が無ければ、訪問日までのいちばん新しい
    定期の処方を1件選ぶ（latest）。state は since_previous・latest・none。"""
    previous = db.execute(
        "SELECT MAX(v.visit_date) FROM visits v JOIN pharmacy_visit_records r ON r.visit_id=v.visit_id "
        "AND r.patient_id=v.patient_id WHERE v.patient_id=? AND v.status='done' AND r.status='confirmed' "
        "AND v.visit_date<?", (patient_id, visit_date)).fetchone()[0]
    if previous is not None:
        ids = [row[0] for row in db.execute(
            f"SELECT prescription_id FROM pharmacy_prescriptions WHERE patient_id=? AND {prescriptions.EFFECTIVE} "
            "AND issued_on>? AND issued_on<=? ORDER BY issued_on,prescription_id", (patient_id, previous, visit_date))]
        if ids:
            return {"state": "since_previous", "previous_visit_on": previous, "prescription_ids": ids}
    latest = db.execute(
        f"SELECT prescription_id FROM pharmacy_prescriptions WHERE patient_id=? AND {prescriptions.EFFECTIVE} "
        "AND prescription_kind<>'temporary' AND issued_on<=? ORDER BY issued_on DESC,prescription_id DESC LIMIT 1",
        (patient_id, visit_date)).fetchone()
    return {"state": "none" if latest is None else "latest", "previous_visit_on": previous,
            "prescription_ids": [] if latest is None else [latest[0]]}


def _same_day_regulars(db, rx):
    """同じ処方元（統合をたどる）・同じ処方日の、取り消していない定期の処方の数。2件以上なら互いを比べてしまう。"""
    key = sources.key_of(db, rx)
    if key is None or rx["prescription_kind"] == "temporary":
        return 0
    return db.execute(
        "SELECT COUNT(*) FROM pharmacy_prescriptions p LEFT JOIN pharmacy_rx_sources s ON s.source_id=p.source_id "
        "WHERE p.patient_id=? AND p.voided_at IS NULL AND p.prescription_kind<>'temporary' AND p.issued_on=? "
        "AND COALESCE(s.merged_into,p.source_id)=?", (rx["patient_id"], rx["issued_on"], key)).fetchone()[0]


def _prescription_lines(db, reading, prescription_id, items):
    """選んだ処方1件の (前回との違いの行, 一覧の行)。違いを載せるときは、比べた前回の処方も根拠に固定する。"""
    issued_on = db.execute("SELECT issued_on FROM pharmacy_prescriptions WHERE prescription_id=?",
                           (prescription_id,)).fetchone()["issued_on"]
    try:
        rx = prescriptions.prescription(db, prescription_id)
    except directions.UnreadableDirection:
        unreadable = [f"処方日 {issued_on} の処方は、用法を読めない行があるため載せていません。"]
        return unreadable, unreadable
    listed = copying.document_lines(rx)
    head = f"処方日 {issued_on} の前回との違い"
    same_day = _same_day_regulars(db, rx)
    if same_day > 1:
        return [head, f"同じ処方元・同じ処方日の定期の処方が{same_day}件あるため、前回との違いは載せていません。"], listed
    try:
        selection = copying.select_comparison(db, rx)
        changes = copying.diff_lines(rx, selection)
    except directions.UnreadableDirection:
        return [head, "比べる前回の処方に用法を読めない行があるため、前回との違いは載せていません。"], listed
    if selection["previous"] is not None and "prescription_changes" in items:
        reading.pin(PRESCRIPTION, selection["previous"]["prescription_id"], items=("prescription_changes",))
    return changes, listed


def _prescriptions(db, reading, visit_date):
    """処方の2項目の行。薬剤師が外した処方は読まず、根拠にも固定しない。

    値は collect の中で文字列にまでする（比べ方は承認済みの辞書を読むので、compose では作らない）。"""
    items = _allowed(reading, ("prescription_changes", "prescription_list"))
    if not items:
        return {}
    excluded = (reading.choice("prescription_excluded") if "prescription_excluded" in reading.items else None) or []
    # 選ぶ処方は訪問日で決まる。
    reading.pin(VISIT_DAY, reading.visit_id, items=items)
    chosen = visit_prescriptions(db, reading.patient_id, visit_date)
    if chosen["state"] == "none":
        return dict.fromkeys(items, ["処方の記録が見つかりません。"])
    shown = [prescription_id for prescription_id in chosen["prescription_ids"] if str(prescription_id) not in excluded]
    if not shown:  # 処方が無かったとは読めない言い方にする
        return dict.fromkeys(items, ["処方は記載しません。"])
    changes, listed = [], []
    for prescription_id in shown:
        reading.pin(PRESCRIPTION, prescription_id, items=items)
        more_changes, more_listed = _prescription_lines(db, reading, prescription_id, items)
        changes.extend(more_changes)
        listed.extend(more_listed)
    if chosen["state"] == "latest":
        why = "前の訪問の記録が無い" if chosen["previous_visit_on"] is None else "前の訪問の後に出た処方が無い"
        day = db.execute("SELECT issued_on FROM pharmacy_prescriptions WHERE prescription_id=?",
                         (chosen["prescription_ids"][0],)).fetchone()["issued_on"]
        lead = f"{why}ため、この訪問日までのいちばん新しい定期の処方（処方日 {day}）を載せています。"
        changes, listed = [lead, *changes], [lead, *listed]
    values = {"prescription_changes": changes, "prescription_list": listed}
    return {item: values[item] for item in items}


PURPOSE_ITEMS = ("purposes", "purpose_note", "request_on", "request_note")
NO_PURPOSE = "未記入"


def _purpose_labels():
    """目的の符号の表示名（core と薬局が宣言したもの）。作り手は登録簿を受け取らないので、宣言から直接読む。"""
    import homecare_modules
    import pharmacy_module
    return {**homecare_modules.CORE.visit_purposes, **pharmacy_module.MODULE.visit_purposes}


def _purpose(db, reading, visit_id):
    """訪問の目的（先頭が主な目的、空なら「未記入」）と一言、緊急の訪問の依頼の日と内容（あるときだけ）。"""
    items = _allowed(reading, PURPOSE_ITEMS)
    if not items:
        return {}
    reading.pin(VISIT_PURPOSE, visit_id, items=items)
    _patient, _day, (codes, note, request_on, request_note) = _visit_purpose(db, visit_id)
    labels = _purpose_labels()
    return {"purposes": [labels.get(code, code) for code in codes] or [NO_PURPOSE], "purpose_note": note,
            "request_on": request_on or "", "request_note": request_note}


def collect(db, reading):
    """訪問・確定した訪問記録・その訪問の処方・その日の保険の別を読み、項目ごとの根拠として固定する。"""
    visit, record = _visit(db, reading)
    reading.pin(VISIT_DAY, visit["visit_id"], items=_allowed(reading, ("visit_date",)))
    reading.pin(VISIT_RECORD, record["record_id"], items=_allowed(reading, RECORD_ITEMS))
    coverage = coverages.on_day(db, reading.patient_id, visit["visit_date"])
    if coverage is not None:
        reading.pin(COVERAGE, coverage["coverage_id"], items=_allowed(reading, ("title", "insurance")))
    return {"visit_date": visit["visit_date"],
            "record": {item: record[item] for item in (*RECORD_ITEMS, "leftover_none")},
            "prescriptions": _prescriptions(db, reading, visit["visit_date"]),
            "purpose": _purpose(db, reading, visit["visit_id"]),
            "coverage": None if coverage is None else {key: coverage[key] for key in ("kind", "care_level")}}


def _insurance(coverage):
    if coverage is None:
        return INSURANCE_UNKNOWN
    label = coverages.KINDS[coverage["kind"]]
    return f"{label}（{coverage['care_level']}）" if coverage["care_level"] else label


def compose(materials, items):
    """rule の値。未記入の欄は値を返さず、書面では空として扱う（「なし」とは書かない）。"""
    record = materials["record"]
    coverage = materials["coverage"]
    values = {"title": TITLES[None if coverage is None else coverage["kind"]], "visit_date": materials["visit_date"],
              "insurance": _insurance(coverage)}
    for item in RECORD_ITEMS:
        values[item] = record[item] or ""
    if record["leftover_none"]:
        values["leftover"] = "　".join(filter(None, (NO_LEFTOVER, values["leftover"])))
    values.update(materials["prescriptions"])
    values.update(materials["purpose"])
    return {item: value for item, value in values.items() if item in items}


def header(db, request):
    """書面の見出しに足す薬局の表示名: 訪問した薬剤師、訪問日に担当していたケアマネジャー、事業所の注記。"""
    visit = db.execute("SELECT v.visit_date,s.name FROM visits v LEFT JOIN staff s ON s.staff_id=v.staff_id "
                       "WHERE v.visit_id=?", (request.visit_id,)).fetchone() if request.visit_id else None
    care_manager = None
    if visit is not None:
        found = db.execute(
            "SELECT o.name AS organization,c.name AS contact FROM patient_organizations p "
            "JOIN organizations o ON o.organization_id=p.organization_id "
            "LEFT JOIN organization_contacts c ON c.contact_id=p.contact_id "
            "WHERE p.patient_id=? AND p.relation='caremanager' AND p.started_on<=? "
            "AND (p.ended_on IS NULL OR p.ended_on>=?) ORDER BY p.started_on DESC,p.link_id DESC LIMIT 1",
            (request.patient_id, visit["visit_date"], visit["visit_date"])).fetchone()
        if found is not None:
            care_manager = {"organization": found["organization"], "contact": found["contact"] or ""}
    note = homecare_settings.stored_value(db, pharmacy_settings.SETTINGS, "pharmacy.report.footer_note")
    return {"pharmacist": (visit["name"] or "") if visit is not None else "", "care_manager": care_manager,
            "footer_note": note.strip() if isinstance(note, str) else ""}


DRAFTER = Drafter(sources=(VISIT_DAY, VISIT_RECORD, COVERAGE, PRESCRIPTION, VISIT_PURPOSE), collect=collect,
                  compose=compose, header=header)
