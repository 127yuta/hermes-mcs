"""OCR・MCS投稿・台帳メモの候補を共通の包み（envelope）に載せる規則（#939 の契約層）。

候補の器（suggestions と propose_tx / decide_tx）は #631 で入っている。
ここでは出どころの違う候補が同じ形で器に入るように、包みの項目と重複キーの
決め方を1か所に置く。個別の判断（何を候補にするか）は共通層へ移さない。

決めごと:
- 包みの項目: source_kind（ocr/post/memo/import）、origin_ref（原本の参照）、
  origin_version（原本の版）、span（根拠の位置）、subject（対象）、
  candidate_kind、payload、created_at、dedupe_key。
- 重複キーは source_kind・origin_ref・origin_version・span・candidate_kind・
  対象の識別子・対象の項目（例: 薬）から作る。人の判断や本文は入れない。
  - 同じ根拠の再取込 → 同じキー → 器が既存の行を返し二重に出ない
  - 1投稿に2人 → subject が違うので別の候補。片方の採用で他方は消えない
  - 同じ人の2薬 → 対象の項目が違うので別の候補
  - 訂正版 → origin_version が変わるので新しいキー。旧版の包みは失効し、
    旧版の再取得で最新版を上書きしない
  - 却下のあと新しい事実 → span か版が違うので新しいキーで出せる。
    同じ包みの再承認は器が既存行を返すので起きない
- 人が accept/reject するまで台帳へ反映しないのは器の契約。ここでは包みに
  ledger_write を持たせないことで構造的に保つ。
- AI が作った文を次の原典にしない: 包みの origin_ref は原本の参照だけを取り、
  候補や下書きの参照を受け付けない。
"""
import hashlib
import json

SOURCE_KINDS = ("ocr", "post", "memo", "import")
# 候補・下書きなど人やAIが作ったものを原典にしてはいけない種別
DERIVED_KINDS = ("candidate", "draft", "suggestion", "envelope")


def dedupe_key(source_kind, origin_ref, origin_version, span, candidate_kind, subject, target=""):
    """重複キー。根拠が同じなら同じ、何か1つ違えば別の候補になる。"""
    parts = [source_kind, str(origin_ref), str(origin_version),
             json.dumps(span or [], separators=(",", ":")), candidate_kind,
             str(subject or ""), str(target or "")]
    raw = "|".join(parts)
    return hashlib.sha256(raw.encode()).hexdigest()[:48]


def wrap(*, source_kind, origin_ref, origin_version, span, candidate_kind,
         subject, payload, created_at, target="", mechanism=""):
    """候補を共通の包みにする。propose_tx へそのまま渡せる形を返す。"""
    if source_kind not in SOURCE_KINDS:
        raise ValueError("unknown_source_kind")
    if source_kind in DERIVED_KINDS or str(origin_ref).startswith(DERIVED_KINDS):
        raise ValueError("derived_origin")
    key = dedupe_key(source_kind, origin_ref, origin_version, span, candidate_kind, subject, target)
    envelope = {
        "kind": candidate_kind,
        "patient_id": subject if isinstance(subject, int) else None,
        "payload": {"target": target, **(payload or {})},
        "evidence": {"source_kind": source_kind, "origin_ref": str(origin_ref),
                     "origin_version": origin_version, "span": span,
                     "created_at": created_at},
        "dedupe_key": key,
        "mechanism": mechanism,
    }
    return envelope


def propose_args(envelope):
    """propose_tx(db, ...) への引数にほぐす。"""
    return (envelope["kind"], envelope["patient_id"], envelope["payload"],
            envelope["evidence"], envelope["dedupe_key"])


def is_current(envelope, current_versions):
    """包みが最新か。原本の版が進んでいれば旧版は失効（current でない）。

    current_versions: origin_ref -> 最新の版。旧版の再取得で最新版を
    上書きしないため、版が進んでいる包みは採用の提示から外す判断材料に使う。
    """
    latest = current_versions.get(envelope["evidence"]["origin_ref"])
    if latest is None:
        return True  # 原本がまだ知られていない=失効と断定しない
    return envelope["evidence"]["origin_version"] == latest


def expiry_note(envelope, current_versions):
    """失効の説明。根拠へ戻れる情報を残す。"""
    if is_current(envelope, current_versions):
        return None
    return {"reason": "origin_superseded",
            "message": "元の投稿や文書が新しい版に変わっています。",
            "origin_ref": envelope["evidence"]["origin_ref"],
            "stale_version": envelope["evidence"]["origin_version"],
            "current_version": current_versions[envelope["evidence"]["origin_ref"]]}
