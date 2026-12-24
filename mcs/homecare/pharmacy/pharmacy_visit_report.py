"""訪問の報告書（pharmacy.visit_report）の様式と作り手（#1416・#1107）。

確定した訪問記録・その訪問の処方・保険の別から、医師あてとケアマネジャーあての報告書の値を規則だけで起こす。推論は使わない。
保存・生成・確定・訂正・提供の記録は文書基盤（homecare_documents・homecare_document_pipeline・
homecare_document_lifecycle）がそのまま行う。旧い様式の報告（pharmacy_reports）は読取りだけで扱う。
規則の正本は docs/specs/pharmacy-visit-report.md。
"""
import hashlib
import json
from dataclasses import dataclass, replace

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
from snapshot_access import table_exists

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


def _prescription_content(db, prescription_id):
    """書面に写す処方の内容（処方日・処方元・薬と用法・調剤の指示・取消し）。メモと服用期間の確定は入れない。"""
    row = db.execute("SELECT patient_id,issued_on,source_id,prescription_kind,voided_at FROM pharmacy_prescriptions "
                     "WHERE prescription_id=?",
                     (prescription_id,)).fetchone()
    if row is None:
        return None
    try:
        shown = copying.document_lines(prescriptions.prescription(db, prescription_id))
    except directions.UnreadableDirection:
        shown = [list(line) for line in db.execute(
            f"SELECT {','.join(prescriptions.LINE_FIELDS)} FROM pharmacy_prescription_lines WHERE prescription_id=? "
            "ORDER BY position", (prescription_id,))]
    # 処方元の付け替え・定期と臨時の別・取消しは、選ぶ処方と比べる前回の処方を変える。
    return row["patient_id"], row["issued_on"], [row["source_id"], row["prescription_kind"], row["voided_at"] is not None,
                                                 shown]


VISIT_DAY = ContentReader("pharmacy.visit_day", _visit_day)
PRESCRIPTION = ContentReader("pharmacy.prescription", _prescription_content)
VISIT_RECORD = EvidenceSource("pharmacy.visit_record", "pharmacy_visit_records", "record_id", "patient_id",
                              status="status")
COVERAGE = EvidenceSource("pharmacy.coverage", "pharmacy_patient_coverages", "coverage_id", "patient_id")

# 訪問記録の欄のうち、報告書へそのまま写すもの（書面の並び）。上限は記録の列の上限。
RECORD_ITEMS = ("consultation", "leftover", "leftover_adjustment", "adherence", "storage", "support",
                "condition_change", "adverse_event", "concurrent", "guidance", "contact_physician", "contact_team",
                "patient_specific", "interactions", "points")
_LIMITS = records_reports.TEXT_LIMITS


def _record_field(item):
    if item in records_reports.RECORD_CHOICES:
        return Field(item, "choice", choices=tuple(records_reports.RECORD_CHOICES[item].values()))
    limit = _LIMITS[item] + (len(NO_LEFTOVER) + 1 if item == "leftover" else 0)
    return Field(item, "multiline", required=item == "patient_specific", max_length=limit)


FIELDS = (Field("title", "text", max_length=100), Field("visit_date", "date"), Field("insurance", "text", max_length=100),
          _record_field("consultation"),
          Field("prescription_changes", "lines", required=False, max_length=PRESCRIPTION_LINE_LIMIT),
          Field("prescription_list", "lines", required=False, max_length=PRESCRIPTION_LINE_LIMIT),
          # 規則が選んだ処方が実際と合わないとき、薬剤師が処方の2項目を外す。未選択は載せる。
          Field("prescription_omitted", "boolean", required=False, generation="manual"),
          *(_record_field(item) for item in RECORD_ITEMS if item != "consultation"))
# ケアマネジャーあても医師あてと同じ内容にする（所有者の決定 2026-12-24）。宛先で違うのは、後で足す先頭の連絡の欄だけ。
PHYSICIAN_ITEMS = tuple(f.item for f in FIELDS)
CAREMANAGER_ITEMS = PHYSICIAN_ITEMS
LABELS = {"title": "題", "visit_date": "訪問日", "insurance": "保険の別", "consultation": "主訴・相談",
          "prescription_changes": "処方の変更", "prescription_list": "処方の内容", "prescription_omitted": "処方を載せない",
          "leftover": "残薬の状況", "adherence": "服用の状況", "storage": "保管の状況", "support": "服薬支援の措置",
          "condition_change": "体調の変化", "concurrent": "併用薬・併診", "guidance": "指導の内容",
          **{k: records_reports.LABELS[k] for k in (*records_reports.CONTACT_FIELDS, *records_reports.RECORD_CHOICES)},
          "patient_specific": "患者個別の確認結果", "interactions": "重複・相互作用の確認", "points": "今後の留意点"}

