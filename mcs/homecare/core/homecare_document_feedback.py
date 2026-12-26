"""推論の候補を人がどう扱ったかの記録（documents D01, #1111）。

生成の終了が、返した候補の digest をその生成の束縛に残し、確定が、確定した値と比べて項目ごとに1行を足す。
記録するだけで、生成にも設定にも効かせない。候補と値の文面は、台帳・監査・例外のどれにも入れない。
規則の正本は docs/specs/homecare-document-feedback.md。
"""
import json
import sqlite3

import homecare_document_context as context
import homecare_document_contract as contract
import homecare_store

ACCEPTED, EDITED, REJECTED = "accepted", "edited", "rejected"


def _digest(value):
    # 項目の値は真偽値や数のこともあるので、並びに包んで正準な JSON にする。
    return context.digest_output([value])


def bind_candidates(db, session_id, candidates, held):
    """返す候補と保留の候補の digest と検査の結果を、終わった生成の束縛に残す。候補が無ければ何も書かない。

    下書きを commit した後に呼ぶ。書けなくても生成は成功のままにし、その候補の扱いは記録しないだけにする。"""
    bound = {item: {"digest": _digest(value), "check": None} for item, value in candidates.items()}
    bound |= {item: {"digest": _digest(found["value"]), "check": found["reason"]} for item, found in held.items()}
    if not bound:
        return
    try:
        with homecare_store.transaction(db):
            db.execute("UPDATE document_sessions SET binding_json=json_set(binding_json,'$.candidates',json(?)) "
                       "WHERE session_id=? AND state='closed'", (json.dumps(bound), session_id))
    except sqlite3.Error:
        pass


def _bound_digests(text):
    """束縛に残した候補の digest（{項目: digest}）。候補の無い生成では None、形の壊れたものは空。

    項目名も様式の規則で確かめる。合わない名前は記録の表に入らず、確定ごと取り消されるため。"""
    try:
        stored = json.loads(text)
        if "candidates" not in stored:
            return None
        digests = {item: found["digest"] for item, found in stored["candidates"].items()}
    except (AttributeError, KeyError, TypeError, ValueError):
        return {}
    readable = all(contract.SYMBOL.fullmatch(item) and isinstance(digest, str) for item, digest in digests.items())
    return digests if readable else {}


def _last_suggestion(db, document_id, since):
    """since 以後に始めて終わった生成のうち、候補を返した最後のもの。(生成の行, {項目: digest}) か None。"""
    for session in db.execute("SELECT session_id,actor_staff_id,binding_json FROM document_sessions WHERE document_id=? "
                              "AND state='closed' AND opened_at>=? ORDER BY opened_at DESC,rowid DESC",
                              (document_id, since)):
        digests = _bound_digests(session["binding_json"])
        if digests is not None:
            return session, digests
    return None


def record_tx(db, row, confirmed_version, values, *, actor, now, retention):
    """確定した値を最後の候補と比べ、項目ごとに結果を1行足す。確定版を足した後に、同じ transaction の中で呼ぶ。

    row は確定する前の文書の行。候補が無い・保持期間を過ぎた・別の職員が作った・束縛が読めないときは何も足さない。
    訂正の版では、その訂正を始めた後の候補だけを見る。"""
    since = now - retention
    if row["status"] == "correcting":
        started = db.execute("SELECT max(at) FROM audit_events WHERE kind='document.correct' AND entity_id=?",
                             (row["document_id"],)).fetchone()[0]
        since = max(since, started or now)
    found = _last_suggestion(db, row["document_id"], since)
    if found is None or found[0]["actor_staff_id"] != actor:
        return
    session, digests = found
    for item, digest in digests.items():
        outcome = REJECTED if item not in values else ACCEPTED if _digest(values[item]) == digest else EDITED
        db.execute("INSERT INTO document_feedback(document_id,confirmed_version,item,session_id,outcome,actor,created_at) "
                   "VALUES(?,?,?,?,?,?,?)",
                   (row["document_id"], confirmed_version, item, session["session_id"], outcome, actor, now))
