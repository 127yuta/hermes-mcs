"""訪問の報告書（pharmacy.visit_report）の宛先のセットをそろえる処理と、作成前の材料の読取り（#1416）。

確定した訪問記録1件から、宛先（主治医・ケアマネジャー）ごとの下書きを1回の呼出しでそろえ、生成する。
何度呼んでも同じ文書を使い、件数も版も増やさない。経路は pharmacy_api.py の visit-report-materials（読取り）と
visit-report.prepare（書込み）。
規則の正本は docs/specs/pharmacy-visit-report.md の「宛先のセット」。
"""
from datetime import date, timedelta

import homecare_document_context as context
import homecare_document_lifecycle as lifecycle
import homecare_document_pipeline as pipeline
import homecare_documents as documents
import homecare_links as links
import homecare_records as records
import homecare_store
import homecare_visits as visits
import pharmacy_coverages as coverages
import pharmacy_prep
import pharmacy_records_reports as records_reports
import pharmacy_visit_report as visit_report
from homecare_document_context import ContextRequest, Recipient
from homecare_store import Conflict

RELATIONS = ("physician", "caremanager")
# この版で作れない宛先。推測で主治医に置き換えず、材料の読取りで理由の符号を返す（所有者の決定 2026-12-24 の20-1）。
UNSUPPORTED = (("other_physician", "主治医と別の医師（緊急の訪問を求めた医師など）"), ("dentist", "歯科医師"))
UNSUPPORTED_CODE = "recipient_not_supported"
TRANSITION_INITIAL = "pharmacy.transition_initial"
# 生成の失敗として宛先ごとに返す例外。ほかの例外（台帳の待ち切れなど）はそのまま返す。
_GENERATION_REFUSALS = (ValueError,)


def _record_and_visit(db, record_id, allowed):
    """患者が一致する記録と訪問だけを読む。範囲外と不一致は同じ not_found にする。"""
    if type(record_id) is not int or record_id < 1:
        raise ValueError("not_found")
    row = db.execute(
        "SELECT r.record_id,r.patient_id,r.version AS record_version,r.status AS record_status,"
        "v.visit_id,v.version,v.visit_date,v.status,v.kind,v.staff_id,v.created_at "
        "FROM pharmacy_visit_records r JOIN visits v ON v.visit_id=r.visit_id AND v.patient_id=r.patient_id "
        "WHERE r.record_id=?", (record_id,)).fetchone()
    if row is None or not links.patient_in_scope(db, row["patient_id"], allowed):
        raise ValueError("not_found")
    record = {"record_id": row["record_id"], "patient_id": row["patient_id"],
              "version": row["record_version"], "status": row["record_status"]}
    return record, row


def _links(db, patient_id, today):
    """今日の時点で結びついている関係事業所（取り下げていない事業所だけ）。同じ関係は同じ時期に1件。"""
    return [dict(row) for row in db.execute(
        "SELECT p.relation,p.organization_id,o.name AS organization,p.contact_id,c.name AS contact "
        "FROM patient_organizations p JOIN organizations o ON o.organization_id=p.organization_id "
        "LEFT JOIN organization_contacts c ON c.contact_id=p.contact_id AND c.organization_id=p.organization_id "
        "WHERE p.patient_id=? AND o.active=1 AND (p.contact_id IS NULL OR c.contact_id IS NOT NULL) "
        "AND p.started_on<=? AND (p.ended_on IS NULL OR p.ended_on>=?) "
        "ORDER BY p.relation,p.link_id", (patient_id, today, today))]


def current_recipients(db, patient_id, today):
    """担当者なしも含め、報告書の宛先は現在の事業所・担当者・関係の組と一致させる。"""
    return {Recipient(link["organization_id"], link["contact_id"], link["relation"])
            for link in _links(db, patient_id, today) if link["relation"] in RELATIONS}


