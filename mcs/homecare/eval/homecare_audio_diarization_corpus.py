"""3話者の完全合成訪問音声と実サンプル数の正解時刻表を生成する。

本モジュールは旧2声承認経路（``homecare_audio_bench.py``・``VISIT_SCRIPT``）とは
独立した話者分離診断用コーパス（``corpus_kind = "diarization_diagnostic"``、
``approval_eligible = False``）を扱う。単体で本番有効化・承認の根拠にはならない。

合成手順:
1. ローカルの日本語音声3声（薬剤師・本人・家族）を検査し、不足・重複・同名別役は
   未実施（``status = "unexecuted"``）として理由コードを返す。
2. 合成開始前に役割と音響話者への声割当を固定する。
3. 16kHz mono s16le（``SAMPLE_RATE = 16000``, ``SAMPLE_WIDTH = 2``, ``CHANNELS = 1``）で
   各発話を合成し、実サンプル数で開始・終了・発言ID・台本役割・音響話者・重要語を記録する。
4. 前後無音・発話間無音・同時発話（重複）・採点対象外欠損区間を個別に表現する。
5. 台本・PCM・声の版・生成設定それぞれの SHA-256 指紋と統合条件指紋を記録する。

容量上限:
- 音声長上限: ``MAX_DURATION_SECONDS = 3600`` 秒（60分 = 57,600,000 サンプル）
- 出力上限: ``MAX_OUTPUT_BYTES = 500 * 1024 * 1024`` バイト
- 単一発話上限: ``MAX_CLIP_BYTES = 2 * 1024 * 1024`` バイト
- 30/60分用の反復再生では ``unique_case_count`` を水増しせず、反復由来を明記する。

欠測・未実施理由（``UNEXECUTED_REASONS``）:
- ``voice_list_unavailable``: 音声一覧の取得元が未提供または取得失敗
- ``insufficient_installed_voices``: ローカル日本語音声が3声未満
- ``missing_role_assignment``: 必須3役割（薬剤師・本人・家族）のいずれかが未指定
- ``unexpected_role_assignment``: 規定外の役割名が含まれる
- ``duplicate_voice_assignment``: 同じ声名が重複指定されている
- ``same_voice_different_role``: 異なる役割に同一話者名（正規化後一致を含む）が割当済み
- ``voice_not_installed``: 指定された声がローカル日本語音声一覧に存在しない

作業音声の破棄:
- ``write_working_session`` は一時作業領域を ``0o700`` で作成し、正常終了・中止
  （``KeyboardInterrupt``）・容量不足（``OSError``）・その他例外のいずれでも ``finally`` で
  作業音声を確実に削除する。CI や通常テストでは ``/usr/bin/say`` を自動起動しない。
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
from typing import Callable
import wave

CORPUS_KIND = "diarization_diagnostic"
CORPUS_VERSION = 1
APPROVAL_ELIGIBLE = False

SAMPLE_RATE = 16000
SAMPLE_WIDTH = 2
CHANNELS = 1
DEFAULT_SPEED = 180
DEFAULT_PAUSE_MS = 500

MAX_DURATION_SECONDS = 3600
MAX_OUTPUT_BYTES = 500 * 1024 * 1024
MAX_CLIP_BYTES = 2 * 1024 * 1024

REQUIRED_ROLES = ("薬剤師", "本人", "家族")
ROLE_TO_ACOUSTIC_SPEAKER = {
    "薬剤師": "spk_staff",
    "本人": "spk_patient",
    "家族": "spk_family",
}

DEFAULT_CORPUS_PATH = (
    Path(__file__).resolve().parents[3]
    / "evaluation/homecare_visit_audio_diarization_cases.json"
)
_SAY_BINARY = "/usr/bin/say"
_VOICE_LINE = re.compile(r"^(.+?)\s+ja_JP\s+#\s*(.*)$")
_VARIANT_SUFFIX = re.compile(r"\s*\([^)]*\)\s*$")

UNEXECUTED_REASONS = {
    "voice_list_unavailable": "ローカル日本語音声一覧を取得できないため未実施",
    "insufficient_installed_voices": "ローカルに異なる日本語音声が3声未満のため未実施",
    "missing_role_assignment": "薬剤師・本人・家族の3役割すべてに声が指定されていないため未実施",
    "unexpected_role_assignment": "規定外の役割指定が含まれるため未実施",
    "duplicate_voice_assignment": "同じ音声が複数回指定されているため未実施",
    "same_voice_different_role": "異なる役割に同一音声（派生名含む）が割り当てられているため未実施",
    "voice_not_installed": "指定音声がローカル日本語音声一覧に存在しないため未実施",
}


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_json(payload: object) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return _sha256_bytes(encoded)


def _canonical_voice_identity(name: str) -> str:
    cleaned = _VARIANT_SUFFIX.sub("", name.strip())
    return re.sub(r"\s+", " ", cleaned).casefold()


def parse_japanese_voice_listing(listing: str) -> list[dict[str, str]]:
    """``say -v ?`` 形式のテキストから日本語音声の候補を抽出する。"""
    voices: list[dict[str, str]] = []
    seen: set[str] = set()
    for line in listing.splitlines():
        match = _VOICE_LINE.match(line.strip())
        if not match:
            continue
        name = match.group(1).strip()
        if not name or name in seen:
            continue
        seen.add(name)
        voices.append({
            "name": name,
            "locale": "ja_JP",
            "canonical_id": _canonical_voice_identity(name),
            "sample_note": match.group(2).strip(),
        })
    return voices


def query_system_say_voices(*, timeout: int = 15) -> list[dict[str, str]]:
    """実機診断時のみ ``/usr/bin/say -v ?`` を呼び出して日本語音声一覧を取得する。"""
    output = subprocess.check_output([_SAY_BINARY, "-v", "?"], text=True, timeout=timeout)
    return parse_japanese_voice_listing(output)


def _normalize_installed_voices(installed_voices) -> dict[str, dict[str, str]]:
    if isinstance(installed_voices, str):
        items = parse_japanese_voice_listing(installed_voices)
    else:
        items = []
        for entry in installed_voices:
            if isinstance(entry, str):
                name = entry.strip()
                if name:
                    items.append({
                        "name": name,
                        "locale": "ja_JP",
                        "canonical_id": _canonical_voice_identity(name),
                        "version": "unknown",
                    })
            elif isinstance(entry, dict) and isinstance(entry.get("name"), str) and entry["name"].strip():
                locale = entry.get("locale", "ja_JP")
                if locale != "ja_JP":
                    continue
                name = entry["name"].strip()
                items.append({
                    "name": name,
                    "locale": locale,
                    "canonical_id": _canonical_voice_identity(name),
                    "version": str(entry.get("version", "unknown")),
                })
    return {item["name"]: item for item in items}


def _unexecuted(reason: str, detail: str) -> dict:
    return {
        "ok": False,
        "status": "unexecuted",
        "qualified_three_speaker": False,
        "reason": reason,
        "reason_description": UNEXECUTED_REASONS.get(reason, reason),
        "detail": detail,
        "role_voices": None,
        "acoustic_voices": None,
        "voice_versions": None,
    }


def validate_three_voices(
    voice_spec,
    *,
    installed_voices=None,
    list_voices_fn: Callable[[], object] | None = None,
    allow_system_say: bool = False,
    voice_versions: dict[str, str] | None = None,
) -> dict:
    """3役割に対する日本語3声の独立割当を検査し、不備は未実施理由を返す。"""
    if installed_voices is None:
        if list_voices_fn is not None:
            try:
                installed_voices = list_voices_fn()
            except Exception as exc:  # noqa: BLE001
                return _unexecuted("voice_list_unavailable", f"{type(exc).__name__}")
        elif allow_system_say:
            try:
                installed_voices = query_system_say_voices()
            except Exception as exc:  # noqa: BLE001
                return _unexecuted("voice_list_unavailable", f"{type(exc).__name__}")
        else:
            return _unexecuted("voice_list_unavailable", "installed_voices or list_voices_fn is required")

    installed_map = _normalize_installed_voices(installed_voices)
    distinct_installed_ids = {item["canonical_id"] for item in installed_map.values()}
    if len(distinct_installed_ids) < len(REQUIRED_ROLES):
        return _unexecuted(
            "insufficient_installed_voices",
            f"installed_distinct={len(distinct_installed_ids)} required={len(REQUIRED_ROLES)}",
        )

    role_voices: dict[str, str] = {}
    if isinstance(voice_spec, dict):
        keys = set(voice_spec.keys())
        extra = keys - set(REQUIRED_ROLES)
        if extra:
            return _unexecuted("unexpected_role_assignment", f"unexpected_roles={sorted(extra)}")
        missing = [r for r in REQUIRED_ROLES if r not in voice_spec or not isinstance(voice_spec[r], str) or not voice_spec[r].strip()]
        if missing:
            return _unexecuted("missing_role_assignment", f"missing_roles={missing}")
        role_voices = {role: voice_spec[role].strip() for role in REQUIRED_ROLES}
    elif isinstance(voice_spec, (list, tuple)):
        if len(voice_spec) != len(REQUIRED_ROLES):
            return _unexecuted(
                "missing_role_assignment",
                f"provided={len(voice_spec)} required={len(REQUIRED_ROLES)}",
            )
        if any(not isinstance(v, str) or not v.strip() for v in voice_spec):
            return _unexecuted("missing_role_assignment", "empty voice name")
        role_voices = {role: voice.strip() for role, voice in zip(REQUIRED_ROLES, voice_spec)}
    else:
        return _unexecuted("missing_role_assignment", "voice_spec must be dict or 3-item sequence")

    assigned_names = [role_voices[r] for r in REQUIRED_ROLES]
    if len(set(assigned_names)) != len(REQUIRED_ROLES):
        return _unexecuted("duplicate_voice_assignment", "multiple roles received the exact same voice")

    canonical_ids = [_canonical_voice_identity(name) for name in assigned_names]
    if len(set(canonical_ids)) != len(REQUIRED_ROLES):
        return _unexecuted("same_voice_different_role", "different roles share the same canonical voice identity")

    not_installed = [name for name in assigned_names if name not in installed_map]
    if not_installed:
        return _unexecuted("voice_not_installed", f"missing={sorted(not_installed)}")

    versions = {}
    for role in REQUIRED_ROLES:
        voice = role_voices[role]
        if voice_versions and voice in voice_versions:
            versions[voice] = str(voice_versions[voice])
        else:
            versions[voice] = installed_map[voice].get("version", "unknown")

    acoustic_voices = {ROLE_TO_ACOUSTIC_SPEAKER[role]: role_voices[role] for role in REQUIRED_ROLES}
    return {
        "ok": True,
        "status": "ready",
        "qualified_three_speaker": True,
        "reason": None,
        "reason_description": None,
        "detail": None,
        "role_voices": role_voices,
        "acoustic_voices": acoustic_voices,
        "voice_versions": versions,
    }


def load_diarization_corpus(path: Path = DEFAULT_CORPUS_PATH) -> tuple[dict, str]:
    """3話者診断用コーパスを読み込み、構造検査と SHA-256 指紋を返す。"""
    raw = Path(path).read_bytes()
    digest = _sha256_bytes(raw)
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("invalid_corpus_root")
    if data.get("synthetic") is not True:
        raise ValueError("corpus_must_be_synthetic")
    if data.get("corpus_kind") != CORPUS_KIND:
        raise ValueError("unexpected_corpus_kind")
    if data.get("approval_eligible") is not False:
        raise ValueError("diagnostic_corpus_must_not_be_approval_eligible")
    if data.get("version") != CORPUS_VERSION:
        raise ValueError("unsupported_corpus_version")
    cases = data.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("empty_cases")

    seen_cases: set[str] = set()
    seen_utterances: set[str] = set()
    for case in cases:
        cid = case.get("id")
        if not isinstance(cid, str) or not cid or cid in seen_cases:
            raise ValueError(f"invalid_case_id:{cid}")
        seen_cases.add(cid)
        turns = case.get("turns")
        if not isinstance(turns, list) or not turns:
            raise ValueError(f"empty_turns:{cid}")
        for turn in turns:
            uid = turn.get("utterance_id")
            if not isinstance(uid, str) or not uid or uid in seen_utterances:
                raise ValueError(f"invalid_utterance_id:{uid}")
            seen_utterances.add(uid)
            kind = turn.get("kind", "speech")
            if kind == "speech":
                if turn.get("script_role") not in REQUIRED_ROLES:
                    raise ValueError(f"invalid_script_role:{uid}")
                if not isinstance(turn.get("acoustic_speaker"), str) or not turn["acoustic_speaker"]:
                    raise ValueError(f"missing_acoustic_speaker:{uid}")
                if not isinstance(turn.get("text"), str) or not turn["text"].strip():
                    raise ValueError(f"empty_speech_text:{uid}")
            elif kind in ("silence", "dropout"):
                if not isinstance(turn.get("duration_ms"), (int, float)) or turn["duration_ms"] <= 0:
                    raise ValueError(f"invalid_non_speech_duration:{uid}")
            else:
                raise ValueError(f"unknown_turn_kind:{kind}")
    return data, digest


def mix_pcm_s16le(base: bytearray, offset_samples: int, clip: bytes) -> None:
    """16kHz mono s16le バッファの指定サンプル位置へクリップを加算合成する。"""
    if offset_samples < 0:
        raise ValueError("negative_offset_samples")
    if len(clip) % SAMPLE_WIDTH != 0:
        raise ValueError("odd_pcm_byte_length")
    clip_samples = len(clip) // SAMPLE_WIDTH
    if clip_samples == 0:
        return
    required_bytes = (offset_samples + clip_samples) * SAMPLE_WIDTH
    if len(base) < required_bytes:
        base.extend(bytes(required_bytes - len(base)))

    byte_start = offset_samples * SAMPLE_WIDTH
    byte_end = byte_start + len(clip)
    existing = struct.unpack(f"<{clip_samples}h", base[byte_start:byte_end])
    incoming = struct.unpack(f"<{clip_samples}h", clip)
    mixed = [
        32767 if (a + b) > 32767 else (-32768 if (a + b) < -32768 else (a + b))
        for a, b in zip(existing, incoming)
    ]
    base[byte_start:byte_end] = struct.pack(f"<{clip_samples}h", *mixed)


def _ms_to_samples(ms: float, sample_rate: int) -> int:
    if ms < 0:
        raise ValueError("negative_milliseconds")
    return int(round(ms * sample_rate / 1000.0))


def _merge_sample_intervals(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    cleaned = sorted((s, e) for s, e in intervals if e > s)
    if not cleaned:
        return []
    merged = [cleaned[0]]
    for start, end in cleaned[1:]:
        prev_s, prev_e = merged[-1]
        if start <= prev_e:
            merged[-1] = (prev_s, max(prev_e, end))
        else:
            merged.append((start, end))
    return merged


def recompute_ground_truth_stats(
    utterances: list[dict],
    total_samples: int,
    *,
    sample_rate: int = SAMPLE_RATE,
    unscored_regions: list[dict] | tuple[dict, ...] = (),
) -> dict:
    """正解時刻表から各話者の総時間・重複区間・無音・対象外区間を再計算する。"""
    if total_samples < 0 or sample_rate <= 0:
        raise ValueError("invalid_timeline_parameters")

    per_acoustic_intervals: dict[str, list[tuple[int, int]]] = {}
    per_role_intervals: dict[str, list[tuple[int, int]]] = {}
    events: list[tuple[int, int, str]] = []

    for utt in utterances:
        if utt.get("scorable") is False:
            continue
        start = int(utt["start_sample"])
        end = int(utt["end_sample"])
        if end <= start:
            continue
        spk = utt["acoustic_speaker"]
        role = utt["script_role"]
        per_acoustic_intervals.setdefault(spk, []).append((start, end))
        per_role_intervals.setdefault(role, []).append((start, end))
        events.append((start, 1, spk))
        events.append((end, -1, spk))

    per_acoustic_samples = {
        spk: sum(e - s for s, e in _merge_sample_intervals(ivs))
        for spk, ivs in sorted(per_acoustic_intervals.items())
    }
    per_role_samples = {
        role: sum(e - s for s, e in _merge_sample_intervals(ivs))
        for role, ivs in sorted(per_role_intervals.items())
    }

    events.sort(key=lambda item: (item[0], item[1]))
    active_counts: dict[str, int] = {}
    overlap_intervals: list[dict] = []
    speech_union_samples = 0
    prev_pos: int | None = None

    idx = 0
    while idx < len(events):
        pos = events[idx][0]
        if prev_pos is not None and pos > prev_pos:
            active_speakers = sorted(spk for spk, cnt in active_counts.items() if cnt > 0)
            span = pos - prev_pos
            if active_speakers:
                speech_union_samples += span
            if len(active_speakers) >= 2:
                if (
                    overlap_intervals
                    and overlap_intervals[-1]["end_sample"] == prev_pos
                    and overlap_intervals[-1]["acoustic_speakers"] == active_speakers
                ):
                    overlap_intervals[-1]["end_sample"] = pos
                    overlap_intervals[-1]["duration_samples"] = pos - overlap_intervals[-1]["start_sample"]
                    overlap_intervals[-1]["end_sec"] = pos / sample_rate
                    overlap_intervals[-1]["duration_sec"] = overlap_intervals[-1]["duration_samples"] / sample_rate
                else:
                    overlap_intervals.append({
                        "start_sample": prev_pos,
                        "end_sample": pos,
                        "duration_samples": span,
                        "start_sec": prev_pos / sample_rate,
                        "end_sec": pos / sample_rate,
                        "duration_sec": span / sample_rate,
                        "acoustic_speakers": active_speakers,
                    })
        while idx < len(events) and events[idx][0] == pos:
            _, delta, spk = events[idx]
            active_counts[spk] = active_counts.get(spk, 0) + delta
            if active_counts[spk] <= 0:
                active_counts.pop(spk, None)
            idx += 1
        prev_pos = pos

    unscored_merged = _merge_sample_intervals([
        (int(r["start_sample"]), int(r["end_sample"]))
        for r in unscored_regions
        if int(r["end_sample"]) > int(r["start_sample"])
    ])
    unscored_samples = sum(e - s for s, e in unscored_merged)
    overlap_samples = sum(item["duration_samples"] for item in overlap_intervals)
    silence_samples = max(0, total_samples - speech_union_samples - unscored_samples)

    return {
        "total_samples": total_samples,
        "total_seconds": total_samples / sample_rate,
        "per_acoustic_speaker_samples": per_acoustic_samples,
        "per_acoustic_speaker_seconds": {k: v / sample_rate for k, v in per_acoustic_samples.items()},
        "per_script_role_samples": per_role_samples,
        "per_script_role_seconds": {k: v / sample_rate for k, v in per_role_samples.items()},
        "overlap_intervals": overlap_intervals,
        "overlap_samples": overlap_samples,
        "overlap_seconds": overlap_samples / sample_rate,
        "speech_union_samples": speech_union_samples,
        "speech_union_seconds": speech_union_samples / sample_rate,
        "silence_samples": silence_samples,
        "silence_seconds": silence_samples / sample_rate,
        "unscored_samples": unscored_samples,
        "unscored_seconds": unscored_samples / sample_rate,
    }


def _check_limits(end_sample: int, max_samples: int, max_output_bytes: int) -> None:
    if end_sample > max_samples:
        raise ValueError("duration_limit_exceeded")
    if end_sample * SAMPLE_WIDTH + 44 > max_output_bytes:
        raise ValueError("size_limit_exceeded")


def render_case_audio(
    case: dict,
    voice_assignment: dict,
    render: Callable[[str, str], bytes],
    *,
    sample_rate: int = SAMPLE_RATE,
    max_duration_seconds: float = MAX_DURATION_SECONDS,
    max_output_bytes: int = MAX_OUTPUT_BYTES,
    base_offset_samples: int = 0,
    repeat_cycle: int = 0,
) -> dict:
    """単一症例の音声を固定済みの声割当で合成し、実サンプル数の時刻表を返す。"""
    if not voice_assignment.get("ok") or not voice_assignment.get("qualified_three_speaker"):
        raise ValueError(f"voice_assignment_not_ready:{voice_assignment.get('reason')}")
    if max_duration_seconds > MAX_DURATION_SECONDS:
        raise ValueError("duration_limit_exceeded")

    frozen_role_voices = dict(voice_assignment["role_voices"])
    max_samples = int(round(max_duration_seconds * sample_rate))

    pcm = bytearray()
    cursor = 0
    utterances: list[dict] = []
    silences: list[dict] = []
    overlaps: list[dict] = []
    unscored_regions: list[dict] = []
    prev_speech: dict | None = None

    lead_samples = _ms_to_samples(case.get("leading_silence_ms", 0), sample_rate)
    if lead_samples > 0:
        _check_limits(base_offset_samples + lead_samples, max_samples, max_output_bytes)
        pcm.extend(bytes(lead_samples * SAMPLE_WIDTH))
        silences.append({
            "kind": "leading_silence",
            "start_sample": base_offset_samples,
            "end_sample": base_offset_samples + lead_samples,
            "duration_samples": lead_samples,
            "start_sec": base_offset_samples / sample_rate,
            "end_sec": (base_offset_samples + lead_samples) / sample_rate,
        })
        cursor = lead_samples

    for turn_index, turn in enumerate(case["turns"]):
        kind = turn.get("kind", "speech")
        if kind == "silence":
            dur = _ms_to_samples(turn["duration_ms"], sample_rate)
            _check_limits(base_offset_samples + cursor + dur, max_samples, max_output_bytes)
            end_local = cursor + dur
            if len(pcm) < end_local * SAMPLE_WIDTH:
                pcm.extend(bytes(end_local * SAMPLE_WIDTH - len(pcm)))
            silences.append({
                "kind": "inter_turn_silence",
                "utterance_id": turn["utterance_id"],
                "start_sample": base_offset_samples + cursor,
                "end_sample": base_offset_samples + end_local,
                "duration_samples": dur,
                "start_sec": (base_offset_samples + cursor) / sample_rate,
                "end_sec": (base_offset_samples + end_local) / sample_rate,
            })
            cursor = end_local
            prev_speech = None
            continue

        if kind == "dropout":
            dur = _ms_to_samples(turn["duration_ms"], sample_rate)
            _check_limits(base_offset_samples + cursor + dur, max_samples, max_output_bytes)
            end_local = cursor + dur
            if len(pcm) < end_local * SAMPLE_WIDTH:
                pcm.extend(bytes(end_local * SAMPLE_WIDTH - len(pcm)))
            unscored_regions.append({
                "utterance_id": turn["utterance_id"],
                "reason": turn.get("unscored_reason", "audio_dropout"),
                "start_sample": base_offset_samples + cursor,
                "end_sample": base_offset_samples + end_local,
                "duration_samples": dur,
                "start_sec": (base_offset_samples + cursor) / sample_rate,
                "end_sec": (base_offset_samples + end_local) / sample_rate,
            })
            cursor = end_local
            prev_speech = None
            continue

        role = turn["script_role"]
        acoustic_speaker = turn["acoustic_speaker"]
        voice = frozen_role_voices[role]
        clip = render(voice, turn["text"])
        if not isinstance(clip, (bytes, bytearray)) or not clip or len(clip) % SAMPLE_WIDTH != 0:
            raise ValueError(f"invalid_rendered_pcm:{turn['utterance_id']}")
        if len(clip) > MAX_CLIP_BYTES:
            raise ValueError(f"clip_limit_exceeded:{turn['utterance_id']}")

        clip_samples = len(clip) // SAMPLE_WIDTH
        overlap_ms = float(turn.get("overlap_ms", 0) or 0)
        gap_before_ms = float(turn.get("gap_before_ms", 0) or 0)
        has_overlap = False

        if overlap_ms > 0 and prev_speech is not None:
            prev_start_local = prev_speech["start_sample"] - base_offset_samples
            prev_end_local = prev_speech["end_sample"] - base_offset_samples
            requested_overlap = _ms_to_samples(overlap_ms, sample_rate)
            actual_overlap = min(requested_overlap, prev_end_local - prev_start_local)
            start_local = max(0, prev_end_local - actual_overlap)
            overlap_end_local = min(prev_end_local, start_local + clip_samples)
            if overlap_end_local > start_local:
                has_overlap = True
                prev_speech["has_overlap"] = True
                overlaps.append({
                    "start_sample": base_offset_samples + start_local,
                    "end_sample": base_offset_samples + overlap_end_local,
                    "duration_samples": overlap_end_local - start_local,
                    "start_sec": (base_offset_samples + start_local) / sample_rate,
                    "end_sec": (base_offset_samples + overlap_end_local) / sample_rate,
                    "utterance_ids": [prev_speech["utterance_id"], turn["utterance_id"]],
                    "acoustic_speakers": [prev_speech["acoustic_speaker"], acoustic_speaker],
                    "script_roles": [prev_speech["script_role"], role],
                })
        else:
            gap_samples = _ms_to_samples(gap_before_ms, sample_rate)
            if gap_samples > 0:
                _check_limits(base_offset_samples + cursor + gap_samples, max_samples, max_output_bytes)
                silences.append({
                    "kind": "turn_gap",
                    "start_sample": base_offset_samples + cursor,
                    "end_sample": base_offset_samples + cursor + gap_samples,
                    "duration_samples": gap_samples,
                    "start_sec": (base_offset_samples + cursor) / sample_rate,
                    "end_sec": (base_offset_samples + cursor + gap_samples) / sample_rate,
                })
                cursor += gap_samples
            start_local = cursor

        end_local = start_local + clip_samples
        _check_limits(base_offset_samples + end_local, max_samples, max_output_bytes)
        mix_pcm_s16le(pcm, start_local, bytes(clip))
        cursor = max(cursor, end_local)

        utt_entry = {
            "utterance_id": turn["utterance_id"] if repeat_cycle == 0 else f"{turn['utterance_id']}#r{repeat_cycle}",
            "source_utterance_id": turn["utterance_id"],
            "case_id": case["id"],
            "turn_index": turn_index,
            "script_role": role,
            "acoustic_speaker": acoustic_speaker,
            "voice": voice,
            "text": turn["text"],
            "start_sample": base_offset_samples + start_local,
            "end_sample": base_offset_samples + end_local,
            "duration_samples": clip_samples,
            "start_sec": (base_offset_samples + start_local) / sample_rate,
            "end_sec": (base_offset_samples + end_local) / sample_rate,
            "keywords": list(turn.get("keywords", [])),
            "short_response": bool(turn.get("short_response", False)),
            "has_overlap": has_overlap,
            "scorable": bool(turn.get("scorable", True)),
            "repeat_cycle": repeat_cycle,
            "is_repeated_source": repeat_cycle > 0,
        }
        utterances.append(utt_entry)
        prev_speech = utt_entry

    trail_samples = _ms_to_samples(case.get("trailing_silence_ms", 0), sample_rate)
    if trail_samples > 0:
        _check_limits(base_offset_samples + cursor + trail_samples, max_samples, max_output_bytes)
        end_local = cursor + trail_samples
        if len(pcm) < end_local * SAMPLE_WIDTH:
            pcm.extend(bytes(end_local * SAMPLE_WIDTH - len(pcm)))
        silences.append({
            "kind": "trailing_silence",
            "start_sample": base_offset_samples + cursor,
            "end_sample": base_offset_samples + end_local,
            "duration_samples": trail_samples,
            "start_sec": (base_offset_samples + cursor) / sample_rate,
            "end_sec": (base_offset_samples + end_local) / sample_rate,
        })
        cursor = end_local

    total_samples = len(pcm) // SAMPLE_WIDTH
    pcm_bytes = bytes(pcm)
    return {
        "case_id": case["id"],
        "repeat_cycle": repeat_cycle,
        "is_repeated_source": repeat_cycle > 0,
        "pcm": pcm_bytes,
        "pcm_sha256": _sha256_bytes(pcm_bytes),
        "start_sample": base_offset_samples,
        "end_sample": base_offset_samples + total_samples,
        "total_samples": total_samples,
        "duration_seconds": total_samples / sample_rate,
        "utterances": utterances,
        "overlaps": overlaps,
        "silences": silences,
        "unscored_regions": unscored_regions,
    }


def assemble_session(
    cases: list[dict],
    voice_assignment: dict,
    render: Callable[[str, str], bytes],
    *,
    script_sha256: str | None = None,
    sample_rate: int = SAMPLE_RATE,
    speed: int = DEFAULT_SPEED,
    target_duration_seconds: float | None = None,
    max_duration_seconds: float = MAX_DURATION_SECONDS,
    max_output_bytes: int = MAX_OUTPUT_BYTES,
    repeat_for_duration: bool = False,
) -> dict:
    """複数症例を1本の診断音声と時刻表・指紋へ組立てる（反復を別症例として水増ししない）。"""
    if not cases:
        raise ValueError("empty_cases")
    if max_duration_seconds <= 0 or max_duration_seconds > MAX_DURATION_SECONDS:
        raise ValueError("duration_limit_exceeded")
    if target_duration_seconds is not None:
        if target_duration_seconds <= 0 or target_duration_seconds > max_duration_seconds:
            raise ValueError("duration_limit_exceeded")

    if script_sha256 is None:
        script_sha256 = _sha256_json(cases)

    pcm_buffer = bytearray()
    all_utterances: list[dict] = []
    all_overlaps: list[dict] = []
    all_silences: list[dict] = []
    all_unscored: list[dict] = []
    segments_meta: list[dict] = []

    target_samples = int(round(target_duration_seconds * sample_rate)) if target_duration_seconds is not None else None
    max_samples = int(round(max_duration_seconds * sample_rate))

    # 最初の1巡は全症例を実合成する。反復延長が必要な場合は既存PCMを再利用せず同じrenderで
    # 実サンプル数を検算しつつ、unique_case_count は絶対に増やさない。
    cycle = 0
    while True:
        # 反復時は目標の長さを上限にし、収まらない症例の追加を合成中に止める。
        cycle_limit = target_duration_seconds if cycle > 0 and target_duration_seconds is not None else max_duration_seconds
        for case in cases:
            offset = len(pcm_buffer) // SAMPLE_WIDTH
            try:
                rendered = render_case_audio(
                    case,
                    voice_assignment,
                    render,
                    sample_rate=sample_rate,
                    max_duration_seconds=cycle_limit,
                    max_output_bytes=max_output_bytes,
                    base_offset_samples=offset,
                    repeat_cycle=cycle,
                )
            except ValueError as exc:
                if cycle == 0 or target_samples is None or str(exc) != "duration_limit_exceeded":
                    raise
                # 繰り返しの最後に収まらない症例は、途中で切らずに入れない。残りは無音で目標の長さに揃える。
                _check_limits(target_samples, max_samples, max_output_bytes)
                pcm_buffer.extend(bytes((target_samples - offset) * SAMPLE_WIDTH))
                all_silences.append({
                    "kind": "target_padding",
                    "start_sample": offset,
                    "end_sample": target_samples,
                    "duration_samples": target_samples - offset,
                    "start_sec": offset / sample_rate,
                    "end_sec": target_samples / sample_rate,
                })
                break
            pcm_buffer.extend(rendered["pcm"])
            all_utterances.extend(rendered["utterances"])
            all_overlaps.extend(rendered["overlaps"])
            all_silences.extend(rendered["silences"])
            all_unscored.extend(rendered["unscored_regions"])
            segments_meta.append({
                "case_id": case["id"],
                "repeat_cycle": cycle,
                "is_repeated_source": cycle > 0,
                "start_sample": rendered["start_sample"],
                "end_sample": rendered["end_sample"],
                "total_samples": rendered["total_samples"],
            })
            if target_samples is not None and repeat_for_duration and (len(pcm_buffer) // SAMPLE_WIDTH) >= target_samples:
                break
        current_samples = len(pcm_buffer) // SAMPLE_WIDTH
        if current_samples > max_samples:
            raise ValueError("duration_limit_exceeded")
        if not repeat_for_duration or target_samples is None or current_samples >= target_samples:
            break
        cycle += 1

    total_samples = len(pcm_buffer) // SAMPLE_WIDTH
    pcm_bytes = bytes(pcm_buffer)
    pcm_sha256 = _sha256_bytes(pcm_bytes)

    generation_config = {
        "corpus_kind": CORPUS_KIND,
        "corpus_version": CORPUS_VERSION,
        "sample_rate": sample_rate,
        "sample_width": SAMPLE_WIDTH,
        "channels": CHANNELS,
        "speed": speed,
        "role_voices": dict(voice_assignment["role_voices"]),
        "acoustic_voices": dict(voice_assignment["acoustic_voices"]),
        "repeat_for_duration": bool(repeat_for_duration),
        "target_duration_seconds": target_duration_seconds,
        "max_duration_seconds": max_duration_seconds,
    }
    voice_versions = dict(voice_assignment.get("voice_versions") or {})
    voice_versions_sha256 = _sha256_json(voice_versions)
    generation_config_sha256 = _sha256_json(generation_config)
    condition_fingerprint = _sha256_json({
        "script_sha256": script_sha256,
        "pcm_sha256": pcm_sha256,
        "voice_versions_sha256": voice_versions_sha256,
        "generation_config_sha256": generation_config_sha256,
    })

    stats = recompute_ground_truth_stats(
        all_utterances,
        total_samples,
        sample_rate=sample_rate,
        unscored_regions=all_unscored,
    )

    included_case_ids = list(dict.fromkeys(seg["case_id"] for seg in segments_meta))
    manifest = {
        "corpus_kind": CORPUS_KIND,
        "corpus_version": CORPUS_VERSION,
        "approval_eligible": APPROVAL_ELIGIBLE,
        "synthetic": True,
        "sample_rate": sample_rate,
        "sample_width": SAMPLE_WIDTH,
        "channels": CHANNELS,
        "total_samples": total_samples,
        "duration_seconds": total_samples / sample_rate,
        "unique_case_ids": included_case_ids,
        "unique_case_count": len(included_case_ids),
        "effective_case_count": len(included_case_ids),
        "inflated_case_count": False,
        "playback_segment_count": len(segments_meta),
        "repeat_cycles": segments_meta[-1]["repeat_cycle"],
        "fingerprints": {
            "script_sha256": script_sha256,
            "pcm_sha256": pcm_sha256,
            "voice_versions_sha256": voice_versions_sha256,
            "generation_config_sha256": generation_config_sha256,
            "condition_fingerprint": condition_fingerprint,
        },
        "voice_assignment": {
            "role_voices": dict(voice_assignment["role_voices"]),
            "acoustic_voices": dict(voice_assignment["acoustic_voices"]),
            "voice_versions": voice_versions,
        },
        "generation_config": generation_config,
        "segments": segments_meta,
        "utterances": all_utterances,
        "overlaps": all_overlaps,
        "silences": all_silences,
        "unscored_regions": all_unscored,
        "recomputed_stats": stats,
    }
    return {"pcm": pcm_bytes, "manifest": manifest}


def check_comparable_manifests(manifest_a: dict, manifest_b: dict) -> dict:
    """2つの診断マニフェストの指紋・埋込条件が矛盾せず比較可能かを検証する。

    台本やPCMの原本は受け取らないため、その実体との一致を保証するものではない。
    """
    fp_a, fp_b = manifest_a.get("fingerprints"), manifest_b.get("fingerprints")
    fp_a = fp_a if isinstance(fp_a, dict) else {}
    fp_b = fp_b if isinstance(fp_b, dict) else {}
    keys = ("script_sha256", "pcm_sha256", "voice_versions_sha256", "generation_config_sha256")
    reasons: list[str] = []
    for key in keys:
        if not fp_a.get(key) or not fp_b.get(key) or fp_a.get(key) != fp_b.get(key):
            reasons.append(f"{key}_mismatch")
    if manifest_a.get("corpus_kind") != CORPUS_KIND or manifest_b.get("corpus_kind") != CORPUS_KIND:
        reasons.append("corpus_kind_mismatch")

    for side, manifest, fingerprints in (("a", manifest_a, fp_a), ("b", manifest_b, fp_b)):
        invalid = set()
        for key in (*keys, "condition_fingerprint"):
            value = fingerprints.get(key)
            if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
                invalid.add(key)
                reasons.append(f"{key}_invalid:{side}")
        if not invalid and fingerprints["condition_fingerprint"] != _sha256_json({key: fingerprints[key] for key in keys}):
            reasons.append(f"condition_fingerprint_mismatch:{side}")
        assignment = manifest.get("voice_assignment")
        metadata_fields = (
            ("generation_config", manifest.get("generation_config")),
            ("voice_versions", assignment.get("voice_versions") if isinstance(assignment, dict) else None),
        )
        for key, metadata in metadata_fields:
            if not isinstance(metadata, dict):
                reasons.append(f"{key}_invalid:{side}")
                continue
            try:
                digest = _sha256_json(metadata)
            except (TypeError, ValueError):
                reasons.append(f"{key}_invalid:{side}")
                continue
            digest_key = f"{key}_sha256"
            if digest_key not in invalid and digest != fingerprints[digest_key]:
                reasons.append(f"{digest_key}_mismatch:{side}")
    return {
        "comparable": not reasons,
        "reasons": reasons,
        "condition_fingerprint_a": fp_a.get("condition_fingerprint"),
        "condition_fingerprint_b": fp_b.get("condition_fingerprint"),
    }


# 評価前に固定する記録と対照条件。
EVALUATION_SPLITS = ("tuning", "heldout")
CONTRAST_VARIANTS = ("no_interim", "no_dictionary", "patient_dictionary", "unspoken_term_injected")
CONTRAST_BEAMS = (1, 8)
_RECORD_CASE_KEYS = ("case_id", "split", "speaker_ids", "script_sha256", "pcm_sha256", "ground_truth_sha256")


def _is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_sha256(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def build_evaluation_record(
    *,
    cases: list[dict],
    seed: int,
    critical_terms: list[str],
    drug_terms: list[str],
    exclusions: list[str],
    denominators: dict[str, str],
    tolerances: dict,
) -> dict:
    """評価前に固定する条件を検査し、指紋を付けて返す。

    ``cases`` は1件ごとに ``case_id``・``split``・``speaker_ids``・台本と PCM と正解標本位置の
    SHA-256 を持つ。調整用（tuning）と未使用評価用（heldout）は、話者と台本を共有できない。
    ``tolerances`` の未設定（``None``）は記録できるが、採否判定では保留になる。
    """
    if type(seed) is not int or not cases:
        raise ValueError("invalid_evaluation_record")
    used = {split: {"speaker_ids": set(), "script_sha256": set()} for split in EVALUATION_SPLITS}
    seen: set[str] = set()
    for case in cases:
        if (
            set(case) != set(_RECORD_CASE_KEYS)
            or case["split"] not in EVALUATION_SPLITS
            or not _is_text(case["case_id"])
            or case["case_id"] in seen
            or not isinstance(case["speaker_ids"], (list, tuple))
            or not case["speaker_ids"]
            or not all(map(_is_text, case["speaker_ids"]))
            or not all(_is_sha256(case[key]) for key in ("script_sha256", "pcm_sha256", "ground_truth_sha256"))
        ):
            raise ValueError("invalid_evaluation_record")
        seen.add(case["case_id"])
        used[case["split"]]["speaker_ids"].update(case["speaker_ids"])
        used[case["split"]]["script_sha256"].add(case["script_sha256"])
    for key in ("speaker_ids", "script_sha256"):
        if used["tuning"][key] & used["heldout"][key]:
            raise ValueError(f"split_overlap:{key}")
    record = {
        "synthetic": True,
        "cases": [{**case, "speaker_ids": sorted(case["speaker_ids"])} for case in cases],
        "seed": seed,
        "critical_terms": sorted(critical_terms),
        "drug_terms": sorted(drug_terms),
        "exclusions": sorted(exclusions),
        "denominators": dict(denominators),
        "tolerances": dict(tolerances),
    }
    return {**record, "record_sha256": _sha256_json(record)}


def compute_contrast_key(
    record: dict,
    *,
    case_id: str,
    variant: str,
    engine: str,
    beam: int,
    vad: str,
    weights_sha256: str,
    settings_sha256: str,
) -> str:
    """固定記録の同じ入力に対する対照条件を区別するキー。記録が書き換わっていたら拒否する。"""
    body = {key: value for key, value in record.items() if key != "record_sha256"}
    case = next((c for c in body.get("cases", []) if c["case_id"] == case_id), None)
    if case is None or record.get("record_sha256") != _sha256_json(body):
        raise ValueError("invalid_evaluation_record")
    if (
        variant not in CONTRAST_VARIANTS
        or type(beam) is not int or beam not in CONTRAST_BEAMS
        or not _is_text(engine) or not _is_text(vad)
        or not _is_sha256(weights_sha256) or not _is_sha256(settings_sha256)
    ):
        raise ValueError("invalid_contrast_condition")
    return _sha256_json({
        "record_sha256": record["record_sha256"],
        "case_id": case_id,
        "pcm_sha256": case["pcm_sha256"],
        "variant": variant,
        "engine": engine,
        "beam": beam,
        "vad": vad,
        "weights_sha256": weights_sha256,
        "settings_sha256": settings_sha256,
    })


def render_with_system_say(work_dir: Path, voice: str, text: str, *, speed: int = DEFAULT_SPEED) -> bytes:
    """実機手動測定専用で ``/usr/bin/say`` により1発話の 16kHz mono s16le PCM を生成する。"""
    import resource

    clip_path = Path(work_dir) / "turn_clip.wav"

    def _limit_fsize() -> None:
        resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_CLIP_BYTES, MAX_CLIP_BYTES))

    try:
        subprocess.run(
            [
                _SAY_BINARY,
                "-v",
                voice,
                "-r",
                str(speed),
                "-o",
                str(clip_path),
                "--file-format=WAVE",
                f"--data-format=LEI16@{SAMPLE_RATE}",
                f"--channels={CHANNELS}",
                text,
            ],
            check=True,
            timeout=30,
            preexec_fn=_limit_fsize,
        )
        with wave.open(str(clip_path), "rb") as stream:
            if (stream.getnchannels(), stream.getsampwidth(), stream.getframerate()) != (
                CHANNELS,
                SAMPLE_WIDTH,
                SAMPLE_RATE,
            ):
                raise ValueError("unexpected_wav_format")
            frames = stream.readframes(stream.getnframes())
            if not frames or len(frames) != stream.getnframes() * SAMPLE_WIDTH:
                raise ValueError("invalid_wav_frames")
            return frames
    finally:
        clip_path.unlink(missing_ok=True)


def write_working_session(
    cases: list[dict],
    voice_assignment: dict,
    render: Callable[[str, str], bytes],
    *,
    work_root: Path | None = None,
    on_ready: Callable[[Path, dict], object] | None = None,
    script_sha256: str | None = None,
    sample_rate: int = SAMPLE_RATE,
    speed: int = DEFAULT_SPEED,
    target_duration_seconds: float | None = None,
    max_duration_seconds: float = MAX_DURATION_SECONDS,
    max_output_bytes: int = MAX_OUTPUT_BYTES,
    repeat_for_duration: bool = False,
) -> dict:
    """作業音声を一時領域へ書き出し、終了・中止・容量不足・例外のすべてで必ず削除する。"""
    base_dir = Path(work_root) if work_root is not None else Path(tempfile.gettempdir())
    session_dir = Path(tempfile.mkdtemp(prefix="visit-diar-", dir=str(base_dir)))
    os.chmod(session_dir, 0o700)
    try:
        built = assemble_session(
            cases,
            voice_assignment,
            render,
            script_sha256=script_sha256,
            sample_rate=sample_rate,
            speed=speed,
            target_duration_seconds=target_duration_seconds,
            max_duration_seconds=max_duration_seconds,
            max_output_bytes=max_output_bytes,
            repeat_for_duration=repeat_for_duration,
        )
        audio_path = session_dir / "session.wav"
        manifest_path = session_dir / "manifest.json"
        with wave.open(str(audio_path), "wb") as wav_out:
            wav_out.setparams((CHANNELS, SAMPLE_WIDTH, sample_rate, 0, "NONE", ""))
            wav_out.writeframes(built["pcm"])
        encoded_manifest = json.dumps(built["manifest"], ensure_ascii=False, sort_keys=True).encode("utf-8")
        if audio_path.stat().st_size + len(encoded_manifest) > max_output_bytes:
            raise ValueError("size_limit_exceeded")
        manifest_path.write_bytes(encoded_manifest)
        callback_result = on_ready(session_dir, built["manifest"]) if on_ready is not None else None
        return {"manifest": built["manifest"], "callback_result": callback_result}
    finally:
        shutil.rmtree(session_dir, ignore_errors=False)
