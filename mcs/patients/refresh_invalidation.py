"""患者コンテキストの増分再計算とキャッシュ無効化の契約（#2076）。

新しい比較・質問・初稿・予定の参照に限り、変更した原典と用途の組だけを再計算する。
保存済みの同じ根拠を閲覧するだけでは再推論しない。キャッシュは患者・権限・職種・目的・
時点・元資料版・モデル版で分離し、旧権限で再表示しない。復旧後は照合の通らない旧
キャッシュへ戻さず、閉じた画面のために新しい通信・推論を起こさない。新たな常駐や
周期ジョブを増やさない。手動経路（推論を伴わない参照）は先に返す。
"""
from __future__ import annotations

# キャッシュの分離に必須の鍵。どれか1つでも欠ける鍵は受理しない。
KEY_DIMENSIONS = ("patient_id", "profession", "purpose", "scope_generation", "model_version",
                  "sources")


def cache_key(patient_id, profession, purpose, scope_generation, model_version, sources):
    """キャッシュの鍵。sources は (id, version) の組の並びで、版まで含める。

    権限（scope_generation）と職種・目的を含むため、担当者切替や権限撤回では同じ鍵に
    ならない。患者・職種・目的・元資料版・モデル版のすべてが一致するときだけ再利用する。
    """
    if not isinstance(patient_id, int) or patient_id < 1:
        raise ValueError("cache_key: patient_id")
    if not isinstance(profession, str) or not profession:
        raise ValueError("cache_key: profession")
    if not isinstance(purpose, str) or not purpose:
        raise ValueError("cache_key: purpose")
    if not isinstance(scope_generation, int) or scope_generation < 0:
        raise ValueError("cache_key: scope_generation")
    if not isinstance(model_version, str) or not model_version:
        raise ValueError("cache_key: model_version")
    normalized = tuple(sorted((str(sid), str(ver)) for sid, ver in (sources or ())))
    return (patient_id, profession, purpose, scope_generation, model_version, normalized)


def same_inputs(key_a, key_b):
    """同一入力か。同一なら再推論しない。"""
    return key_a == key_b


def recompute_plan(previous_keys, current_keys):
    """増分の計画。現在の鍵のうち以前に存在しない組だけを返す。

    変更のない（鍵の同じ）組は再計算しない。職種変更だけで無関係な患者の鍵は変わらず、
    再生成は起きない（患者ごとに鍵が分かれるため）。
    """
    before = set(previous_keys or ())
    return [key for key in (current_keys or ()) if key not in before]


def invalidate_sources(key, changed_source_ids):
    """原典の訂正・取消で無効化されるか。変更のあった原典を含む鍵だけが無効になる。"""
    if not changed_source_ids:
        return False
    changed = {str(sid) for sid in changed_source_ids}
    return any(sid in changed for sid, _ver in key[5])


def usable_after_restore(entry, validation_verdict):
    """復旧後に旧キャッシュを使えるか。#2087 の照合で discard / hold のものは使わない。

    resume と判定されたものだけが使える。未照合・照合不能なキャッシュは使わず、
    対象を限定して再開する。"""
    return validation_verdict == "resume"


def manual_path_first(manual_available):
    """推論を伴わない手動経路があれば先に返す。推論の完了を待たない。"""
    return bool(manual_available)


def inference_allowed_for_view(view_open):
    """閉じた画面・非表示のタブのために新しい推論・通信を起こさない。"""
    return bool(view_open)
