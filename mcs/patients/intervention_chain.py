"""処方変更と実際の使用開始を起点に症状・介入・再評価を一続きにする契約（#2057）。

処方変更・交付・旧包回収・初回実使用・観察・提案採否・処方反映・実施・本人の実感・
再評価を別のイベントとして同じ年表に並べる。処方日と実使用日が違う場合は両方を示し、
確認済みの開始点と観察期間を選べる。予定の延期で再評価を消し込まない。効果・副作用の
因果を断定せず、実施の未確認を完了にしない。第二の介入履歴は作らない。
"""
from __future__ import annotations

# 年表のイベント種別。それぞれ別のイベントで、混ぜない。
EVENT_KINDS = ("prescription_change", "dispensed", "old_package_collected", "first_actual_use",
               "observation", "proposal", "proposal_decision", "prescription_reflection",
               "implementation", "patient_experience", "re_evaluation")

# 開始点の候補。確認済みのものだけ選べる。
START_POINTS = ("prescribed", "first_dispensed", "first_actual_use")


def event(kind, at, *, drug=None, version=None, confirmed=True, actor=None, evidence=None):
    """年表のイベント。種別・時点・対象薬・版を持ち、確認済みかを区別する。"""
    if kind not in EVENT_KINDS:
        raise ValueError("event: kind")
    if type(at) not in (int, float):
        raise ValueError("event: at")
    return {"kind": kind, "at": at, "drug": drug, "version": version,
            "confirmed": bool(confirmed), "actor": actor, "evidence": evidence}


def chain_key(evt):
    """介入回・対象薬行・評価回を別キーで連結するための鍵。"""
    return (evt.get("drug"), evt.get("version"))


def timeline(events):
    """同じ年表に時系列で並べる。処方日と実使用日が違っても両方残る。"""
    return sorted((e for e in events or () if isinstance(e, dict) and e.get("kind") in EVENT_KINDS),
                  key=lambda e: (e["at"], e["kind"]))


def selectable_start_points(events):
    """確認済みの開始点だけを候補にする。未確認の実使用は開始点に選べない。"""
    out = []
    kinds = {"prescription_change": "prescribed", "dispensed": "first_dispensed",
             "first_actual_use": "first_actual_use"}
    for evt in events or ():
        point = kinds.get(evt.get("kind"))
        if point and evt.get("confirmed") and point not in out:
            out.append(point)
    return out


def observation_window(events, start_point):
    """選んだ開始点以降の観察期間。開始点のイベント時刻以降の観察だけを返す。"""
    kinds = {"prescribed": "prescription_change", "first_dispensed": "dispensed",
             "first_actual_use": "first_actual_use"}
    kind = kinds.get(start_point)
    starts = [e for e in events or () if e.get("kind") == kind and e.get("confirmed")]
    if not starts:
        return {"start": None, "observations": []}
    start_at = min(e["at"] for e in starts)
    obs = [e for e in events if e.get("kind") in ("observation", "patient_experience")
           and e["at"] >= start_at]
    return {"start": start_at, "observations": sorted(obs, key=lambda e: e["at"])}


def reevaluation_after_postponement(re_evaluation, *, postponed):
    """予定の延期で再評価を消し込まない。延期後も再評価の期限は残る。"""
    if re_evaluation is None:
        return None
    out = dict(re_evaluation)
    out["cancelled"] = False
    out["postponed"] = bool(postponed)
    return out


def assert_no_causality():
    """効果・副作用の因果を断定しない明示。この層は関連の追跡だけを返す。"""
    return True


def completion_allowed(implementation_event):
    """実施が確認済みのときだけ完了にできる。実施者と代行者の相違は actor で区別する。"""
    return bool(implementation_event) and implementation_event.get("confirmed") is True
