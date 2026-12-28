"""訪問録音の話者分離・文字起こし・重要発言帰属を独立指標で採点する。

本モジュールは既存の ``homecare_conversation_score.score_asr`` や
``homecare_inference_contract.METRICS`` を変更せず、話者別の誤りと重要発言の誤帰属を
独立した診断明細として算出する。採点結果単体では承認（``approval``）にならない。

評価仕様（分子・分母・対応単位・同率決定順）:
1. 対応単位:
   録音単位で1回だけ参照話者と予測話者の1対1最適対応を求める。発話単位やチャンク単位での
   再対応は行わない。未割当ラベル（``UNASSIGNED_SPEAKERS``）はどの参照話者にも割り当てない。
2. 同率時の決定順:
   - DER 用の話者対応: (a) 採点対象区間内の総一致秒数を最大化 → (b) 対応ペア数最小 →
     (c) ``tuple(sorted((ref_speaker, hyp_speaker)))`` の辞書順昇順で一意に固定する。
   - cpCER 用の話者対応: (a) 話者連結文字の総編集距離を最小化 →
     (b) ``tuple(sorted((ref_speaker, hyp_speaker)))`` の辞書順昇順で一意に固定する。
3. DER（境界許容 0.0 秒・重複込み）:
   - 採点対象外区間（``unscored_regions``）を除外した各微小時間区間 ``dt`` について、
     参照アクティブ話者数 ``n_ref``、予測アクティブ話者数 ``n_hyp``、最適対応後の一致話者数
     ``matched`` を集計する。
   - 分子: ``miss_seconds = sum(max(0, n_ref - n_hyp) * dt)``,
     ``false_alarm_seconds = sum(max(0, n_hyp - n_ref) * dt)``,
     ``confusion_seconds = sum((min(n_ref, n_hyp) - matched) * dt)``。
   - 分母: ``total_ref_seconds = sum(n_ref * dt)``。
   - ``der = (miss + false_alarm + confusion) / total_ref_seconds``。
   - 分母 0 のときは ``None``（0 や成功に丸めない）。1.0 を超える生値も丸めず保持する。
   - 採点対象外欠損区間と秒数は ``unscored_regions`` / ``unscored_seconds`` として別途報告する。
4. cpCER / 文字だけ CER / 役割帰属 CER:
   - ``text_cer``: 話者を無視して時系列連結した全文字の編集距離 / 参照文字数（分母0は ``None``、1超保持）。
   - ``cp_cer``: 話者別連結文字の1対1最小編集距離（未割当発話は全文字挿入扱い）/ 参照文字数。
   - ``der_mapped_speaker_cer``: DER の時刻最適対応をそのまま適用した話者別連結 CER。
   - ``role_attributed_cer``: 予測側に台本役割（``script_role``）が付与されている場合、役割入れ替えを
     許さず直接比較した文字誤り率。
5. 未割当率・重複検出・話者数誤差・重要語帰属・時刻ずれ・層別集計:
   - 未割当率: 未割当発話時間 / 全予測発話時間、および未割当発話数 / 全予測発話数。
   - 同時発話の予測区間（``kind="overlap"``）は、``candidates`` の全員が声を出しているとして時間を数える。
     その文字は誰の語か決まらないので、未割当として数える。
   - 重複検出: 参照重複秒と予測重複秒の重なりから適合率・再現率・F1 を算出（分母0は ``None``）。
   - 重要発言（否定・用量・訂正・薬名・別患者言及）: 誤帰属・脱落・未割当を独立集計し、
     「不明」で誤帰属を減らしても未割当と必須発言欠落で判定を保留（``status = "hold"``）とする。
   - 正解台本→要約（``summary_from_reference``）と認識文→要約（``summary_from_transcript``）は
     別ラベル・別集計で分離保持する。
"""
from __future__ import annotations

import itertools
import math
import re

import homecare_conversation_score as conv_score

APPROVAL_ELIGIBLE = False
COLLAR_SECONDS = 0.0
UNASSIGNED_SPEAKERS = frozenset({"", "unknown", "unassigned", "不明", "未割当"})
CRITICAL_KINDS = ("negation", "dosage", "correction", "drug", "third_party")

_WIDTH = str.maketrans("０１２３４５６７８９．", "0123456789.")
_KANJI_NUM = re.compile(r"[〇零一二三四五六七八九十百千]+(?=月|日|錠|包|回|時|枚|個|mg|mL|$)")
_PUNCT_SPACE = re.compile(r"[\s、。！？,!?「」『』]|(?<!\d)\.(?!\d)")


def _kanji_to_arabic(match: re.Match[str]) -> str:
    value = match.group().replace("零", "〇")
    digits = "〇一二三四五六七八九"
    if all(ch in digits for ch in value):
        return "".join(str(digits.index(ch)) for ch in value)
    if not re.fullmatch(
        r"(?:[一二三四五六七八九]?千)?(?:[一二三四五六七八九]?百)?(?:[一二三四五六七八九]?十)?[一二三四五六七八九]?",
        value,
    ):
        return value
    total = digit = 0
    for ch in value:
        if ch in digits:
            digit = digits.index(ch)
        else:
            total += (digit or 1) * {"千": 1000, "百": 100, "十": 10}[ch]
            digit = 0
    return str(total + digit)


