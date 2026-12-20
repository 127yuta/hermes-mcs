"""意味解析の要約段の意味世代と分割要約: 事実候補を回に分ける・回ごとの指示と schema・結合・途中結果の保存。

The summary meaning generation is the one hand-raised number for what a
stored summary means (its prompt, output schema and request shape). It is
deliberately outside ``semantic_store.bundle_fingerprint``: the generation-1
prompt literals (``semantic_llm._SUMMARY_PROMPT`` and ``_REPAIR_SUFFIX``) stay
there byte for byte as compatibility tokens, so raising the generation never
invalidates the facts, assessments or the summaries readers show today. A
summary of an older generation stays current until its replacement is written;
``semantic_runtime.execution_generation`` names generations from 2 on so the
existing bounded reprocess queue re-runs the completed jobs.

Generation 2 summarizes the fact candidates in bounded parts. The fixed
instruction goes first as the system part (one byte-identical prefix for every
summary request), each part asks only for its own candidates under a schema
that enumerates their numbers, and the code joins the parts. A part stopped
by its output ceiling is split in half; only one candidate that still does not
fit makes the no-claims stub. Each answered part is stored so a later job
resumes where a deadline stopped this one.
"""
from __future__ import annotations

import json

SUMMARY_MEANING_GENERATION = 2

# Stored meta key of a summary-stage row written under generation 2 or later.
# Absent means generation 1, so generation-1 receipts keep their exact meta.
META_KEY = "summary_meaning_generation"

# One answered part of a generation-2 summary (resumable progress).
KIND_SUMMARY_CHUNK = "semantic_summary_chunk"

# Output sizing of one part, from the measured summaries (design note
# 2026-12-17): about one claim per fact and 115 output tokens per fact at
# p99, plus a fixed JSON frame and the bounded limitations.
TOKENS_PER_FACT = 115
FRAME_TOKENS = 150
LIMITATION_TOKENS = 250

# Schema bounds of one part. Reaching one is read as a cut answer.
CLAIM_TEXT_MAX = 80
CLAIM_REFS_MAX = 4
CLAIMS_EXTRA = 2
LIMITATIONS_MAX = 5
LIMITATION_TEXT_MAX = 60


# Generation-2 fixed instruction, sent as the system part of every summary
# request (one byte-identical prefix the server can keep). Its wording is this
# generation's meaning: change it only together with a new generation.
SUMMARY_SYSTEM = """あなたは在宅医療チャット記録の要約器です。対象投稿と同一スレッド文脈、
検証済み事実候補から、全セクション共通のclaim構造を持つJSONのみ出力してください。
事実候補が多い投稿は複数の回に分けて要約し、回ごとの結果はプログラムが結合します。

ルール:
文体:
- claim text は体言止めか短い常体にする。です・ます調、前置き、言い換え、繰り返しを書かない
- 1文に1つの事柄。全角40字前後を目安に、誰・何・いつ・数値・次にすることが分かる短さにする
- 数値・薬剤名・日付・単位、否定・取消・予定・伝聞・本人以外の区別は必ず残す
- 「記録なし」と「対応なし」を混同しない。未取得・取得失敗は明示する
- 各claimは {"section","text","claim_kind","fact_refs","status","polarity"}
- 一つのclaimは一つの対象・事象・時点。複数薬剤や複数時点は別claimに分割する
- section: medication|status|pharmacy|followup|progress|flow|other
- claim_kind: reported_fact|inference|limitation
- status: considered|planned|order_reported|execution_reported|cancelled|not_stated|conflicting
- polarity: affirmed|negated|uncertain
- fact_refs: この回の事実候補の番号（一覧に書かれた番号のまま）の配列。reported_factは必須で空は不可。一覧に無い番号は使わない
- この回の事実候補は、どれも少なくとも1つのclaimで参照する
- claimの内容は fact_refs が指す候補の statement の言い換えに留める。
  候補に無い数値・主体・時制・推測をclaimに追加しない
- 「数量表記」が付いた候補は、その候補1つだけを fact_refs に持つclaimにし、
  数量表記の数値と単位をすべて原文の表記のまま text に書く。換算・合算・省略をしない
- 対象時点の情報として書く（現在の診察結果と断定しない）
- 「対応不要」を既定にしない。この回の候補に関わる未記載だけを limitations に書く（5件以内、各60字未満）
- 本文にあってもこの回の一覧に無い内容は別の回で扱う。claimにもlimitationsにも書かない。
  ただし回が「1/1」のときに限り、事実候補の無い本文の内容は claim にせず limitations に「〜は事実候補なし」と書く
- 依頼の確認提案は原文の依頼と分け、claim_kind="inference" とする
- 命題評価は別系統の参考信号 — そのまま断定に使わず、claimの真偽は
  必ず本文と事実候補から判断する
- claim の text は80字未満、fact_refs は3件以内にする

出力は {"claims":[...], "limitations":[...]} のJSON objectを1つだけ。
"""

