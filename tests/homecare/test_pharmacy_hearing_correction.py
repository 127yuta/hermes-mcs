"""確定した引用位置に戻す操作と、取り消した訂正にだけあった引用を合成台帳で確認する。"""
import homecare_api
from test_pharmacy_reuse import BODY, choice, impacts, kit, read, reports, save, session


def test_cancel_restores_last_confirmed_spans_and_releases_only_new_adoptions(db, monkeypatch):
    world, args, docs = reports(db, monkeypatch)
    actor, patient, _, _ = args
    key = docs[0]["document_id"]

    def push(op, doc, **values):
        body = dict(actor=actor, id=key, expected_version=doc["version"], **values)
        return homecare_api.write(db, "document." + op, body, registry=kit.REGISTRY, allowed=None,
                                  actor_context=session(actor))["record"]

    def begin(doc):
        return push("correct", doc, reason="合成の訂正")

    original = save(db, choice(db, args, "doctor", start=BODY.index("来月"), addition="合成の加筆"))
    first = world.confirm(world.get(docs[0]))
    prefix = "合成の冒頭\n"
    text = prefix + first["values"]["key_message"]
    second = world.confirm(push("save", begin(first), values={"key_message": text}))
    assert second["confirmed_version"] == 2
    confirmed = second
    for _ in range(2):
        draft = begin(confirmed)
        row, = impacts(db, actor, patient, document=key, version=draft["version"])
        source, = row["sources"]
        assert not row["reasons"] and not draft["problems"]
        assert source["use_id"] == original["use_id"] and source["offset"] == len(prefix)
        edited = push("save", draft, values={"key_message": prefix + "合成の加筆"},
                      removed_hearing_uses=[original["use_id"]])
        extra = save(db, choice(db, args, "doctor", end=BODY.index("、")))
        confirmed = push("correct-cancel", world.get(edited))
        assert confirmed["values"]["key_message"] == text and confirmed["digest"] == second["digest"]
        history = {item["use_id"]: item for item in read(db, *args)["history"]}
        assert history[extra["use_id"]]["removed"] and not history[original["use_id"]].get("removed")
    assert db.execute("SELECT COUNT(*) FROM document_versions WHERE document_id=?", (key,)).fetchone()[0] == 2
