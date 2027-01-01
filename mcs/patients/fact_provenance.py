"""事実の出所契約（#2053）: 患者コンテキストの事実に結ぶ原典・時点・有効期間・訂正関係の型。

職種別の患者状態（#1973 の宣言）と原典照合を両立させるため、事実1件がどの原典のどの版の
どの位置から来て、いつ起き・いつ把握され・いつまで有効で、誰の伝聞か・何の用途か・
どこまで共有できるか・どの事実を訂正するかを、1つの形で結ぶ。第二の患者DBは作らず、
この形は既存の公開スナップショットと台帳への参照だけを持つ（値の複製ではない）。

主語・同意・発生時刻を把握日時で補わない: 分からないものは分からないまま渡し、
当時・後着・時刻不明・失効の分離だけをここで決める。#2079 が認可後の一括読取に、
#2080 が集約範囲外の区別に、#2081 が二次利用の制限にこの型を使う。
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import re

# 参照の10領域。所有元（職種モジュール）とは別の軸で、事実がどの業務領域の材料かを示す。
DOMAINS = (
    "basic",            # 基本
    "living",           # 生活
    "medical",          # 医療
    "prescription",     # 処方
    "medication_support",  # 服薬支援
    "other_professions",   # 他職種
    "visits_and_wishes",   # 訪問と意向
    "future_plans",     # 将来予定
    "unresolved",       # 未解決
    "interventions",    # 介入結果
)

# 出所の時点の分離。当時=発生時刻が分かり投稿と同じ時系列に置ける、後着=発生は過去で把握が遅れた、
# 時刻不明=発生時点を結べない、失効=有効期間を外れた・訂正された・範囲を外れた。
TEMPORAL_CLASSES = ("at_time", "late_arrival", "time_unknown", "expired")

USES = ("visit_prep", "record", "document", "search", "extraction", "notification", "question")
SHARE_SCOPES = ("office", "profession", "care_team", "patient_family")

_HASH = re.compile(r"[0-9a-f]{16,64}")


@dataclass(frozen=True)
class Provenance:
    """事実1件の出所。値ではなく参照を持ち、採否を再現できる原典へたどれる単位。

    ``source_id`` は原典の識別（投稿ID・書類ID・台帳の行ID）、``source_version`` はその版。
    ``position`` は原典内の該当位置（文字スパン等、なければ None）。
    ``occurred_at`` は出来事の時点、``recorded_at`` は把握された時点（epoch秒、不明は None）。
    ``valid_until`` を過ぎた事実は失効と読む。``hearsay`` は伝聞元（direct なら None）。
    ``use`` と ``share_scope`` はこの参照が許される用途と共有範囲。
    ``corrects`` は訂正する先行事実の fingerprint（なければ None）。
    """
    source_id: str
    source_version: str
    domain: str
    owner: str
    position: tuple | None = None
    occurred_at: float | None = None
    recorded_at: float | None = None
    valid_until: float | None = None
    hearsay: str | None = None
    use: str = "record"
    share_scope: str = "office"
    corrects: str | None = None

    def __post_init__(self):
        if (not isinstance(self.source_id, str) or not self.source_id
                or not isinstance(self.source_version, str) or not self.source_version
                or self.domain not in DOMAINS
                or not isinstance(self.owner, str) or not re.fullmatch(r"[a-z][a-z0-9]{1,30}", self.owner)
                or self.position is not None and (not isinstance(self.position, tuple) or len(self.position) != 2
                                                  or any(type(x) is not int or x < 0 for x in self.position))
                or any(x is not None and (type(x) not in (int, float) or not math.isfinite(x))
                       for x in (self.occurred_at, self.recorded_at, self.valid_until))
                or self.hearsay is not None and not isinstance(self.hearsay, str)
                or self.use not in USES
                or self.share_scope not in SHARE_SCOPES
                or self.corrects is not None and (not isinstance(self.corrects, str)
                                                  or not _HASH.fullmatch(self.corrects))):
            raise ValueError("malformed provenance")

    def definition(self):
        out = {"source_id": self.source_id, "source_version": self.source_version,
               "domain": self.domain, "owner": self.owner, "use": self.use,
               "share_scope": self.share_scope}
        if self.position is not None:
            out["position"] = list(self.position)
        for key, value in (("occurred_at", self.occurred_at), ("recorded_at", self.recorded_at),
                           ("valid_until", self.valid_until), ("hearsay", self.hearsay),
                           ("corrects", self.corrects)):
            if value is not None:
                out[key] = value
        return out


def frozen(definition):
    """Rebuild a Provenance from its JSON-stable definition, or None when malformed."""
    try:
        if not isinstance(definition, dict) or set(definition) - {
                "source_id", "source_version", "domain", "owner", "use", "share_scope",
                "position", "occurred_at", "recorded_at", "valid_until", "hearsay", "corrects"}:
            return None
        position = definition.get("position")
        return Provenance(
            definition.get("source_id"), definition.get("source_version"),
            definition.get("domain"), definition.get("owner"),
            tuple(position) if isinstance(position, (list, tuple)) else None,
            definition.get("occurred_at"), definition.get("recorded_at"), definition.get("valid_until"),
            definition.get("hearsay"), definition.get("use", "record"),
            definition.get("share_scope", "office"), definition.get("corrects"))
    except (TypeError, ValueError):
        return None


def temporal_class(prov: Provenance, evaluation_time, *, corrected=False, scope_lost=False) -> str:
    """当時・後着・時刻不明・失効の分離。判定は evaluation_time に対して行い、経過日数では決めない。

    失効は事実の側の理由（有効期限切れ・訂正済み・共有範囲の喪失）だけで決める。
    時刻不明は発生時点が結べないことで、把握時刻で補わない。
    後着は発生と把握に有意なずれ（投稿と出来事の時系列が異なる）があること。
    """
    if corrected or scope_lost:
        return "expired"
    if prov.valid_until is not None and evaluation_time is not None and evaluation_time > prov.valid_until:
        return "expired"
    if prov.occurred_at is None:
        return "time_unknown"
    if prov.recorded_at is not None and prov.recorded_at - prov.occurred_at > 86400:
        # 出来事から把握まで1日を超えるずれは後着と読む。発生時刻そのものは分かっている。
        return "late_arrival"
    return "at_time"


def usable_during_regeneration(prov: Provenance, evaluation_time, *, published=True, corrected=False):
    """新版の生成中に旧公開の事実を使えるかを事実単位で判定する。

    公開版にある事実は、生成中の版に置き換わる予定でも、失効していなければ使える。
    使える理由（published / published_update_pending）を返し、使えなければ None。
    """
    if not published:
        return None
    cls = temporal_class(prov, evaluation_time, corrected=corrected)
    if cls == "expired":
        return None
    return "published"


_DOMAIN_BY_KEY = {
    # 患者状態の宣言キー（#1973 の9項目を含む）から参照領域への写し。宣言にないキーは領域を推測しない。
    "medication": "medication_support", "nutrition": "living", "excretion": "living",
    "pain": "medical", "sleep": "living", "mobility": "living", "assistance": "living",
    "patient_wish": "visits_and_wishes", "family_wish": "visits_and_wishes", "unknown_wish": "visits_and_wishes",
}


def from_state_item(report):
    """患者状態の行（``patient_state_items`` の出力）から出所を引く。引けない要素は None のまま残す。

    行の message_id・content_hash・posted_at_ts・fingerprint・parent_fingerprint は既存の
    出所の結びで、この関数は値を複製せず参照の形へ並べ直すだけ。版は content_hash、
    訂正関係は parent_fingerprint から引く。発生時刻は行が結べない限り None（把握日時で補わない）。
    """
    if not isinstance(report, dict):
        return None
    message_id = report.get("message_id")
    content_hash = report.get("content_hash")
    if type(message_id) is not int or not isinstance(content_hash, str) or not content_hash:
        return None
    owner = report.get("owner")
    if not isinstance(owner, str) or not owner:
        owner = "pharmacy"  # 旧形式の行は所有元を持たず、薬局の歴史的な行と読む
    key = report.get("key")
    domain = _DOMAIN_BY_KEY.get(key, "unresolved" if key else "basic")
    posted = report.get("posted_at_ts")
    if type(posted) not in (int, float):
        posted = report.get("posted_at") if type(report.get("posted_at")) in (int, float) else None
    corrects = report.get("parent_fingerprint")
    return Provenance(
        str(message_id), content_hash, domain, owner,
        tuple(report["evidence_span"]) if isinstance(report.get("evidence_span"), (list, tuple))
        and len(report["evidence_span"]) == 2 else None,
        None, float(posted) if posted is not None else None,
        None, report.get("source_kind") if report.get("source_kind") in ("hearsay", "patient_said", "quoted") else None,
        "record", "office", corrects if isinstance(corrects, str) and _HASH.fullmatch(corrects) else None)
