"""在宅文書の確定版の出力と、提供先へ渡した事実の記録（documents B04, #1106）。

出力は紙面へ出す前に記録を書き、確定版を返す。描画も送信もしない。提供の記録は追記だけで、誤りは打ち消しの行で直す。
どの操作も呼出し側の transaction の中で動く。規則の正本は docs/specs/homecare-document-lifecycle.md。
例外・監査・出力の記録には ID・版・digest・方法・日付だけを入れ、項目の値・氏名・備考は入れない。
"""
import json
import time

import homecare_document_review as review
import homecare_documents as documents
import homecare_links as links
import homecare_outputs as outputs
import homecare_records as records
import homecare_visits as visits
from homecare_document_context import ContextError
from homecare_document_contract import ContractError
from homecare_store import Conflict, audit
from mcs_util import positive

METHODS = {"hand": "手渡し", "fax": "FAX", "mail": "郵送", "electronic": "電磁的方法", "other": "その他"}
FIELDS = ("method", "provided_on", "note")
NOTE_LIMIT = 200
# 一度に出力できる確定版の数。1日の訪問ぶんを宛先ごとに束ねる（#1418）。
BUNDLE_LIMIT = 30
BUNDLE_FIELDS = ("id", "confirmed_version", "expected_version", "expected_digest")


# ---- 出力 ----

def output_tx(db, registry, document_id, confirmed_version, *, expected_version, expected_digest, actor, allowed=None,
              today=None, expected_check=None, checked=None, bundle=False):
    """確定版1件を紙面へ出す記録を書き、その確定版に output_id を足して返す。前の版も出力できる。"""
    row, _schema = documents.operable(db, registry, document_id, actor=actor, allowed=allowed)
    records.require_same_version(row, expected_version)
    found = documents.confirmed_row(db, row, confirmed_version)
    if found is None:
        raise ValueError("not_found")
    if bundle and (row["status"] != "confirmed" or confirmed_version != row["confirmed_version"]):
        raise Conflict("version_conflict")
    if found["digest"] != expected_digest:
        raise Conflict("version_conflict")
    schema = registry.document_contract.schema(row["kind"], found["schema_version"])
    items = documents.allowed_items(schema, documents.request_of(row).recipient)
    if any(item not in items for item in json.loads(found["values_json"])):
        raise ContractError("item_not_allowed")
    observations = []
    document = documents.version(db, registry, document_id, confirmed_version, allowed=allowed, today=today,
                                 observations=observations)
    result = review.inspect(db, registry, document, allowed=allowed, observations=observations, today=today)
    scope = {"document_id": document_id, "confirmed_version": confirmed_version, "patient_id": row["patient_id"],
             "kind": row["kind"], "digest": found["digest"], "check": review.receipt(result, expected_check, checked)}
    if len(json.dumps(scope, ensure_ascii=False, separators=(",", ":"))) > 1000:
        raise ValueError("invalid_fields")
    output_id = outputs.record_output(db, actor, "document", scope, "print", "document", 1)
    return {**document, "output_id": output_id}


def bundle_entries(entries):
    """一括の出力の要求を確かめる。各件に必須の4項目と任意の点検の digest だけを許し、回答は受け付けない。
    形の合わない要求は、1件ずつの経路と同じく bad_request で拒む（画面が件数と形を作るので、入力エラーにしない）。"""
    if (not isinstance(entries, list) or not 1 <= len(entries) <= BUNDLE_LIMIT
            or any(not isinstance(entry, dict) or set(entry) - {"expected_check"} != set(BUNDLE_FIELDS)
                   or ("expected_check" in entry and not isinstance(entry["expected_check"], str))
                   for entry in entries)):
        raise ValueError("bad_request")
    parsed = [{**entry, "id": records.record_id(entry["id"]),
               "confirmed_version": records.record_id(entry["confirmed_version"])} for entry in entries]
    if len({entry["id"] for entry in parsed}) != len(parsed):
        raise ValueError("bad_request")
    return parsed


