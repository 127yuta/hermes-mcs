"""MCS の投稿の構造から、入院・退院・転院と他職種の訪問予定の候補を作る純粋な判定（#709）。

入力はすでに抽出済みの構造（event_records・intervention_schedule の読取り結果の写し）で、
このモジュールは推論を呼ばない・MCS へ書かない・台帳へも直接書かない。
候補の条件:
- 対象が患者本人で、否定がなく、未検証の印がなく、本文が全部取れている
- past・conditional・unknown は候補にしない。本人の planned の入院は「予定」の印つきで出す
- 自事業所の職員の投稿からは作らない（12/20決定）
- 複数患者が混ざる部屋で患者が決まらないものは候補にしない
重複の鍵は 種類＋患者＋投稿ID＋根拠の位置。投稿のハッシュが変わった候補は採用できない。
文言は断定しない。候補0件は「変更なし」と出さず、未取得の投稿は別に示す。"""
from __future__ import annotations

KINDS = {"admission": "入院", "discharge": "退院", "transfer": "転院",
         "visit_plan": "他職種の訪問の予定", "visit_cancel": "他職種の訪問の取消"}
_PERIOD_KINDS = ("admission", "discharge", "transfer")
_STATUSES_EXCLUDED = ("past", "conditional", "unknown")


def _event_candidates(rows, links, own_authors):
    out = []
    for row in rows:
        if row.get("kind") not in _PERIOD_KINDS:
            continue
        if row.get("subject") != "self" or row.get("negated") or row.get("unverified"):
            continue
        if row.get("body_state") != "complete":
            continue
        if row.get("status") in _STATUSES_EXCLUDED:
            continue
        if row.get("author_id") in own_authors:
            continue
        patient = links.get(row.get("project_id"))
        if patient is None:
            continue  # 患者が決まらない部屋の投稿は候補にしない
        planned = row.get("status") == "planned"
        out.append({"kind": row["kind"], "kind_label": KINDS[row["kind"]], "patient_id": patient,
                    "post_id": row["post_id"], "post_hash": row.get("post_hash"),
                    "evidence": row.get("evidence"), "span": row.get("span"),
                    "date": row.get("date"),  # 構造に日付がないものは空——「日付は投稿で確認」
                    "planned": planned,
                    "wording": f"{KINDS[row['kind']]}の記載があります" + ("（予定）" if planned else ""),
                    "key": (row["kind"], patient, row["post_id"], tuple(row.get("span") or ()))})
    return out


def _visit_candidates(rows, links, own_authors):
    out = []
    for row in rows:
        status = row.get("status")
        if status not in ("planned", "cancelled"):
            continue  # completed・planned_date_unknown・schedule_mention_unconfirmed・unknown は出さない
        if row.get("author_id") in own_authors:
            continue
        if row.get("body_state", "complete") != "complete":
            continue
        patient = links.get(row.get("project_id"))
        if patient is None:
            continue
        if status == "planned" and not row.get("date"):
            continue  # 日付の決まっていない予定は候補にしない
        kind = "visit_plan" if status == "planned" else "visit_cancel"
        out.append({"kind": kind, "kind_label": KINDS[kind], "patient_id": patient,
                    "post_id": row["post_id"], "post_hash": row.get("post_hash"),
                    "evidence": row.get("evidence"), "span": row.get("span"),
                    "date": row.get("date"), "actor_role": row.get("role"),
                    "planned": status == "planned",
                    "wording": f"{KINDS[kind]}の記載があります",
                    "key": (kind, patient, row["post_id"], tuple(row.get("span") or ()))})
    return out


def candidates(event_rows, schedule_rows, links, own_authors, missing_posts=()):
    """links: {project_id: patient_id or None（患者が決まらない部屋は None か欠損）}。
    own_authors: 自事業所の職員の投稿者IDの集合。missing_posts: 本文を取れていない投稿のある部屋。
    返り値は候補の一覧（重複の鍵で一意）と未取得の注意。採用は既存の書込み操作で行い、
    このモジュールは書込みの道を持たない。"""
    seen = set()
    out = []
    for cand in _event_candidates(event_rows, links, own_authors) + _visit_candidates(schedule_rows, links, own_authors):
        if cand["key"] in seen:
            continue
        seen.add(cand["key"])
        out.append(cand)
    return {"items": out,
            "missing_note": "未取得の投稿があります" if missing_posts else None,
            "note": "記載のある事実を並べるだけで、確定ではありません。採用は既存の操作で行います。"
                    "候補が0件でも「変更なし」とは出しません。"}


def adoptable(cand, current_hash):
    """投稿が編集・削除されてハッシュが変わった候補は採用できない。"""
    if cand.get("post_hash") != current_hash:
        return False, "元の投稿が変わりました"
    return True, None