def initial_recipients(registry, visit_kind, coverage_kind):
    """初期に選ぶ宛先とその理由の符号。緊急の訪問と保険が未登録のときは選ばない。"""
    if visit_kind in registry.urgent_kinds:
        return (), "emergency_visit"
    if visit_kind == TRANSITION_INITIAL:
        return RELATIONS, "transition_initial"
    if coverage_kind is None:
        return (), "no_coverage"
    if coverage_kind == "care":
        return RELATIONS, "care_insurance"
    return ("physician",), "medical_insurance"


def _existing(db, record, visit_id, organization_id, relation, contact_id):
    """同じ訪問・事業所・関係の、取り下げていない文書を担当者で分ける。

    (今の担当者あての文書, 宛先を今の担当者に替えて使う前の担当あての下書き, 前の担当あての確定済み・訂正中の文書)。
    前の担当あての確定版は訂正も確定もできない（所有者の決定 20-2）ので、今の担当者あてに新しく作る。"""
    rows = db.execute(
        "SELECT d.document_id,d.recipient_contact_id,d.status,d.version,c.name AS contact FROM documents d "
        "LEFT JOIN organization_contacts c ON c.contact_id=d.recipient_contact_id "
        "AND c.organization_id=d.recipient_organization_id WHERE d.kind=? AND d.patient_id=? "
        "AND d.visit_id=? AND d.recipient_organization_id=? AND d.recipient_relation=? AND d.status<>'discarded' "
        "ORDER BY d.document_id DESC",
        (visit_report.KIND, record["patient_id"], visit_id, organization_id, relation)).fetchall()
    current = next((row for row in rows if row["recipient_contact_id"] == contact_id), None)
    others = [row for row in rows if row["recipient_contact_id"] != contact_id]
    draft = None if current is not None else next((row for row in others if row["status"] == "draft"), None)
    former = [{"document_id": row["document_id"], "status": row["status"], "contact": row["contact"] or ""}
              for row in others if row["status"] != "draft"]
    return current, draft, former


def _old_reports(db, record, relations):
    """同じ記録・同じ宛先の種類の、旧い様式の報告。患者が違えば作成も確認も止める。"""
    marks = ",".join("?" * len(relations))
    rows = db.execute(
        f"SELECT report_id,patient_id,recipient_kind,status FROM pharmacy_reports WHERE record_id=? AND recipient_kind IN ({marks}) "
        "ORDER BY report_id", (record["record_id"], *relations)).fetchall() if relations else []
    if any(row["patient_id"] != record["patient_id"] for row in rows):
        raise ValueError("not_found")
    return [{key: row[key] for key in ("report_id", "recipient_kind", "status")} for row in rows]


def _shown(db, registry, document_id, *, allowed, today):
    document = documents.get(db, registry, document_id, allowed=allowed, today=today)
    return {"document_id": document_id, "status": document["status"], "version": document["version"],
            "generated": document["generated"], "problems": document["problems"],
            "key_message": document["values"].get("key_message")}


def _prescription_rows(db, ids):
    """載る処方の行。処方ごとの照会を繰り返さず、見出しは束縛変数の上限（500）ごとの1読みで揃える（#1911）。

    日・施設・科・区分が同じ行は見た目で区別しにくいので、版と内訳数と、同じ組のほかの処方に無い薬の名前を
    添える。薬の名前は規格を含む記入のままで、詳細を開かなくても区別できる範囲に限る。"""
    if not ids:
        return []
    rows = []
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        rows.extend(dict(row) for row in db.execute(
            "SELECT prescription_id,issued_on,institution,department,prescription_kind,version "
            f"FROM pharmacy_prescriptions WHERE prescription_id IN ({','.join('?' * len(chunk))})",
            tuple(chunk)).fetchall())
    order = {prescription_id: index for index, prescription_id in enumerate(ids)}
    rows.sort(key=lambda row: order[row["prescription_id"]])
    groups = {}
    for row in rows:
        key = (row["issued_on"], row["institution"], row["department"], row["prescription_kind"])
        groups.setdefault(key, []).append(row)
    duplicates = [row for group in groups.values() if len(group) > 1 for row in group]
    if not duplicates:
        return rows
    dup_ids = [row["prescription_id"] for row in duplicates]
    names = {prescription_id: [] for prescription_id in dup_ids}
    for start in range(0, len(dup_ids), 500):
        chunk = dup_ids[start:start + 500]
        for line in db.execute(
                f"SELECT prescription_id,drug_name FROM pharmacy_prescription_lines "
                f"WHERE prescription_id IN ({','.join('?' * len(chunk))}) ORDER BY prescription_id,position",
                tuple(chunk)).fetchall():
            names[line["prescription_id"]].append(line["drug_name"])
    for group in groups.values():
        if len(group) <= 1:
            continue
        common = None
        for row in group:
            own = set(names[row["prescription_id"]])
            common = own if common is None else common & own
        for row in group:
            own = names[row["prescription_id"]]
            row["line_count"] = len(own)
            row["identity"] = sorted(set(own) - common)
    return rows


