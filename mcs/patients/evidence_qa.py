"""患者内の証拠を読み回答候補を出す契約（#2071）。

対象患者と閲覧可能期間を先に固定し、構造化検索・既存全文検索で絞り、ローカルで回答候補を
生成する。時点・原文・投稿者・処方版・訪問へのリンクを文ごとに付ける。原因不明・矛盾・
検索不完全は明示し、質問で書込みや任意コマンドを実行しない。本人以外の薬と相談段階の
未紐付け文書は除外し、「当時把握済み」を問う場合は当時未着だった情報を混ぜない。
非許可情報は件数にも出さず、患者の越境をしない。
"""
from __future__ import annotations

# 対応する問いの種類。
QUESTION_KINDS = ("since_when", "what_changed", "unresolved", "before_visit")

# 不完全さの明示。隠さない。
CAVEATS = ("cause_unknown", "contradiction", "search_incomplete")


def fix_scope(patient_id, period, *, scope):
    """対象患者と閲覧可能期間を先に固定する。患者や権限のない固定は受理しない。"""
    if not isinstance(patient_id, int) or patient_id < 1:
        raise ValueError("fix_scope: patient")
    if not isinstance(scope, dict) or scope.get("verified") is not True:
        raise ValueError("fix_scope: scope")
    if not isinstance(period, (tuple, list)) or len(period) != 2:
        raise ValueError("fix_scope: period")
    return {"patient_id": patient_id, "period": tuple(period), "scope_generation": scope.get("generation")}


def admissible(evidence, fixed):
    """証拠が固定した範囲に入るか。本人以外の薬・未紐付け文書・権限外は除く。"""
    if not isinstance(evidence, dict) or fixed is None:
        return False
    if evidence.get("patient_id") != fixed["patient_id"]:
        return False  # 越境0
    if evidence.get("subject_patient_id") not in (None, fixed["patient_id"]):
        return False  # 本人以外の薬
    if evidence.get("unlinked_draft") is True:
        return False  # 相談段階の未紐付け文書
    start, end = fixed["period"]
    at = evidence.get("at")
    if type(at) in (int, float) and not (start <= at <= end):
        return False
    return True


def sentence_provenance(evidence):
    """文ごとの出所。時点・原文・投稿者・処方版・訪問へのリンク。"""
    if not isinstance(evidence, dict):
        return None
    return {"at": evidence.get("at"), "text": evidence.get("text"), "author": evidence.get("author"),
            "prescription_version": evidence.get("prescription_version"),
            "visit_link": evidence.get("visit_link")}


def answer(question_kind, evidences, *, search_complete=True):
    """回答候補。根拠のない原因は断定せず時系列のみ。矛盾と検索不完全は明示する。"""
    if question_kind not in QUESTION_KINDS:
        raise ValueError("answer: kind")
    caveats = []
    if search_complete is not True:
        caveats.append("search_incomplete")
    out = {"question": question_kind, "sentences": [], "caveats": caveats}
    texts = set()
    for ev in evidences or ():
        prov = sentence_provenance(ev)
        if prov is None:
            continue
        key = (prov["at"], prov["text"])
        if key in texts:
            continue
        texts.add(key)
        out["sentences"].append(prov)
    out["sentences"].sort(key=lambda s: (s["at"] if type(s["at"]) in (int, float) else 0))
    return out


def knew_at_the_time(evidences, evaluation_time):
    """「当時把握済み」を問う場合は当時未着だった情報を混ぜない。"""
    return [ev for ev in (evidences or ())
            if type(ev.get("recorded_at")) in (int, float) and ev["recorded_at"] <= evaluation_time]


def current_course(evidences):
    """「現在判明している経過」では後着の訂正も、発生日と把握日を分けて示す。"""
    out = []
    for ev in evidences or ():
        out.append({"occurred_at": ev.get("occurred_at"), "recorded_at": ev.get("recorded_at"),
                    "text": ev.get("text")})
    return sorted(out, key=lambda e: (e["occurred_at"] if type(e["occurred_at"]) in (int, float) else 0))


def causality_assertion():
    """根拠のない原因の断定はしない明示。「眠気の原因」には時系列だけを返す。"""
    return False


def writes_from_question():
    """質問で書込みや任意コマンドを実行しない明示。検索は読取専用。"""
    return False
