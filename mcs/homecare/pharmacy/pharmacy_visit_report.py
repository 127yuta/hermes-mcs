"""訪問の報告書（pharmacy.visit_report）の様式と作り手（#1416・#1107）。

確定した訪問記録・その訪問の処方・保険の別から、医師あてとケアマネジャーあての報告書の値を規則だけで起こす。ケアマネジャーあてでは選択済みの原文を反映する。
保存・生成・確定・訂正・提供の記録は文書基盤（homecare_documents・homecare_document_pipeline・
homecare_document_lifecycle）がそのまま行う。旧い様式の報告（pharmacy_reports）は読取りだけで扱う。
規則の正本は docs/specs/pharmacy-visit-report.md。
"""
import hashlib
import json
from dataclasses import dataclass, replace

import homecare_records as records
import homecare_settings
import homecare_visits as visits
import pharmacy_copy as copying
import pharmacy_coverages as coverages
from pharmacy_hearing_evidence import HEARING, NO_LEFTOVER, report_fields, shareable
import pharmacy_instruction_diff as instruction_diff
import pharmacy_instruction_store as instruction_store
import pharmacy_paper_lifecycle as paper
import pharmacy_prescriptions as prescriptions
import pharmacy_records_reports as records_reports
import pharmacy_report_shorten as shorten
import pharmacy_settings
import pharmacy_sources as sources
from homecare_document_context import ContextError, EvidenceReader, EvidenceSource, Observation
from homecare_document_contract import Confirmation, Field, Schema
from homecare_document_pipeline import Drafter
from homecare_store import Conflict

KIND = "pharmacy.visit_report"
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
    covers_visit: bool = False

    def observe(self, db, row_id, *, allowed=None):
        found = self.read(db, row_id)
        if found is None:
            return None
        patient_id, day, content = found
        return Observation(patient_id, 1, _canonical_digest(content), day)


def _visit_day(db, visit_id):
    """訪問の日付・状態・訪問の種類・担当者。報告書は実施済みの訪問から作るので、状態が変わる（予定へ戻す・取り消す）と
    下書きは作り直しになり、確定版は「元の記録が変わった」と出る。

    種類は報告書の対象かどうかに、担当者は見出しの薬剤師の名前に関わる。この読み手は訪問の変化を引き受ける
    （covers_visit）ので、集金の記録など書面に関わらない保存で訪問の版が進んでも、作り直しにならない。"""
    row = db.execute("SELECT patient_id,visit_date,status,kind,staff_id FROM visits WHERE visit_id=?",
                     (visit_id,)).fetchone()
    if row is None:
        return None
    return row["patient_id"], row["visit_date"], [row["visit_date"], row["status"], row["kind"], row["staff_id"]]


# 書面に写す処方の行の列。服用期間（開始日・終了日）は書面に出さないので入れない。
_CONTENT_LINE_FIELDS = tuple(field for field in prescriptions.LINE_FIELDS if field not in ("started_on", "ended_on"))


def _include_paper_timings(db, contents):
    """旧形式の明細にない時点だけを、書面と同じ行の対応で根拠に加える。"""
    dosage_index = _CONTENT_LINE_FIELDS.index("dosage")

    def needs_origin(row):
        raw = row[dosage_index]
        dose = json.loads(raw) if raw else None
        return dose and dose.get("portions") and not dose.get("portion_codes")

    ids = [key for key, (_, _, content) in contents.items() if any(map(needs_origin, content["lines"]))]
    for key, origin in paper.load_paper_origins(db, ids).items():
        content = contents[key][2]
        # 同じ薬が複数行あるときの曖昧さも判定するため、照合には処方の全行を渡す。
        lines = [prescriptions._line(dict(zip(_CONTENT_LINE_FIELDS, row, strict=True)), for_review=True)
                 for row in content["lines"]]
        codes = paper.registered_codes({"lines": lines, "paper_origin": origin})
        additions = [[pos, slots] for pos, (line, slots) in enumerate(zip(lines, codes, strict=True), 1)
                     if not line.get("portion_codes") and any(slots)]
        if additions:
            content["paper_timings"] = additions


def prescription_contents(db, ids):
    """書面に関わる保存列と紙から補った時点を処方ごとにまとめる。メモや服用期間の確定は含めない。"""
    if not ids:
        return {}
    args = (json.dumps(sorted(ids)),)
    scope = "WHERE prescription_id IN (SELECT value FROM json_each(?))"
    result = {}
    inst_rows = []
    for row in db.execute("SELECT prescription_id,patient_id,issued_on,source_id,prescription_kind,voided_at,"
                          "institution,department,prescriber,version,instruction_version "
                          f"FROM pharmacy_prescriptions {scope}", args):
        head = [row["issued_on"], row["source_id"], row["prescription_kind"], row["voided_at"] is not None,
                row["institution"], row["department"], row["prescriber"]]
        result[row["prescription_id"]] = (row["patient_id"], row["issued_on"],
                                           {"head": head, "lines": [], "groups": [], "members": [], "mixes": []})
        if row["instruction_version"] is not None:
            inst_rows.append({"prescription_id": row["prescription_id"], "patient_id": row["patient_id"],
                              "version": row["version"], "instruction_version": row["instruction_version"]})
    if inst_rows:
        instruction_store.attach(db, "prescription", inst_rows)
        for row in inst_rows:
            if row.get("instructions"):
                result[row["prescription_id"]][2]["instructions"] = row["instructions"]
    for field, table, columns, order in (
            ("lines", "lines", ",".join(_CONTENT_LINE_FIELDS), "position"),
            ("groups", "prep_groups", "group_no,kind,label,timings,note", "group_no"),
            ("members", "prep_members", "group_no,position", "group_no,position"),
            ("mixes", "mixes", "mix_no,rp_no,ratio_text,note", "mix_no")):
        for row in db.execute(f"SELECT prescription_id,{columns} FROM pharmacy_prescription_{table} "
                              f"{scope} ORDER BY prescription_id,{order}", args):
            result[row[0]][2][field].append(list(row[1:]))
    _include_paper_timings(db, result)
    return result