def output_bundle_tx(db, registry, entries, *, actor, allowed=None, today=None):
    """bundle_entries で確かめた確定版の並びを、まとめて紙面へ出す記録を書く。1件でも拒めば例外で終わり、
    呼出し側の transaction ごと取り消される。1件ずつ呼ぶと、途中の失敗で印刷しない文書の記録だけが残るため、全件を1つの transaction で記録する。"""
    result = []
    for index, entry in enumerate(entries, 1):
        try:
            document = output_tx(db, registry, entry["id"], entry["confirmed_version"],
                                 expected_version=entry["expected_version"], expected_digest=entry["expected_digest"],
                                 expected_check=entry.get("expected_check"), actor=actor, allowed=allowed,
                                 today=today, bundle=True)
            result.append(document)
        except ValueError as error:
            # The route checks visibility of the whole bundle before entering this transaction.
            error.batch_index = index
            raise
    return result


# ---- 提供の記録 ----

# 提供と打ち消しはいずれも追記。提供日が変わらない訂正も、文書と確定版を絞った行数で照合する。
PROVISION_EVENTS = ("(SELECT COUNT(*) FROM document_provisions p "
                    "WHERE p.document_id={document} AND p.confirmed_version={edition}) AS provision_events")


def _clean(values):
    if not isinstance(values, dict) or records.unknown_fields(values, FIELDS):
        raise records.InvalidFields(["values"])
    bad = []
    method = values.get("method")
    if not isinstance(method, str) or method not in METHODS:
        bad.append("method")
    provided_on = records.past_date(values, bad, "provided_on", visits.site_today())
    note = records.text_field(values, bad, "note", NOTE_LIMIT)
    if bad:
        raise records.InvalidFields(bad)
    return method, provided_on, note


def _recipient(db, document, number):
    """宛先を検証できない版でも、提供した日や打ち消しの記録は残す。"""
    try:
        version = documents.confirmed_row(db, document, number)
    except ContextError as error:
        if error.code != "version_altered":
            raise
        return None
    return json.loads(version["header_json"]).get("recipient") if version else None


def _read(db, document, where="1", params=(), *, registry=None, allowed=None):
    """1通の提供の記録を古い順に返す。確定時の宛先と、種別が示す対象日との関係は版ごとに一度だけ照合する。"""
    shown, recipients, editions = [], {}, {}
    check = getattr(registry, "document_provision_checks", {}).get(document["kind"]) if registry is not None else None
    for row in db.execute(
            "SELECT p.*,EXISTS(SELECT 1 FROM document_provisions r WHERE r.reverses=p.provision_id) AS reversed "
            f"FROM document_provisions p WHERE p.document_id=? AND {where} ORDER BY p.provision_id",
            (document["document_id"], *params)):
        number = row["confirmed_version"]
        if number not in recipients:
            recipients[number] = _recipient(db, document, number)
        item = {**dict(row), "reversed": bool(row["reversed"]), "superseded": number < document["confirmed_version"],
                "recipient": recipients[number]}
        if check is not None:
            if number not in editions:
                try:
                    editions[number] = documents.version(db, registry, document["document_id"], number, allowed=allowed)
                except (ContextError, ValueError):
                    # 版を照合できない記録も履歴として返し、有効な提供の証拠にはしない。
                    editions[number] = None
            edition = editions[number]
            target = check.document_target_date(db, edition) if edition is not None else None
            item["provision_target_date"] = target
            item["provided_date_state"] = check.state(target, row["provided_on"])
        shown.append(item)
    return shown


