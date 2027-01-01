"""#2076 増分再計算とキャッシュ無効化の検証。合成の鍵だけを使う。"""
import refresh_invalidation as ri


def key(sources=(("post-1", "v1"),), **kw):
    args = dict(patient_id=1, profession="pharmacy", purpose="visit_prep",
                scope_generation=1, model_version="m1", sources=sources)
    args.update(kw)
    return ri.cache_key(**args)


def test_cache_key_separates_all_dimensions():
    base = key()
    assert ri.cache_key(1, "pharmacy", "visit_prep", 1, "m1", (("post-1", "v1"),)) == base
    assert key(patient_id=2) != base  # 患者が違う
    assert key(profession="nursing") != base  # 職種が違う
    assert key(purpose="question") != base  # 目的が違う
    assert key(scope_generation=2) != base  # 権限の世代が違う
    assert key(model_version="m2") != base  # モデル版が違う
    assert key(sources=(("post-1", "v2"),)) != base  # 元資料版が違う


def test_reading_same_saved_basis_does_not_recompute():
    base = key()
    assert ri.same_inputs(base, key()) is True
    plan = ri.recompute_plan([base], [base])
    assert plan == []  # 再表示だけでは再推論0


def test_only_changed_source_and_use_pairs_are_recomputed():
    k1, k2, k3 = key(), key(sources=(("post-2", "v1"),)), key(purpose="question")
    plan = ri.recompute_plan([k1, k2, k3], [k1, k2, k3, key(sources=(("post-3", "v1"),))])
    assert len(plan) == 1  # 増えた組だけ。無関係な既存の組は再計算0
    # 職種変更は自分の職種の鍵だけ。無関係な患者の再生成0
    nurse_key = key(profession="nursing")
    plan = ri.recompute_plan([k1], [k1, nurse_key])
    assert plan == [nurse_key] and k1 not in plan


def test_invalidation_touches_only_entries_containing_the_changed_source():
    hit = key(sources=(("post-1", "v1"), ("post-2", "v1")))
    miss = key(sources=(("post-9", "v1"),))
    assert ri.invalidate_sources(hit, ["post-1"]) is True
    assert ri.invalidate_sources(miss, ["post-1"]) is False
    assert ri.invalidate_sources(hit, []) is False


def test_old_permission_never_reuses_cache():
    # 権限撤回で世代が進むと鍵が変わり、旧権限のキャッシュは再利用されない
    revoked = key(scope_generation=1)
    current = key(scope_generation=2)
    assert ri.same_inputs(revoked, current) is False
    assert current in ri.recompute_plan([revoked], [current])


def test_restore_never_returns_to_unvalidated_cache():
    assert ri.usable_after_restore({}, "discard") is False
    assert ri.usable_after_restore({}, "hold") is False
    assert ri.usable_after_restore({}, "unknown") is False
    assert ri.usable_after_restore({}, "resume") is True


def test_manual_path_returns_first_and_closed_views_trigger_nothing():
    assert ri.manual_path_first(True) is True
    assert ri.inference_allowed_for_view(False) is False  # 閉じた画面の新規推論0
    assert ri.inference_allowed_for_view(True) is True


def test_invalid_keys_are_rejected():
    for bad in (dict(patient_id=0), dict(profession=""), dict(purpose=""),
                dict(scope_generation=-1), dict(model_version="")):
        args = dict(patient_id=1, profession="pharmacy", purpose="p", scope_generation=1,
                    model_version="m", sources=())
        args.update(bad)
        try:
            ri.cache_key(**args)
            raise AssertionError(f"accepted bad key: {bad}")
        except ValueError:
            pass
