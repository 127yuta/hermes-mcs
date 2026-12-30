"""処方の新規登録に付く根拠の受け口。種類ごとの照合を同じ取引で順に行い、作成監査に残す値を集める。何も書かない。"""
import pharmacy_carryover_registration as carryover_registration


def _carryover(db, body, draft, read, ctx, *, base):
    digest, recorded = carryover_registration.review_registration(db, body, draft, read, ctx, base=base)
    return digest, recorded, {}


# 要求の欄の名前がそのまま作成監査の欄の名前になる。照合は (digest, 監査に足す値か None, 画面に返す値の辞書) を返す。
KINDS = {"carryover": _carryover}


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
