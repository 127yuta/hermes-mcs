"""MCS 投稿の構造からの候補（#709）— 完全合成、推論なし。"""
import homecare_event_candidates as ec

LINKS = {"roomA": 1, "roomMixed": None}
OWN = {"own-staff-1"}


def _row(**kw):
    base = {"kind": "admission", "subject": "self", "negated": False, "unverified": False,
            "body_state": "complete", "status": "current", "author_id": "facility-1",
            "project_id": "roomA", "post_id": "p1", "post_hash": "h1", "evidence": "入院しました",
            "span": [0, 5], "date": None}
    base.update(kw)
    return base


def test_negated_family_past_conditional_excluded():
    rows = [_row(post_id="ok"), _row(post_id="neg", negated=True),
            _row(post_id="fam", subject="family"), _row(post_id="past", status="past"),
            _row(post_id="cond", status="conditional"), _row(post_id="unk", status="unknown"),
            _row(post_id="unv", unverified=True), _row(post_id="part", body_state="partial"),
            _row(post_id="own", author_id="own-staff-1"), _row(post_id="mixed", project_id="roomMixed")]
    found = ec.candidates(rows, [], LINKS, OWN)
    assert [i["post_id"] for i in found["items"]] == ["ok"]
    assert "確定ではありません" in found["note"]


def test_planned_admission_marked_as_plan():
    found = ec.candidates([_row(status="planned")], [], LINKS, OWN)
    item = found["items"][0]
    assert item["planned"] is True and "（予定）" in item["wording"]
    assert item["date"] is None  # 構造に日付がないものは空


def test_visit_plan_requires_date_cancel_allowed():
    rows = [{"status": "planned", "author_id": "x", "project_id": "roomA", "post_id": "v1",
             "post_hash": "h", "evidence": "訪問予定", "span": [0, 4], "date": "2026-06-05", "role": "nurse"},
            {"status": "planned", "author_id": "x", "project_id": "roomA", "post_id": "v2",
             "post_hash": "h", "evidence": "訪問予定", "span": [0, 4], "date": None},
            {"status": "cancelled", "author_id": "x", "project_id": "roomA", "post_id": "v3",
             "post_hash": "h", "evidence": "中止しました", "span": [0, 5], "date": "2026-06-05"},
            {"status": "completed", "author_id": "x", "project_id": "roomA", "post_id": "v4",
             "post_hash": "h", "evidence": "実施しました", "span": [0, 5], "date": "2026-06-05"}]
    found = ec.candidates([], rows, LINKS, OWN)
    ids = [i["post_id"] for i in found["items"]]
    assert ids == ["v1", "v3"]
    assert found["items"][0]["kind"] == "visit_plan" and found["items"][1]["kind"] == "visit_cancel"


def test_dedup_key_and_hash_staleness():
    rows = [_row(), _row()]  # 同じ鍵は1件だけ
    found = ec.candidates(rows, [], LINKS, OWN)
    assert len(found["items"]) == 1
    item = found["items"][0]
    assert ec.adoptable(item, "h1") == (True, None)
    ok, why = ec.adoptable(item, "h2-edited")
    assert ok is False and "変わりました" in why


def test_missing_posts_note_and_no_inference():
    found = ec.candidates([], [], LINKS, OWN, missing_posts=["roomA"])
    assert found["missing_note"] == "未取得の投稿があります"
    import inspect
    src = inspect.getsource(ec)
    assert "llm" not in src.lower() and "inference" not in src.lower()
