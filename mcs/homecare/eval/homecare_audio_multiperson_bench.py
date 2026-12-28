"""多人数（1/2/3人対照および4/6/10人）の訪問会話話者分離診断ベンチマークを実行・採点する。

本モジュールは標準ライブラリのみを使用し、完全合成の多人数台本
（``evaluation/homecare_visit_multiperson_cases.json``）に対する音響評価と
手動修正 UI 用 fixture 評価を厳密に分離して集計する。

主な規約:
1. 固有合成声の厳格な割当:
   - 異なる登場人物ごとに固有の正規化音声 ID を割り当て、同じ声（派生名を含む）の
     使い回しを別人として採点することを拒否する。
   - 必要人数分の固有合成声を確保できない人数帯は、音響評価を未実施
     （``audio_eval_status = "unexecuted"``, ``ui_fixture_only = True``）として記録し、
     手動修正 UI fixture の確認と混同しない。
2. 話者数指定モードの分離測定:
   - 話者数自動（``num_speakers_mode = "auto"``）と既知（``"known"``）を別々に測定・集計する。
3. 人数別の独立集計と誤解防止:
   - 人数ごとに DER・cpCER・発言者混同・重要発言未割当・過分割・統合/分割/再割当操作数・
     手動修正秒・ピークメモリを集計し、非対応や使えない場合の「分離なし」「手動確認」への
     フォールバック可否を記録する。
   - 欠測・未実施・非対応を合格値（0 や pass）や機能の人数上限と混同しない。
4. 非実施・非有効化の境界:
   - 声紋登録・別録音照合は一切行わない（``VOICEPRINT_MATCHING_ENABLED = False``,
     ``CROSS_RECORDING_MATCHING_ENABLED = False``）。
   - 大人数の声不足や未実施によって通常の 1〜3 人訪問の受入を止めない。
   - 会議録音は有効にしない（``MEETING_RECORDING_ENABLED = False``）、単体で本番承認の根拠にならない
     （``APPROVAL_ELIGIBLE = False``）。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import statistics
from typing import Callable

import homecare_audio_diarization_score as diar_score

CORPUS_KIND = "multiperson_diagnostic"
CORPUS_VERSION = 1
APPROVAL_ELIGIBLE = False
MEETING_RECORDING_ENABLED = False
VOICEPRINT_MATCHING_ENABLED = False
CROSS_RECORDING_MATCHING_ENABLED = False

EXPECTED_SPEAKER_COUNTS = (1, 2, 3, 4, 6, 10)
CONTROL_SPEAKER_COUNTS = (1, 2, 3)
MULTIPERSON_SPEAKER_COUNTS = (4, 6, 10)
NUM_SPEAKERS_MODES = ("auto", "known")

DEFAULT_CORPUS_PATH = (
    Path(__file__).resolve().parents[3]
    / "evaluation/homecare_visit_multiperson_cases.json"
)

_VARIANT_SUFFIX = re.compile(r"\s*\([^)]*\)\s*$")
_MERGE_OP_SECONDS = 8.0
_SPLIT_OP_SECONDS = 12.0
_REASSIGN_OP_SECONDS = 6.0

UNEXECUTED_REASONS = {
    "voice_list_unavailable": "ローカル合成音声一覧が取得できないため音響評価を未実施としUI用fixtureのみ確認",
    "insufficient_unique_voices": "対象人数分の固有合成声を確保できないため音響評価を未実施としUI用fixtureのみ確認",
    "duplicate_voice_reuse_rejected": "同一音声の使い回しを別人として採点することを拒否",
    "same_voice_canonical_reuse_rejected": "同一話者系の派生音声使い回しを別人として採点することを拒否",
    "voice_not_installed": "指定された合成音声が利用可能一覧に存在しないため未実施",
    "missing_speaker_voice": "登場人物の一部へ固有音声が未指定のため未実施",
    "runner_not_provided": "音響推論ランナー未指定のため音響評価を未実施としUI用fixtureのみ確認",
    "unsupported_speaker_count": "評価対象エンジンが当該人数に非対応のため分離なし/手動確認フォールバックを記録",
}


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_voice_identity(name: str) -> str:
    cleaned = _VARIANT_SUFFIX.sub("", name.strip())
    return re.sub(r"\s+", " ", cleaned).casefold()


def _normalize_installed_voices(installed_voices) -> dict[str, dict[str, str]]:
    items: list[dict[str, str]] = []
    for entry in installed_voices or ():
        if isinstance(entry, str):
            name = entry.strip()
            if name:
                items.append({
                    "name": name,
                    "locale": "ja_JP",
                    "canonical_id": _canonical_voice_identity(name),
                })
        elif isinstance(entry, dict) and isinstance(entry.get("name"), str) and entry["name"].strip():
            locale = str(entry.get("locale", "ja_JP"))
            if locale != "ja_JP":
                continue
            name = entry["name"].strip()
            items.append({
                "name": name,
                "locale": locale,
                "canonical_id": _canonical_voice_identity(name),
            })
    return {item["name"]: item for item in items}


def load_multiperson_corpus(path: Path = DEFAULT_CORPUS_PATH) -> tuple[dict, str]:
    """多人数診断用コーパスを読み込み、構造・安全境界・人数帯を検証して SHA-256 指紋を返す。"""
    raw = Path(path).read_bytes()
    digest = _sha256_bytes(raw)
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("invalid_corpus_root")
    if data.get("synthetic") is not True:
        raise ValueError("corpus_must_be_synthetic")
    if data.get("corpus_kind") != CORPUS_KIND:
        raise ValueError("unexpected_corpus_kind")
    if data.get("version") != CORPUS_VERSION:
        raise ValueError("unsupported_corpus_version")
    if data.get("approval_eligible") is not False:
        raise ValueError("multiperson_corpus_must_not_be_approval_eligible")
    if data.get("meeting_recording_enabled") is not False:
        raise ValueError("meeting_recording_must_remain_disabled")
    if data.get("voiceprint_matching_enabled") is not False:
        raise ValueError("voiceprint_matching_must_remain_disabled")
    if data.get("cross_recording_matching_enabled") is not False:
        raise ValueError("cross_recording_matching_must_remain_disabled")

    cases = data.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("empty_cases")

    seen_cases: set[str] = set()
    seen_utterances: set[str] = set()
    observed_counts: set[int] = set()

    for case in cases:
        cid = case.get("id")
        if not isinstance(cid, str) or not cid or cid in seen_cases:
            raise ValueError(f"invalid_case_id:{cid}")
        seen_cases.add(cid)

        spk_count = case.get("speaker_count")
        if isinstance(spk_count, bool) or not isinstance(spk_count, int) or spk_count < 1:
            raise ValueError(f"invalid_speaker_count:{cid}")
        observed_counts.add(spk_count)

        participants = case.get("participants")
        if not isinstance(participants, list) or len(participants) != spk_count:
            raise ValueError(f"participant_count_mismatch:{cid}")
        part_speakers = [p.get("acoustic_speaker") for p in participants]
        if any(not isinstance(s, str) or not s for s in part_speakers) or len(set(part_speakers)) != spk_count:
            raise ValueError(f"invalid_participants:{cid}")

        turns = case.get("turns")
        if not isinstance(turns, list) or not turns:
            raise ValueError(f"empty_turns:{cid}")
        speech_speakers: set[str] = set()
        for turn in turns:
            uid = turn.get("utterance_id")
            if not isinstance(uid, str) or not uid or uid in seen_utterances:
                raise ValueError(f"invalid_utterance_id:{uid}")
            seen_utterances.add(uid)
            kind = turn.get("kind", "speech")
            if kind == "speech":
                spk = turn.get("acoustic_speaker")
                if spk not in part_speakers:
                    raise ValueError(f"unknown_turn_speaker:{uid}")
                speech_speakers.add(spk)
                if not isinstance(turn.get("text"), str) or not turn["text"].strip():
                    raise ValueError(f"empty_speech_text:{uid}")
            elif kind in ("silence", "dropout"):
                dur = turn.get("duration_ms")
                if not isinstance(dur, (int, float)) or dur <= 0:
                    raise ValueError(f"invalid_non_speech_duration:{uid}")
            else:
                raise ValueError(f"unknown_turn_kind:{kind}")
        if len(speech_speakers) != spk_count:
            raise ValueError(f"unused_participant_speaker:{cid}")

        fixture = case.get("manual_fix_fixture")
        if not isinstance(fixture, dict) or not isinstance(fixture.get("hyp_segments"), list):
            raise ValueError(f"missing_manual_fix_fixture:{cid}")

    missing_counts = [c for c in EXPECTED_SPEAKER_COUNTS if c not in observed_counts]
    if missing_counts:
        raise ValueError(f"missing_expected_speaker_counts:{missing_counts}")

    return data, digest


def _voice_unexecuted(
    reason: str,
    detail: str,
    *,
    required_count: int,
    available_count: int,
    voice_reuse_rejected: bool = False,
) -> dict:
    return {
        "ok": False,
        "audio_eval_status": "unexecuted",
        "ui_fixture_only": True,
        "reason": reason,
        "reason_description": UNEXECUTED_REASONS.get(reason, reason),
        "detail": detail,
        "required_unique_voices": required_count,
        "available_unique_voices": available_count,
        "voice_reuse_rejected": voice_reuse_rejected,
        "speaker_voices": None,
        "is_product_speaker_limit": False,
        "blocks_normal_visit_acceptance": False,
    }


def allocate_unique_voices(
    speaker_ids: list[str] | tuple[str, ...],
    *,
    voice_spec=None,
    installed_voices=None,
    list_voices_fn: Callable[[], object] | None = None,
) -> dict:
    """登場人物ごとに固有の合成声を1対1で割り当て、不足や使い回しを音響評価未実施として分離する。"""
    unique_speakers = list(dict.fromkeys(speaker_ids))
    required = len(unique_speakers)
    if required == 0:
        return _voice_unexecuted(
            "missing_speaker_voice",
            "no speakers requested",
            required_count=0,
            available_count=0,
        )

    if installed_voices is None:
        if list_voices_fn is not None:
            try:
                installed_voices = list_voices_fn()
            except Exception as exc:  # noqa: BLE001
                return _voice_unexecuted(
                    "voice_list_unavailable",
                    type(exc).__name__,
                    required_count=required,
                    available_count=0,
                )
        else:
            return _voice_unexecuted(
                "voice_list_unavailable",
                "installed_voices or list_voices_fn is required",
                required_count=required,
                available_count=0,
            )

    installed_map = _normalize_installed_voices(installed_voices)
    distinct_canonical: dict[str, str] = {}
    for name, info in installed_map.items():
        distinct_canonical.setdefault(info["canonical_id"], name)
    available_unique = len(distinct_canonical)

    # 明示指定がある場合は、まず使い回し拒否を優先検査する。
    assigned: dict[str, str] = {}
    if voice_spec is not None:
        if isinstance(voice_spec, dict):
            missing = [
                spk for spk in unique_speakers
                if spk not in voice_spec or not isinstance(voice_spec[spk], str) or not voice_spec[spk].strip()
            ]
            if missing:
                return _voice_unexecuted(
                    "missing_speaker_voice",
                    f"missing_speakers={missing}",
                    required_count=required,
                    available_count=available_unique,
                )
            assigned = {spk: voice_spec[spk].strip() for spk in unique_speakers}
        elif isinstance(voice_spec, (list, tuple)):
            if len(voice_spec) != required or any(not isinstance(v, str) or not v.strip() for v in voice_spec):
                return _voice_unexecuted(
                    "missing_speaker_voice",
                    f"provided={len(voice_spec)} required={required}",
                    required_count=required,
                    available_count=available_unique,
                )
            assigned = {spk: voice.strip() for spk, voice in zip(unique_speakers, voice_spec)}
        else:
            return _voice_unexecuted(
                "missing_speaker_voice",
                "voice_spec must be dict or sequence",
                required_count=required,
                available_count=available_unique,
            )

        names = [assigned[spk] for spk in unique_speakers]
        if len(set(names)) != required:
            return _voice_unexecuted(
                "duplicate_voice_reuse_rejected",
                "same synthetic voice cannot be reused for multiple speakers",
                required_count=required,
                available_count=available_unique,
                voice_reuse_rejected=True,
            )
        canon_ids = [_canonical_voice_identity(n) for n in names]
        if len(set(canon_ids)) != required:
            return _voice_unexecuted(
                "same_voice_canonical_reuse_rejected",
                "same canonical voice variant cannot be reused for multiple speakers",
                required_count=required,
                available_count=available_unique,
                voice_reuse_rejected=True,
            )
        not_installed = [n for n in names if n not in installed_map]
        if not_installed:
            return _voice_unexecuted(
                "voice_not_installed",
                f"missing={sorted(not_installed)}",
                required_count=required,
                available_count=available_unique,
            )
        if available_unique < required:
            return _voice_unexecuted(
                "insufficient_unique_voices",
                f"available={available_unique} required={required}",
                required_count=required,
                available_count=available_unique,
            )
    else:
        if available_unique < required:
            return _voice_unexecuted(
                "insufficient_unique_voices",
                f"available={available_unique} required={required}",
                required_count=required,
                available_count=available_unique,
            )
        chosen = [distinct_canonical[cid] for cid in sorted(distinct_canonical.keys())[:required]]
        assigned = {spk: voice for spk, voice in zip(unique_speakers, chosen)}

    return {
        "ok": True,
        "audio_eval_status": "ready",
        "ui_fixture_only": False,
        "reason": None,
        "reason_description": None,
        "detail": None,
        "required_unique_voices": required,
        "available_unique_voices": available_unique,
        "voice_reuse_rejected": False,
        "speaker_voices": assigned,
        "is_product_speaker_limit": False,
        "blocks_normal_visit_acceptance": False,
    }


def build_reference_segments(case: dict) -> tuple[list[dict], list[dict], float]:
    """台本定義から決定論的な参照時刻表（speech区間・採点対象外区間・総秒数）を生成する。"""
    cursor = float(case.get("leading_silence_ms", 0) or 0) / 1000.0
    ref_segments: list[dict] = []
    unscored_regions: list[dict] = []
    prev_speech: dict | None = None

    for turn in case["turns"]:
        kind = turn.get("kind", "speech")
        if kind == "silence":
            cursor += float(turn["duration_ms"]) / 1000.0
            prev_speech = None
            continue
        if kind == "dropout":
            dur = float(turn["duration_ms"]) / 1000.0
            unscored_regions.append({
                "utterance_id": turn["utterance_id"],
                "reason": turn.get("unscored_reason", "recording_interruption"),
                "start_sec": cursor,
                "end_sec": cursor + dur,
                "duration_sec": dur,
            })
            cursor += dur
            prev_speech = None
            continue

        dur = float(turn.get("duration_ms", 1500)) / 1000.0
        overlap_sec = float(turn.get("overlap_ms", 0) or 0) / 1000.0
        gap_sec = float(turn.get("gap_before_ms", 0) or 0) / 1000.0
        has_overlap = False

        if overlap_sec > 0.0 and prev_speech is not None:
            actual_ov = min(overlap_sec, prev_speech["end_sec"] - prev_speech["start_sec"])
            start_sec = max(0.0, prev_speech["end_sec"] - actual_ov)
            has_overlap = actual_ov > 0.0
            if has_overlap:
                prev_speech["has_overlap"] = True
        else:
            cursor += gap_sec
            start_sec = cursor

        end_sec = start_sec + dur
        cursor = max(cursor, end_sec)
        seg = {
            "utterance_id": turn["utterance_id"],
            "script_role": turn["script_role"],
            "acoustic_speaker": turn["acoustic_speaker"],
            "role_instance": turn.get("role_instance") or turn["acoustic_speaker"],
            "text": turn["text"],
            "start_sec": round(start_sec, 6),
            "end_sec": round(end_sec, 6),
            "duration_sec": round(dur, 6),
            "keywords": list(turn.get("keywords", [])),
            "short_response": bool(turn.get("short_response", False)),
            "has_overlap": has_overlap,
            "scorable": bool(turn.get("scorable", True)),
        }
        ref_segments.append(seg)
        prev_speech = seg

    cursor += float(case.get("trailing_silence_ms", 0) or 0) / 1000.0
    return ref_segments, unscored_regions, round(cursor, 6)


def _overlap_sec(a_start: float, a_end: float, b_start: float, b_end: float) -> float:
    return max(0.0, min(a_end, b_end) - max(a_start, b_start))


def _analyze_multiperson_diagnostics(
    ref_segments: list[dict],
    hyp_segments: list[dict],
    mapping: dict[str, str],
    score: dict,
    *,
    manual_fix_seconds: float | None = None,
) -> dict:
    scorable_ref = [
        s for s in ref_segments
        if s.get("scorable") is not False and not diar_score.is_unassigned_speaker(s.get("acoustic_speaker"))
    ]
    scorable_hyp = [s for s in hyp_segments if s.get("scorable") is not False]

    ref_durations: dict[str, float] = {}
    ref_role_by_speaker: dict[str, str] = {}
    role_to_ref_speakers: dict[str, set[str]] = {}
    for seg in scorable_ref:
        spk = seg["acoustic_speaker"]
        ref_durations[spk] = ref_durations.get(spk, 0.0) + max(0.0, float(seg["end_sec"]) - float(seg["start_sec"]))
        role = seg.get("script_role") or ""
        if role:
            ref_role_by_speaker[spk] = role
            role_to_ref_speakers.setdefault(role, set()).add(spk)

    # 各参照話者に重なった予測話者集合と一致秒数を集計
    matched_sec_by_ref: dict[str, float] = {spk: 0.0 for spk in ref_durations}
    hyp_clusters_per_ref: dict[str, set[str]] = {spk: set() for spk in ref_durations}
    ref_speakers_per_hyp: dict[str, set[str]] = {}

    speaker_confusion_count = 0
    same_role_confusion_count = 0
    role_mismatch_count = 0
    split_utterance_ops = 0
    reassign_ops = 0

    def _mixed_sec(ref_seg: dict, hyp_seg: dict, hyp_speaker: str) -> float:
        """参照の発言に重なる予測のうち、同時に話した別の人の正しい予測では説明できない秒数。"""
        lo = max(float(ref_seg["start_sec"]), float(hyp_seg["start_sec"]))
        hi = min(float(ref_seg["end_sec"]), float(hyp_seg["end_sec"]))
        owner = mapping.get(hyp_speaker)
        if owner is None or owner == ref_seg["acoustic_speaker"]:
            return max(0.0, hi - lo)
        left, cursor = 0.0, lo
        for start, end in sorted(
            (float(s["start_sec"]), float(s["end_sec"])) for s in scorable_ref if s["acoustic_speaker"] == owner
        ):
            left += max(0.0, min(start, hi) - cursor)
            cursor = max(cursor, min(end, hi))
        return left + max(0.0, hi - cursor)

    for ref_seg in scorable_ref:
        r_start, r_end = float(ref_seg["start_sec"]), float(ref_seg["end_sec"])
        r_spk = ref_seg["acoustic_speaker"]
        r_role = ref_seg.get("script_role")
        overlapping: list[tuple[float, bool, dict]] = []
        for h in scorable_hyp:
            if _overlap_sec(r_start, r_end, float(h["start_sec"]), float(h["end_sec"])) <= 1e-9:
                continue
            h_spk = h.get("speaker") if "speaker" in h else h.get("acoustic_speaker")
            ov = _mixed_sec(ref_seg, h, h_spk)
            if ov > 1e-9:
                overlapping.append((ov, mapping.get(h_spk) == r_spk, h))
        if not overlapping:
            reassign_ops += 1
            continue

        distinct_hyp_in_utt: set[str] = set()
        for ov, _mapped, h in overlapping:
            h_spk = h.get("speaker") if "speaker" in h else h.get("acoustic_speaker")
            if not diar_score.is_unassigned_speaker(h_spk):
                distinct_hyp_in_utt.add(h_spk)
                hyp_clusters_per_ref[r_spk].add(h_spk)
                ref_speakers_per_hyp.setdefault(h_spk, set()).add(r_spk)
                if mapping.get(h_spk) == r_spk:
                    matched_sec_by_ref[r_spk] += ov
        # 重なりが同じ長さなら、その人に対応づいた予測を選ぶ。
        best_h = max(overlapping, key=lambda row: row[:2])[2]

        if len(distinct_hyp_in_utt) > 1:
            split_utterance_ops += len(distinct_hyp_in_utt) - 1

        h_spk = best_h.get("speaker") if "speaker" in best_h else best_h.get("acoustic_speaker")
        if diar_score.is_unassigned_speaker(h_spk):
            reassign_ops += 1
        else:
            mapped_ref = mapping.get(h_spk)
            if mapped_ref != r_spk:
                speaker_confusion_count += 1
                reassign_ops += 1
                if mapped_ref is not None and ref_role_by_speaker.get(mapped_ref) == r_role and r_role:
                    same_role_confusion_count += 1
        h_role = best_h.get("script_role")
        if isinstance(h_role, str) and not diar_score.is_unassigned_speaker(h_role) and r_role and h_role != r_role:
            role_mismatch_count += 1

    # 過分割・統合操作数・分割操作数
    ref_spk_count = score["speaker_count"]["ref_speaker_count"]
    hyp_spk_count = score["speaker_count"]["hyp_speaker_count"]
    over_segmentation_speakers = max(0, hyp_spk_count - ref_spk_count)
    under_segmentation_speakers = max(0, ref_spk_count - hyp_spk_count)

    # 1つの参照話者が複数予測クラスタへ割れた分＋余剰クラスタを統合操作として数える
    extra_clusters_on_refs = sum(max(0, len(clusters) - 1) for clusters in hyp_clusters_per_ref.values())
    merge_ops = max(over_segmentation_speakers, extra_clusters_on_refs)

    # 1つの予測クラスタへ複数の参照話者が混ざった分をクラスタ分割操作として数える
    merged_cluster_splits = sum(max(0, len(refs) - 1) for refs in ref_speakers_per_hyp.values())
    split_ops = max(split_utterance_ops, merged_cluster_splits)

    # 最少発話者の脱落判定
    dropped_speakers = sorted(
        spk for spk in ref_durations
        if spk not in mapping.values() or matched_sec_by_ref.get(spk, 0.0) <= 1e-9
    )
    minimal_speakers: list[str] = []
    if ref_durations:
        min_dur = min(ref_durations.values())
        minimal_speakers = sorted(spk for spk, dur in ref_durations.items() if abs(dur - min_dur) <= 1e-6)
    minimal_speaker_dropped = any(spk in dropped_speakers for spk in minimal_speakers)

    # 同じ役割2名以上の区別判定
    same_role_groups = {
        role: sorted(spks)
        for role, spks in sorted(role_to_ref_speakers.items())
        if len(spks) >= 2
    }
    same_role_merged_speakers: dict[str, list[str]] = {}
    for role, spks in same_role_groups.items():
        # 各同職種メンバーが別々の予測クラスタへ写像されているか確認する
        dominant_hyp: dict[str, str | None] = {}
        for spk in spks:
            mapped_hyps = [h for h, r in mapping.items() if r == spk]
            dominant_hyp[spk] = mapped_hyps[0] if mapped_hyps else None
        distinct_mapped = {h for h in dominant_hyp.values() if h is not None}
        if len(distinct_mapped) < len(spks):
            same_role_merged_speakers[role] = spks

    same_role_distinguished = (
        None if not same_role_groups
        else (not same_role_merged_speakers and same_role_confusion_count == 0)
    )

    # 話者数のみ正しくて帰属が誤っているケースの検出
    der_val = score["der"]["der"]
    cp_cer_val = score["cp_cer"]["cer"]
    conf_rate = score["der"]["confusion_rate"]
    count_only_correct_misattribution = bool(
        ref_spk_count > 0
        and score["speaker_count"]["speaker_count_error"] == 0
        and (
            (conf_rate is not None and conf_rate > 0.0)
            or speaker_confusion_count > 0
            or (der_val is not None and der_val > 0.0)
            or (cp_cer_val is not None and cp_cer_val > 0.0)
        )
    )

    total_manual_ops = merge_ops + split_ops + reassign_ops
    if manual_fix_seconds is not None:
        est_seconds = float(manual_fix_seconds)
        fix_seconds_source = "measured"
    else:
        est_seconds = (
            merge_ops * _MERGE_OP_SECONDS
            + split_ops * _SPLIT_OP_SECONDS
            + reassign_ops * _REASSIGN_OP_SECONDS
        )
        fix_seconds_source = "estimated_from_ops"

    return {
        "speaker_confusion_count": speaker_confusion_count,
        "speaker_confusion_rate": conf_rate,
        "same_role_confusion_count": same_role_confusion_count,
        "role_mismatch_count": role_mismatch_count,
        "critical_unassigned_count": score["critical_terms"]["unassigned"],
        "critical_misattributed_count": score["critical_terms"]["misattributed"],
        "critical_omitted_count": score["critical_terms"]["omitted"],
        "over_segmentation_speakers": over_segmentation_speakers,
        "over_segmentation_splits": split_utterance_ops,
        "over_segmentation_count": over_segmentation_speakers + split_utterance_ops,
        "under_segmentation_speakers": under_segmentation_speakers,
        "dropped_speakers": dropped_speakers,
        "minimal_speakers": minimal_speakers,
        "minimal_speaker_dropped": minimal_speaker_dropped,
        "same_role_groups": same_role_groups,
        "same_role_merged_speakers": same_role_merged_speakers,
        "same_role_distinguished": same_role_distinguished,
        "count_only_correct_misattribution": count_only_correct_misattribution,
        "merge_ops": merge_ops,
        "split_ops": split_ops,
        "reassign_ops": reassign_ops,
        "total_manual_ops": total_manual_ops,
        "manual_fix_seconds": est_seconds,
        "manual_fix_seconds_source": fix_seconds_source,
    }


def score_multiperson_case(
    case: dict,
    hyp_segments: list[dict],
    *,
    num_speakers_mode: str = "auto",
    ref_segments: list[dict] | None = None,
    unscored_regions: list[dict] | None = None,
    peak_memory_mb: float | None = None,
    manual_fix_seconds: float | None = None,
    fallback_no_diarization_ok: bool = True,
    fallback_manual_review_ok: bool = True,
) -> dict:
    """単一の多人数症例を採点し、DER・cpCER・混同・脱落・手動修正負荷を返す。"""
    if num_speakers_mode not in NUM_SPEAKERS_MODES:
        raise ValueError(f"invalid_num_speakers_mode:{num_speakers_mode}")

    if ref_segments is None or unscored_regions is None:
        built_ref, built_unscored, total_sec = build_reference_segments(case)
        if ref_segments is None:
            ref_segments = built_ref
        if unscored_regions is None:
            unscored_regions = built_unscored
    else:
        total_sec = max((float(s["end_sec"]) for s in ref_segments), default=0.0)

    base_score = diar_score.score_diarization_recording(
        ref_segments,
        hyp_segments,
        unscored_regions=unscored_regions,
    )
    diag = _analyze_multiperson_diagnostics(
        ref_segments,
        hyp_segments,
        base_score["speaker_mapping"],
        base_score,
        manual_fix_seconds=manual_fix_seconds,
    )

    return {
        "case_id": case["id"],
        "speaker_count": int(case.get("speaker_count", base_score["speaker_count"]["ref_speaker_count"])),
        "group": case.get("group", "control" if case.get("speaker_count", 0) in CONTROL_SPEAKER_COUNTS else "multiperson"),
        "num_speakers_mode": num_speakers_mode,
        "audio_eval_status": "executed",
        "ui_fixture_only": False,
        "duration_seconds": total_sec,
        "der": base_score["der"]["der"],
        "cp_cer": base_score["cp_cer"]["cer"],
        "text_cer": base_score["text_cer"]["cer"],
        "role_attributed_cer": base_score["role_attributed_cer"]["cer"],
        "speaker_count_detail": base_score["speaker_count"],
        "der_detail": base_score["der"],
        "cp_cer_detail": base_score["cp_cer"],
        "critical_terms": base_score["critical_terms"],
        "unassigned": base_score["unassigned"],
        "speaker_mapping": base_score["speaker_mapping"],
        "diagnostics": diag,
        "peak_memory_mb": float(peak_memory_mb) if peak_memory_mb is not None else None,
        "fallback": {
            "no_diarization_ok": bool(fallback_no_diarization_ok),
            "manual_review_ok": bool(fallback_manual_review_ok),
        },
        "judgment": base_score["judgment"],
        "meeting_recording_enabled": MEETING_RECORDING_ENABLED,
        "approval_eligible": APPROVAL_ELIGIBLE,
        "approval": None,
        "voiceprint_matching_enabled": VOICEPRINT_MATCHING_ENABLED,
        "cross_recording_matching_enabled": CROSS_RECORDING_MATCHING_ENABLED,
        "is_product_speaker_limit": False,
    }


def _mean_or_none(values: list[float | int | None]) -> float | None:
    present = [float(v) for v in values if v is not None]
    return (sum(present) / len(present)) if present else None


def _max_or_none(values: list[float | int | None]) -> float | None:
    present = [float(v) for v in values if v is not None]
    return max(present) if present else None


def _median_or_none(values: list[float | int | None]) -> float | None:
    present = [float(v) for v in values if v is not None]
    return statistics.median(present) if present else None


def _evaluate_ui_fixture(case: dict, *, num_speakers_mode: str) -> dict:
    fixture = case.get("manual_fix_fixture") or {}
    hyp_segments = list(fixture.get("hyp_segments") or [])
    scored = score_multiperson_case(
        case,
        hyp_segments,
        num_speakers_mode=num_speakers_mode,
        manual_fix_seconds=fixture.get("reference_manual_fix_seconds"),
        fallback_no_diarization_ok=bool(fixture.get("fallback_no_diarization_ok", True)),
        fallback_manual_review_ok=bool(fixture.get("fallback_manual_review_ok", True)),
    )
    return {
        "fixture_ready": bool(hyp_segments),
        "merge_ops": scored["diagnostics"]["merge_ops"],
        "split_ops": scored["diagnostics"]["split_ops"],
        "reassign_ops": scored["diagnostics"]["reassign_ops"],
        "total_manual_ops": scored["diagnostics"]["total_manual_ops"],
        "manual_fix_seconds": scored["diagnostics"]["manual_fix_seconds"],
        "fallback_no_diarization_ok": scored["fallback"]["no_diarization_ok"],
        "fallback_manual_review_ok": scored["fallback"]["manual_review_ok"],
    }


def run_multiperson_benchmark(
    cases: list[dict],
    *,
    installed_voices=None,
    list_voices_fn: Callable[[], object] | None = None,
    voice_specs_by_case: dict[str, object] | None = None,
    runner: Callable[..., dict] | None = None,
    num_speakers_modes: tuple[str, ...] = NUM_SPEAKERS_MODES,
) -> dict:
    """1/2/3人対照と4/6/10人台本を auto/known 別・人数別に評価し、声不足や非対応を分離集計する。"""
    if not cases:
        raise ValueError("empty_cases")
    if not num_speakers_modes or any(m not in NUM_SPEAKERS_MODES for m in num_speakers_modes):
        raise ValueError("invalid_num_speakers_modes")

    results_by_mode: dict[str, list[dict]] = {m: [] for m in num_speakers_modes}
    by_speaker_count: dict[str, dict[str, dict]] = {}

    for case in cases:
        cid = case["id"]
        spk_count = int(case["speaker_count"])
        group = case.get("group", "control" if spk_count in CONTROL_SPEAKER_COUNTS else "multiperson")
        speaker_ids = [p["acoustic_speaker"] for p in case["participants"]]
        spec = (voice_specs_by_case or {}).get(cid)
        voice_alloc = allocate_unique_voices(
            speaker_ids,
            voice_spec=spec,
            installed_voices=installed_voices,
            list_voices_fn=list_voices_fn,
        )

        for mode in num_speakers_modes:
            ui_fixture_report = _evaluate_ui_fixture(case, num_speakers_mode=mode)
            if not voice_alloc["ok"]:
                entry = {
                    "case_id": cid,
                    "speaker_count": spk_count,
                    "group": group,
                    "num_speakers_mode": mode,
                    "audio_eval_status": "unexecuted",
                    "ui_fixture_only": True,
                    "unexecuted_reason": voice_alloc["reason"],
                    "unexecuted_reason_description": voice_alloc["reason_description"],
                    "voice_allocation": voice_alloc,
                    "der": None,
                    "cp_cer": None,
                    "speaker_confusion_rate": None,
                    "critical_unassigned_count": None,
                    "over_segmentation_count": None,
                    "merge_ops": None,
                    "split_ops": None,
                    "reassign_ops": None,
                    "total_manual_ops": None,
                    "manual_fix_seconds": None,
                    "peak_memory_mb": None,
                    "ui_fixture": ui_fixture_report,
                    "fallback": {
                        "no_diarization_ok": ui_fixture_report["fallback_no_diarization_ok"],
                        "manual_review_ok": ui_fixture_report["fallback_manual_review_ok"],
                    },
                    "passed": None,
                    "is_product_speaker_limit": False,
                    "blocks_normal_visit_acceptance": False,
                }
                results_by_mode[mode].append(entry)
                continue

            if runner is None:
                entry = {
                    "case_id": cid,
                    "speaker_count": spk_count,
                    "group": group,
                    "num_speakers_mode": mode,
                    "audio_eval_status": "unexecuted",
                    "ui_fixture_only": True,
                    "unexecuted_reason": "runner_not_provided",
                    "unexecuted_reason_description": UNEXECUTED_REASONS["runner_not_provided"],
                    "voice_allocation": voice_alloc,
                    "der": None,
                    "cp_cer": None,
                    "speaker_confusion_rate": None,
                    "critical_unassigned_count": None,
                    "over_segmentation_count": None,
                    "merge_ops": None,
                    "split_ops": None,
                    "reassign_ops": None,
                    "total_manual_ops": None,
                    "manual_fix_seconds": None,
                    "peak_memory_mb": None,
                    "ui_fixture": ui_fixture_report,
                    "fallback": {
                        "no_diarization_ok": ui_fixture_report["fallback_no_diarization_ok"],
                        "manual_review_ok": ui_fixture_report["fallback_manual_review_ok"],
                    },
                    "passed": None,
                    "is_product_speaker_limit": False,
                    "blocks_normal_visit_acceptance": False,
                }
                results_by_mode[mode].append(entry)
                continue

            run_out = runner(case, voice_alloc, num_speakers_mode=mode)
            if not run_out.get("supported", True):
                entry = {
                    "case_id": cid,
                    "speaker_count": spk_count,
                    "group": group,
                    "num_speakers_mode": mode,
                    "audio_eval_status": "unsupported",
                    "ui_fixture_only": False,
                    "unexecuted_reason": run_out.get("reason") or "unsupported_speaker_count",
                    "unexecuted_reason_description": UNEXECUTED_REASONS.get(
                        run_out.get("reason") or "unsupported_speaker_count",
                        str(run_out.get("reason") or "unsupported_speaker_count"),
                    ),
                    "voice_allocation": voice_alloc,
                    "der": None,
                    "cp_cer": None,
                    "speaker_confusion_rate": None,
                    "critical_unassigned_count": None,
                    "over_segmentation_count": None,
                    "merge_ops": None,
                    "split_ops": None,
                    "reassign_ops": None,
                    "total_manual_ops": None,
                    "manual_fix_seconds": None,
                    "peak_memory_mb": (
                        float(run_out["peak_memory_mb"])
                        if run_out.get("peak_memory_mb") is not None
                        else None
                    ),
                    "ui_fixture": ui_fixture_report,
                    "fallback": {
                        "no_diarization_ok": bool(run_out.get("fallback_no_diarization_ok", True)),
                        "manual_review_ok": bool(run_out.get("fallback_manual_review_ok", True)),
                    },
                    "passed": None,
                    "is_product_speaker_limit": False,
                    "blocks_normal_visit_acceptance": False,
                }
                results_by_mode[mode].append(entry)
                continue

            scored = score_multiperson_case(
                case,
                list(run_out["hyp_segments"]),
                num_speakers_mode=mode,
                peak_memory_mb=run_out.get("peak_memory_mb"),
                manual_fix_seconds=run_out.get("manual_fix_seconds"),
                fallback_no_diarization_ok=bool(run_out.get("fallback_no_diarization_ok", True)),
                fallback_manual_review_ok=bool(run_out.get("fallback_manual_review_ok", True)),
            )
            diag = scored["diagnostics"]
            entry = {
                **scored,
                "voice_allocation": voice_alloc,
                "unexecuted_reason": None,
                "unexecuted_reason_description": None,
                "speaker_confusion_rate": diag["speaker_confusion_rate"],
                "critical_unassigned_count": diag["critical_unassigned_count"],
                "over_segmentation_count": diag["over_segmentation_count"],
                "merge_ops": diag["merge_ops"],
                "split_ops": diag["split_ops"],
                "reassign_ops": diag["reassign_ops"],
                "total_manual_ops": diag["total_manual_ops"],
                "manual_fix_seconds": diag["manual_fix_seconds"],
                "ui_fixture": ui_fixture_report,
                "passed": None,
                "blocks_normal_visit_acceptance": False,
            }
            results_by_mode[mode].append(entry)

    # 人数別 × モード別の独立集計
    all_counts = sorted({int(c["speaker_count"]) for c in cases})
    for cnt in all_counts:
        cnt_key = str(cnt)
        by_speaker_count[cnt_key] = {}
        for mode in num_speakers_modes:
            subset = [r for r in results_by_mode[mode] if r["speaker_count"] == cnt]
            executed = [r for r in subset if r["audio_eval_status"] == "executed"]
            unexecuted = [r for r in subset if r["audio_eval_status"] == "unexecuted"]
            unsupported = [r for r in subset if r["audio_eval_status"] == "unsupported"]
            status = (
                "executed" if executed and not unexecuted and not unsupported
                else ("unexecuted" if len(unexecuted) == len(subset)
                      else ("unsupported" if len(unsupported) == len(subset) else "partial"))
            )
            by_speaker_count[cnt_key][mode] = {
                "speaker_count": cnt,
                "group": "control" if cnt in CONTROL_SPEAKER_COUNTS else "multiperson",
                "num_speakers_mode": mode,
                "audio_eval_status": status,
                "ui_fixture_only": all(r["ui_fixture_only"] for r in subset),
                "total_cases": len(subset),
                "executed_cases": len(executed),
                "unexecuted_cases": len(unexecuted),
                "unsupported_cases": len(unsupported),
                "unexecuted_reasons": sorted({r["unexecuted_reason"] for r in subset if r["unexecuted_reason"]}),
                "der_mean": _mean_or_none([r["der"] for r in executed]),
                "cp_cer_mean": _mean_or_none([r["cp_cer"] for r in executed]),
                "speaker_confusion_rate_mean": _mean_or_none([r["speaker_confusion_rate"] for r in executed]),
                "critical_unassigned_total": sum(r["critical_unassigned_count"] for r in executed) if executed else None,
                "over_segmentation_total": sum(r["over_segmentation_count"] for r in executed) if executed else None,
                "merge_ops_total": sum(r["merge_ops"] for r in executed) if executed else None,
                "split_ops_total": sum(r["split_ops"] for r in executed) if executed else None,
                "reassign_ops_total": sum(r["reassign_ops"] for r in executed) if executed else None,
                "manual_fix_seconds_median": _median_or_none([r["manual_fix_seconds"] for r in executed]),
                "manual_fix_seconds_max": _max_or_none([r["manual_fix_seconds"] for r in executed]),
                "peak_memory_mb_max": _max_or_none([r["peak_memory_mb"] for r in subset]),
                "fallback_no_diarization_all_ok": all(r["fallback"]["no_diarization_ok"] for r in subset),
                "fallback_manual_review_all_ok": all(r["fallback"]["manual_review_ok"] for r in subset),
                "is_product_speaker_limit": False,
                "missing_treated_as_pass": False,
            }

    # 通常訪問（1〜3人対照）が大人数（4〜10人）の声不足等で阻害されていないことを明示記録する。
    control_entries = [
        r for mode in num_speakers_modes for r in results_by_mode[mode]
        if r["speaker_count"] in CONTROL_SPEAKER_COUNTS
    ]
    multiperson_entries = [
        r for mode in num_speakers_modes for r in results_by_mode[mode]
        if r["speaker_count"] in MULTIPERSON_SPEAKER_COUNTS
    ]

    return {
        "benchmark_kind": CORPUS_KIND,
        "corpus_version": CORPUS_VERSION,
        "meeting_recording_enabled": MEETING_RECORDING_ENABLED,
        "approval_eligible": APPROVAL_ELIGIBLE,
        "approval": None,
        "voiceprint_matching_enabled": VOICEPRINT_MATCHING_ENABLED,
        "cross_recording_matching_enabled": CROSS_RECORDING_MATCHING_ENABLED,
        "num_speakers_modes": list(num_speakers_modes),
        "by_mode": results_by_mode,
        "by_speaker_count": by_speaker_count,
        "normal_visit_acceptance_boundary": {
            "blocks_normal_visit_acceptance": False,
            "normal_visit_control_executed_count": sum(1 for r in control_entries if r["audio_eval_status"] == "executed"),
            "multiperson_unexecuted_count": sum(1 for r in multiperson_entries if r["audio_eval_status"] == "unexecuted"),
            "missing_or_unsupported_treated_as_pass": False,
            "missing_or_unsupported_treated_as_limit": False,
        },
    }
