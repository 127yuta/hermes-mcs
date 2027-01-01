"""開始日の由来を、登録と同じ取引で読み直した継続判定と権限に照らして判定モジュールへ渡す。何も書かない。"""
from dataclasses import asdict

from homecare_records import InvalidFields, require_actor
from homecare_settings import launch_level
from mcs_util import payload_hash, positive
import pharmacy_carryover_registration as carryover_registration
import pharmacy_period_confirmation_guard as guard
import pharmacy_prescriptions as prescriptions
import pharmacy_regular_continuation as continuation
import pharmacy_staff

# 判定へ渡す本文。受付キーと期間確定の選択は渡さない。
_REQUEST = ("values", "expected_patient_version", "expected_source_version", "expected_previous_key", "read",
            "dispensing_link")


def _allowed(check, *args):
    try:
        check(*args)
    except ValueError:
        return False
    return True


def _context(db, body, ctx, auto_used):
    """操作者と権限はサーバーが確かめる。画面の申告は世代と自動案の使用だけ。"""
    screen = body.get("period_context", {})
    if not isinstance(screen, dict):
        raise InvalidFields(["period_context"])
    session = ctx.actor_context or {}
    signed_in = session.get("auth_method") == "session"
    # 確認の照会は操作者を省ける。サインイン中は本人とする。
    actor = ctx.actor if ctx.actor is not None or not signed_in else ctx.staff_id
    level = launch_level(db, ctx.registry, ctx.actor_context)
    return {"actor": actor, "staff_id": ctx.staff_id, "write_level": level, "read_only": level == "read_only",
            "resident": signed_in and session.get("resident") is True,
            "active": positive(actor) and _allowed(require_actor, db, actor),
            "pharmacist": signed_in and positive(actor) and actor == ctx.staff_id
            and _allowed(pharmacy_staff.require_pharmacist, db, actor, ctx.registry),
            "operation": "create", "state": "ready", "generation": screen.get("generation"),
            "auto_used": auto_used or screen.get("auto_used") is not False}


def _carried(body, lines):
    """前回の日付を開始日に採用した明細。引継ぎの照合が先に通っている本文だけを受ける。"""
    return {item["target"]["number"] for item in body.get("carryover", {}).get("targets", ())
            if "started_on" in item["fields"] and "started_on" not in item.get("manual", ())
            and lines[item["target"]["number"] - 1].get("started_on") == item.get("on")}


def _origins(db, body, draft, ctx):
    """画面が申告した由来に、サーバーの継続判定の前回末と根拠を添える。"""
    lines, declared = draft["lines"], body.get("period_origins")
    if not isinstance(declared, list) or len(declared) > len(lines):
        raise InvalidFields(["period_origins"])
    carried = _carried(body, lines)
    result = carryover_registration.continuation_of(db, draft, ctx)
    rows = {row["position"]: row for row in result["lines"]}
    origins = []
    for position, line in enumerate(lines, 1):
        item = declared[position - 1] if position <= len(declared) else None
        origin = item.get("origin") if isinstance(item, dict) else None
        row = rows[position]
        proven = (position in carried and row["decision"] == continuation.AUTO_INITIAL
                  and row["auto_started_on"] == line.get("started_on"))
        if origin == "auto" and not proven or position in carried and origin != "auto":
            raise InvalidFields(["period_origins"])
        # 手入力の参考日は残すが、採用していない薬の交付資料や包装を登録の条件にしない。
        basis = row["basis"]
        revision = row["period_revision"] if proven else row["manual_revision"]
        origins.append({"origin": origin, "previous_end": basis.get("previous_ended_on"),
                        "basis": {**basis, "revision": revision}})
    return origins


def check(db, body, draft, read, ctx, *, base):
    """確認では判定を返し、登録では同じ判定で通る場合だけ由来を作成監査に残す。"""
    if body.get("id") not in (None, ""):
        raise InvalidFields(["period_origins"])  # 由来は新しい登録だけに付く
    origins = _origins(db, body, draft, ctx)
    request = {name: body[name] for name in _REQUEST if name in body}
    copied = draft.get("copied_from")
    reviewed = guard.review(request, origins, _context(db, body, ctx, "carryover" in body),  # 自動の行は引継ぎがないと認めない
                            source=prescriptions.prescription(db, copied) if copied else None)
    # 確認値を持つのは登録の要求だけ。判定が通らない登録は、未確定の登録に読み替えず全体を拒否する。
    if "expected_period_digest" in body and body["expected_period_digest"] != reviewed.digest:
        raise InvalidFields(["expected_period_digest"])
    if "expected_digest" in body and reviewed.verb(body.get("confirm_periods") is True) is None:
        raise InvalidFields(["period_review"])
    periods = [asdict(period) for period in reviewed.periods]
    shown = {name: getattr(reviewed, name) for name in
             ("digest", "can_register", "can_confirm", "initial_checked", "previous_rps", "individual_rps")}
    return payload_hash([base, reviewed.digest]), periods, {"period_review": {**shown, "periods": periods}}