def _request(record, visit, recipient):
    return ContextRequest(record["patient_id"], visit_report.KIND, visit_report.SCHEMA.version,
                          visit_id=visit["visit_id"], recipient=recipient)


def _add_previews(db, registry, record, visit, candidates, *, actor, allowed, today):
    """宛先の引継ぎや旧様式の照合を要しない、新規の書面だけを組み立てる。"""
    try:
        records_reports.confirmed_record(db, record["record_id"], patient_id=record["patient_id"],
                                         expected_record_version=record["version"], expected_visit_version=visit["version"])
    except Conflict:
        return
    for entry in candidates:
        if entry["document"] or entry["former"] or entry["old_reports"]:
            continue
        recipient = Recipient(entry["organization_id"], entry["contact_id"], entry["relation"])
        try:
            paper = pipeline.preview(db, registry, _request(record, visit, recipient),
                                     actor=actor, allowed=allowed, today=today)
        except _GENERATION_REFUSALS:
            # 作成前に根拠や開示範囲を確かめられない宛先には、本文も途中の値も返さない。
            continue
        # 処方の確認案内は材料の欄にあり、紙面には載らない。
        paper["header"].get("drafter", {}).pop("confirmation_notice", None)
        entry["preview"] = paper


def materials(db, registry, record_id, *, allowed=None, today=None, preview_actor=None):
    """作成の前に見せる材料。宛先の候補と初期の選択・その理由、既にある文書と旧い様式の報告、作れない宛先、
    載る処方（外す候補）、今の訪問と保険、作成を止める理由と事業所の設定の不足。台帳には書かない。
    作成権限を確かめた職員が初稿を求めたときは、宛先の候補と本文を同じ時点の台帳から読む。"""
    if preview_actor is not None and not db.in_transaction:
        with homecare_store.read_snapshot(db):
            return materials(db, registry, record_id, allowed=allowed, today=today, preview_actor=preview_actor)
    record, visit = _record_and_visit(db, record_id, allowed)
    today = today or visits.site_today()
    coverage = coverages.on_day(db, record["patient_id"], visit["visit_date"])
    selected, reason = initial_recipients(registry, visit["kind"], coverage["kind"] if coverage else None)
    chosen = visit_report.visit_prescriptions(db, record["patient_id"], visit["visit_date"])
    prep = _prep_changes(db, record["patient_id"], chosen["previous_visit_on"], visit["visit_date"])
    office = documents.office(db)
    problem = visit_report.visit_problem(db, visit)
    blockers = [code for code, stops in (("not_confirmed", record["status"] != "confirmed"),
                                         (problem, problem is not None),
                                         ("office_profile_missing", not office["name"])) if stops]
    candidates, unsupported = [], [{"recipient": key, "label": label, "code": UNSUPPORTED_CODE}
                                   for key, label in UNSUPPORTED]
    for link in _links(db, record["patient_id"], today):
        if link["relation"] not in RELATIONS:
            unsupported.append({"recipient": link["relation"], "label": link["organization"], "code": UNSUPPORTED_CODE})
            continue
        current, draft, former = _existing(db, record, visit["visit_id"], link["organization_id"], link["relation"],
                                           link["contact_id"])
        held = current or draft
        document = _shown(db, registry, held["document_id"], allowed=allowed, today=today) if held else None
        blocked = False
        if draft is not None:
            binding = documents.row(db, draft["document_id"])["binding_json"]
            blocked = bool(documents.manual_references(binding))
            if blocked:
                # Do not preview a quotation selected for the former contact under the successor's name.
                document.update(remove_references_first=True, key_message=None)
            else:
                document["retarget"] = True
        # 前の担当あての確定版があるときは、初期には選ばない（選べば今の担当者あてに新しく作る）。
        candidates.append({**link, "contact": link["contact"] or "",
                           "selected": link["relation"] in selected and not former and not blocked, "former": former,
                           "document": document,
                           "old_reports": _old_reports(db, record, (link["relation"],))})
    if preview_actor is not None and not blockers:
        _add_previews(db, registry, record, visit, candidates, actor=preview_actor, allowed=allowed, today=today)
    chosen["items"] = _prescription_rows(db, chosen.pop("prescription_ids"))
    return {"record": record,
            "visit": {key: visit[key] for key in ("visit_id", "version", "visit_date", "status", "kind", "created_at")},
            "coverage": None if coverage is None else {
                key: coverage[key] for key in ("coverage_id", "kind", "care_level")},
            "selection_reason": reason, "recipients": candidates, "unsupported": unsupported,
            "prescriptions": chosen,
            "prep_changes": prep,
            "blockers": blockers, "office_missing": [key for key in ("name", "address", "phone", "fax") if not office[key]]}