def _prescription_content(db, prescription_id):
    return prescription_contents(db, [prescription_id]).get(prescription_id)


def _visit_purpose(db, visit_id):
    """訪問の目的・一言と、緊急の訪問の依頼の日と内容。"""
    row = db.execute("SELECT patient_id,visit_date,purposes,purpose_note,request_on,request_note FROM visits "
                     "WHERE visit_id=?", (visit_id,)).fetchone()
    if row is None:
        return None
    return row["patient_id"], row["visit_date"], [json.loads(row["purposes"]), row["purpose_note"], row["request_on"],
                                                  row["request_note"]]


VISIT_DAY = ContentReader("pharmacy.visit_day", _visit_day, covers_visit=True)
PRESCRIPTION = ContentReader("pharmacy.prescription", _prescription_content)
VISIT_PURPOSE = ContentReader("pharmacy.visit_purpose", _visit_purpose)
# 選び方の結果は _selection（下）が読む。後から処方や保険を登録した・取り消した・処方元を統合した・解除したときに変わる。
SELECTION = ContentReader("pharmacy.visit_report_selection", lambda db, visit_id: _selection(db, visit_id))
VISIT_RECORD = EvidenceSource("pharmacy.visit_record", "pharmacy_visit_records", "record_id", "patient_id",
                              status="status")
COVERAGE = EvidenceSource("pharmacy.coverage", "patient_coverages", "coverage_id", "patient_id")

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


KEY_MESSAGE_LIMIT = 1000
FIELDS = (Field("title", "text", max_length=100),
          # 薬剤師が訪問で得た情報のうち、いちばん伝えたいこと。本文の先頭に出す（所有者の指示 2026-12-24）。
          Field("key_message", "multiline", required=False, max_length=KEY_MESSAGE_LIMIT, generation="manual",
                qualification="pharmacy.pharmacist", paper="lead"),
          Field("visit_date", "date"), Field("insurance", "text", max_length=100),
          Field("purposes", "lines", max_length=100), Field("purpose_note", "text", required=False, max_length=100),
          Field("request_on", "date", required=False), Field("request_note", "multiline", required=False, max_length=200),
          _record_field("consultation"),
          Field("prescription_changes", "lines", required=False, max_length=PRESCRIPTION_LINE_LIMIT),
          Field("prescription_list", "lines", required=False, max_length=PRESCRIPTION_LINE_LIMIT),
          # 規則が選んだ処方のうち、薬剤師が書面から外す処方の番号。既定は何も外さない。
          Field("prescription_excluded", "lines", required=False, max_length=20, generation="manual",
                qualification="pharmacy.pharmacist", paper="none"),
          *(_record_field(item) for item in RECORD_ITEMS if item != "consultation"))
# ケアマネジャーあても医師あてと同じ内容にする（所有者の決定 2026-12-24）。宛先で違うのは、後で足す先頭の連絡の欄だけ。
PHYSICIAN_ITEMS = tuple(f.item for f in FIELDS)
CAREMANAGER_ITEMS = PHYSICIAN_ITEMS + tuple(shorten.EXCERPTS.values())
LABELS = {"title": "題", "key_message": "一番伝えたいこと",
          "visit_date": "訪問日", "insurance": "保険の別", "consultation": "主訴・相談",
          "prescription_changes": "処方の変更", "prescription_list": "処方の内容", "prescription_excluded": "載せない処方",
          "purposes": "訪問の目的", "purpose_note": "目的の補足", "request_on": "依頼の日", "request_note": "依頼の内容",
          "leftover": "残薬の状況", "adherence": "服用の状況", "storage": "保管の状況", "support": "服薬支援の措置",
          "condition_change": "体調の変化", "concurrent": "併用薬・併診", "guidance": "指導の内容",
          **{k: records_reports.LABELS[k] for k in (*records_reports.CONTACT_FIELDS, *records_reports.RECORD_CHOICES)},
          "patient_specific": "患者個別の確認結果", "interactions": "重複・相互作用の確認", "points": "今後の留意点"}

FIELDS += tuple(Field(item, "multiline", required=False, generation="llm_candidate", checks=shorten.EXCERPT_CHECKS,
                      max_length=_LIMITS[key], paper="none") for key, item in shorten.EXCERPTS.items())
LABELS.update({item: LABELS[key] + "（残す文）" for key, item in shorten.EXCERPTS.items()})
SCHEMA = Schema(KIND, 1, "rule", tuple(replace(f, label=LABELS[f.item]) for f in FIELDS),
                confirmation=Confirmation("pharmacy.pharmacist"), subjects=("encounter",),
                audiences={"physician": PHYSICIAN_ITEMS, "caremanager": CAREMANAGER_ITEMS})


