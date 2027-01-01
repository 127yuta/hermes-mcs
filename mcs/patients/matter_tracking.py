"""依頼・部分回答・期限・担当交代を照合し、未解決の用件だけを次の勤務へ渡す契約（#2055）。

MCS・電話・訪問・照会・報告後の依頼を同じ用件から参照し、依頼先・担当・期限・回答待ち・
実施確認・再評価を別の状態として保持する。新しい回答は対象・相手・版・質問ごとに照合し、
解決の候補を提示するだけで自動確定しない。確定済み回答の訂正では該当分だけを再開する。
未割当・期限不明・次回訪問未定でも埋没させず、翌日の担当へ再入力なしで原文と残件を渡す。
既存の用件と連絡記録が正本で、この層は照合と残件の判定だけを行う。業務書込みはしない。
"""
from __future__ import annotations

# 質問ごとの状態。受領の連絡だけでは正式回答にしない。
QUESTION_STATES = ("open", "acknowledged", "answered", "implemented", "re_evaluated", "reopened")

# 用件の状態。1問でも開いていれば unresolved。未割当・期限不明は状態ではなく属性で保持する。
MATTER_STATES = ("unresolved", "resolved")


def new_matter(matter_id, questions, *, recipient, version, source):
    """用件を質問ごとの状態で開く。questions は質問の識別子の列（1連絡に複数の問いを保持）。"""
    if (not isinstance(matter_id, str) or not matter_id
            or not isinstance(questions, (list, tuple)) or not questions
            or len(set(questions)) != len(questions)
            or not isinstance(recipient, str) or not recipient
            or not isinstance(version, str) or not version
            or not isinstance(source, str) or not source):
        raise ValueError("malformed matter")
    return {"matter_id": matter_id, "recipient": recipient, "version": version, "source": source,
            "questions": {q: {"state": "open", "answer": None, "history": []} for q in questions},
            "assignee": None, "proxy": None, "due": None}


def match_answer(matter, answer):
    """回答を対象・相手・版・質問ごとに照合し、解決の候補を提示する。

    answer は ``{"matter_id", "recipient", "version", "question", "text", "by", "proxy_for"}``。
    対象・相手・版が合わなければ照合しない（無関係な完了0）。既に回答済みの質問への
    重複回答は新しい事実として扱わず ``duplicate`` を返す。代理の入力は proxy として記録し、
    担当者と区別する。戻り値は ``{"match": bool, "resolution": "candidate"|"duplicate"|None, ...}``。
    """
    if not isinstance(answer, dict) or not isinstance(matter, dict):
        return {"match": False, "resolution": None}
    for key in ("matter_id", "recipient", "version"):
        if answer.get(key) != matter.get(key):
            return {"match": False, "resolution": None}
    question = answer.get("question")
    entry = matter["questions"].get(question)
    if entry is None:
        return {"match": False, "resolution": None}
    if entry["state"] in ("answered", "implemented", "re_evaluated"):
        # すでに回答した質問を聞き直さず、二重返信にも数えない。
        return {"match": True, "resolution": "duplicate", "question": question}
    return {"match": True, "resolution": "candidate", "question": question}


def apply_answer(matter, answer):
    """照合済みの回答を質問へ適用する。受領だけの段階は acknowledged で正式回答にしない。

    回答は人の確定で answered になる。この関数は回答の記録だけを行い、
    実施確認・再評価は別の出来事として残す。
    """
    matched = match_answer(matter, answer)
    if not matched["match"] or matched["resolution"] == "duplicate":
        return matter
    question = matched["question"]
    entry = matter["questions"][question]
    entry["state"] = "answered" if answer.get("kind") != "acknowledgement" else "acknowledged"
    entry["answer"] = answer.get("text")
    entry["history"].append({"at": answer.get("at"), "by": answer.get("by"),
                             "proxy_for": answer.get("proxy_for")})
    if answer.get("proxy_for"):
        matter["proxy"] = answer.get("by")
    return matter


def correct_answer(matter, question):
    """確定済み回答の訂正。該当する質問だけを reopened に戻し、ほかの質問は再開しない。"""
    entry = matter["questions"].get(question)
    if entry is not None and entry["state"] in ("answered", "implemented", "re_evaluated"):
        entry["state"] = "reopened"
    return matter


def unresolved_questions(matter):
    """未解決の質問だけを返す。acknowledged はまだ回答ではないので残件に含める。"""
    return sorted(q for q, entry in matter["questions"].items()
                  if entry["state"] in ("open", "acknowledged", "reopened"))


def matter_state(matter):
    return "unresolved" if unresolved_questions(matter) else "resolved"


def handover(matter, *, next_assignee):
    """翌日の担当へ渡す残件。原文（source）と未解決の質問を再入力なしで渡す。

    未割当・期限不明・次回訪問未定でも残件は残る（埋没させない）。担当の交代で
    引受け済みの用件を自動移管せず、引継ぎは明示の next_assignee だけを記録する。
    """
    return {"matter_id": matter["matter_id"], "source": matter["source"],
            "questions": unresolved_questions(matter),
            "assignee": next_assignee if isinstance(next_assignee, str) and next_assignee else None,
            "due": matter.get("due"), "carried": True}


def handover_filter(matters, *, now=None):
    """用件の列から翌勤務へ渡すものだけを選ぶ。解決済みは渡さない。

    期限の有無・担当の有無で落とさない。未割当でも期限不明でも未解決なら残件である。
    """
    return [handover(matter, next_assignee=None) for matter in matters or ()
            if matter_state(matter) == "unresolved"]
