"""#2053 事実の出所契約: 型の検証・時点の分離・生成中の利用可否を合成入力で確かめる。"""
import pytest

import fact_provenance as fp


def prov(**kw):
    base = dict(source_id="m100", source_version="v1", domain="medical", owner="pharmacy",
                occurred_at=1000.0, recorded_at=1005.0)
    return fp.Provenance(**{**base, **kw})


def test_a_wellformed_provenance_roundtrips_through_json_definition():
    p = prov(position=(3, 20), valid_until=2000.0, hearsay="家族", use="visit_prep",
             share_scope="care_team", corrects="a" * 16)
    assert fp.frozen(p.definition()) == p
    minimal = fp.Provenance("d1", "1", "basic", "nursing")
    assert fp.frozen(minimal.definition()) == minimal


def test_malformed_definitions_freeze_to_none_and_never_raise():
    for bad in (None, {}, {"source_id": "m1"}, {"source_id": "m1", "source_version": "v", "domain": "x",
                                                 "owner": "pharmacy"},
                {"source_id": "m1", "source_version": "v", "domain": "medical", "owner": "Pharmacy"},
                {"source_id": "m1", "source_version": "v", "domain": "medical", "owner": "pharmacy",
                 "use": "invented_use"}, []):
        assert fp.frozen(bad) is None


def test_construction_refuses_malformed_values():
    with pytest.raises(ValueError):
        fp.Provenance("m1", "v1", "invented_domain", "pharmacy")
    with pytest.raises(ValueError):
        prov(occurred_at=float("nan"))
    with pytest.raises(ValueError):
        prov(corrects="not-a-hash")
    with pytest.raises(ValueError):
        prov(share_scope="everyone")


def test_temporal_classes_separate_at_time_late_unknown_and_expired():
    assert fp.temporal_class(prov(), 1500) == "at_time"
    # 把握が発生から1日を超えて遅れたものは後着。発生時刻は分かっているので時刻不明ではない
    assert fp.temporal_class(prov(occurred_at=1000.0, recorded_at=1000.0 + 90000), 1500) == "late_arrival"
    # 発生時点を結べないものは時刻不明。把握時刻で補わない
    assert fp.temporal_class(prov(occurred_at=None), 1500) == "time_unknown"
    # 有効期限を過ぎたもの・訂正されたものは失効
    assert fp.temporal_class(prov(valid_until=1400.0), 1500) == "expired"
    assert fp.temporal_class(prov(), 1500, corrected=True) == "expired"
    assert fp.temporal_class(prov(), 1500, scope_lost=True) == "expired"


def test_publishability_during_regeneration_is_per_fact():
    # 生成中の新版がある間も、公開版の失効していない事実は使える
    assert fp.usable_during_regeneration(prov(), 1500) == "published"
    # 失効した事実は公開版にあっても使えない
    assert fp.usable_during_regeneration(prov(valid_until=1400.0), 1500) is None
    # 公開版にない事実は存在自体を返さない
    assert fp.usable_during_regeneration(prov(), 1500, published=False) is None


def test_correction_relations_reference_the_antecedent_by_fingerprint():
    # 訂正は先行事実の fingerprint を指し、自動で別訪問・別事実へ結び替えない
    corrected = prov(corrects="b" * 16)
    assert corrected.corrects == "b" * 16
    assert fp.frozen(corrected.definition()).corrects == "b" * 16


def test_the_ten_domains_and_uses_are_fixed_vocabulary():
    assert len(fp.DOMAINS) == 10
    assert "unresolved" in fp.DOMAINS and "interventions" in fp.DOMAINS
    assert set(fp.TEMPORAL_CLASSES) == {"at_time", "late_arrival", "time_unknown", "expired"}


def test_provenance_derives_from_existing_state_item_rows_without_copying_values():
    row = {"key": "pain", "message_id": 100, "content_hash": "c" * 16, "posted_at_ts": 1500.0,
           "fingerprint": "f" * 16, "parent_fingerprint": "a" * 16, "evidence_span": [3, 20],
           "owner": "nursing", "source_kind": "hearsay"}
    p = fp.from_state_item(row)
    assert (p.source_id, p.source_version, p.owner, p.corrects) == ("100", "c" * 16, "nursing", "a" * 16)
    assert p.recorded_at == 1500.0 and p.occurred_at is None  # 発生時刻は行が結ばない限り補わない
    assert p.domain == "medical" and p.position == (3, 20) and p.hearsay == "hearsay"


def test_legacy_rows_without_owner_read_as_the_historical_pharmacy_rows():
    row = {"key": "medication", "message_id": 42, "content_hash": "c" * 16, "posted_at_ts": 100.0}
    p = fp.from_state_item(row)
    assert p.owner == "pharmacy" and p.domain == "medication_support"


def test_unbindable_rows_yield_no_provenance():
    assert fp.from_state_item(None) is None
    assert fp.from_state_item({}) is None
    assert fp.from_state_item({"key": "pain"}) is None  # 原典なしの行は参照を作らない


def test_mixed_same_day_sources_keep_their_own_identities():
    # 同日再訪・同文別投稿の混在: 出所はmessage_idと版で区別され、一つに束ねられない
    first = fp.from_state_item({"key": "pain", "message_id": 100, "content_hash": "a" * 16, "posted_at_ts": 1000.0})
    second = fp.from_state_item({"key": "pain", "message_id": 101, "content_hash": "a" * 16, "posted_at_ts": 1000.0})
    assert first.source_id != second.source_id and first != second