PREP_CHANGES = 20


def _prep_changes(db, patient_id, previous, visit_date):
    """前の訪問の翌日からこの訪問日までに変えた調剤方法（日付・何を・理由）。画面で読むだけで、書面には入れない。
    前の訪問が無ければ、訪問日までの変更を新しい順に。"""
    start = None if previous is None else (date.fromisoformat(previous) + timedelta(days=1)).isoformat()
    found = pharmacy_prep.changes(db, patient_id, PREP_CHANGES, start=start, end=visit_date)
    return {"since": previous, "items": found["items"], "more": found["more"], "unreadable": found["unreadable"]}


def _clean_recipients(recipients):
    """同一の関係は1件。前任者の下書きを使うときは材料に表示した文書番号と版を受け取る。"""
    if not isinstance(recipients, list) or not recipients or len(recipients) > len(RELATIONS):
        raise records.InvalidFields(["recipients"])
    cleaned, transfers = [], {}
    for entry in recipients:
        if (not isinstance(entry, dict) or set(entry) - {"organization_id", "contact_id", "relation", "retarget"}
                or entry.get("relation") not in RELATIONS
                or type(entry.get("organization_id")) is not int or entry["organization_id"] < 1
                or entry.get("contact_id") is not None and (type(entry["contact_id"]) is not int or entry["contact_id"] < 1)):
            raise records.InvalidFields(["recipients"])
        recipient = Recipient(entry["organization_id"], entry.get("contact_id"), entry["relation"])
        cleaned.append(recipient)
        if "retarget" in entry:
            expected = entry["retarget"]
            if (not isinstance(expected, dict) or set(expected) != {"document_id", "version"}
                    or any(type(n) is not int or not 0 < n < 2**63 for n in expected.values())):
                raise records.InvalidFields(["recipients"])
            transfers[recipient] = expected
    if len({recipient.relation for recipient in cleaned}) != len(cleaned):
        raise records.InvalidFields(["recipients"])
    return cleaned, transfers


