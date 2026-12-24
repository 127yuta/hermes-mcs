"""在宅文書の確定版の出力と、提供先へ渡した事実の記録（documents B04, #1106）。

出力は紙面へ出す前に記録を書き、確定版を返す。描画も送信もしない。提供の記録は追記だけで、誤りは打ち消しの行で直す。
どの操作も呼出し側の transaction の中で動く。規則の正本は docs/specs/homecare-document-lifecycle.md。
例外・監査・出力の記録には ID・版・digest・方法・日付だけを入れ、項目の値・氏名・備考は入れない。
"""
import json
import time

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
              today=None):
    """確定版1件を紙面へ出す記録を書き、その確定版に output_id を足して返す。前の版も出力できる。"""
    row, schema = documents.operable(db, registry, document_id, actor=actor, allowed=allowed)
    records.require_same_version(row, expected_version)
    found = documents.confirmed_row(db, row, confirmed_version)
    if found is None:
        raise ValueError("not_found")
    if found["digest"] != expected_digest:
        raise Conflict("version_conflict")
    items = documents.allowed_items(schema, documents.request_of(row).recipient)
    if any(item not in items for item in json.loads(found["values_json"])):
        raise ContractError("item_not_allowed")
    output_id = outputs.record_output(
        db, actor, "document", {"document_id": document_id, "confirmed_version": confirmed_version,
                                "patient_id": row["patient_id"], "kind": row["kind"], "digest": found["digest"]},
        "print", "document", 1)
    return {**documents.version(db, registry, document_id, confirmed_version, allowed=allowed, today=today),
            "output_id": output_id}


def bundle_entries(entries):
    """一括の出力の要求を確かめる。1〜30件の並びで、各件が4つの値をちょうど持ち、文書の重複が無いこと。
    形の合わない要求は、1件ずつの経路と同じく bad_request で拒む（画面が件数と形を作るので、入力エラーにしない）。"""
    if (not isinstance(entries, list) or not 1 <= len(entries) <= BUNDLE_LIMIT
            or any(not isinstance(entry, dict) or set(entry) != set(BUNDLE_FIELDS) for entry in entries)):
        raise ValueError("bad_request")
    parsed = [{**entry, "id": records.record_id(entry["id"]),
               "confirmed_version": records.record_id(entry["confirmed_version"])} for entry in entries]
    if len({entry["id"] for entry in parsed}) != len(parsed):
        raise ValueError("bad_request")
    return parsed


def output_bundle_tx(db, registry, entries, *, actor, allowed=None, today=None):
    """bundle_entries で確かめた確定版の並びを、まとめて紙面へ出す記録を書く。1件でも拒めば例外で終わり、
    呼出し側の transaction ごと取り消される。1件ずつ呼ぶと、途中の失敗で印刷しない文書の記録だけが残るため、全件を1つの transaction で記録する。"""
    return [output_tx(db, registry, entry["id"], entry["confirmed_version"], expected_version=entry["expected_version"],
                      expected_digest=entry["expected_digest"], actor=actor, allowed=allowed, today=today)
            for entry in entries]


# ---- 提供の記録 ----

def _clean(values):
    if not isinstance(values, dict) or records.unknown_fields(values, FIELDS):
        raise records.InvalidFields(["values"])
    bad = []
    method, provided_on = values.get("method"), values.get("provided_on")
    if not isinstance(method, str) or method not in METHODS:
        bad.append("method")
    # 渡した事実の記録なので、先の日付は受け付けない。日付はサイトの暦（日本時間）で比べる。
    if not records.calendar_date(provided_on) or provided_on > visits.site_today():
        bad.append("provided_on")
    note = records.text_field(values, bad, "note", NOTE_LIMIT)
    if bad:
        raise records.InvalidFields(bad)
    return method, provided_on, note


def _read(db, where, params):
    """提供の記録（古い順）に、打ち消されたか（reversed）と後の確定版があるか（superseded）を足したもの。"""
    return [{**dict(row), "reversed": bool(row["reversed"]), "superseded": bool(row["superseded"])} for row in db.execute(
        "SELECT p.*,EXISTS(SELECT 1 FROM document_provisions r WHERE r.reverses=p.provision_id) AS reversed,"
        "p.confirmed_version<d.confirmed_version AS superseded FROM document_provisions p "
        f"JOIN documents d ON d.document_id=p.document_id WHERE {where} ORDER BY p.provision_id", params)]


def _insert(db, document_id, confirmed_version, method, provided_on, note, *, reverses, actor):
    provision_id = db.execute(
        "INSERT INTO document_provisions(document_id,confirmed_version,method,provided_on,note,reverses,actor,created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (document_id, confirmed_version, method, provided_on, note, reverses, actor, time.time())).lastrowid
    audit(db, actor, "document.provided", document_id, None,
          {"provision_id": provision_id, "confirmed_version": confirmed_version, "method": method, "on": provided_on,
           "reverses": reverses})
    return _read(db, "p.provision_id=?", (provision_id,))[0]


def provide_tx(db, registry, document_id, confirmed_version, values, *, expected_version, actor, allowed=None):
    """確定版を提供先へ渡した事実を1件残す。同じ記録の再送は足さずに、前の記録を返す。"""
    row, _schema = documents.operable(db, registry, document_id, actor=actor, allowed=allowed)
    records.require_same_version(row, expected_version)
    if row["recipient_organization_id"] is None:
        raise ContextError("recipient_required")
    if documents.confirmed_row(db, row, confirmed_version) is None:
        raise ValueError("not_found")
    method, provided_on, note = _clean(values)
    same = [held for held in _read(
        db, "p.document_id=? AND p.confirmed_version=? AND p.method=? AND p.provided_on=? AND p.reverses IS NULL",
        (document_id, confirmed_version, method, provided_on)) if not held["reversed"]]
    if same:
        if (same[0]["actor"], same[0]["note"]) != (actor, note):
            raise Conflict("already_provided")
        return same[0]
    return _insert(db, document_id, confirmed_version, method, provided_on, note, reverses=None, actor=actor)


def reverse_provision_tx(db, registry, provision_id, *, actor, allowed=None):
    """誤った提供の記録を打ち消す行を足す。元の行は残る。打ち消しは1件につき1回で、打ち消しの行は打ち消せない。"""
    found = _read(db, "p.provision_id=?", (provision_id,)) if positive(provision_id) else []
    # 記録が無いときも、職員の確認を先にしてから not_found で拒む。
    documents.operable(db, registry, found[0]["document_id"] if found else None, actor=actor, allowed=allowed)
    held = found[0]
    if held["reverses"] is not None:
        raise Conflict("not_reversible")
    if held["reversed"]:
        raise Conflict("already_reversed")
    return _insert(db, held["document_id"], held["confirmed_version"], held["method"], held["provided_on"],
                   f"記録 {provision_id} の打ち消し", reverses=provision_id, actor=actor)


def provisions(db, document_id, *, allowed=None):
    """文書の提供の記録の一覧（古い順）。打ち消した記録と打ち消しの行も含む。"""
    row = documents.row(db, document_id)
    links.require_patient_scope(db, row["patient_id"], allowed)
    return _read(db, "p.document_id=?", (document_id,))