def _allowed(reading, items):
    return tuple(item for item in items if item in reading.items)


PHARMACIST = "pharmacy.pharmacist"


def _report_kinds():
    """この報告書の対象の訪問の種類: 実施に薬剤師の資格が要る種類。配薬だけの訪問などは入らない。
    作り手は登録簿を受け取らないので、薬局モジュールの宣言から直接読む。"""
    import pharmacy_module
    return {kind for kind, codes in pharmacy_module.MODULE.done_requires.items() if PHARMACIST in codes}


def _is_pharmacist(db, staff_id):
    return staff_id is not None and PHARMACIST in records.qualifications(db, staff_id)


def visit_problem(db, visit):
    """訪問がこの報告書の対象でない理由の符号か None。visit は kind・status・staff_id を持つ行。

    対象でない種類は invalid_visit_kind、実施済みでなければ visit_not_done、訪問した職員の薬剤師の資格を
    確かめられなければ pharmacist_required（薬剤師の訪問の報告なので作らない）。"""
    if visit["kind"] not in _report_kinds():
        return "invalid_visit_kind"
    if visit["status"] != "done":
        return "visit_not_done"
    if not _is_pharmacist(db, visit["staff_id"]):
        return "pharmacist_required"
    return None


def _visit(db, reading):
    """報告する訪問。対象の種類で、実施済みで、薬剤師が訪問し、確定した訪問記録があること。"""
    if reading.visit_id is None:
        raise ContextError("unsupported_context", f"{KIND}: 訪問の文書")
    visit = db.execute("SELECT visit_id,visit_date,status,kind,staff_id FROM visits WHERE visit_id=?",
                       (reading.visit_id,)).fetchone()
    problem = visit_problem(db, visit)
    if problem is not None:
        raise Conflict(problem)
    record = db.execute("SELECT * FROM pharmacy_visit_records WHERE visit_id=? AND patient_id=?",
                        (reading.visit_id, reading.patient_id)).fetchone()
    if record is None or record["status"] != "confirmed":
        raise Conflict("not_confirmed")
    return visit, record


def visit_prescriptions(db, patient_id, visit_date):
    """その訪問の処方の選び方。取り消した処方は選ばない。

    前の訪問の日（この訪問日より前で、確定した訪問記録がある直近の実施済みの訪問日）より後で、この訪問日までに
    出た処方をすべて選ぶ（処方元が複数でも、臨時でも、区分が未入力でも）。それが無いか前の訪問が無ければ、
    訪問日までのいちばん新しい定期の処方を1件選ぶ（latest）。区分が未入力の処方は定期と決め込まない。
    state は since_previous・latest・none。"""
    previous, done = db.execute(
        "SELECT MAX(CASE WHEN r.status='confirmed' THEN v.visit_date END), MAX(v.visit_date) "
        f"FROM {visits.CARE_VISITS} v LEFT JOIN pharmacy_visit_records r ON r.visit_id=v.visit_id "
        "AND r.patient_id=v.patient_id WHERE v.patient_id=? AND v.status='done' AND v.visit_date<?",
        (patient_id, visit_date)).fetchone()
    sql = (f"SELECT prescription_id,issued_on FROM pharmacy_prescriptions WHERE patient_id=? "
           f"AND {prescriptions.EFFECTIVE} AND issued_on<=? ")
    rows = []
    if previous is not None:
        rows = db.execute(sql + "AND issued_on>? ORDER BY issued_on,prescription_id",
                          (patient_id, visit_date, previous)).fetchall()
    state = "since_previous"
    if not rows:
        rows = db.execute(sql + "AND prescription_kind='regular' ORDER BY issued_on DESC,prescription_id DESC LIMIT 1",
                          (patient_id, visit_date)).fetchall()
        state = "latest" if rows else "none"
    # 日が一致する場合は従来の選定根拠を維持する。配薬のみの実施も直前の実施日には含める。
    period = {"previous_visit_on": previous}
    if done != previous:
        period["previous_done_on"] = done
        period["visit_on"] = visit_date
        period["issued_on"] = {str(row[0]): row[1] for row in rows}
    return {"state": state, **period, "prescription_ids": [row[0] for row in rows]}


def _same_day_ids(db, rx):
    """同じ処方元（統合をたどる）・同じ処方日の、取り消していない定期の処方の番号。

    区分が未入力の処方は定期と決め込まないので入れない（比べる相手に選ばれたときは呼出元が区分を見て断る）。"""
    key = sources.key_of(db, rx)
    if key is None or rx["prescription_kind"] != "regular":
        return []
    return [row[0] for row in db.execute(
        "SELECT p.prescription_id FROM pharmacy_prescriptions p LEFT JOIN pharmacy_rx_sources s "
        "ON s.source_id=p.source_id WHERE p.patient_id=? AND p.voided_at IS NULL AND p.prescription_kind='regular' "
        "AND p.issued_on=? AND COALESCE(s.merged_into,p.source_id)=? ORDER BY p.prescription_id",
        (rx["patient_id"], rx["issued_on"], key))]


def _same_day_regulars(db, rx, skip=()):
    """同じ日の定期の処方の件数。薬剤師が外した処方（skip）は数えない。2件以上なら互いを比べてしまうので、
    違いを載せない。"""
    return len([prescription_id for prescription_id in _same_day_ids(db, rx) if prescription_id not in skip])


