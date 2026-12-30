"""処方の登録と訂正に付く根拠の受け口。照合は同じ取引で順に行って何も書かず、欄を持つ種類だけが保存の時に書く。"""
import pharmacy_carryover_registration as carryover_registration
import pharmacy_onetime_store as onetime_store


def _carryover(db, body, draft, read, ctx, *, base):
    digest, recorded = carryover_registration.review_registration(db, body, draft, read, ctx, base=base)
    return digest, recorded, {}


# 要求の欄の名前がそのまま作成監査の欄の名前になる。照合は (digest, 監査に足す値か None, 画面に返す値の辞書) を返す。
KINDS = {"carryover": _carryover, "onetime": onetime_store.review}
# 処方の欄にも書く種類。欄は監査の写しに載るので、要求の値は監査に足さない（同じ名前の欄を上書きしない）。
COLUMNS = {"onetime": onetime_store.write_tx}


def requested(body):
    """根拠を伴う登録の要求かどうか。"""
    return any(kind in body for kind in KINDS)


def review(db, body, draft, read, ctx, *, base):
    """要求にある根拠を確かめ、確認ダイジェスト、監査に足す値、画面に返す値を返す。

    ``base`` は根拠を含まない確認のダイジェスト。``draft`` は同じ取引の下書き。"""
    digest, evidence, shown = base, {}, {}
    for kind, check in KINDS.items():
        if kind in body:
            digest, recorded, display = check(db, body, draft, read, ctx, base=digest)
            if recorded is not None:
                evidence[kind] = recorded
            shown.update(display)
    return digest, evidence, shown


def columns(body):
    """訂正の要求から、処方の欄に書く種類の値だけを取り出す。"""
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
