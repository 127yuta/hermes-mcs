"""#2087 復旧・再有効化後の初回参照の照合の検証。"""
import restore_revalidation as rv


RESTORED = {"office": "o1", "owner_modules": ("pharmacy",), "residency": ("2026-01-01", None),
            "room_generation": 3, "source_version": "v10", "publication": "pub4",
            "consent": 2, "scope": "s1"}


def test_identical_state_resumes_from_the_latest_saved_step():
    out = rv.revalidate(RESTORED, dict(RESTORED))
    assert out["verdict"] == "resume" and out["reasons"] == []
    assert all(v == "match" for v in out["aspects"].values())


def test_any_mismatch_discards_pre_stop_derivations_without_touching_records():
    for aspect in rv.ASPECTS:
        current = dict(RESTORED)
        current[aspect] = "changed" if aspect != "consent" and aspect != "room_generation" else 99
        out = rv.revalidate(RESTORED, current)
        assert out["verdict"] == "discard", aspect
        assert aspect in out["reasons"]


def test_unverifiable_aspects_hold_with_reasons_never_resume():
    current = dict(RESTORED)
    del current["room_generation"]  # 部屋リンク世代を照合できない
    out = rv.revalidate(RESTORED, current)
    assert out["verdict"] == "hold" and "room_generation" in out["reasons"]
    out = rv.revalidate(RESTORED, dict(RESTORED), scope_lost=True)
    assert out["verdict"] == "hold" and "scope" in out["reasons"]
    # 未知を一致と読んで再開しない
    assert rv.revalidate({}, {})["verdict"] == "hold"


def test_consent_withdrawal_is_a_mismatch_not_a_continuation():
    assert rv.consent_still_valid(RESTORED, dict(RESTORED))
    newer = dict(RESTORED, consent=3)
    assert not rv.consent_still_valid(RESTORED, newer)
    assert rv.revalidate(RESTORED, newer)["verdict"] == "discard"
    # 照合できない同意は有効とみなさない
    assert not rv.consent_still_valid(RESTORED, {})


def test_pre_stop_candidates_never_reexecute_whatever_the_verdict():
    for kind in ("search_results", "pending_suggestions", "notifications", "external_reservations"):
        for verdict in ("resume", "hold", "discard"):
            assert not rv.reexecution_allowed(kind, verdict)
    # 再開できるのは認可後の必要差分を既存の巡回へ戻すことだけ
    assert rv.reexecution_allowed("derived_diff", "resume")
    assert not rv.reexecution_allowed("derived_diff", "hold")
    assert not rv.reexecution_allowed("derived_diff", "discard")


def test_module_disabled_and_reenabled_is_visible_in_owner_modules():
    # 職種の無効→再有効で同じ構成へ戻れば再開できるが、構成が変わっていれば破棄する
    reenabled = dict(RESTORED)
    assert rv.revalidate(RESTORED, reenabled)["verdict"] == "resume"
    changed = dict(RESTORED, owner_modules=("pharmacy", "nursing"))
    assert rv.revalidate(RESTORED, changed)["verdict"] == "discard"