def _comparison_courses(db, prescription_ids):
    """処方ごとの統合をたどった処方元と比べる相手の候補、それぞれの同じ日の定期の処方。

    外せるのは選ばれた処方なので、比べる相手は選ばれていない最初の1件までを残す。
    処方ごとに照会を繰り返さず、対象患者の処方の見出しと処方元の統合をそれぞれ1回で読み、`_previous`・
    `_same_day_ids` と同じ選択規則（NULL の扱い・統合の1段目だけ・同じ並び）を読んだ値だけで計算する（#1911）。
    読み終わりまで台帳に書き込まないので、読んだ範囲は同じスナップショットのまま。"""
    picked, courses = set(prescription_ids), []
    if not prescription_ids:
        return courses
    patients = [row[0] for row in db.execute(
        "SELECT DISTINCT patient_id FROM pharmacy_prescriptions WHERE prescription_id IN "
        f"({','.join('?' * len(prescription_ids))})", tuple(prescription_ids)).fetchall()]
    rows = [dict(row) for patient_id in patients for row in db.execute(
        "SELECT prescription_id,patient_id,issued_on,source_id,prescription_kind,voided_at "
        "FROM pharmacy_prescriptions WHERE patient_id=? ORDER BY issued_on,prescription_id",
        (patient_id,)).fetchall()]
    by_id = {row["prescription_id"]: row for row in rows}
    merges = {row["source_id"]: row["merged_into"]
              for row in db.execute("SELECT source_id,merged_into FROM pharmacy_rx_sources").fetchall()}

    def key_of(rx):
        # sources.key_of と同じ、統合の1段目だけ。
        source_id = rx["source_id"]
        if source_id is None:
            return None
        return merges.get(source_id) or source_id

    def coalesce_key(rx):
        # _same_day_ids の COALESCE(merged_into, source_id) と同じ。統合表に無い処方元は自分自身。
        source_id = rx["source_id"]
        return merges.get(source_id) or source_id

    def same_day(rx):
        # `_same_day_ids` と同じ: 取り消していない定期で同じ日、処方元は COALESCE の一致。自分も数える。
        key = key_of(rx)
        if key is None or rx["prescription_kind"] != "regular":
            return []
        return sorted(row["prescription_id"] for row in rows
                      if row["patient_id"] == rx["patient_id"] and row["voided_at"] is None
                      and row["prescription_kind"] == "regular" and row["issued_on"] == rx["issued_on"]
                      and coalesce_key(row) == key)

    def partner(rx, skip):
        # copying.partner_id と同じ: 臨時・処方元なしは無し。比べる相手は source_id が key そのものか、
        # key に統合された処方元（`_previous` の照合と同じで、COALESCE の一致ではない）。
        if rx["prescription_kind"] == "temporary" or not rx["source_id"]:
            return None
        key = key_of(rx)
        if key is None:
            return None
        best = None
        for row in rows:
            if row["patient_id"] != rx["patient_id"] or row["voided_at"] is not None:
                continue
            kind, pid = row["prescription_kind"], row["prescription_id"]
            if kind is None or kind == "temporary" or pid == rx["prescription_id"] or pid in skip:
                continue
            if row["issued_on"] is None or (row["issued_on"], pid) >= (rx["issued_on"], rx["prescription_id"]):
                continue
            if row["source_id"] != key and merges.get(row["source_id"]) != key:
                continue
            if best is None or (row["issued_on"], pid) > best[0]:
                best = ((row["issued_on"], pid), pid)
        return None if best is None else best[1]

    for prescription_id in prescription_ids:
        rx, partners = by_id[prescription_id], []
        while len(partners) <= len(picked):
            found = partner(rx, partners)
            if found is None:
                break
            partners.append(found)
            if found not in picked:
                break
        courses.append([prescription_id, key_of(rx), same_day(rx),
                        [[found, same_day(by_id[found])] for found in partners]])
    return courses


def _selection(db, visit_id):
    """この訪問で選んだ処方と保険（選び方の結果）。(患者, 訪問日, 内容) か None。

    内容は、選び方（state・前の訪問の日・処方の番号）、比較の周辺（courses）、その日の保険。"""
    row = db.execute("SELECT patient_id,visit_date FROM visits WHERE visit_id=?", (visit_id,)).fetchone()
    if row is None:
        return None
    chosen = visit_prescriptions(db, row["patient_id"], row["visit_date"])
    ids = chosen.pop("prescription_ids")
    coverage = coverages.on_day(db, row["patient_id"], row["visit_date"])
    return row["patient_id"], row["visit_date"], {
        **chosen, "prescriptions": ids, "courses": _comparison_courses(db, ids),
        "coverage": None if coverage is None else coverage["coverage_id"]}


# 組（調剤の指示のグループ）にしていない、行ごとの印。今の違いの比べ方は印を見ないので、報告書の側で比べる。
_MARKS = (("one_pack", "一包化"), ("mixing", "混合"))