def _open_tx(db, registry, record_id, wanted, transfers, *, expected_record_version, expected_visit_version,
             expected_visit_created_at, seen_old_reports, key_message, actor, allowed, today):
    """1つの transaction で範囲・版・状態を確かめ、宛先ごとの文書を見つけるか開く。どれか1つでも合わなければ、
    1件も開かない。旧い様式の報告を見たと示されていなければ開かず、その報告を返す。

    key_message（空なら無し）は、ここで新しく開いた下書きにだけ人の保存として入れる。既にある文書は変えない。"""
    record, visit = _record_and_visit(db, record_id, allowed)
    if key_message and visit_report.PHARMACIST not in records.qualifications(db, actor):
        raise ValueError("not_qualified")
    for expected in (expected_record_version, expected_visit_version):
        if type(expected) is not int:
            raise Conflict("version_conflict")
    records_reports.confirmed_record(db, record_id, expected_record_version=expected_record_version,
                                     expected_visit_version=expected_visit_version,
                                     expected_visit_created_at=expected_visit_created_at)
    problem = visit_report.visit_problem(db, visit)
    if problem is not None:
        raise Conflict(problem)
    if not documents.office(db)["name"]:
        raise Conflict("office_profile_missing")
    # 既にある文書の宛先も含めて、全部の宛先を今の結びつきで確かめてから開く。1件でも合わなければ1件も開かない。
    requests = [_request(record, visit, recipient) for recipient in wanted]
    for request in requests:
        context.validate_request(db, registry.document_contract, request, actor=actor, allowed=allowed, today=today)
    # 宛先は、材料の読取りが見せる今の候補と、事業所・担当者・関係が完全に一致するものだけ。共通の基盤（上の検査。
    # 取り下げた事業所などはそこで断る）は担当者が未登録の結びつきに担当者つきの宛先を許すが、報告書では、担当者の
    # 無い結びつきに担当者を付けた宛先も、担当者のいる結びつきに担当者の無い宛先も断る（宛先違いの報告書を作らない）。
    current = current_recipients(db, record["patient_id"], today)
    if not current.issuperset(wanted):
        raise context.ContextError("unlinked_recipient")
    old = _old_reports(db, record, tuple(recipient.relation for recipient in wanted))
    if sorted(report["report_id"] for report in old) != sorted(seen_old_reports):
        return old, []
    opened = []
    for recipient, request in zip(wanted, requests):
        current, draft, _former_rows = _existing(db, record, visit["visit_id"], recipient.organization_id,
                                                 recipient.relation, recipient.contact_id)
        expected = transfers.get(recipient)
        if (draft is None) != (expected is None):
            raise Conflict("version_conflict")
        if current is not None:
            opened.append((recipient, current["document_id"], False))
        elif draft is not None:  # 前の担当あての下書きは、宛先を今の担当者に替えて使う
            if draft["document_id"] != expected["document_id"]:
                raise Conflict("version_conflict")
            lifecycle.retarget_draft_tx(db, registry, draft["document_id"], recipient.contact_id,
                                        expected_version=expected["version"], actor=actor, allowed=allowed, today=today)
            opened.append((recipient, draft["document_id"], False))
        else:
            made = documents.open_draft_tx(db, registry, request, actor=actor, allowed=allowed, today=today)
            if key_message:
                documents.save_draft_tx(db, registry, made["document_id"], {"key_message": key_message},
                                        expected_version=made["version"], actor=actor, allowed=allowed)
            opened.append((recipient, made["document_id"], True))
    return [], opened


def _versions_held(db, record_id, record_version, visit_version, visit_created_at):
    """記録と訪問の版、訪問の作成時刻が、呼出し側が見たままか。"""
    row = db.execute("SELECT r.version AS record_version,v.version AS visit_version,v.created_at FROM pharmacy_visit_records r "
                     "JOIN visits v ON v.visit_id=r.visit_id AND v.patient_id=r.patient_id WHERE r.record_id=?", (record_id,)).fetchone()
    return (row is not None and (row["record_version"], row["visit_version"]) == (record_version, visit_version)
            and records_reports.visit_creation_matches(row, visit_created_at))


def _code(problem):
    return getattr(problem, "code", None) or (str(problem.args[0]) if problem.args else type(problem).__name__)


