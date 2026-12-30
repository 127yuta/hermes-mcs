"""処方の登録と訂正に付く根拠の受け口。照合は同じ取引で順に行って何も書かず、欄を持つ種類だけが保存の時に書く。"""
from homecare_records import InvalidFields
from homecare_store import Conflict
import pharmacy_carryover_registration as carryover_registration
import pharmacy_defaults_evidence as defaults_evidence
import pharmacy_onetime_store as onetime_store
import pharmacy_period_origins as period_origins
import pharmacy_read_carryover_registration as read_carryover
from pharmacy_read_carryover_registration import check_recovery as check_recovery


def _carryover(db, body, draft, read, ctx, *, base):
    digest, recorded = carryover_registration.review_registration(db, body, draft, read, ctx, base=base)
    return digest, recorded, {}


# 要求の欄の名前がそのまま作成監査の欄の名前になる。照合は (digest, 監査に足す値か None, 画面に返す値の辞書) を返す。
# 由来の照合は引継ぎの照合が通った本文を前提にするため、この順を保つ。
KINDS = {"carryover": _carryover, "read_carryover": read_carryover.review,
         "period_origins": period_origins.check, "prep_default": defaults_evidence.review, "onetime": onetime_store.review}
# 処方の欄にも書く種類。欄は監査の写しに載るので、要求の値は監査に足さない（同じ名前の欄を上書きしない）。
COLUMNS = {"onetime": onetime_store.write_tx}
# 種類の欄がなくても照合を始める欄。欠けた要求を種類の側で拒否する。
ALSO = {"period_origins": ("period_context", "expected_period_digest", "carryover")}


def _asked(kind, body):
    return kind in body or any(name in body for name in ALSO.get(kind, ()))


def recovery_features():
    """復旧用の版で停止している処方入力の機能。利用者の要求から設定しない。"""
    return [name for name, source in (("onetime", onetime_store), ("read_carryover", read_carryover))
            if source.RECOVERY]


def requested(body):
    """根拠を伴う登録の要求かどうか。"""
    return any(_asked(kind, body) for kind in KINDS)


def review(db, body, draft, read, ctx, *, base):
    """要求にある根拠を確かめ、確認ダイジェスト、監査に足す値、画面に返す値を返す。

    ``base`` は根拠を含まない確認のダイジェスト。``draft`` は同じ取引の下書き。"""
    digest, evidence, shown = base, {}, {}
    for kind, check in KINDS.items():
        if _asked(kind, body):
            digest, recorded, display = check(db, body, draft, read, ctx, base=digest)
            if recorded is not None:
                evidence[kind] = recorded
            shown.update(display)
    return digest, evidence, shown


def unpaired_offers(db, body, draft, read, ctx):
    """自局の同じ手帳を照合した後、対応行を選ぶ前でも調剤案だけを返す。登録用の確認値は作らない。"""
    request = body.get("read_carryover")
    if (not read or read.get("source_kind") != "techo" or not draft.get("digest")
            or "pairs" in body["dispensing_link"] or not isinstance(request, dict)
            or request.get("preview") is not True or "adopted" in request or "carryover" in body):
        return {}
    # review_combined が同一読取と患者・薬剤師を検証済み。候補の計算に確定前の対応行は使わない。
    _, _, shown = read_carryover.review(db, body, draft, read, ctx, base=draft["digest"])
    return shown


def unpaired_periods(db, body, draft, read, ctx):
    """同じ手帳で対応や同日の登録方法を選ぶ前に、要約の自動採用日を再照合する。"""
    origins = body.get("period_origins")
    if not read or read.get("source_kind") != "techo" or not isinstance(origins, list):
        return {}
    # 明示消去は表示に残す。申告された日付や根拠を照合済みの値として使わない。
    pending = {n: {"origin": row["origin"]} for n, row in enumerate(origins, 1)
               if isinstance(row, dict) and row.get("origin") in ("auto", "cleared")}
    if (not any(row["origin"] == "auto" for row in pending.values())
            or not draft.get("digest") or not {"read_carryover", "carryover"} <= body.keys()):
        return pending
    # review_combined が同一読取と薬剤師を検証済み。登録時と同じ順に照合し、登録用の値は返さない。
    try:
        _, _, shown = review(db, body, draft, read, ctx, base=draft["digest"])
    except (InvalidFields, Conflict):
        return pending
    period = shown["period_review"]
    if not period["can_register"]:
        return pending
    return {n: row for n, row in enumerate(period["periods"], 1) if n in pending}


def columns(body):
    """訂正の要求から、処方の欄に書く種類の値だけを取り出す。"""
    for kind in ("read_carryover", "prep_default"):
        if kind in body:
            raise InvalidFields([kind])
    return {kind: body[kind] for kind in COLUMNS if kind in body}


def write_tx(db, prescription_id, evidence, *, before=None, copy_origin=None):
    """処方を書いた取引の中で種類ごとの欄を書き、監査に足す値を返す。

    要求に欄がなくても呼ぶ。保存済みの欄を持つ処方は、欄を知らない画面の書込みを断るためである。"""
    rest = dict(evidence or {})
    for kind, write in COLUMNS.items():
        write(db, prescription_id, rest.pop(kind, None), before=before, copy_origin=copy_origin)
    return rest


def proposals(db, draft):
    """根拠を伴わない下書きにも返す案。"""
    return onetime_store.carry_proposal(db, draft)