def _mark_changes(previous, rx):
    """同じ薬（薬剤コードと薬の名前が同じ行）の、一包化・混合の印の変更。

    1行ずつで対応するなら行の印を比べる。同じ薬が前回と今回で同じ数の2行以上なら、行の対応が1つに決まらないので
    印の付いた行の数で比べ、数が同じでも並びが違えば、どの行が変わったかを決められないと書く。行の数が違う薬は、
    今の違いの比べ方（行の追加・削除）に任せる。"""
    def keyed(lines):
        found = {}
        for line in lines:
            found.setdefault((line["drug_code"] or "", line["drug_name"]), []).append(line)
        return found

    before, out = keyed(previous["lines"]), []
    for key, rows in keyed(rx["lines"]).items():
        old = before.get(key, [])
        if len(old) != len(rows):
            continue
        for field, label in _MARKS:
            was, now = [bool(line.get(field)) for line in old], [bool(line.get(field)) for line in rows]
            if was == now:
                continue
            name = rows[0]["drug_name"]
            if len(rows) == 1:
                shown = ["なし", "あり"]
                out.append(f"{label}の印の変更 {name} {shown[was[0]]} → {shown[now[0]]}")
            elif sum(was) != sum(now):
                out.append(f"{label}の印の変更 {name}（{len(rows)}行のうち {sum(was)}行 → {sum(now)}行）")
            else:
                out.append(f"{label}の印 {name}: 同じ薬の行が{len(rows)}行あり、どの行の印が変わったかを決められません。")
    return out


NO_CHANGE = "前回から変わりはありません。"
UNKNOWN_KIND = "定期・臨時の区分が未入力のため、前回の処方とは比べていません。"


def _instruction_report_lines(previous, rx):
    """Project X15 complex instruction summaries and unconfirmed reasons with original prescription reference."""
    if not rx.get("instructions") and not (previous or {}).get("instructions"):
        return []
    report_summary = instruction_diff.summarize_prior_instructions(previous, rx)["report"]
    ref = f"処方#{rx['prescription_id']}（処方日 {rx['issued_on']}）"
    return [f"複雑指示 {ref}：{entry['summary']}" for entry in report_summary["items"]]


def _uncompared_prescription_changes(rx, reason):
    """比較できない処方の見出し・理由・複雑指示の行。"""
    return [f"処方日 {rx['issued_on']} の前回との違い", reason, *_instruction_report_lines(None, rx)]


def _prescription_lines(db, reading, prescription_id, items, skip=()):
    """選んだ処方1件の (前回との違いの行, 一覧の行, 内容を載せたか)。違いを載せるときは、比べた前回の処方も根拠に
    固定する。skip は薬剤師が外した処方で、比べる相手にも同じ日の件数にも入れない。"""
    rx = prescriptions.prescription(db, prescription_id, for_review=True)
    issued_on = rx["issued_on"]
    if problem := copying.comparison_problem(rx):
        if problem == "unreadable_targets":
            unreadable = [f"処方日 {issued_on} の処方は、指示の対象薬を特定できないため載せていません。原本を確認してください。"]
        else:
            unreadable = [f"処方日 {issued_on} の処方は、用法を読めない行があるため載せていません。"]
        return unreadable, unreadable, False
    listed = copying.document_lines(rx)
    if rx["prescription_kind"] == "":
        # 区分が未入力の処方は定期と決め込まない。一覧にも区分が未入力と分かる行を添える。
        return (_uncompared_prescription_changes(rx, UNKNOWN_KIND),
                [*listed[:1], "定期・臨時の区分は未入力です。", *listed[1:]], True)
    same_day = _same_day_regulars(db, rx, skip)
    if same_day > 1:
        reason = f"同じ処方元・同じ処方日の定期の処方が{same_day}件あるため、前回との違いは載せていません。"
        return _uncompared_prescription_changes(rx, reason), listed, True
    selection = copying.select_comparison(db, rx, skip=skip)
    changes = copying.diff_lines(rx, selection)
    if "prescription_changes" in items and (partner := copying.partner_reference(selection)):
        reading.pin(PRESCRIPTION, partner["prescription_id"], items=("prescription_changes",))
    previous = selection["previous"]
    if previous is None:
        inst_notes = _instruction_report_lines(None, rx)
        if inst_notes:
            changes = [text for text in changes if text != NO_CHANGE] + inst_notes
        return changes, listed, True
    before = f"比べる前回の処方（処方日 {previous['issued_on']}）"
    if previous["prescription_kind"] != "regular":
        reason = f"{before}の定期・臨時の区分が未入力のため、前回との違いは載せていません。"
        return _uncompared_prescription_changes(rx, reason), listed, True
    previous_same_day = _same_day_regulars(db, previous, skip)
    if previous_same_day > 1:
        reason = (f"{before}と同じ処方元・同じ処方日の定期の処方が{previous_same_day}件あるため、"
                  "どれと比べるかを決められず、前回との違いは載せていません。")
        return _uncompared_prescription_changes(rx, reason), listed, True
    marks = _mark_changes(previous, rx)
    inst_notes = _instruction_report_lines(previous, rx)
    if marks or inst_notes:
        changes = [text for text in changes if text != NO_CHANGE] + marks + inst_notes
    return changes, listed, True


def _nothing_found(chosen):
    """何を探して無かったのかを書く。臨時や区分が未入力の処方だけがあるときも、定期の処方が無いと分かるようにする。"""
    if chosen["previous_visit_on"] is None:
        return "前の訪問の確定した記録が無く、この訪問日までの定期の処方の記録も見つかりません。"
    return (f"前の訪問（{chosen['previous_visit_on']}）の後からこの訪問日までの処方と、この訪問日までの定期の処方の"
            "記録が見つかりません。")