# Generation-2 variable part of one summary request, after SUMMARY_SYSTEM.
SUMMARY_PART = """回: %s
対象投稿:
<<<
%s
>>>
同一スレッド文脈:
<<<
%s
>>>
事実候補(番号付き):
%s
命題評価(参考):
%s

{"claims":[...], "limitations":[...]} のみ出力。
JSON:"""


def summary_meaning_generation() -> int:
    """The summary meaning generation this code writes."""
    return SUMMARY_MEANING_GENERATION


def row_generation(meta) -> int:
    """Summary meaning generation one stored summary-stage row was written under."""
    value = meta.get(META_KEY) if isinstance(meta, dict) else None
    return value if type(value) is int and value >= 1 else 1


def row_current(meta) -> bool:
    """Whether a stored summary-stage row belongs to the generation this code writes."""
    return row_generation(meta) == summary_meaning_generation()


def generation_meta() -> dict:
    """Meta to add to a summary-stage row written now (empty for generation 1)."""
    generation = summary_meaning_generation()
    return {} if generation == 1 else {META_KEY: generation}


def facts_per_part(output_cap: int) -> int:
    """Fact candidates one part may carry so its expected answer fits ``output_cap``."""
    return max(1, (int(output_cap) - FRAME_TOKENS - LIMITATION_TOKENS) // TOKENS_PER_FACT)


def plan_parts(facts: list, per_part: int) -> list[list[int]]:
    """Split fact indexes into parts of at most ``per_part``, deterministically.

    Facts naming the same drug stay together in the part of their first
    mention (a group larger than one part is split in order); the global
    numbering is kept, so a part's claims cite the same numbers as the
    whole list."""
    per_part = max(1, int(per_part))
    groups: dict = {}
    order: list = []
    for index, fact in enumerate(facts):
        drug = fact.get("drug_ref") if isinstance(fact, dict) else None
        key = ("drug", drug.strip()) if isinstance(drug, str) and drug.strip() else ("fact", index)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(index)
    parts: list[list[int]] = []
    current: list[int] = []
    for key in order:
        group = groups[key]
        if len(current) + len(group) > per_part and current:
            parts.append(current)
            current = []
        while len(group) > per_part:
            parts.append(group[:per_part])
            group = group[per_part:]
        current.extend(group)
    if current or not parts:
        parts.append(current)
    return parts


def split_part(part: list[int], limit: int | None = None) -> list[list[int]]:
    """Halve one cut part (or cut it to ``limit`` when that is smaller)."""
    size = max(1, len(part) // 2)
    if limit is not None:
        size = max(1, min(size, int(limit)))
    return [part[i:i + size] for i in range(0, len(part), size)]


def part_schema(part: list[int], sections, claim_kinds, statuses, polarities) -> dict:
    """The response schema of one part: only its own fact numbers, bounded sizes."""
    refs = {"type": "array", "items": {"type": "integer", "enum": list(part)},
            "maxItems": CLAIM_REFS_MAX} if part else {"type": "array", "maxItems": 0}
    return {
        "type": "object", "additionalProperties": False,
        "properties": {
            "claims": {"type": "array", "maxItems": len(part) + CLAIMS_EXTRA, "items": {
                "type": "object", "additionalProperties": False,
                "properties": {
                    "section": {"type": "string", "enum": list(sections)},
                    "text": {"type": "string", "minLength": 1, "maxLength": CLAIM_TEXT_MAX},
                    "claim_kind": {"type": "string", "enum": list(claim_kinds)},
                    "fact_refs": refs,
                    "status": {"type": "string", "enum": list(statuses)},
                    "polarity": {"type": "string", "enum": list(polarities)}},
                "required": ["section", "text", "claim_kind", "fact_refs", "status", "polarity"]}},
            "limitations": {"type": "array", "maxItems": LIMITATIONS_MAX,
                            "items": {"type": "string", "maxLength": LIMITATION_TEXT_MAX}}},
        "required": ["claims", "limitations"]}


def answer_at_bound(claims: list, limitations: list, part: list[int]) -> bool:
    """Whether a parsed part answer reached a schema bound (a grammar-cut answer).

    The grammar closes the JSON at a bound, so a cut answer looks complete;
    taking it would turn "not obtained" into "absent". Only the exact bound
    counts: a longer value can only come from an unconstrained fallback form.
    The limitations count is exempt — the parts' notes are capped anyway.
    So is the claims count of a part that cannot be split (one candidate or
    none): its claims are whole and cite that candidate, so splitting cannot
    help and the stub would lose a usable answer."""
    if len(part) > 1 and len(claims) == len(part) + CLAIMS_EXTRA:
        return True
    for claim in claims:
        if not isinstance(claim, dict):
            continue
        text = claim.get("text")
        refs = claim.get("fact_refs")
        if isinstance(text, str) and len(text) == CLAIM_TEXT_MAX:
            return True
        if isinstance(refs, list) and len(refs) == CLAIM_REFS_MAX:
            return True
    return any(isinstance(item, str) and len(item) == LIMITATION_TEXT_MAX for item in limitations)


def merge_limitations(parts: list[list]) -> list:
    """Join the parts' limitations in part order without repeating one."""
    seen, out = set(), []
    for items in parts:
        for item in items:
            if item not in seen:
                seen.add(item)
                out.append(item)
    return out


def part_key(model: str, prompt: str, cap: int, schema: dict | None) -> str:
    """Identity of one part request: its exact text, ceiling, form and generation."""
    from mcs_util import payload_hash
    return payload_hash({"generation": summary_meaning_generation(), "model": model,
                         "prompt": prompt, "cap": cap, "schema": schema})


class PartStore:
    """Stored answers of one target's summary parts under its fingerprint and policy.

    A stored part is reused only while it belongs to the current unfinished
    summary attempt (written after the latest summary, candidate or repair row
    for this message), matches the input fingerprint, the policy, the
    publication mode, the target revision and this generation, and its producer
    is still accepted (a local result only for the local model that wrote it)."""

    def __init__(self, ledger, project_id: int, message_id: int, fp: str, policy: str,
                 revision, guard=None, *, publication_mode: str | None = None):
        self.ledger, self.project_id, self.message_id = ledger, project_id, message_id
        self.fp, self.policy, self.revision, self.guard = fp, policy, revision, guard
        self.publication_mode = publication_mode

    def _attempt_floor(self) -> int:
        from semantic_policy import KIND_CANDIDATE, KIND_REPAIR, KIND_SUMMARY
        row = self.ledger.db.execute(
            "SELECT COALESCE(MAX(artifact_id), 0) FROM artifacts "
            "WHERE kind IN (?,?,?) AND project_id=? AND message_id=?",
            (KIND_SUMMARY, KIND_CANDIDATE, KIND_REPAIR, self.project_id, self.message_id)).fetchone()
        return int(row[0] or 0) if row is not None else 0

    def load(self, key: str):
        """Return the stored answer or split instruction for this request, if any."""
        import semantic_store
        from inference_version import is_current
        from mcs_util import loads_dict
        import artifact_content
        floor = self._attempt_floor()
        rows = self.ledger.db.execute(
            "SELECT content,meta,model FROM artifacts WHERE kind=? AND project_id=? AND message_id=? "
            "AND artifact_id>? ORDER BY artifact_id DESC",
            (KIND_SUMMARY_CHUNK, self.project_id, self.message_id, floor))
        for row in rows:
            meta = loads_dict(row["meta"])
            if (meta is None or meta.get("part_key") != key or not is_current(meta)
                    or meta.get("fingerprint") != self.fp or meta.get("policy_fingerprint") != self.policy
                    or meta.get("target_revision") != self.revision or not row_current(meta)
                    or (self.publication_mode is not None
                        and meta.get("publication_mode") != self.publication_mode)):
                continue
            if not semantic_store.producer_current(KIND_SUMMARY_CHUNK, row["model"], meta):
                return None
            content = loads_dict(artifact_content.json_text(row["content"]))
            if content is not None and "split_size" in content:
                size = content["split_size"]
                return {"split_size": size} if type(size) is int and size > 0 else None
            if (content is None or not isinstance(content.get("claims"), list)
                    or not isinstance(content.get("limitations"), list)):
                return None
            providers = meta.get("provider_provenance", {}).get("providers")
            requests = meta.get("inference_requests")
            return {"claims": content["claims"], "limitations": content["limitations"],
                    "providers": providers if isinstance(providers, list) else [],
                    "requests": ([item for item in requests if isinstance(item, str)]
                                 if isinstance(requests, list) else []),
                    "model": row["model"] if isinstance(row["model"], str) and row["model"] else None}
        return None

    def save(self, key: str, claims: list, limitations: list, provider: str | None) -> None:
        """Record one answered part so a later pass resumes after it."""
        self._save(key, {"claims": claims, "limitations": limitations}, provider)

    def save_split(self, key: str, size: int) -> None:
        """Keep the subdivision, never the rejected or incomplete response."""
        self._save(key, {"split_size": size}, None)

    def _save(self, key: str, content: dict, provider: str | None) -> None:
        import semantic_transport
        from inference_version import CURRENT_VERSION, VERSION_KEY
        if self.guard is not None:
            self.guard("summary_chunk")
        meta = {VERSION_KEY: CURRENT_VERSION, "inference_requests": semantic_transport.inference_requests(),
                "fingerprint": self.fp, "policy_fingerprint": self.policy,
                "target_revision": self.revision, "part_key": key,
                "provider_provenance": {"version": 1, "stage": "summary_chunk",
                                        "providers": [provider] if provider else [],
                                        "complete": bool(provider)},
                **generation_meta()}
        if self.publication_mode is not None:
            meta["publication_mode"] = self.publication_mode
        self.ledger.artifact_add(
            KIND_SUMMARY_CHUNK,
            json.dumps(content, ensure_ascii=False),
            project_id=self.project_id, message_id=self.message_id,
            model=semantic_transport.llm_model(),
            meta=meta)