def normalize_text(text: str) -> str:
    """全角数字・漢数字を正規化する（小数と同音異義の漢字差は保持する）。"""
    normalized = _KANJI_NUM.sub(_kanji_to_arabic, (text or "").translate(_WIDTH))
    return _PUNCT_SPACE.sub("", normalized)


def edit_distance(source: str, target: str) -> tuple[int, int, int, int]:
    """文字編集距離 (total, substitutions, deletions, insertions) を返す。"""
    row = [(j, 0, 0, j) for j in range(len(target) + 1)]
    for i, left in enumerate(source, 1):
        prev, row = row, [(i, 0, i, 0)]
        for j, right in enumerate(target, 1):
            if left == right:
                row.append(prev[j - 1])
                continue
            index, best = min(
                enumerate((prev[j - 1], prev[j], row[-1]), 1),
                key=lambda pair: pair[1][0],
            )
            counts = list(best)
            counts[0] += 1
            counts[index] += 1
            row.append(tuple(counts))
    return row[-1]


def is_unassigned_speaker(label) -> bool:
    """話者ラベルが未割当・不明かどうかを判定する。"""
    if label is None:
        return True
    if not isinstance(label, str):
        return False
    return label.strip().casefold() in UNASSIGNED_SPEAKERS


def _merge_intervals(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    cleaned = sorted((float(s), float(e)) for s, e in intervals if float(e) > float(s))
    if not cleaned:
        return []
    merged = [cleaned[0]]
    for start, end in cleaned[1:]:
        prev_s, prev_e = merged[-1]
        if start <= prev_e + 1e-12:
            merged[-1] = (prev_s, max(prev_e, end))
        else:
            merged.append((start, end))
    return merged


def _subtract_intervals(
    start: float,
    end: float,
    excluded: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    if end <= start:
        return []
    pieces = [(start, end)]
    for ex_s, ex_e in excluded:
        next_pieces: list[tuple[float, float]] = []
        for p_s, p_e in pieces:
            if ex_e <= p_s or ex_s >= p_e:
                next_pieces.append((p_s, p_e))
            else:
                if p_s < ex_s:
                    next_pieces.append((p_s, ex_s))
                if ex_e < p_e:
                    next_pieces.append((ex_e, p_e))
        pieces = next_pieces
        if not pieces:
            break
    return [(s, e) for s, e in pieces if e - s > 1e-12]


def _extract_unscored(unscored_regions) -> list[tuple[float, float]]:
    raw: list[tuple[float, float]] = []
    for region in unscored_regions or ():
        if isinstance(region, dict):
            s = float(region["start_sec"])
            e = float(region["end_sec"])
        else:
            s, e = float(region[0]), float(region[1])
        if e > s:
            raw.append((s, e))
    return _merge_intervals(raw)


def _segment_speaker(seg: dict, *, ref: bool) -> str | None:
    if ref:
        return seg.get("acoustic_speaker") or seg.get("speaker")
    if "speaker" in seg:
        return seg["speaker"]
    return seg.get("acoustic_speaker")


def _hungarian_min_cost(cost_matrix: list[list[float]]) -> list[int]:
    """正方行列の最小コスト割当を求める純 Python ハンガリアン法。"""
    n = len(cost_matrix)
    if n == 0:
        return []
    u = [0.0] * (n + 1)
    v = [0.0] * (n + 1)
    p = [0] * (n + 1)
    way = [0] * (n + 1)

    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = [math.inf] * (n + 1)
        used = [False] * (n + 1)
        while True:
            used[j0] = True
            i0 = p[j0]
            delta = math.inf
            j1 = 0
            for j in range(1, n + 1):
                if not used[j]:
                    cur = cost_matrix[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j] - 1e-12:
                        minv[j] = cur
                        way[j] = j0
                    if minv[j] < delta - 1e-12:
                        delta = minv[j]
                        j1 = j
            for j in range(n + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break

    assignment = [-1] * n
    for j in range(1, n + 1):
        if p[j] > 0:
            assignment[p[j] - 1] = j - 1
    return assignment


def _compute_overlap_matrix(
    ref_pieces: list[tuple[float, float, str]],
    hyp_pieces: list[tuple[float, float, str]],
) -> dict[tuple[str, str], float]:
    ref_by_spk: dict[str, list[tuple[float, float]]] = {}
    for rs, re_t, rspk in ref_pieces:
        ref_by_spk.setdefault(rspk, []).append((rs, re_t))
    hyp_by_spk: dict[str, list[tuple[float, float]]] = {}
    for hs, he_t, hspk in hyp_pieces:
        hyp_by_spk.setdefault(hspk, []).append((hs, he_t))
    merged_ref = {spk: _merge_intervals(ivs) for spk, ivs in ref_by_spk.items()}
    merged_hyp = {spk: _merge_intervals(ivs) for spk, ivs in hyp_by_spk.items()}

    overlap: dict[tuple[str, str], float] = {}
    for rspk, rivs in merged_ref.items():
        for hspk, hivs in merged_hyp.items():
            total = 0.0
            i = j = 0
            while i < len(rivs) and j < len(hivs):
                lo = max(rivs[i][0], hivs[j][0])
                hi = min(rivs[i][1], hivs[j][1])
                if hi > lo:
                    total += hi - lo
                if rivs[i][1] < hivs[j][1]:
                    i += 1
                else:
                    j += 1
            if total > 0.0:
                overlap[(rspk, hspk)] = total
    return overlap


def _hyp_voices(seg: dict) -> list[str]:
    """予測区間で声が出ている話者。同時発話は候補の全員とし、文字の帰属には使わない（誰の語かは決まらない）。"""
    voices = [c for c in seg.get("candidates") or () if not is_unassigned_speaker(c)] if seg.get("kind") == "overlap" else []
    return sorted(set(voices)) if len(set(voices)) >= 2 else [_segment_speaker(seg, ref=False)]


def find_optimal_speaker_mapping(
    ref_segments: list[dict],
    hyp_segments: list[dict],
    unscored_regions=(),
) -> dict[str, str]:
    """録音単位で1回だけ参照話者と予測話者の1対1最適対応（hyp -> ref）を求める。"""
    excluded = _extract_unscored(unscored_regions)
    ref_pieces: list[tuple[float, float, str]] = []
    hyp_pieces: list[tuple[float, float, str]] = []
    ref_speakers: set[str] = set()
    hyp_speakers: set[str] = set()

    for seg in ref_segments:
        if seg.get("scorable") is False:
            continue
        spk = _segment_speaker(seg, ref=True)
        if is_unassigned_speaker(spk):
            continue
        for s, e in _subtract_intervals(float(seg["start_sec"]), float(seg["end_sec"]), excluded):
            ref_pieces.append((s, e, spk))
            ref_speakers.add(spk)

    for seg in hyp_segments:
        if seg.get("scorable") is False:
            continue
        for spk in _hyp_voices(seg):
            if is_unassigned_speaker(spk):
                continue
            for s, e in _subtract_intervals(float(seg["start_sec"]), float(seg["end_sec"]), excluded):
                hyp_pieces.append((s, e, spk))
                hyp_speakers.add(spk)

    ref_list = sorted(ref_speakers)
    hyp_list = sorted(hyp_speakers)
    if not ref_list or not hyp_list:
        return {}

    overlap = _compute_overlap_matrix(ref_pieces, hyp_pieces)
    if max(len(ref_list), len(hyp_list)) <= 8:
        k = min(len(ref_list), len(hyp_list))
        best_key = None
        best_pairs: tuple[tuple[str, str], ...] = ()
        if len(ref_list) <= len(hyp_list):
            for perm in itertools.permutations(hyp_list, k):
                pairs = tuple(
                    sorted(
                        (r, h)
                        for r, h in zip(ref_list, perm)
                        if overlap.get((r, h), 0.0) > 1e-12
                    )
                )
                score = sum(overlap[(r, h)] for r, h in pairs)
                key = (-round(score, 12), len(pairs), pairs)
                if best_key is None or key < best_key:
                    best_key = key
                    best_pairs = pairs
        else:
            for perm in itertools.permutations(ref_list, k):
                pairs = tuple(
                    sorted(
                        (r, h)
                        for r, h in zip(perm, hyp_list)
                        if overlap.get((r, h), 0.0) > 1e-12
                    )
                )
                score = sum(overlap[(r, h)] for r, h in pairs)
                key = (-round(score, 12), len(pairs), pairs)
                if best_key is None or key < best_key:
                    best_key = key
                    best_pairs = pairs
        return {h: r for r, h in best_pairs}

    size = max(len(ref_list), len(hyp_list))
    max_val = max(overlap.values(), default=0.0)
    cost = [[max_val for _ in range(size)] for _ in range(size)]
    for i, r in enumerate(ref_list):
        for j, h in enumerate(hyp_list):
            cost[i][j] = max_val - overlap.get((r, h), 0.0)
    assignment = _hungarian_min_cost(cost)
    mapping: dict[str, str] = {}
    for i, j in enumerate(assignment):
        if i < len(ref_list) and j < len(hyp_list):
            r, h = ref_list[i], hyp_list[j]
            if overlap.get((r, h), 0.0) > 1e-12:
                mapping[h] = r
    return mapping


def _compute_der_and_overlap(
    ref_segments: list[dict],
    hyp_segments: list[dict],
    mapping: dict[str, str],
    excluded: list[tuple[float, float]],
) -> tuple[dict, dict, dict]:
    ref_pieces: list[tuple[float, float, str]] = []
    hyp_assigned_pieces: list[tuple[float, float, str]] = []
    hyp_unassigned_pieces: list[tuple[float, float, int]] = []

    for seg in ref_segments:
        if seg.get("scorable") is False:
            continue
        spk = _segment_speaker(seg, ref=True)
        if is_unassigned_speaker(spk):
            continue
        for s, e in _subtract_intervals(float(seg["start_sec"]), float(seg["end_sec"]), excluded):
            ref_pieces.append((s, e, spk))

    unassigned_idx = 0
    for seg in hyp_segments:
        if seg.get("scorable") is False:
            continue
        pieces = _subtract_intervals(float(seg["start_sec"]), float(seg["end_sec"]), excluded)
        for spk in _hyp_voices(seg):
            if is_unassigned_speaker(spk):
                for s, e in pieces:
                    hyp_unassigned_pieces.append((s, e, unassigned_idx))
                    unassigned_idx += 1
            else:
                for s, e in pieces:
                    hyp_assigned_pieces.append((s, e, spk))

    points: set[float] = set()
    for s, e, _ in ref_pieces:
        points.add(s)
        points.add(e)
    for s, e, _ in hyp_assigned_pieces:
        points.add(s)
        points.add(e)
    for s, e, _ in hyp_unassigned_pieces:
        points.add(s)
        points.add(e)
    sorted_pts = sorted(points)

    total_ref = miss = false_alarm = confusion = 0.0
    ref_overlap_sec = hyp_overlap_sec = detected_overlap_sec = 0.0
    unassigned_sec = hyp_total_speech_sec = 0.0

    for idx in range(len(sorted_pts) - 1):
        t0, t1 = sorted_pts[idx], sorted_pts[idx + 1]
        dt = t1 - t0
        if dt <= 1e-12:
            continue
        mid = (t0 + t1) / 2.0
        r_active = {spk for s, e, spk in ref_pieces if s <= mid < e}
        h_assigned = {spk for s, e, spk in hyp_assigned_pieces if s <= mid < e}
        h_unassigned_cnt = sum(1 for s, e, _ in hyp_unassigned_pieces if s <= mid < e)

        n_ref = len(r_active)
        n_hyp = len(h_assigned) + h_unassigned_cnt
        total_ref += n_ref * dt
        miss += max(0, n_ref - n_hyp) * dt
        false_alarm += max(0, n_hyp - n_ref) * dt

        mapped_hyp = {mapping[h] for h in h_assigned if h in mapping}
        matched = len(r_active & mapped_hyp)
        confusion += max(0, min(n_ref, n_hyp) - matched) * dt

        if n_hyp > 0:
            hyp_total_speech_sec += n_hyp * dt
        if h_unassigned_cnt > 0:
            unassigned_sec += h_unassigned_cnt * dt

        ref_is_ov = n_ref >= 2
        hyp_is_ov = n_hyp >= 2
        if ref_is_ov:
            ref_overlap_sec += dt
        if hyp_is_ov:
            hyp_overlap_sec += dt
        if ref_is_ov and hyp_is_ov:
            detected_overlap_sec += dt

    if total_ref > 0.0:
        der_val = (miss + false_alarm + confusion) / total_ref
        miss_rate = miss / total_ref
        fa_rate = false_alarm / total_ref
        conf_rate = confusion / total_ref
    else:
        der_val = miss_rate = fa_rate = conf_rate = None

    unscored_sec = sum(e - s for s, e in excluded)
    der_block = {
        "collar_seconds": COLLAR_SECONDS,
        "include_overlap": True,
        "total_ref_seconds": total_ref,
        "miss_seconds": miss,
        "false_alarm_seconds": false_alarm,
        "confusion_seconds": confusion,
        "miss_rate": miss_rate,
        "false_alarm_rate": fa_rate,
        "confusion_rate": conf_rate,
        "der": der_val,
        "unscored_regions": [{"start_sec": s, "end_sec": e, "duration_sec": e - s} for s, e in excluded],
        "unscored_seconds": unscored_sec,
    }

    ov_precision = (detected_overlap_sec / hyp_overlap_sec) if hyp_overlap_sec > 0.0 else None
    ov_recall = (detected_overlap_sec / ref_overlap_sec) if ref_overlap_sec > 0.0 else None
    if ov_precision is not None and ov_recall is not None and (ov_precision + ov_recall) > 0.0:
        ov_f1 = 2.0 * ov_precision * ov_recall / (ov_precision + ov_recall)
    else:
        ov_f1 = None
    overlap_block = {
        "ref_overlap_seconds": ref_overlap_sec,
        "hyp_overlap_seconds": hyp_overlap_sec,
        "detected_overlap_seconds": detected_overlap_sec,
        "precision": ov_precision,
        "recall": ov_recall,
        "f1": ov_f1,
    }

    scorable_hyp_utts = [s for s in hyp_segments if s.get("scorable") is not False]
    unassigned_utt_count = sum(1 for s in scorable_hyp_utts if is_unassigned_speaker(_segment_speaker(s, ref=False)))
    unassigned_block = {
        "unassigned_seconds": unassigned_sec,
        "hyp_total_speech_seconds": hyp_total_speech_sec,
        "unassigned_time_rate": (unassigned_sec / hyp_total_speech_sec) if hyp_total_speech_sec > 0.0 else None,
        "unassigned_utterance_count": unassigned_utt_count,
        "hyp_utterance_count": len(scorable_hyp_utts),
        "unassigned_utterance_rate": (unassigned_utt_count / len(scorable_hyp_utts)) if scorable_hyp_utts else None,
    }
    return der_block, overlap_block, unassigned_block


def _compute_text_and_cp_cer(
    ref_segments: list[dict],
    hyp_segments: list[dict],
    der_mapping: dict[str, str],
) -> tuple[dict, dict, dict, dict]:
    scorable_ref = sorted(
        [s for s in ref_segments if s.get("scorable") is not False and not is_unassigned_speaker(_segment_speaker(s, ref=True))],
        key=lambda s: (float(s["start_sec"]), float(s["end_sec"]), str(s.get("utterance_id", ""))),
    )
    scorable_hyp = sorted(
        [s for s in hyp_segments if s.get("scorable") is not False],
        key=lambda s: (float(s["start_sec"]), float(s["end_sec"]), str(s.get("utterance_id", ""))),
    )

    ref_all_text = "".join(normalize_text(s.get("text", "")) for s in scorable_ref)
    hyp_all_text = "".join(normalize_text(s.get("text", "")) for s in scorable_hyp)
    t_edits, t_sub, t_del, t_ins = edit_distance(ref_all_text, hyp_all_text)
    ref_chars = len(ref_all_text)
    text_cer = {
        "ref_chars": ref_chars,
        "hyp_chars": len(hyp_all_text),
        "edits": t_edits,
        "substitutions": t_sub,
        "deletions": t_del,
        "insertions": t_ins,
        "cer": (t_edits / ref_chars) if ref_chars > 0 else None,
    }

    ref_by_spk: dict[str, str] = {}
    for seg in scorable_ref:
        spk = _segment_speaker(seg, ref=True)
        ref_by_spk[spk] = ref_by_spk.get(spk, "") + normalize_text(seg.get("text", ""))

    hyp_by_spk: dict[str, str] = {}
    unassigned_text = ""
    for seg in scorable_hyp:
        spk = _segment_speaker(seg, ref=False)
        norm = normalize_text(seg.get("text", ""))
        if is_unassigned_speaker(spk):
            unassigned_text += norm
        else:
            hyp_by_spk[spk] = hyp_by_spk.get(spk, "") + norm

    ref_list = sorted(ref_by_spk.keys())
    hyp_list = sorted(hyp_by_spk.keys())
    pair_edits: dict[tuple[str, str], tuple[int, int, int, int]] = {}
    for r in ref_list:
        for h in hyp_list:
            pair_edits[(r, h)] = edit_distance(ref_by_spk[r], hyp_by_spk[h])

    best_cp_pairs: tuple[tuple[str, str], ...] = ()
    if max(len(ref_list), len(hyp_list)) <= 8:
        k = min(len(ref_list), len(hyp_list))
        best_key = None
        if len(ref_list) <= len(hyp_list):
            for perm in itertools.permutations(hyp_list, k):
                pairs = tuple(sorted(zip(ref_list, perm)))
                matched_h = {h for _, h in pairs}
                edits = (
                    sum(pair_edits[(r, h)][0] for r, h in pairs)
                    + sum(len(hyp_by_spk[h]) for h in hyp_list if h not in matched_h)
                    + len(unassigned_text)
                )
                key = (edits, pairs)
                if best_key is None or key < best_key:
                    best_key = key
                    best_cp_pairs = pairs
        else:
            for perm in itertools.permutations(ref_list, k):
                pairs = tuple(sorted(zip(perm, hyp_list)))
                matched_r = {r for r, _ in pairs}
                edits = (
                    sum(pair_edits[(r, h)][0] for r, h in pairs)
                    + sum(len(ref_by_spk[r]) for r in ref_list if r not in matched_r)
                    + len(unassigned_text)
                )
                key = (edits, pairs)
                if best_key is None or key < best_key:
                    best_key = key
                    best_cp_pairs = pairs
    else:
        size = max(len(ref_list), len(hyp_list))
        cost = [[0.0 for _ in range(size)] for _ in range(size)]
        for i in range(size):
            for j in range(size):
                if i < len(ref_list) and j < len(hyp_list):
                    cost[i][j] = float(pair_edits[(ref_list[i], hyp_list[j])][0])
                elif i < len(ref_list):
                    cost[i][j] = float(len(ref_by_spk[ref_list[i]]))
                elif j < len(hyp_list):
                    cost[i][j] = float(len(hyp_by_spk[hyp_list[j]]))
        assignment = _hungarian_min_cost(cost)
        best_cp_pairs = tuple(
            sorted(
                (ref_list[i], hyp_list[j])
                for i, j in enumerate(assignment)
                if i < len(ref_list) and j < len(hyp_list)
            )
        )

    def _tally_by_pairs(pairs_list: list[tuple[str, str]]) -> dict:
        matched_r = {r for r, _ in pairs_list}
        matched_h = {h for _, h in pairs_list}
        total = sub = dele = ins = 0
        for r, h in pairs_list:
            e, s_c, d_c, i_c = edit_distance(ref_by_spk.get(r, ""), hyp_by_spk.get(h, ""))
            total += e
            sub += s_c
            dele += d_c
            ins += i_c
        for r in ref_list:
            if r not in matched_r:
                n = len(ref_by_spk[r])
                total += n
                dele += n
        for h in hyp_list:
            if h not in matched_h:
                n = len(hyp_by_spk[h])
                total += n
                ins += n
        if unassigned_text:
            n = len(unassigned_text)
            total += n
            ins += n
        return {
            "ref_chars": ref_chars,
            "edits": total,
            "substitutions": sub,
            "deletions": dele,
            "insertions": ins,
            "cer": (total / ref_chars) if ref_chars > 0 else None,
            "mapping": {h: r for r, h in pairs_list},
        }

    cp_cer = _tally_by_pairs(list(best_cp_pairs))
    der_pairs = [(r, h) for h, r in sorted(der_mapping.items(), key=lambda kv: (kv[1], kv[0])) if r in ref_by_spk and h in hyp_by_spk]
    der_mapped_cer = _tally_by_pairs(der_pairs)

    # 役割ラベルが予測側に明示されている場合は、入替なし直接比較の role_attributed_cer も算出する。
    has_hyp_roles = any(
        isinstance(s.get("script_role"), str) and not is_unassigned_speaker(s.get("script_role"))
        for s in scorable_hyp
    )
    if has_hyp_roles:
        ref_by_role: dict[str, str] = {}
        hyp_by_role: dict[str, str] = {}
        unassigned_role_text = ""
        for seg in scorable_ref:
            role = seg.get("script_role") or _segment_speaker(seg, ref=True)
            ref_by_role[role] = ref_by_role.get(role, "") + normalize_text(seg.get("text", ""))
        for seg in scorable_hyp:
            role = seg.get("script_role")
            norm = normalize_text(seg.get("text", ""))
            if is_unassigned_speaker(role):
                unassigned_role_text += norm
            else:
                hyp_by_role[role] = hyp_by_role.get(role, "") + norm
        all_roles = sorted(set(ref_by_role) | set(hyp_by_role))
        r_total = r_sub = r_del = r_ins = 0
        for role in all_roles:
            e, s_c, d_c, i_c = edit_distance(ref_by_role.get(role, ""), hyp_by_role.get(role, ""))
            r_total += e
            r_sub += s_c
            r_del += d_c
            r_ins += i_c
        r_total += len(unassigned_role_text)
        r_ins += len(unassigned_role_text)
        role_attributed_cer = {
            "evaluated": True,
            "ref_chars": ref_chars,
            "edits": r_total,
            "substitutions": r_sub,
            "deletions": r_del,
            "insertions": r_ins,
            "cer": (r_total / ref_chars) if ref_chars > 0 else None,
        }
    else:
        role_attributed_cer = {
            "evaluated": False,
            "ref_chars": ref_chars,
            "edits": None,
            "substitutions": None,
            "deletions": None,
            "insertions": None,
            "cer": None,
        }

    return text_cer, cp_cer, der_mapped_cer, role_attributed_cer


def _term_present(norm_text: str, raw_term: str) -> bool:
    norm_term = normalize_text(raw_term)
    if not norm_term:
        return False
    # 小数・桁数の誤一致（0.5錠の中に5錠を誤マッチ等）を防ぐため先頭・末尾の数字境界を検査する。
    prefix = r"(?<![0-9.])" if norm_term[0].isdigit() else ""
    suffix = r"(?![0-9.])" if norm_term[-1].isdigit() else ""
    return bool(re.search(prefix + re.escape(norm_term) + suffix, norm_text))


def _overlap_duration(a_start: float, a_end: float, b_start: float, b_end: float) -> float:
    return max(0.0, min(a_end, b_end) - max(a_start, b_start))


def _speaker_matches(ref_seg: dict, hyp_seg: dict, mapping: dict[str, str]) -> bool:
    h_spk = _segment_speaker(hyp_seg, ref=False)
    if is_unassigned_speaker(h_spk):
        return False
    r_spk = _segment_speaker(ref_seg, ref=True)
    if mapping.get(h_spk) != r_spk:
        return False
    h_role = hyp_seg.get("script_role")
    r_role = ref_seg.get("script_role")
    if isinstance(h_role, str) and not is_unassigned_speaker(h_role) and isinstance(r_role, str):
        if h_role != r_role:
            return False
    return True


def _compute_critical_terms(
    ref_segments: list[dict],
    hyp_segments: list[dict],
    mapping: dict[str, str],
) -> dict:
    scorable_hyp = [s for s in hyp_segments if s.get("scorable") is not False]
    by_kind = {
        kind: {"total": 0, "matched": 0, "misattributed": 0, "omitted": 0, "unassigned": 0}
        for kind in CRITICAL_KINDS
    }
    total = matched = misattributed = omitted = unassigned = 0
    third_party_misattributed = 0
    details: list[dict] = []

    for ref_seg in ref_segments:
        if ref_seg.get("scorable") is False:
            continue
        r_start, r_end = float(ref_seg["start_sec"]), float(ref_seg["end_sec"])
        overlapping_hyps = [
            h for h in scorable_hyp
            if _overlap_duration(r_start, r_end, float(h["start_sec"]), float(h["end_sec"])) > 0.0
        ]
        for kw in ref_seg.get("keywords", []):
            if not kw.get("critical", True):
                continue
            term = str(kw["term"])
            kind = str(kw.get("kind", "drug"))
            if kind not in by_kind:
                by_kind[kind] = {"total": 0, "matched": 0, "misattributed": 0, "omitted": 0, "unassigned": 0}
            total += 1
            by_kind[kind]["total"] += 1

            matching_text_hyps = [
                h for h in overlapping_hyps
                if _term_present(normalize_text(h.get("text", "")), term)
            ]
            if any(_speaker_matches(ref_seg, h, mapping) for h in matching_text_hyps):
                outcome = "matched"
                matched += 1
                by_kind[kind]["matched"] += 1
            elif any(not is_unassigned_speaker(_segment_speaker(h, ref=False)) for h in matching_text_hyps):
                outcome = "misattributed"
                misattributed += 1
                by_kind[kind]["misattributed"] += 1
                if kind == "third_party":
                    for h in matching_text_hyps:
                        h_spk = _segment_speaker(h, ref=False)
                        if mapping.get(h_spk) == "spk_patient" or h.get("script_role") == "本人":
                            third_party_misattributed += 1
                            break
            elif matching_text_hyps:
                outcome = "unassigned"
                unassigned += 1
                by_kind[kind]["unassigned"] += 1
            else:
                outcome = "omitted"
                omitted += 1
                by_kind[kind]["omitted"] += 1

            details.append({
                "utterance_id": ref_seg.get("utterance_id"),
                "term": term,
                "kind": kind,
                "outcome": outcome,
            })

    return {
        "total_critical": total,
        "matched": matched,
        "misattributed": misattributed,
        "omitted": omitted,
        "unassigned": unassigned,
        "third_party_misattributed": third_party_misattributed,
        "misattribution_rate": (misattributed / total) if total > 0 else None,
        "omission_rate": (omitted / total) if total > 0 else None,
        "unassigned_rate": (unassigned / total) if total > 0 else None,
        "by_kind": by_kind,
        "details": details,
    }


def _compute_timestamp_offsets_and_strata(
    ref_segments: list[dict],
    hyp_segments: list[dict],
    mapping: dict[str, str],
) -> tuple[dict, dict]:
    scorable_ref = [
        s for s in ref_segments
        if s.get("scorable") is not False and not is_unassigned_speaker(_segment_speaker(s, ref=True))
    ]
    scorable_hyp = [s for s in hyp_segments if s.get("scorable") is not False]

    # 参照発話同士の重複有無を再確認する
    ref_has_overlap: list[bool] = []
    for idx, seg in enumerate(scorable_ref):
        ov = bool(seg.get("has_overlap", False))
        if not ov:
            s0, e0 = float(seg["start_sec"]), float(seg["end_sec"])
            for j, other in enumerate(scorable_ref):
                if j != idx and _overlap_duration(s0, e0, float(other["start_sec"]), float(other["end_sec"])) > 1e-12:
                    ov = True
                    break
        ref_has_overlap.append(ov)

    start_offsets: list[float] = []
    end_offsets: list[float] = []
    boundary_offsets: list[float] = []

    strata_buckets = {
        "short_responses": {"count": 0, "matched_speaker": 0, "missed": 0, "ref_chars": 0, "edits": 0},
        "overlaps": {"count": 0, "matched_speaker": 0, "missed": 0, "ref_chars": 0, "edits": 0},
        "non_overlap_regular": {"count": 0, "matched_speaker": 0, "missed": 0, "ref_chars": 0, "edits": 0},
    }

    for idx, ref_seg in enumerate(scorable_ref):
        r_start, r_end = float(ref_seg["start_sec"]), float(ref_seg["end_sec"])
        candidates = [
            (
                1 if _speaker_matches(ref_seg, h, mapping) else 0,
                _overlap_duration(r_start, r_end, float(h["start_sec"]), float(h["end_sec"])),
                -abs(float(h["start_sec"]) - r_start),
                h,
            )
            for h in scorable_hyp
            if _overlap_duration(r_start, r_end, float(h["start_sec"]), float(h["end_sec"])) > 0.0
        ]
        best_hyp = max(candidates, key=lambda row: (row[0], row[1], row[2]))[3] if candidates else None

        if best_hyp is not None:
            s_off = abs(float(best_hyp["start_sec"]) - r_start)
            e_off = abs(float(best_hyp["end_sec"]) - r_end)
            start_offsets.append(s_off)
            end_offsets.append(e_off)
            boundary_offsets.append((s_off + e_off) / 2.0)

        norm_ref = normalize_text(ref_seg.get("text", ""))
        norm_hyp = normalize_text(best_hyp.get("text", "")) if best_hyp is not None else ""
        edits = edit_distance(norm_ref, norm_hyp)[0]
        spk_ok = best_hyp is not None and _speaker_matches(ref_seg, best_hyp, mapping)

        bucket_names: list[str] = []
        if bool(ref_seg.get("short_response", False)):
            bucket_names.append("short_responses")
        if ref_has_overlap[idx]:
            bucket_names.append("overlaps")
        if not bucket_names:
            bucket_names.append("non_overlap_regular")

        for name in bucket_names:
            bucket = strata_buckets[name]
            bucket["count"] += 1
            bucket["ref_chars"] += len(norm_ref)
            bucket["edits"] += edits
            if best_hyp is None:
                bucket["missed"] += 1
            elif spk_ok:
                bucket["matched_speaker"] += 1

    timestamp_offset = {
        "matched_utterance_count": len(boundary_offsets),
        "total_ref_utterance_count": len(scorable_ref),
        "mean_start_offset_sec": (sum(start_offsets) / len(start_offsets)) if start_offsets else None,
        "mean_end_offset_sec": (sum(end_offsets) / len(end_offsets)) if end_offsets else None,
        "mean_boundary_offset_sec": (sum(boundary_offsets) / len(boundary_offsets)) if boundary_offsets else None,
        "max_boundary_offset_sec": max(max(start_offsets, default=0.0), max(end_offsets, default=0.0)) if boundary_offsets else None,
    }

    strata_result = {}
    for name, bucket in strata_buckets.items():
        cnt = bucket["count"]
        rc = bucket["ref_chars"]
        strata_result[name] = {
            **bucket,
            "speaker_accuracy": (bucket["matched_speaker"] / cnt) if cnt > 0 else None,
            "miss_rate": (bucket["missed"] / cnt) if cnt > 0 else None,
            "cer": (bucket["edits"] / rc) if rc > 0 else None,
        }
    return timestamp_offset, strata_result


def score_diarization_recording(
    ref_segments: list[dict],
    hyp_segments: list[dict],
    *,
    unscored_regions=(),
) -> dict:
    """1録音の話者分離・文字起こし・重要発言帰属を独立採点して診断報告を返す。"""
    excluded = _extract_unscored(unscored_regions)
    mapping = find_optimal_speaker_mapping(ref_segments, hyp_segments, unscored_regions=excluded)
    der_block, overlap_block, unassigned_block = _compute_der_and_overlap(
        ref_segments, hyp_segments, mapping, excluded,
    )
    text_cer, cp_cer, der_mapped_cer, role_attributed_cer = _compute_text_and_cp_cer(
        ref_segments, hyp_segments, mapping,
    )
    critical_terms = _compute_critical_terms(ref_segments, hyp_segments, mapping)
    timestamp_offset, strata = _compute_timestamp_offsets_and_strata(ref_segments, hyp_segments, mapping)

    ref_speakers = sorted({
        _segment_speaker(s, ref=True)
        for s in ref_segments
        if s.get("scorable") is not False and not is_unassigned_speaker(_segment_speaker(s, ref=True))
    })
    hyp_speakers = sorted({
        spk
        for s in hyp_segments if s.get("scorable") is not False
        for spk in _hyp_voices(s) if not is_unassigned_speaker(spk)
    })
    speaker_count = {
        "ref_speaker_count": len(ref_speakers),
        "hyp_speaker_count": len(hyp_speakers),
        "speaker_count_error": len(hyp_speakers) - len(ref_speakers),
        "speaker_count_abs_error": abs(len(hyp_speakers) - len(ref_speakers)),
    }

    hold_reasons: list[str] = []
    if unassigned_block["unassigned_utterance_count"] > 0 or unassigned_block["unassigned_seconds"] > 0.0:
        hold_reasons.append("unassigned_speech_present")
    if critical_terms["omitted"] > 0:
        hold_reasons.append("critical_term_omitted")
    if critical_terms["unassigned"] > 0:
        hold_reasons.append("critical_term_unassigned")
    if critical_terms["misattributed"] > 0:
        hold_reasons.append("critical_term_misattributed")
    if critical_terms["third_party_misattributed"] > 0:
        hold_reasons.append("third_party_misattributed")
    if der_block["der"] is None or cp_cer["cer"] is None:
        hold_reasons.append("zero_denominator_metric")

    return {
        "scoring_kind": "diarization_diagnostic",
        "approval_eligible": APPROVAL_ELIGIBLE,
        "approval": None,
        "mapping_unit": "recording_once_1to1",
        "tie_break_rule": "max_overlap_then_min_pairs_then_lex_ref_hyp_pairs",
        "speaker_mapping": dict(sorted(mapping.items())),
        "speaker_count": speaker_count,
        "der": der_block,
        "text_cer": text_cer,
        "cp_cer": cp_cer,
        "der_mapped_speaker_cer": der_mapped_cer,
        "role_attributed_cer": role_attributed_cer,
        "overlap": overlap_block,
        "unassigned": unassigned_block,
        "critical_terms": critical_terms,
        "timestamp_offset": timestamp_offset,
        "strata": strata,
        "judgment": {
            "status": "hold" if hold_reasons else "diagnostic_complete",
            "hold_reasons": sorted(hold_reasons),
            "approval_eligible": APPROVAL_ELIGIBLE,
            "approval": None,
        },
    }


def score_summary_pipelines(
    expect: dict,
    *,
    summary_from_reference: list[dict] | None = None,
    summary_from_transcript: list[dict] | None = None,
) -> dict:
    """正解台本→要約と認識文→要約を別ラベル・別集計で独立採点する。"""
    results: dict[str, dict] = {
        "approval_eligible": APPROVAL_ELIGIBLE,
        "approval": None,
        "pipelines": {},
    }
    if summary_from_reference is not None:
        results["pipelines"]["summary_from_reference"] = {
            "pipeline": "summary_from_reference",
            "input_source": "reference_script",
            "metrics": conv_score.score_summary(expect, summary_from_reference),
        }
    else:
        results["pipelines"]["summary_from_reference"] = {
            "pipeline": "summary_from_reference",
            "input_source": "reference_script",
            "metrics": None,
        }

    if summary_from_transcript is not None:
        results["pipelines"]["summary_from_transcript"] = {
            "pipeline": "summary_from_transcript",
            "input_source": "asr_transcript",
            "metrics": conv_score.score_summary(expect, summary_from_transcript),
        }
    else:
        results["pipelines"]["summary_from_transcript"] = {
            "pipeline": "summary_from_transcript",
            "input_source": "asr_transcript",
            "metrics": None,
        }
    return results