def _prescriptions(db, reading, visit_date):
    """処方の2項目の行。薬剤師が外した処方は読まず、根拠にも固定しない。

    値は collect の中で文字列にまでする（比べ方は承認済みの辞書を読むので、compose では作らない）。"""
    items = _allowed(reading, ("prescription_changes", "prescription_list"))
    if not items:
        return {}
    excluded = (reading.choice("prescription_excluded") if "prescription_excluded" in reading.items else None) or []
    # 選ぶ処方は訪問日で決まり、選び方の結果は後から登録した処方や処方元の統合でも変わる。
    reading.pin(VISIT_DAY, reading.visit_id, items=items)
    reading.pin(SELECTION, reading.visit_id, items=items)
    chosen = visit_prescriptions(db, reading.patient_id, visit_date)
    if chosen["state"] == "none":
        return dict.fromkeys(items, [_nothing_found(chosen)])
    shown = [prescription_id for prescription_id in chosen["prescription_ids"] if str(prescription_id) not in excluded]
    if not shown:  # 処方が無かったとは読めない言い方にする
        return dict.fromkeys(items, ["処方は記載しません。"])
    # 外した処方は、ほかの処方の比べる相手にも同じ日の件数にも入れず、読まない。
    skip = tuple(prescription_id for prescription_id in chosen["prescription_ids"] if prescription_id not in shown)
    changes, listed, readable = [], [], False
    for prescription_id in shown:
        reading.pin(PRESCRIPTION, prescription_id, items=items)
        more_changes, more_listed, more_readable = _prescription_lines(db, reading, prescription_id, items, skip)
        changes.extend(more_changes)
        listed.extend(more_listed)
        readable = readable or more_readable
    if chosen["state"] == "latest" and readable:  # 用法を読めず載せられなかったときは「載せています」と書かない
        why = ("前の訪問の確定した記録が無い" if chosen["previous_visit_on"] is None
               else f"前の訪問（{chosen['previous_visit_on']}）の後に出た処方が無い")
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
    record = report_fields(db, record["record_id"], record)
    reading.pin(VISIT_DAY, visit["visit_id"], items=_allowed(reading, ("visit_date",)))
    reading.pin(VISIT_RECORD, record["record_id"], items=_allowed(reading, RECORD_ITEMS))
    coverage = coverages.on_day(db, reading.patient_id, visit["visit_date"])
    # 保険を後から登録した・替えたときも、選び方の結果が変わる。
    reading.pin(SELECTION, visit["visit_id"], items=_allowed(reading, ("title", "insurance")))
    if coverage is not None:
        reading.pin(COVERAGE, coverage["coverage_id"], items=_allowed(reading, ("title", "insurance")))
    return {"visit_date": visit["visit_date"],
            "candidate_target": record["record_id"], "excerpts": shorten.selections(reading, VISIT_RECORD, record),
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
    """選択欄は未記入を含めて表示名に置き換え、自由記述の空欄は空のままにする。"""
    record = materials["record"]
    coverage = materials["coverage"]
    values = {"title": TITLES[None if coverage is None else coverage["kind"]], "visit_date": materials["visit_date"],
              "insurance": _insurance(coverage)}
    for item in RECORD_ITEMS:
        options = records_reports.RECORD_CHOICES.get(item)
        values[item] = options[record[item]] if options else record[item] or ""
    values.update(materials["excerpts"])
    if record["leftover_none"]:
        values["leftover"] = "　".join(filter(None, (NO_LEFTOVER, values["leftover"])))
    values.update(materials["prescriptions"])
    values.update(materials["purpose"])
    return {item: value for item, value in values.items() if item in items}


def header(db, request):
    """書面の見出しに足す薬局の表示名: 訪問した薬剤師、訪問日に担当していたケアマネジャー、事業所の注記。"""
    visit = db.execute("SELECT v.visit_date,v.staff_id,s.name FROM visits v LEFT JOIN staff s ON s.staff_id=v.staff_id "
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
    # 薬剤師の名前は、訪問した職員が薬剤師の資格を持つときだけ載せる。
    pharmacist = (visit["name"] or "") if visit is not None and _is_pharmacist(db, visit["staff_id"]) else ""
    shown = {"pharmacist": pharmacist, "care_manager": care_manager,
             "footer_note": note.strip() if isinstance(note, str) else ""}
    if visit is not None:
        chosen = visit_prescriptions(db, request.patient_id, visit["visit_date"])
        if "previous_done_on" in chosen:
            shown["confirmation_notice"] = chosen
    return shown


def _can_share(db, session, values, *, generating):
    relation = session.recipient.relation if session.recipient else None
    return all(shareable(db, pin.row_id, session.patient_id, relation, values, generating=generating, source_version=pin.version)
               for pin in session.pins if pin.source == VISIT_RECORD.code)


DRAFTER = Drafter(sources=(VISIT_DAY, VISIT_RECORD, COVERAGE, PRESCRIPTION, VISIT_PURPOSE, SELECTION, HEARING), collect=collect,
                  compose=compose, header=header, candidates=shorten.candidates, candidate_purpose=shorten.CODE,
                  can_share=_can_share)


def report_rows(db, *, search=False):
    """統計・検索・出力の確認で共有する、訪問記録にひも付く新旧の報告（1通1行）の副問合せ。

    provided_on は有効な提供の証拠だけを示す。記録された日付そのものは recorded_provided_on に残し、
    対象訪問より前の日付と、確定時の対象日を復元できないものは provided_date_state で区別する。"""
    # 統計や一覧のために報告の本文を取り出さない。
    old_text = ",snapshot_json,provided_note" if search else ""
    old_inner_text = ",pharmacy_reports.snapshot_json,pharmacy_reports.provided_note" if search else ""

    def sql_day(expr):
        """SQLite で実在する年月日だけを元の文字列へ往復させる。date() は 2月30日を通すため使わない。"""
        return f"strftime('%Y-%m-%d',strftime('%s',{expr}),'unixepoch')"

    valid_raw_day = f"{sql_day('valid_provided_on')}=valid_provided_on"
    invalid_raw_day = f"{sql_day('raw_provided_on')} IS NULL OR {sql_day('raw_provided_on')}<>raw_provided_on"
    valid_evidence = ("COALESCE(valid_provided_on,'')<>'' AND " + valid_raw_day +
                      " AND provision_target_date IS NOT NULL AND valid_provided_on>=provision_target_date")
    target = """COALESCE(
        (SELECT json_extract(u.after_json,'$.visit_date') FROM audit_events u
         WHERE u.kind='visit.update' AND u.entity_id=report_record.visit_id AND u.event_id<report_confirm.event_id
         ORDER BY u.event_id DESC LIMIT 1),
        (SELECT json_extract(c.after_json,'$.visit_date') FROM audit_events c
         WHERE c.kind='visit.create' AND c.entity_id=report_record.visit_id AND c.event_id<report_confirm.event_id
         ORDER BY c.event_id DESC LIMIT 1))"""
    old = f"""
        SELECT record_id,patient_id,report_id,document_id,recipient_kind,recipient,organization_id,contact_id,status,
               raw_provided_on,raw_provided_on AS valid_provided_on,created_at,version,confirmed_version,digest{old_text},
               CASE WHEN provision_visit_matches=1 AND {sql_day('raw_target_date')}=raw_target_date THEN raw_target_date END
                 AS provision_target_date
        FROM (
          SELECT pharmacy_reports.record_id,pharmacy_reports.patient_id,pharmacy_reports.report_id,
                 NULL AS document_id,pharmacy_reports.recipient_kind,pharmacy_reports.recipient,
                 NULL AS organization_id,NULL AS contact_id,pharmacy_reports.status,
                 pharmacy_reports.provided_on AS raw_provided_on,pharmacy_reports.created_at,
                 pharmacy_reports.version,0 AS confirmed_version,NULL AS digest{old_inner_text},
                 {target} AS raw_target_date,
                 EXISTS(SELECT 1 FROM visits target_visit WHERE target_visit.visit_id=report_record.visit_id
                        AND target_visit.patient_id=pharmacy_reports.patient_id) AS provision_visit_matches
          FROM pharmacy_reports
          LEFT JOIN pharmacy_visit_records report_record
            ON report_record.record_id=pharmacy_reports.record_id AND report_record.patient_id=pharmacy_reports.patient_id
          LEFT JOIN (SELECT entity_id AS report_id,MIN(event_id) AS event_id FROM audit_events
                     WHERE kind='report.confirm' GROUP BY entity_id HAVING COUNT(*)=1) report_confirm
            ON report_confirm.report_id=pharmacy_reports.report_id
        )"""
    # 共通0059は下書きだけで、確定版と提供記録は0060で同時に加わる。
    # 移行済みの表が失われた場合は旧台帳とみなさず、読取りの失敗を伝える。
    tables = {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
        "('documents','document_versions','document_provisions','schema_migrations')")}
    documents = tables - {"schema_migrations"}
    search_columns = ",snapshot_json,provided_note" if search else ""
    if not documents or documents == {"documents"}:
        applied = "schema_migrations" in tables and db.execute(
            "SELECT 1 FROM schema_migrations WHERE module='core' AND number>=? LIMIT 1",
            (60 if documents else 59,)).fetchone()
        if not applied and not db.execute(
                "SELECT 1 FROM pragma_table_info('documents') WHERE name='correction_reason'").fetchone():
            union = old
            return f"""(
        SELECT record_id,patient_id,report_id,document_id,recipient_kind,recipient,organization_id,contact_id,status,
               CASE WHEN {valid_evidence} THEN valid_provided_on END AS provided_on,
               created_at,version,confirmed_version,digest{search_columns},
               raw_provided_on AS recorded_provided_on,provision_target_date,
               CASE WHEN COALESCE(raw_provided_on,'')='' THEN 'unrecorded'
                    WHEN {valid_evidence} THEN 'valid'
                    WHEN {invalid_raw_day} OR provision_target_date IS NULL THEN 'unknown'
                    WHEN raw_provided_on<provision_target_date THEN 'before_visit' ELSE 'valid' END AS provided_date_state
        FROM ({union}))"""
    # 確定版の本文は、患者の範囲を絞った後に文書基盤で digest を確かめてから読む。
    new_text = ",d.draft_json,''" if search else ""
    new_target = """CASE WHEN json_valid(c.values_json)
                     AND strftime('%Y-%m-%d',strftime('%s',json_extract(c.values_json,'$.visit_date')),'unixepoch')=
                         json_extract(c.values_json,'$.visit_date')
                     AND json_valid(c.binding_json)
                     AND json_array_length(json_extract(c.binding_json,'$.evidence.visit_date'))=1
                     AND json_extract(c.binding_json,'$.evidence.visit_date[0][0]')='pharmacy.visit_day'
                     AND json_extract(c.binding_json,'$.evidence.visit_date[0][1]')=d.visit_id
                     AND json_extract(c.binding_json,'$.session.visit_id')=d.visit_id
                     AND json_extract(c.binding_json,'$.session.patient_id')=d.patient_id
                     AND json_extract(c.binding_json,'$.session.kind')=d.kind
                     AND json_extract(c.binding_json,'$.session.version')=c.schema_version
                     AND json_extract(c.binding_json,'$.session.recipient.organization_id')=d.recipient_organization_id
                     AND json_extract(c.binding_json,'$.session.recipient.contact_id') IS d.recipient_contact_id
                     AND json_extract(c.binding_json,'$.session.recipient.relation')=d.recipient_relation
                     AND EXISTS(SELECT 1 FROM visits target_visit WHERE target_visit.visit_id=d.visit_id
                                AND target_visit.patient_id=d.patient_id)
                     THEN json_extract(c.values_json,'$.visit_date') END"""

    new = f"""
        SELECT r.record_id,d.patient_id,NULL,d.document_id,d.recipient_relation,
               CASE WHEN d.status='confirmed' AND json_valid(c.header_json) THEN
                 trim(json_extract(c.header_json,'$.recipient.organization') || ' ' ||
                      COALESCE(json_extract(c.header_json,'$.recipient.contact'),''))
               ELSE trim(o.name || ' ' || COALESCE(t.name,'')) END,
               d.recipient_organization_id,d.recipient_contact_id,d.status,
               (SELECT MIN(p.provided_on) FROM document_provisions p
                WHERE p.document_id=d.document_id AND p.confirmed_version=d.confirmed_version
                AND p.reverses IS NULL AND NOT EXISTS
                    (SELECT 1 FROM document_provisions a WHERE a.reverses=p.provision_id)) AS raw_provided_on,
               (SELECT MIN(p.provided_on) FROM document_provisions p
                WHERE p.document_id=d.document_id AND p.confirmed_version=d.confirmed_version
                AND p.reverses IS NULL AND NOT EXISTS
                    (SELECT 1 FROM document_provisions a WHERE a.reverses=p.provision_id)
                AND strftime('%Y-%m-%d',strftime('%s',p.provided_on),'unixepoch')=p.provided_on
                AND p.provided_on>=({new_target})) AS valid_provided_on,
               d.created_at,d.version,d.confirmed_version,c.digest{new_text},
               CASE WHEN json_valid(c.values_json)
                     AND strftime('%Y-%m-%d',strftime('%s',json_extract(c.values_json,'$.visit_date')),'unixepoch')=
                         json_extract(c.values_json,'$.visit_date')
                     AND json_valid(c.binding_json)
                     AND json_array_length(json_extract(c.binding_json,'$.evidence.visit_date'))=1
                     AND json_extract(c.binding_json,'$.evidence.visit_date[0][0]')='pharmacy.visit_day'
                     AND json_extract(c.binding_json,'$.evidence.visit_date[0][1]')=d.visit_id
                     AND json_extract(c.binding_json,'$.session.visit_id')=d.visit_id
                     AND json_extract(c.binding_json,'$.session.patient_id')=d.patient_id
                     AND json_extract(c.binding_json,'$.session.kind')=d.kind
                     AND json_extract(c.binding_json,'$.session.version')=c.schema_version
                     AND json_extract(c.binding_json,'$.session.recipient.organization_id')=d.recipient_organization_id
                     AND json_extract(c.binding_json,'$.session.recipient.contact_id') IS d.recipient_contact_id
                     AND json_extract(c.binding_json,'$.session.recipient.relation')=d.recipient_relation
                     AND EXISTS(SELECT 1 FROM visits target_visit WHERE target_visit.visit_id=d.visit_id
                                AND target_visit.patient_id=d.patient_id)
                     THEN json_extract(c.values_json,'$.visit_date') END AS provision_target_date
        FROM documents d JOIN pharmacy_visit_records r ON r.visit_id=d.visit_id AND r.patient_id=d.patient_id
        LEFT JOIN document_versions c ON c.document_id=d.document_id AND c.confirmed_version=d.confirmed_version
        LEFT JOIN organizations o ON o.organization_id=d.recipient_organization_id
        LEFT JOIN organization_contacts t ON t.contact_id=d.recipient_contact_id AND t.organization_id=o.organization_id
        WHERE d.kind='{KIND}' AND d.status<>'discarded'"""
    return f"""(
        SELECT record_id,patient_id,report_id,document_id,recipient_kind,recipient,organization_id,contact_id,status,
               CASE WHEN {valid_evidence} THEN valid_provided_on END AS provided_on,
               created_at,version,confirmed_version,digest{search_columns},
               raw_provided_on AS recorded_provided_on,provision_target_date,
               CASE WHEN COALESCE(raw_provided_on,'')='' THEN 'unrecorded'
                    WHEN {valid_evidence} THEN 'valid'
                    WHEN {invalid_raw_day} OR provision_target_date IS NULL THEN 'unknown'
                    WHEN raw_provided_on<provision_target_date THEN 'before_visit' ELSE 'valid' END AS provided_date_state
        FROM ({old}
        UNION ALL
        {new}))"""