def _insert(db, document, confirmed_version, method, provided_on, note, *, reverses, actor, registry=None,
            allowed=None):
    document_id = document["document_id"]
    provision_id = db.execute(
        "INSERT INTO document_provisions(document_id,confirmed_version,method,provided_on,note,reverses,actor,created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (document_id, confirmed_version, method, provided_on, note, reverses, actor, time.time())).lastrowid
    audit(db, actor, "document.provided", document_id, None,
          {"provision_id": provision_id, "confirmed_version": confirmed_version, "method": method, "on": provided_on,
           "reverses": reverses})
    return _read(db, document, "p.provision_id=?", (provision_id,), registry=registry, allowed=allowed)[0]


def provide_tx(db, registry, document_id, confirmed_version, values, *, expected_version, actor, allowed=None):
    """確定版を提供先へ渡した事実を1件残す。同じ記録の再送は足さずに、前の記録を返す。"""
    row, _schema = documents.operable(db, registry, document_id, actor=actor, allowed=allowed)
    records.require_same_version(row, expected_version)
    if row["recipient_organization_id"] is None:
        raise ContextError("recipient_required")
    edition = documents.version(db, registry, document_id, confirmed_version, allowed=allowed)
    method, provided_on, note = _clean(values)
    check = getattr(registry, "document_provision_checks", {}).get(row["kind"])
    if check is not None:
        check.validate_document(db, edition, provided_on)
    same = [held for held in _read(
        db, row, "p.confirmed_version=? AND p.method=? AND p.provided_on=? AND p.reverses IS NULL",
        (confirmed_version, method, provided_on), registry=registry, allowed=allowed) if not held["reversed"]]
    if same:
        if (same[0]["actor"], same[0]["note"]) != (actor, note):
            raise Conflict("already_provided")
        return same[0]
    review.require_shareable(registry, edition)
    return _insert(db, row, confirmed_version, method, provided_on, note, reverses=None, actor=actor,
                   registry=registry, allowed=allowed)


def reverse_provision_tx(db, registry, provision_id, *, actor, allowed=None):
    """誤った提供の記録を打ち消す行を足す。元の行は残る。打ち消しは1件につき1回で、打ち消しの行は打ち消せない。"""
    found = db.execute("SELECT document_id FROM document_provisions WHERE provision_id=?",
                       (provision_id,)).fetchone() if positive(provision_id) else None
    # 記録が無いときも、職員の確認を先にしてから not_found で拒む。
    row, _schema = documents.operable(db, registry, found["document_id"] if found else None, actor=actor, allowed=allowed)
    held = _read(db, row, "p.provision_id=?", (provision_id,), registry=registry, allowed=allowed)[0]
    records.require_reversible(db, "document_provisions", "provision_id", held)
    return _insert(db, row, held["confirmed_version"], held["method"], held["provided_on"],
                   f"記録 {provision_id} の打ち消し", reverses=provision_id, actor=actor,
                   registry=registry, allowed=allowed)


def provisions(db, document_id, *, allowed=None, registry=None):
    """文書の提供の記録の一覧（古い順）。打ち消した記録と打ち消しの行も含む。"""
    row = documents.row(db, document_id)
    links.require_patient_scope(db, row["patient_id"], allowed)
    return _read(db, row, registry=registry, allowed=allowed)


# 出力した版のうち最も新しいもの。旧版を後から出力しても、現行版の出力の記録は消えない。
# 呼出し側で閲覧範囲を絞った文書に、患者・種別・文書番号をそろえて結ぶ。
OUTPUT_VERSIONS = """
    SELECT json_extract(scope_json,'$.patient_id') AS patient_id,
           json_extract(scope_json,'$.kind') AS kind,
           json_extract(scope_json,'$.document_id') AS document_id,
           MAX(json_extract(scope_json,'$.confirmed_version')) AS output_version
    FROM output_events
    WHERE report='document' AND CASE WHEN json_valid(scope_json) THEN
        json_type(scope_json,'$.patient_id')='integer' AND json_type(scope_json,'$.document_id')='integer'
        AND json_type(scope_json,'$.confirmed_version')='integer' END
    GROUP BY 1,2,3
"""
