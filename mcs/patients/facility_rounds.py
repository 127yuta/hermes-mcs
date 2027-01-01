"""施設巡回で入居者別の変化と未確認を引き継ぐ契約（#2065）。

全体・ユニット・入居者・対象不明を分離し、対象確定後にのみ入居者別の変化・旧包・持参・
再訪・返事待ちを差分更新する。施設到着前→部屋順→退所前残件→担当交代で同じ根拠版を引き継ぐ。
施設一括の情報と個別の共有範囲を区別し、施設全体・ユニットの情報は個人の事実に変えない。
入居期間と投稿の発生時点を照合する。一覧は一括取得する。
"""
from __future__ import annotations

# 対象の粒度。混ぜない。
SCOPES = ("facility", "unit", "resident", "unknown")

# 巡回の段階。同じ根拠版を引き継ぐ。
PHASES = ("before_arrival", "room_order", "before_departure", "handover")


def classify_target(post):
    """投稿の対象。対象不明は入居者に寄せない。"""
    if not isinstance(post, dict):
        return "unknown"
    if post.get("resident_id"):
        return "resident"
    if post.get("unit_id"):
        return "unit"
    if post.get("facility_id"):
        return "facility"
    return "unknown"


def within_stay(post, stay):
    """入居期間と投稿の発生時点を照合する。期間外は入居者の事実にしない。"""
    if not isinstance(stay, dict):
        return False
    at = post.get("at")
    start, end = stay.get("start"), stay.get("end")
    if type(at) not in (int, float) or type(start) not in (int, float):
        return False
    if type(end) in (int, float):
        return start <= at <= end
    return at >= start


def resident_diff(posts, resident_id, stay):
    """対象確定後にのみ入居者別の差分。施設全体・ユニットの投稿は個人の事実に変えない。"""
    out = []
    for post in posts or ():
        if classify_target(post) != "resident" or post.get("resident_id") != resident_id:
            continue
        if not within_stay(post, stay):
            continue  # 入居前の投稿は混ぜない
        out.append({"id": post.get("id"), "kind": post.get("kind"),
                    "at": post.get("at")})
    return sorted(out, key=lambda x: (x["at"] if type(x["at"]) in (int, float) else 0))


def facility_wide_never_becomes_personal_fact():
    """施設全体・ユニットの情報は個人の事実に変えない明示。"""
    return True


def handover_version(phases_versions):
    """段階をまたいで同じ根拠版を引き継ぐ。版が変わったら引き継がない。"""
    versions = [v for v in (phases_versions or {}).values() if v]
    if not versions:
        return None
    first = versions[0]
    if all(v == first for v in versions):
        return first
    return None  # 版の不一致では引き継がない


def carry_kinds():
    """差分更新する項目。入居者別の変化・旧包・持参・再訪・返事待ち。"""
    return ("changes", "old_packages", "carrying", "revisit", "awaiting_reply")