def prepare(db, registry, record_id, *, expected_record_version, expected_visit_version, recipients, actor,
            expected_visit_created_at=records_reports.VISIT_TIME_UNSET, seen_old_reports=(), key_message="",
            allowed=None, now=None, today=None):
    """宛先のセットをそろえる。開く処理を1つの transaction で終えてから、宛先ごとに生成する。

    key_message は「一番伝えたいこと」の文で、今回新しく開いた下書きすべてに入る（前後の空白だけなら入れない）。
    文を渡せるのは薬剤師だけで、ほかの職員なら not_qualified で1件も開かない。

    生成するのは、状態が draft で、まだ生成していないか problems があるものだけ。確定済み・訂正中には触れない。
    宛先ごとに created・regenerated・kept・failed（符号つき）を返し、1件の失敗でほかを取り消さない。
    記録の変更で着手しなかった宛先には attempted=False を付ける。再試行は失敗・未着手の分だけが続く。生成は transaction の中では動かないので、呼出し側は transaction を
    開かずに呼ぶ。"""
    wanted, transfers = _clean_recipients(recipients)
    if not isinstance(seen_old_reports, (list, tuple)) or any(type(item) is not int for item in seen_old_reports):
        raise records.InvalidFields(["seen_old_reports"])
    if not isinstance(key_message, str) or len(key_message) > visit_report.KEY_MESSAGE_LIMIT:
        raise records.InvalidFields(["key_message"])
    today = today or visits.site_today()
    with homecare_store.transaction(db):
        old, opened = _open_tx(db, registry, record_id, wanted, transfers,
                               expected_record_version=expected_record_version,
                               expected_visit_version=expected_visit_version, expected_visit_created_at=expected_visit_created_at,
                               seen_old_reports=seen_old_reports,
                               key_message=key_message if key_message.strip() else "", actor=actor, allowed=allowed, today=today)
    results, stale = [], False

    def unchanged():
        return _versions_held(db, record_id, expected_record_version, expected_visit_version, expected_visit_created_at)

    def held(_session_id):
        # 生成の束縛を保存する取引の中で訪問の同一性と版を確かめる。
        if not unchanged():
            raise Conflict("version_conflict")

    for recipient, document_id, created in opened:
        entry = {"relation": recipient.relation, "organization_id": recipient.organization_id,
                 "document_id": document_id}
        document = documents.get(db, registry, document_id, allowed=allowed, today=today)
        if document["status"] != "draft" or (document["generated"] and not document["problems"]):
            results.append({**entry, "state": "kept", "status": document["status"]})
            continue
        # 生成の途中で記録か訪問が訂正されたら、残りを作らない（宛先ごとに違う版で作らない）。
        if stale or (results and not unchanged()):
            results.append({**entry, "state": "failed", "status": "draft", "code": "version_conflict", "attempted": False})
            continue
        try:
            job = pipeline.begin(db, registry, document_id, actor=actor, allowed=allowed, now=now, today=today,
                                 on_start=held)
            pipeline.complete(db, registry, job, actor=actor, allowed=allowed, suggest=False, now=now, today=today)
        except _GENERATION_REFUSALS as problem:
            stale = _code(problem) == "version_conflict"
            results.append({**entry, "state": "failed", "status": "draft", "code": _code(problem)})
            continue
        results.append({**entry, "state": "created" if created else "regenerated", "status": "draft"})
    # 最後に全部の宛先を1つの読取りで確かめる。記録か訪問の版が変わっていれば、作った分をすべて version_conflict に
    # する。作った後に問題が残る下書きは作れたと返さず、既にあった文書も残っている問題を problems で返す。
    with homecare_store.read_snapshot(db):
        moved = not unchanged()
        problems = {result["document_id"]: documents.get(db, registry, result["document_id"], allowed=allowed,
                                                         today=today)["problems"] for result in results}
    for result in results:
        found = problems[result["document_id"]]
        if result["state"] == "kept":
            result["problems"] = found
        elif result["state"] in ("created", "regenerated"):
            if moved:
                result.update(state="failed", code="version_conflict")
            elif found:
                result.update(state="failed", code=found[0])
    return {"record_id": record_id, "old_reports": old, "results": results}