SCHEMA = Schema(KIND, 1, "rule", tuple(replace(f, label=LABELS[f.item]) for f in FIELDS),
                confirmation=Confirmation("pharmacy.pharmacist"), subjects=("encounter",),
                audiences={"physician": PHYSICIAN_ITEMS, "caremanager": CAREMANAGER_ITEMS})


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
    """処方の2項目の行。薬剤師が外したときは処方を読まず、根拠にも固定しない。

    値は collect の中で文字列にまでする（比べ方は承認済みの辞書を読むので、compose では作らない）。"""
    items = _allowed(reading, ("prescription_changes", "prescription_list"))
    if not items or ("prescription_omitted" in reading.items and reading.choice("prescription_omitted") is True):
        return {}
    # 選ぶ処方は訪問日で決まる。
    reading.pin(VISIT_DAY, reading.visit_id, items=items)
    chosen = visit_prescriptions(db, reading.patient_id, visit_date)
    if chosen["state"] == "none":
        return dict.fromkeys(items, ["処方の記録が見つかりません。"])
    changes, listed = [], []
    for prescription_id in chosen["prescription_ids"]:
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
            "coverage": None if coverage is None else {key: coverage[key] for key in ("kind", "care_level")}}


def _insurance(coverage):
    if coverage is None:
        return INSURANCE_UNKNOWN
    label = coverages.KINDS[coverage["kind"]]
    return f"{label}（{coverage['care_level']}）" if coverage["care_level"] else label


def compose(materials, items):
    """選択欄は未記入を含めて表示名に置き換え、自由記述の空欄は空のままにする。"""
    record = materials["record"]
    coverage = materials["coverage"]
    values = {"title": TITLES[None if coverage is None else coverage["kind"]], "visit_date": materials["visit_date"],
              "insurance": _insurance(coverage)}
    for item in RECORD_ITEMS:
        options = records_reports.RECORD_CHOICES.get(item)
        values[item] = options[record[item]] if options else record[item] or ""
    if record["leftover_none"]:
        values["leftover"] = "　".join(filter(None, (NO_LEFTOVER, values["leftover"])))
    values.update(materials["prescriptions"])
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


DRAFTER = Drafter(sources=(VISIT_DAY, VISIT_RECORD, COVERAGE, PRESCRIPTION), collect=collect, compose=compose,
                  header=header)


def report_rows(db, *, search=False):
    """統計・検索・出力の確認で共有する、訪問記録にひも付く新旧の報告（1通1行）の副問合せ。"""
    # 統計や一覧のために報告の本文を取り出さない。
    old_text = ",snapshot_json,provided_note" if search else ""
    old = f"""
        SELECT record_id,patient_id,report_id,NULL AS document_id,recipient_kind,recipient,
               NULL AS organization_id,NULL AS contact_id,status,provided_on,created_at,
               version,0 AS confirmed_version,NULL AS digest {old_text}
        FROM pharmacy_reports"""
    if not table_exists(db, "documents"):
        return f"({old})"
    # 確定版の本文は、患者の範囲を絞った後に文書基盤で digest を確かめてから読む。
    new_text = ",d.draft_json,''" if search else ""
    return f"""({old}
        UNION ALL
        SELECT r.record_id,d.patient_id,NULL,d.document_id,d.recipient_relation,
               CASE WHEN d.status='confirmed' AND json_valid(c.header_json) THEN
                 trim(json_extract(c.header_json,'$.recipient.organization') || ' ' ||
                      COALESCE(json_extract(c.header_json,'$.recipient.contact'),''))
               ELSE trim(o.name || ' ' || COALESCE(t.name,'')) END,
               d.recipient_organization_id,d.recipient_contact_id,d.status,
               (SELECT MIN(p.provided_on) FROM document_provisions p
                WHERE p.document_id=d.document_id AND p.confirmed_version=d.confirmed_version
                AND p.reverses IS NULL AND NOT EXISTS
                    (SELECT 1 FROM document_provisions a WHERE a.reverses=p.provision_id)),
               d.created_at,d.version,d.confirmed_version,c.digest {new_text}
        FROM documents d JOIN pharmacy_visit_records r ON r.visit_id=d.visit_id AND r.patient_id=d.patient_id
        LEFT JOIN document_versions c ON c.document_id=d.document_id AND c.confirmed_version=d.confirmed_version
        LEFT JOIN organizations o ON o.organization_id=d.recipient_organization_id
        LEFT JOIN organization_contacts t ON t.contact_id=d.recipient_contact_id AND t.organization_id=o.organization_id
        WHERE d.kind='{KIND}' AND d.status<>'discarded')"""
