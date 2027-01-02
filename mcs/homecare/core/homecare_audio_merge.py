"""単語時刻配列と話者区間を元の発言番号・文字を変えずに統合する決定規則を提供する。

既存の非重複な発言（``n``, ``start_sample``, ``end_sample``, ``text``）を一切改変せず、
VA08 の単語時刻配列と VA09/VA10 の重複可能な話者区間を O(W + D) のスイープラインで照合する。
単独（``single``）・重複（``overlap``）・不明（``unknown``）・未実行（``not_run``）・失敗（``failed``）を
厳密に区別し、同時発話は複数候補を保持して単一テキストを両話者へ複製しない。
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import math
import re
import time
from typing import Any

import homecare_audio_isolation as iso
from homecare_audio_diarizer import DiarizationOutput, DiarizationSegment
from mcs_util import payload_hash

MERGE_VERSION = 1
MERGE_RULE_NAME = "word_diarization_sweep_v1"

SAMPLE_RATE = iso.SAMPLE_RATE
MAX_SAMPLES = iso.MAX_SAMPLES

MERGE_STATES = frozenset({"ready", "not_run", "failed", "silent"})
WORD_KINDS = frozenset({"single", "overlap", "unknown", "not_run", "failed"})
SPAN_KINDS = frozenset({"single", "overlap", "unknown"})

_STORE_SPEAKER_RE = re.compile(r"^S[1-9][0-9]{0,2}$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
# 時刻補正の語に含まれなくても、話者の判定に影響しない区切り記号。
_SEPARATORS = frozenset("、。，．,.!?！？「」『』（）()・…")


@dataclass(frozen=True)
class MergeConfig:
    """単語・話者区間統合の版管理された決定規則パラメータ。"""

    version: int = MERGE_VERSION
    min_coverage_ratio: float = 0.5
    min_overlap_ratio: float = 0.25
    min_dominance_margin: float = 0.2

    def __post_init__(self) -> None:
        if type(self.version) is not int or self.version != MERGE_VERSION:
            raise ValueError("invalid_fields")
        for field_val in (self.min_coverage_ratio, self.min_overlap_ratio, self.min_dominance_margin):
            if isinstance(field_val, bool) or type(field_val) not in (int, float):
                raise ValueError("invalid_fields")
            if not math.isfinite(field_val):
                raise ValueError("invalid_fields")
        if not (0.0 < float(self.min_coverage_ratio) <= 1.0):
            raise ValueError("invalid_fields")
        if not (0.0 < float(self.min_overlap_ratio) <= 1.0):
            raise ValueError("invalid_fields")
        if not (0.0 <= float(self.min_dominance_margin) <= 1.0):
            raise ValueError("invalid_fields")

    @property
    def rule_digest(self) -> str:
        return payload_hash({
            "rule": MERGE_RULE_NAME,
            "version": self.version,
            "min_coverage_ratio": round(float(self.min_coverage_ratio), 6),
            "min_overlap_ratio": round(float(self.min_overlap_ratio), 6),
            "min_dominance_margin": round(float(self.min_dominance_margin), 6),
        })


# 台帳に登録できる統合の規則名と、承認時に変えられる値。実装のある規則だけを置く。
# asr_only は話者を付けない構成、overlap_weighted は下の merge_words_with_diarization を指す。
RULE_PARAMS: dict[str, frozenset[str]] = {
    "asr_only": frozenset(),
    "overlap_weighted": frozenset({"min_coverage_ratio", "min_overlap_ratio", "min_dominance_margin"}),
}


def config_from_rule(merge_rule: dict[str, Any]) -> MergeConfig:
    """登録された統合の規則と値を、統合処理の設定へ直す。登録時・評価・本番が同じ関数を使う。"""
    allowed = RULE_PARAMS.get(merge_rule["rule"])
    params = merge_rule.get("params") or {}
    if allowed is None or not set(params) <= allowed:
        raise ValueError("invalid_fields")
    return MergeConfig(**params)


@dataclass(frozen=True)
class MergedWord:
    """1 単語に対する話者帰属判定。unaligned 語の時刻は偽装せず ``None`` を維持する。"""

    word_index: int
    segment_n: int
    char_start: int
    char_end: int
    start_sample: int | None
    end_sample: int | None
    align_status: str
    kind: str
    speaker_label: str | None
    candidates: tuple[str, ...] = ()
    confidence: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "word_index": self.word_index,
            "segment_n": self.segment_n,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "start_sample": self.start_sample,
            "end_sample": self.end_sample,
            "align_status": self.align_status,
            "kind": self.kind,
            "speaker_label": self.speaker_label,
            "candidates": list(self.candidates),
            "confidence": self.confidence,
        }


@dataclass(frozen=True)
class SpeakerSpan:
    """元の発言番号 ``segment_n`` 内の文字部分範囲に対する話者区間。

    ``homecare_audio_diarization_store.save_diarization_tx`` と完全互換の項目を持つ。
    """

    segment_n: int
    char_start: int
    char_end: int
    start_sample: int
    end_sample: int
    speaker_label: str
    kind: str
    candidates: tuple[str, ...] = ()
    confidence: float | None = None

    def to_store_dict(self, *, audio_id: int | None = None) -> dict[str, Any]:
        """``save_diarization_tx`` が受け付けるスパン辞書を返す。"""
        out: dict[str, Any] = {
            "segment_n": self.segment_n,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "start_sample": self.start_sample,
            "end_sample": self.end_sample,
            "speaker_label": self.speaker_label,
            "kind": self.kind,
            "candidates": list(self.candidates),
            "confidence": self.confidence,
        }
        if audio_id is not None:
            out["audio_id"] = audio_id
        return out


@dataclass(frozen=True)
class MergeMetrics:
    """スイープライン統合の処理量とピーク使用量の計測結果。"""

    word_count: int
    aligned_word_count: int
    unaligned_word_count: int
    diar_segment_count: int
    comparisons: int
    peak_active_segments: int
    elapsed_ms: float
    single_words: int
    overlap_words: int
    unknown_words: int
    not_run_words: int
    failed_words: int

    def public(self) -> dict[str, Any]:
        return {
            "word_count": self.word_count,
            "aligned_word_count": self.aligned_word_count,
            "unaligned_word_count": self.unaligned_word_count,
            "diar_segment_count": self.diar_segment_count,
            "comparisons": self.comparisons,
            "peak_active_segments": self.peak_active_segments,
            "elapsed_ms": self.elapsed_ms,
            "single_words": self.single_words,
            "overlap_words": self.overlap_words,
            "unknown_words": self.unknown_words,
            "not_run_words": self.not_run_words,
            "failed_words": self.failed_words,
        }


@dataclass(frozen=True)
class MergeResult:
    """単語時刻と話者区間の統合結果。元の発言配列（n・文字列・サンプル境界）を不変に保つ。"""

    merge_version: int
    rule_digest: str
    state: str
    store_state: str
    diarization_config_digest: str | None
    diarization_adapter: str | None
    total_samples: int
    segments: tuple[dict[str, Any], ...]
    words: tuple[MergedWord, ...]
    spans: tuple[SpeakerSpan, ...]
    metrics: MergeMetrics
    unavailable_reason: str | None = None

    def to_store_spans(self, *, audio_id: int | None = None) -> list[dict[str, Any]]:
        """``homecare_audio_diarization_store.save_diarization_tx`` 用のスパン一覧を返す。"""
        if self.store_state != "ready":
            return []
        return [span.to_store_dict(audio_id=audio_id) for span in self.spans]

    def to_eval_segments(self) -> list[dict[str, Any]]:
        """独立採点器向けの区間一覧を返す（同時発話でもテキストを複製しない）。"""
        seg_map = {seg["n"]: seg for seg in self.segments}
        out: list[dict[str, Any]] = []
        for idx, span in enumerate(self.spans):
            seg = seg_map[span.segment_n]
            text = seg["text"][span.char_start:span.char_end]
            speaker = span.speaker_label if span.kind == "single" else "unknown"
            out.append({
                "utterance_id": f"m_{span.segment_n}_{idx}",
                "acoustic_speaker": speaker,
                "speaker": speaker,
                "start_sec": span.start_sample / SAMPLE_RATE,
                "end_sec": span.end_sample / SAMPLE_RATE,
                "text": text,
                "scorable": True,
                "kind": span.kind,
                "candidates": list(span.candidates),
                "segment_n": span.segment_n,
                "char_start": span.char_start,
                "char_end": span.char_end,
            })
        return out

    def evidence(self) -> dict[str, Any]:
        """会話本文・ファイルパス・特徴量を含まない固定診断サマリを返す。"""
        return {
            "merge_version": self.merge_version,
            "rule_digest": self.rule_digest,
            "state": self.state,
            "store_state": self.store_state,
            "diarization_config_digest": self.diarization_config_digest,
            "diarization_adapter": self.diarization_adapter,
            "total_samples": self.total_samples,
            "segment_count": len(self.segments),
            "span_count": len(self.spans),
            "unavailable_reason": self.unavailable_reason,
            "metrics": self.metrics.public(),
        }


def _is_int(value: Any) -> bool:
    return type(value) is int


def _clone_segments(segments: Sequence[dict[str, Any]]) -> tuple[dict[str, Any], ...]:
    """元の発言辞書を変更せず不変コピーを返す。"""
    cloned: list[dict[str, Any]] = []
    for seg in segments:
        item = {
            "n": seg["n"],
            "start_sample": seg["start_sample"],
            "end_sample": seg["end_sample"],
            "text": seg["text"],
        }
        if "device" in seg:
            item["device"] = seg["device"]
        if "chunk_index" in seg:
            item["chunk_index"] = seg["chunk_index"]
        cloned.append(item)
    return tuple(cloned)


@dataclass(frozen=True)
class _DiarInterval:
    speaker_label: str
    start_sample: int
    end_sample: int


def _extract_diarization(
    diarization: DiarizationOutput | dict[str, Any] | None,
    total_samples: int,
) -> tuple[str, list[_DiarInterval], str | None, str | None, str | None]:
    """pyannote/FluidAudio 共通出力または辞書から統合入力を取り出し検証する。

    戻り値: ``(status, merged_intervals, config_digest, adapter, unavailable_reason)``
    """
    if diarization is None:
        return "not_run", [], None, None, "diarization_not_run"

    if isinstance(diarization, DiarizationOutput):
        if diarization.total_samples != total_samples:
            raise ValueError("invalid_fields")
        status = diarization.status
        raw_segs: Any = diarization.segments
        digest: str | None = diarization.config_digest
        adapter: str | None = diarization.adapter
        reason: str | None = diarization.unavailable_reason
    elif isinstance(diarization, dict):
        status = diarization.get("status", "ok")
        raw_segs = diarization.get("segments", [])
        digest = diarization.get("config_digest")
        adapter = diarization.get("adapter")
        reason = diarization.get("unavailable_reason")
        if digest is not None and (not isinstance(digest, str) or not _HEX64_RE.fullmatch(digest)):
            raise ValueError("invalid_fields")
    else:
        raise ValueError("invalid_fields")

    if status in ("not_run", "none"):
        return "not_run", [], digest, adapter, reason or "diarization_not_run"
    if status in ("failed", "unavailable", "cancelled"):
        return "failed", [], digest, adapter, reason or status
    if status == "silent":
        return "silent", [], digest, adapter, None
    if status != "ok":
        raise ValueError("invalid_fields")

    if not isinstance(raw_segs, (list, tuple)):
        raise ValueError("invalid_fields")

    parsed: list[tuple[int, int, str]] = []
    all_store_format = True
    for item in raw_segs:
        if isinstance(item, DiarizationSegment):
            label = item.speaker_label
            s_start = item.start_sample
            s_end = item.end_sample
        elif isinstance(item, dict):
            label = item.get("speaker_label")
            s_start = item.get("start_sample")
            s_end = item.get("end_sample")
        else:
            raise ValueError("invalid_fields")
        if not isinstance(label, str) or not iso.ANONYMOUS_SPEAKER_RE.fullmatch(label):
            raise ValueError("invalid_fields")
        if not _is_int(s_start) or not _is_int(s_end) or not (0 <= s_start < s_end <= total_samples):
            raise ValueError("invalid_fields")
        if not _STORE_SPEAKER_RE.fullmatch(label):
            all_store_format = False
        parsed.append((s_start, s_end, label))

    parsed.sort(key=lambda row: (row[0], row[1], row[2]))

    # すでに S1..S999 の形式であれば番号を保持し（全入替試験の検証互換）、
    # SPEAKER_00 等の場合は録音内の初出順に S1, S2, ... へ正規化する。
    if all_store_format:
        normalized = parsed
    else:
        label_map: dict[str, str] = {}
        normalized = []
        for s_start, s_end, raw_label in parsed:
            canon = label_map.get(raw_label)
            if canon is None:
                idx = len(label_map) + 1
                if idx > 999:
                    raise ValueError("invalid_fields")
                canon = f"S{idx}"
                label_map[raw_label] = canon
            normalized.append((s_start, s_end, canon))

    # 同一話者内の隣接・重複区間を統合し、スイープラインの同時アクティブ数を同時話者数以下に抑える。
    by_speaker: dict[str, list[tuple[int, int]]] = {}
    for s_start, s_end, spk in normalized:
        bucket = by_speaker.setdefault(spk, [])
        if bucket and s_start <= bucket[-1][1]:
            prev_s, prev_e = bucket[-1]
            bucket[-1] = (prev_s, max(prev_e, s_end))
        else:
            bucket.append((s_start, s_end))

    merged: list[_DiarInterval] = []
    for spk, spans in by_speaker.items():
        for s_start, s_end in spans:
            merged.append(_DiarInterval(speaker_label=spk, start_sample=s_start, end_sample=s_end))
    merged.sort(key=lambda iv: (iv.start_sample, iv.end_sample, iv.speaker_label))
    return "ok", merged, digest, adapter, None


def _classify_word_intersections(
    word_start: int,
    word_end: int,
    active: list[_DiarInterval],
    config: MergeConfig,
) -> tuple[str, str, tuple[str, ...], float | None, int]:
    """1 単語と現在アクティブな話者区間集合の交差から単独・重複・不明を決定する。"""
    word_len = word_end - word_start
    if word_len <= 0 or not active:
        return "unknown", "unknown", (), None, 0

    comparisons = 0
    speaker_cov: dict[str, int] = {}
    events: list[tuple[int, int]] = []

    for iv in active:
        comparisons += 1
        lo = word_start if word_start >= iv.start_sample else iv.start_sample
        hi = word_end if word_end <= iv.end_sample else iv.end_sample
        if hi <= lo:
            continue
        dur = hi - lo
        speaker_cov[iv.speaker_label] = speaker_cov.get(iv.speaker_label, 0) + dur
        events.append((lo, 1))
        events.append((hi, -1))

    if not speaker_cov:
        return "unknown", "unknown", (), None, comparisons

    # クリップ区間上の微小スイープで、総被覆長と 2 話者以上の同時重複長を厳密に算出する。
    events.sort(key=lambda ev: (ev[0], ev[1]))
    union_samples = 0
    multi_samples = 0
    cur_count = 0
    prev_pos = events[0][0]
    for pos, delta in events:
        if pos > prev_pos:
            dt = pos - prev_pos
            if cur_count >= 1:
                union_samples += dt
            if cur_count >= 2:
                multi_samples += dt
            prev_pos = pos
        cur_count += delta

    total_cov_ratio = union_samples / word_len
    if total_cov_ratio < config.min_coverage_ratio:
        # 根拠薄弱な語を最寄り話者へ強制割当しない。
        return "unknown", "unknown", (), None, comparisons

    multi_ratio = multi_samples / word_len
    if multi_ratio >= config.min_overlap_ratio:
        overlap_speakers = sorted(
            spk for spk, cov in speaker_cov.items()
            if (cov / word_len) >= config.min_overlap_ratio
        )
        if len(overlap_speakers) > iso.MAX_SPEAKER_CANDIDATES:
            # 全員を保存できないときは一部だけを採らず、元の発言を話者不明で残す。
            return "unknown", "unknown", (), None, comparisons
        if len(overlap_speakers) >= 2:
            conf = round(min(1.0, total_cov_ratio), 6)
            return "overlap", "overlap", tuple(overlap_speakers), conf, comparisons

    ranked = sorted(speaker_cov.items(), key=lambda pair: (-pair[1], pair[0]))
    top_spk, top_cov = ranked[0]
    second_cov = ranked[1][1] if len(ranked) > 1 else 0
    top_ratio = top_cov / word_len
    margin_ratio = (top_cov - second_cov) / word_len

    if top_ratio >= config.min_coverage_ratio and margin_ratio >= config.min_dominance_margin:
        conf = round(min(1.0, top_ratio), 6)
        return "single", top_spk, (top_spk,), conf, comparisons

    # 境界跨ぎの拮抗など確信できない語は不明に保つ。
    return "unknown", "unknown", (), None, comparisons


def _clamp_span_samples(
    start_s: int,
    end_s: int,
    seg_start: int,
    seg_end: int,
) -> tuple[int, int]:
    """スパンのサンプル境界を発言区間 ``[seg_start, seg_end)`` 内へ安全に収める。"""
    lo = max(seg_start, min(start_s, seg_end - 1))
    hi = min(seg_end, max(end_s, lo + 1))
    if hi <= lo:
        return seg_start, seg_end
    return lo, hi


def _build_spans_for_segment(
    seg: dict[str, Any],
    seg_words: list[MergedWord],
) -> list[SpeakerSpan]:
    """1 発言内の単語判定を文字部分範囲（``char_start``, ``char_end``）のスパン列へまとめる。"""
    seg_n = seg["n"]
    seg_start = seg["start_sample"]
    seg_end = seg["end_sample"]
    text_len = len(seg["text"])

    if not seg_words:
        return [
            SpeakerSpan(
                segment_n=seg_n,
                char_start=0,
                char_end=text_len,
                start_sample=seg_start,
                end_sample=seg_end,
                speaker_label="unknown",
                kind="unknown",
                candidates=(),
                confidence=None,
            )
        ]

    # 同じ (kind, speaker_label, candidates) を持つ連続語を 1 つのスパンへ結合する。
    groups: list[list[MergedWord]] = []
    for word in seg_words:
        key = (word.kind, word.speaker_label, word.candidates)
        if groups:
            prev = groups[-1][-1]
            prev_key = (prev.kind, prev.speaker_label, prev.candidates)
            if key == prev_key:
                groups[-1].append(word)
                continue
        groups.append([word])

    # 各グループのサンプル範囲（aligned 語があれば実時刻、なければ前後グループまたは発言全体）。
    raw_bounds: list[tuple[int | None, int | None]] = []
    for grp in groups:
        aligned_starts = [w.start_sample for w in grp if w.start_sample is not None]
        aligned_ends = [w.end_sample for w in grp if w.end_sample is not None]
        if aligned_starts and aligned_ends:
            raw_bounds.append((min(aligned_starts), max(aligned_ends)))
        else:
            raw_bounds.append((None, None))

    spans: list[SpeakerSpan] = []
    for idx, grp in enumerate(groups):
        first = grp[0]
        last = grp[-1]
        g_start, g_end = raw_bounds[idx]
        if g_start is None or g_end is None:
            # unaligned 語のみのグループは偽の単語時刻を作らず、発言内の許容境界へ収める。
            prev_end = seg_start
            for p in range(idx - 1, -1, -1):
                if raw_bounds[p][1] is not None:
                    prev_end = max(seg_start, min(raw_bounds[p][1], seg_end - 1))
                    break
            next_start = seg_end
            for nxt in range(idx + 1, len(groups)):
                if raw_bounds[nxt][0] is not None:
                    next_start = min(seg_end, max(raw_bounds[nxt][0], prev_end + 1))
                    break
            if next_start <= prev_end:
                g_start, g_end = seg_start, seg_end
            else:
                g_start, g_end = prev_end, next_start
        clamped_start, clamped_end = _clamp_span_samples(g_start, g_end, seg_start, seg_end)

        confs = [w.confidence for w in grp if w.confidence is not None]
        mean_conf = round(sum(confs) / len(confs), 6) if confs else None
        kind = first.kind if first.kind in SPAN_KINDS else "unknown"
        label = first.speaker_label if first.speaker_label is not None else "unknown"
        spans.append(
            SpeakerSpan(
                segment_n=seg_n,
                char_start=first.char_start,
                char_end=last.char_end,
                start_sample=clamped_start,
                end_sample=clamped_end,
                speaker_label=label,
                kind=kind,
                candidates=first.candidates,
                confidence=mean_conf,
            )
        )
    return spans


def merge_by_rule(
    segments: list[dict[str, Any]],
    words: list[dict[str, Any]] | None,
    diarize_rows: list[dict[str, Any]],
    total_samples: int,
    merge_rule: dict[str, Any],
    *,
    aligner_used: bool = False,
) -> MergeResult:
    """承認済み構成の統合の規則で、発言と話者分離の結果を統合する。評価と本番が同じ処理を通る。

    時刻補正のある構成（``aligner_used`` か、語が渡された場合）では、語が覆わない文字の話者を推定で埋めず、
    時刻なし（不明）にする。時刻補正の無い構成は、これまでどおり発言全体を1語とみなす。
    """
    if words:
        iso.validate_align(list(words), total_samples, asr_rows=list(segments), allow_empty=True)
    if words or aligner_used:
        merge_words = _cover_uncorrected_text(segments, words or [])
    else:
        merge_words = [
            {**_word_row(seg["n"], 0, len(seg["text"]), seg["start_sample"], seg["end_sample"]), "word_index": idx}
            for idx, seg in enumerate(segments)
        ]
    return merge_words_with_diarization(
        segments,
        merge_words,
        {"status": "ok", "segments": list(diarize_rows)},
        total_samples,
        config=config_from_rule(merge_rule),
    )


def _word_row(segment_n: int, char_start: int, char_end: int,
              start_sample: int | None = None, end_sample: int | None = None) -> dict[str, Any]:
    return {
        "segment_n": segment_n,
        "char_start": char_start,
        "char_end": char_end,
        "start_sample": start_sample,
        "end_sample": end_sample,
        "status": "unaligned" if start_sample is None else "aligned",
    }


def _cover_uncorrected_text(
    segments: Sequence[dict[str, Any]], words: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    """時刻補正の語が覆わない文字を、時刻なしの語として加える。発言の文字と番号は変えない。"""
    by_segment: dict[int, list[dict[str, Any]]] = {}
    for word in words:
        by_segment.setdefault(word["segment_n"], []).append(word)
    rows: list[dict[str, Any]] = []
    for seg in segments:
        text = seg["text"]
        position = 0
        for word in [*by_segment.get(seg["n"], []), None]:
            end = len(text) if word is None else word["char_start"]
            if any(not (ch.isspace() or ch in _SEPARATORS) for ch in text[position:end]):
                rows.append(_word_row(seg["n"], position, end))
            if word is not None:
                rows.append(dict(word))
                position = word["char_end"]
    return [{**row, "word_index": index} for index, row in enumerate(rows)]


def merge_words_with_diarization(
    segments: Sequence[dict[str, Any]],
    words: Sequence[dict[str, Any]],
    diarization: DiarizationOutput | dict[str, Any] | None,
    total_samples: int,
    *,
    config: MergeConfig | None = None,
) -> MergeResult:
    """単語時刻配列・話者区間・元の発言を O(W + D) のスイープラインで統合する。

    - 元の発言番号 ``n``・``text``・引用オフセットを 1 文字も変更しない。
    - 同時発話は複数候補（``candidates``）を保持し、単一テキストを両話者へ複製しない。
    - 根拠薄弱な語や ``unaligned`` 語は最寄り話者へ強制割当せず ``unknown`` とする。
    - 区間跨ぎ・声紋照合・職種推定は一切行わない。
    """
    t0 = time.monotonic()
    cfg = MergeConfig() if config is None else config
    if not isinstance(cfg, MergeConfig):
        raise ValueError("invalid_fields")
    if not _is_int(total_samples) or not (1 <= total_samples <= MAX_SAMPLES):
        raise ValueError("invalid_fields")

    seg_list = list(segments)
    iso.validate_asr(seg_list, total_samples, allow_empty=True)
    word_list = list(words)
    iso.validate_align(word_list, total_samples, asr_rows=seg_list, allow_empty=True)
    immutable_segments = _clone_segments(seg_list)

    diar_status, diar_intervals, diar_digest, diar_adapter, unavail_reason = _extract_diarization(
        diarization, total_samples,
    )

    aligned_count = sum(1 for w in word_list if w["status"] == "aligned")
    unaligned_count = len(word_list) - aligned_count

    # 無音または発言なし: テキスト不変のまま silent を返す。
    if not immutable_segments or diar_status == "silent":
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        return MergeResult(
            merge_version=cfg.version,
            rule_digest=cfg.rule_digest,
            state="silent",
            store_state="none",
            diarization_config_digest=diar_digest,
            diarization_adapter=diar_adapter,
            total_samples=total_samples,
            segments=immutable_segments,
            words=(),
            spans=(),
            metrics=MergeMetrics(
                word_count=len(word_list),
                aligned_word_count=aligned_count,
                unaligned_word_count=unaligned_count,
                diar_segment_count=len(diar_intervals),
                comparisons=0,
                peak_active_segments=0,
                elapsed_ms=elapsed_ms,
                single_words=0,
                overlap_words=0,
                unknown_words=0,
                not_run_words=0,
                failed_words=0,
            ),
            unavailable_reason=None,
        )

    # 話者分離未実行または失敗: 元の発言文字を不変のまま状態を明示区別して返す。
    if diar_status in ("not_run", "failed"):
        word_kind = "not_run" if diar_status == "not_run" else "failed"
        store_state = "none" if diar_status == "not_run" else "failed"
        merged_words = tuple(
            MergedWord(
                word_index=w["word_index"],
                segment_n=w["segment_n"],
                char_start=w["char_start"],
                char_end=w["char_end"],
                start_sample=w["start_sample"],
                end_sample=w["end_sample"],
                align_status=w["status"],
                kind=word_kind,
                speaker_label=None,
                candidates=(),
                confidence=None,
            )
            for w in word_list
        )
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        return MergeResult(
            merge_version=cfg.version,
            rule_digest=cfg.rule_digest,
            state=diar_status,
            store_state=store_state,
            diarization_config_digest=diar_digest,
            diarization_adapter=diar_adapter,
            total_samples=total_samples,
            segments=immutable_segments,
            words=merged_words,
            spans=(),
            metrics=MergeMetrics(
                word_count=len(word_list),
                aligned_word_count=aligned_count,
                unaligned_word_count=unaligned_count,
                diar_segment_count=0,
                comparisons=0,
                peak_active_segments=0,
                elapsed_ms=elapsed_ms,
                single_words=0,
                overlap_words=0,
                unknown_words=0,
                not_run_words=len(merged_words) if word_kind == "not_run" else 0,
                failed_words=len(merged_words) if word_kind == "failed" else 0,
            ),
            unavailable_reason=unavail_reason,
        )

    # O(W + D) スイープライン（アクティブ区間集合方式）。
    # aligned 語は validate_align により単調非重複昇順であることが保証されている。
    d_idx = 0
    d_len = len(diar_intervals)
    active: list[_DiarInterval] = []
    comparisons = 0
    peak_active = 0

    single_words = 0
    overlap_words = 0
    unknown_words = 0
    merged_words_list: list[MergedWord] = []

    for w in word_list:
        if w["status"] == "unaligned":
            unknown_words += 1
            merged_words_list.append(
                MergedWord(
                    word_index=w["word_index"],
                    segment_n=w["segment_n"],
                    char_start=w["char_start"],
                    char_end=w["char_end"],
                    start_sample=None,
                    end_sample=None,
                    align_status="unaligned",
                    kind="unknown",
                    speaker_label="unknown",
                    candidates=(),
                    confidence=None,
                )
            )
            continue

        ws = w["start_sample"]
        we = w["end_sample"]

        # 単語開始前に終了した話者区間をアクティブ集合から除去する。
        if active:
            kept: list[_DiarInterval] = []
            for iv in active:
                comparisons += 1
                if iv.end_sample > ws:
                    kept.append(iv)
            active = kept

        # 単語終了前に開始する話者区間をアクティブ集合へ追加する（各区間は最大 1 回のみ通過）。
        while d_idx < d_len:
            comparisons += 1
            iv = diar_intervals[d_idx]
            if iv.start_sample >= we:
                break
            d_idx += 1
            if iv.end_sample > ws:
                active.append(iv)

        if len(active) > peak_active:
            peak_active = len(active)

        kind, label, candidates, conf, inner_cmp = _classify_word_intersections(ws, we, active, cfg)
        comparisons += inner_cmp

        if kind == "single":
            single_words += 1
        elif kind == "overlap":
            overlap_words += 1
        else:
            unknown_words += 1

        merged_words_list.append(
            MergedWord(
                word_index=w["word_index"],
                segment_n=w["segment_n"],
                char_start=w["char_start"],
                char_end=w["char_end"],
                start_sample=ws,
                end_sample=we,
                align_status="aligned",
                kind=kind,
                speaker_label=label,
                candidates=candidates,
                confidence=conf,
            )
        )

    # 発言番号ごとにスパンを構築する（元の発言順・文字・引用オフセットを完全保持）。
    words_by_seg: dict[int, list[MergedWord]] = {seg["n"]: [] for seg in immutable_segments}
    for mw in merged_words_list:
        words_by_seg[mw.segment_n].append(mw)

    all_spans: list[SpeakerSpan] = []
    for seg in immutable_segments:
        all_spans.extend(_build_spans_for_segment(seg, words_by_seg[seg["n"]]))

    elapsed_ms = (time.monotonic() - t0) * 1000.0
    return MergeResult(
        merge_version=cfg.version,
        rule_digest=cfg.rule_digest,
        state="ready",
        store_state="ready",
        diarization_config_digest=diar_digest,
        diarization_adapter=diar_adapter,
        total_samples=total_samples,
        segments=immutable_segments,
        words=tuple(merged_words_list),
        spans=tuple(all_spans),
        metrics=MergeMetrics(
            word_count=len(word_list),
            aligned_word_count=aligned_count,
            unaligned_word_count=unaligned_count,
            diar_segment_count=d_len,
            comparisons=comparisons,
            peak_active_segments=peak_active,
            elapsed_ms=elapsed_ms,
            single_words=single_words,
            overlap_words=overlap_words,
            unknown_words=unknown_words,
            not_run_words=0,
            failed_words=0,
        ),
        unavailable_reason=None,
    )


def verify_text_invariance(
    original_segments: Sequence[dict[str, Any]],
    result: MergeResult,
) -> bool:
    """統合前後で元の発言番号・開始終了サンプル・文字列・引用オフセットが 1 文字も変わらず、
    かつ同一発言内でテキスト複製が起きていないことを検証する。"""
    if len(original_segments) != len(result.segments):
        return False
    for orig, kept in zip(original_segments, result.segments):
        if (
            orig["n"] != kept["n"]
            or orig["start_sample"] != kept["start_sample"]
            or orig["end_sample"] != kept["end_sample"]
            or orig["text"] != kept["text"]
        ):
            return False
    seg_map = {seg["n"]: seg for seg in original_segments}
    prev_end_by_seg: dict[int, int] = {}
    for span in result.spans:
        seg = seg_map.get(span.segment_n)
        if seg is None:
            return False
        if not (0 <= span.char_start < span.char_end <= len(seg["text"])):
            return False
        if not (seg["start_sample"] <= span.start_sample < span.end_sample <= seg["end_sample"]):
            return False
        prev_end = prev_end_by_seg.get(span.segment_n, 0)
        if span.char_start < prev_end:
            return False
        prev_end_by_seg[span.segment_n] = span.char_end
    return True
