"""派生文の出所と利用制限の伝播（#2081）。

録音由来の発言を手で整えた文、NSIPS の処方と合わせた記録、要約やコピーを経た文が、
翌日の質問応答や文書へ使われるとき、元の制限を失わないための契約。元資料の種類・版・目的・
許可・同意世代を参照で結び、引用からの編集・連結・コピー・保存再開で出所が不明なら
外部推論へは送らない。台帳OCRをMCS原文へ逆流させない。推論先の可否と人による文書提供の
可否は別の問いとして評価する。
"""
from __future__ import annotations

from dataclasses import dataclass

# 元資料の種類。録音系とNSIPSは常にローカル限定で、事業所の一般設定が外部を許しても外へ出ない。
SOURCE_KINDS = ("transcript", "nsips", "ocr_document", "manual_entry", "chat_post", "record", "derived")

# 常に外部推論を禁じる出所。混在した派生はこの制限を失わない。
LOCAL_ONLY_KINDS = frozenset({"transcript", "nsips"})

ROUTES = ("local_inference", "external_inference", "document_provision", "search", "question")


@dataclass(frozen=True)
class Derivation:
    """派生文1件の出所。値ではなく元資料への参照を持つ。

    ``sources`` は元資料の (kind, source_id, version) の組。混在なら複数持つ。
    ``consent_generation`` は同意の世代で、撤回後の世代は利用できない。
    ``routes`` はこの派生が使える経路。出所が不明なら external_inference を含まない。
    """
    sources: tuple
    consent_generation: int
    routes: frozenset
    purpose: str = "record"

    def __post_init__(self):
        if (not isinstance(self.sources, tuple) or not self.sources
                or any(not isinstance(src, tuple) or len(src) != 3
                       or src[0] not in SOURCE_KINDS
                       or not isinstance(src[1], str) or not src[1]
                       or not isinstance(src[2], str) or not src[2] for src in self.sources)
                or type(self.consent_generation) is not int or self.consent_generation < 0
                or not isinstance(self.routes, frozenset) or not set(self.routes) <= set(ROUTES)
                or not isinstance(self.purpose, str)):
            raise ValueError("malformed derivation")

    def definition(self):
        return {"sources": [list(src) for src in self.sources],
                "consent_generation": self.consent_generation,
                "routes": sorted(self.routes), "purpose": self.purpose}


def frozen(definition):
    try:
        if not isinstance(definition, dict) or set(definition) - {"sources", "consent_generation", "routes", "purpose"}:
            return None
        return Derivation(tuple(tuple(src) for src in definition.get("sources") or ()),
                          definition.get("consent_generation"), frozenset(definition.get("routes") or ()),
                          definition.get("purpose", "record"))
    except (TypeError, ValueError):
        return None


def leaf(kind, source_id, version, *, consent_generation=0, routes=ROUTES, purpose="record"):
    """元資料そのものの出所。ローカル限定の種類は外部推論の経路を最初から持たない。"""
    allowed = frozenset(r for r in routes if not (kind in LOCAL_ONLY_KINDS and r == "external_inference"))
    return Derivation(((kind, source_id, version),), consent_generation, allowed, purpose)


def derive(parents, *, purpose=None):
    """引用からの編集・連結・コピーで派生した文の出所。制限は緩和されず、許可は共通範囲だけ。

    混在時は全ての元が許す経路だけが残る。1件でもローカル限定の出所を含めば外部推論は外れる。
    同意世代は最も古いものに合わせる（新しい同意で古い制限を解除しない）。
    """
    parents = tuple(parents)
    if not parents or any(not isinstance(p, Derivation) for p in parents):
        raise ValueError("derivation_requires_known_sources")
    sources = tuple(src for parent in parents for src in parent.sources)
    common = frozenset.intersection(*(p.routes for p in parents))
    if any(src[0] in LOCAL_ONLY_KINDS for src in sources):
        common = common - {"external_inference"}
    return Derivation(sources, min(p.consent_generation for p in parents), common,
                      purpose or parents[0].purpose)


def unknown_origin(*, purpose="record"):
    """出所の分からない文。外部推論へは送れず、原本の確認へ戻す経路だけを持つ。

    参照を持たないため sources はダミーを置かず表せない。復元不能な入力はこの形を作らず、
    呼出側は出所不明として external_permitted=False だけを必要とする。
    """
    return Derivation((("derived", "unknown", "unknown"),), 0,
                      frozenset({"document_provision", "search"}) & frozenset(ROUTES) - {"external_inference"},
                      purpose)


def external_permitted(derivation, *, consent_generation=None):
    """外部推論へ送ってよいか。同意の撤回（世代が進んだ）後は送らない。"""
    if not isinstance(derivation, Derivation):
        return False  # 出所不明は送らない
    if "external_inference" not in derivation.routes:
        return False
    if consent_generation is not None and derivation.consent_generation < consent_generation:
        return False  # 同意が撤回・更新された世代の資料は使わない
    return True


def inference_vs_provision(derivation):
    """推論先と人による文書提供を別に評価する。返り値は経路ごとの可否。"""
    if not isinstance(derivation, Derivation):
        return {"inference": False, "document_provision": False}
    return {"inference": "external_inference" in derivation.routes or "local_inference" in derivation.routes,
            "document_provision": "document_provision" in derivation.routes}
