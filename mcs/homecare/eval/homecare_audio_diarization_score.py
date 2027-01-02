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
6. 重要発言の独立採点（``critical_terms.independent_checks``）:
   重要語の ``matched`` は存在の確認だけなので、正解と予測へ同じ抽出を掛けた差を別に数える。
   採点対象外（``scorable=False``・``unscored_regions``）は両側から除く。
   採点対象外の時間に重なる認識区間は、時間と本文が採点対象の正解区間に最も近ければ残す。
   数量は節（句読点・括弧で区切る）ごとに読み、値は数として、単位は表記を揃えて比べる。
   「マイナス」は符号とする。「-」「−」は、直前が数量（単位を含む）や英字でないときだけ符号とする。
   改行・「-」と数字の並びの前・ピリオドと数字の間・数字どうし・文末の後・「いいえ」の前の空白だけを区切りとし、ほかは詰める。
   否定は節内で直前の数量と、その間の語（助詞を除く末尾3文字）に結び付け、正解の重要語
   （``kind="drug"``）にある直近の薬名にもひも付ける。数量の後に別の薬名があれば、その薬の否定とする。
   認識の区切りは文の区切りとは限らないので、同じ話者の続く区間が正解の同じ1発話に重なれば空白で
   つないで読む。つなぎ目が正解の節の切れ目なら節を分ける。話者の替わり目と正解の発話の境界ではつながない。
   - ``unspoken_quantity``: 正解に無い数量の個数（時間が重なる区間をまとめて比べる）。
   - ``negation_mismatch``: 否定の数か対象が違うまとまりの数。
   - ``correction_order_mismatch``: 数量の中身は同じで順序が違う話者の数。
   - ``speaker_final_value_mismatch``: 話者ごと・薬ごと・単位ごとの、否定されていない最後の値が違う数。
   話者の対応はここだけ発話の時刻と本文の順で同点を決め、ラベル名に依存させない。
   1件でもあれば判定を保留する。
7. 仮表示・区間末・後処理（``score_partial_stream``）とライブの話者（``score_live_speaker``）は
   停止後の採点と別に集計する。
   - 表示の文字列はそのまま比べ、表記だけの書換えも訂正に数える。
   - 最初の文字までの時間: 発話開始から、空でない表示が最初に出るまで。
   - 安定までの時間: 発話開始から、以後の表示が最後の文字列と変わらなくなるまで。
   - 訂正回数: 直前の表示の末尾への追記ではない書換えの回数。
   - ライブの話者は、その時点までの表示だけで表示ラベルと正解話者を1対1に結ぶ。書換えで
     根拠の表示が無くなった結び付きは解く。録音全体の最適対応では付け直さない。
"""
from __future__ import annotations

from collections import Counter
from decimal import Decimal
from itertools import accumulate
import math
import re
import unicodedata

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


def _hungarian_min_cost(cost_matrix: list[list[int]]) -> list[int]:
    """整数の正方行列の最小コスト割当を求める純 Python ハンガリアン法。"""
    n = len(cost_matrix)
    if n == 0:
        return []
    u: list[float] = [0] * (n + 1)
    v: list[float] = [0] * (n + 1)
    p = [0] * (n + 1)
    way = [0] * (n + 1)

    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv: list[float] = [math.inf] * (n + 1)
        used = [False] * (n + 1)
        while True:
            used[j0] = True
            i0 = p[j0]
            delta: float = math.inf
            j1 = 0
            for j in range(1, n + 1):
                if not used[j]:
                    cur = cost_matrix[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j] = cur
                        way[j] = j0
                    if minv[j] < delta:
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


def _best_pairs(
    ref_list: list[str], hyp_list: list[str], cost: list[list[int]], can_pair: list[list[bool]],
) -> tuple[tuple[str, str], ...]:
    """総コストが最小の 1 対 1 対応を返す。同率なら ``(参照, 予測)`` を並べた組の辞書順で先のものに決める。

    ``cost`` は余りの行・列を足した正方行列。``can_pair`` が偽の割当は「対応なし」とみなす。
    同率の候補どうしで対応の数が等しくなるよう、呼び出し元がコストを組む。
    """
    size = len(cost)
    work = [list(row) for row in cost]
    blocked = sum(max(abs(value) for value in row) for row in cost) * 2 + 1

    def solve() -> tuple[int, list[int]]:
        assignment = _hungarian_min_cost(work)
        return sum(work[i][j] for i, j in enumerate(assignment)), assignment

    best, assignment = solve()
    pairs: list[tuple[str, str]] = []
    for i, ref in enumerate(ref_list):
        current = assignment[i] if assignment[i] < len(hyp_list) and can_pair[i][assignment[i]] else len(hyp_list)
        # いまの最適解より前の予測話者で、総コストを変えずに固定できるものを探す。
        for j in range(current):
            if not can_pair[i][j]:
                continue
            saved = work[i]
            work[i] = [saved[j] if k == j else blocked for k in range(size)]
            total, forced = solve()
            if total == best:
                assignment, current = forced, j
                break
            work[i] = saved
        if current < len(hyp_list):
            work[i] = [work[i][current] if k == current else blocked for k in range(size)]
            pairs.append((ref, hyp_list[current]))
        else:
            work[i] = [blocked if k < len(hyp_list) and can_pair[i][k] else work[i][k] for k in range(size)]
    return tuple(pairs)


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
    size = max(len(ref_list), len(hyp_list))
    # 一致秒数（ナノ秒の整数）の最大化を先に、対応の数の最小化を次に効かせる。
    cost = [[0] * size for _ in range(size)]
    can_pair = [[False] * size for _ in range(size)]
    for i, r in enumerate(ref_list):
        for j, h in enumerate(hyp_list):
            matched = round(overlap.get((r, h), 0.0) * 1_000_000_000)
            if matched > 0:
                cost[i][j] = 1 - matched * (size + 1)
                can_pair[i][j] = True
    return {h: r for r, h in _best_pairs(ref_list, hyp_list, cost, can_pair)}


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
    overlap_total = ref_overlap_sec + hyp_overlap_sec
    ov_f1 = 2.0 * detected_overlap_sec / overlap_total if overlap_total > 0.0 else None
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

    size = max(len(ref_list), len(hyp_list))
    cost = [
        [
            pair_edits[(ref_list[i], hyp_list[j])][0] if i < len(ref_list) and j < len(hyp_list)
            else len(ref_by_spk[ref_list[i]]) if i < len(ref_list)
            else len(hyp_by_spk[hyp_list[j]])
            for j in range(size)
        ]
        for i in range(size)
    ]
    can_pair = [[i < len(ref_list) and j < len(hyp_list) for j in range(size)] for i in range(size)]
    best_cp_pairs = _best_pairs(ref_list, hyp_list, cost, can_pair)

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


# 英字の単位は後ろに英字が続かないときだけ読む（``label`` の ``l`` などを単位にしない）。
_UNIT = (
    r"(?:ミリグラム|ミリリットル|マイクログラム|ミリ|グラム|リットル|(?:mcg|mg|ml|μg|ug|kg|g|l)(?![A-Za-z])|"
    r"錠|包|回|個|枚|本|滴|単位|カプセル|%|時間|分|秒|日|週|か月|ヶ月|カ月|月|年|時|度)"
)
_PER = r"(?:ミリリットル|リットル|(?:ml|min|hr|day|dl|kg|l|h|d)(?![A-Za-z])|時間|時|分|秒|日|週|回)"
_QUANTITY = re.compile(rf"(マイナス|[-−])?(?<![0-9.])(\d+(?:\.\d+)?)({_UNIT})?((?:/{_PER}){{0,2}})", re.IGNORECASE)
# 直前がこの形の「-」は範囲や型番で、符号ではない。
_BEFORE_DASH = re.compile(rf"(?:[A-Za-z]|\d(?:{_UNIT})?(?:/{_PER}){{0,2}})$", re.IGNORECASE)
# 単位が続く漢数字だけを数量にする。数を表さない語は除く。
_KANJI_QUANTITY = re.compile(
    r"(?<![〇零一二三四五六七八九十百千])(?!一緒|一包化|一時[中的停帰保休退預]|十分(?![間後前]))"
    rf"[〇零一二三四五六七八九十百千]+(?={_UNIT})",
    re.IGNORECASE,
)
_UNIT_ALIASES = {
    "ミリグラム": "mg", "ミリリットル": "mL", "マイクログラム": "μg", "グラム": "g", "リットル": "L",
    "mcg": "μg", "ug": "μg", "ml": "mL", "l": "L",
}
_PER_ALIASES = {**_UNIT_ALIASES, "dl": "dL", "min": "分", "h": "時間", "hr": "時間", "時": "時間", "d": "日", "day": "日"}
# 「ん」の否定は動詞の語彙だけを読む（「がまん」「じかん」などの名詞を巻き込まない）。
_N_STEMS = (
    r"(?:飲ま|のま|効か|変わら|かわら|わから|分から|しら|知ら|なら|おら|いら|要ら|食べ|たべ|眠れ|ねむれ|寝れ|"
    r"でき|出来|足り|たり|痛ま|使え|使わ|かまわ|動け|歩け|出|見|(?:(?<=[はもを])|^)せ)"
)
_NEGATION = re.compile(
    r"ではありません|じゃありません|ありません|ではない|じゃない|ではなく|じゃなく|でなく|ません|なかった|ない|なく|なし|"
    r"中止|不要|禁止|^いいえ|^いえ(?![にでのをはがと])|"
    rf"{_N_STEMS}ん(?=$|かった|です|ので|と|し|よ|ね|けど|が)"
)
_NOT_NEGATION = re.compile(r"(?:間違い|まちがい|仕方|しかた|危|あぶ)な[くい]|(?:少|すく)な[くいめ]?")
_FILLER = re.compile(r"[はがをもにでてい]")
_DIGIT = r"[\d〇零一二三四五六七八九十百千]"
# 区切りとして残す空白。改行・符号の前・ピリオドと数字の間・数字どうし（連結させない）・英字どうし・
# 文末の後・「いいえ」の前。文末の「ん」は否定の語彙だけを読む（「お母さん」などを区切らない）。
_SPACE_BOUNDARY = re.compile(
    rf"[^\S\r\n]*[\r\n]\s*|\s+(?=[-−]\d)|(?<=\.)\s+(?=\d)|(?<={_DIGIT})\s+(?={_DIGIT})|(?<=[A-Za-z])\s+(?=[A-Za-z])|"
    rf"(?:(?<=です)|(?<=ます)|(?<=ません))\s+|(?P<verb>{_N_STEMS}ん)\s+|\s+(?=いいえ|いえ(?![にでのをはがと]))"
)

def _clauses(text: str) -> list[str]:
    """数量と否定を結び付ける単位（節）に分ける。"""
    text = unicodedata.normalize("NFKC", text or "")
    text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text)
    text = re.sub(r"\s+", "", _SPACE_BOUNDARY.sub(lambda m: (m["verb"] or "") + "、", text))
    return re.split(r"[、。!?,「」『』()\[\]【】]+", text)


def _clause_length(clause: str) -> int:
    return len(normalize_text(clause))


def _parse_speech(text: str, drugs=()) -> tuple[list[tuple[Decimal, str]], list[bool], Counter, int, list[str]]:
    """(数量の出現順, 各数量が否定されているか, 否定の対象, 否定の無い節の数, 各数量の薬名) を返す。

    ``drugs`` は評価で固定した薬名。数量は、直後の「の＋薬名」、同じ節の直前の薬名、同じ節の後ろの
    薬名、前の節の薬名の順でひも付ける。どれも無ければ空文字。否定は直前の数量に結び付けるが、
    間に別の薬名があればその薬の否定とする。
    """
    names = sorted({normalize_text(unicodedata.normalize("NFKC", d)) for d in drugs} - {""},
                   key=lambda name: (-len(name), name))
    drug_pattern = re.compile("|".join(map(re.escape, names)) or r"(?!)")
    carried = ""
    quantity_drugs: list[str] = []
    quantities: list[tuple[Decimal, str]] = []
    negated: list[bool] = []
    targets: Counter = Counter()
    affirmative = 0
    for clause in _clauses(text):
        norm = _KANJI_QUANTITY.sub(_kanji_to_arabic, clause.translate(_WIDTH))
        norm = _NOT_NEGATION.sub("○", _PUNCT_SPACE.sub("", norm))
        if not norm:
            continue
        found = list(_QUANTITY.finditer(norm))
        offset = len(quantities)
        mentions = list(drug_pattern.finditer(norm))
        for match in found:
            sign, number, unit = match.group(1), match.group(2), (match.group(3) or "").lower()
            if sign and (sign == "マイナス" or not _BEFORE_DASH.search(norm[:match.start()])):
                number = "-" + number
            unit = _UNIT_ALIASES.get(unit, unit)
            for per in match.group(4).lower().split("/")[1:]:
                unit += "/" + _PER_ALIASES.get(per, per)
            quantities.append((Decimal(number), unit))
            negated.append(False)
            following = drug_pattern.match(norm, match.end() + 1) if norm.startswith("の", match.end()) else None
            before = [m.group() for m in mentions if m.end() <= match.start()]
            after = [m.group() for m in mentions if m.start() >= match.end()]
            quantity_drugs.append(
                following.group() if following else (before[-1] if before else next(iter(after), carried)),
            )
        marks = list(_NEGATION.finditer(norm))
        affirmative += not marks
        for mark in marks:
            index = max((i for i, q in enumerate(found) if q.end() <= mark.start()), default=None)
            quantity, begin = None, 0
            mention = next((m for m in reversed(mentions) if m.end() <= mark.start()), None)
            drug = mention.group() if mention else carried
            if index is not None and mention and mention.start() >= found[index].end() \
                    and drug != quantity_drugs[offset + index]:
                begin = mention.start()
            elif index is not None:
                negated[offset + index] = True
                quantity, begin = quantities[offset + index], found[index].end()
                drug = quantity_drugs[offset + index]
            targets[(drug, quantity, _FILLER.sub("", norm[begin:mark.start()])[-3:])] += 1
        if mentions:
            carried = mentions[-1].group()
    return quantities, negated, targets, affirmative, quantity_drugs


def _ordered(segments: list[dict]) -> list[dict]:
    return sorted(segments, key=lambda s: (float(s["start_sec"]), float(s["end_sec"]), str(s.get("utterance_id", ""))))


def _joined(segments: list[dict]) -> str:
    return "。".join(s.get("text", "") for s in _ordered(segments))


def _time_clusters(ref_segments: list[dict], hyp_segments: list[dict]) -> list[tuple[list[dict], list[dict]]]:
    """時間が重なり合う正解と予測の区間をまとめる。端が接するだけの区間は分ける。"""
    items = sorted(
        [(float(s["start_sec"]), float(s["end_sec"]), 0, i, s) for i, s in enumerate(ref_segments)]
        + [(float(s["start_sec"]), float(s["end_sec"]), 1, i, s) for i, s in enumerate(hyp_segments)],
        key=lambda item: item[:4],
    )
    clusters: list[tuple[list[dict], list[dict]]] = []
    cluster_end = -math.inf
    for start, end, side, _, seg in items:
        if start >= cluster_end:
            clusters.append(([], []))
        clusters[-1][side].append(seg)
        cluster_end = max(cluster_end, end)
    return clusters


def _canonical_speakers(segments: list[dict], *, ref: bool) -> list[dict]:
    """話者ラベルを、その話者の区間（時刻と本文）の順の番号へ置き換える。同点の対応がラベル名で変わらない。"""
    def voices(seg: dict) -> list:
        return [_segment_speaker(seg, ref=True)] if ref else _hyp_voices(seg)

    spoken: dict[str, list] = {}
    for seg in segments:
        for label in voices(seg):
            if not is_unassigned_speaker(label):
                spoken.setdefault(label, []).append(
                    (float(seg["start_sec"]), float(seg["end_sec"]), str(seg.get("text", ""))),
                )
    names = {label: f"{i:04d}" for i, label in enumerate(sorted(spoken, key=lambda k: sorted(spoken[k])))}

    result = []
    for seg in segments:
        label = _segment_speaker(seg, ref=ref)
        copy = {**seg, "speaker": names.get(label, label), "acoustic_speaker": names.get(label, label)}
        if seg.get("candidates"):
            copy["candidates"] = [names.get(c, c) for c in seg["candidates"]]
        result.append(copy)
    return result


def _merge_split_utterances(refs: list[dict], hyps: list[dict], mapping: dict[str, str]) -> list[dict]:
    """認識の区切りは文の区切りとは限らない。同じ話者の続く区間が正解の同じ1発話に重なれば1区間にする。

    話者の替わり目と正解の発話の境界ではまとめない。つなぎ目が正解の節の切れ目（そこまでの文字数が
    一致）なら節を分け、そうでなければ空白でつなぐ。
    """
    merged: list[dict] = []
    last: dict[str, tuple[int, dict]] = {}
    for seg in _ordered(hyps):
        label = _segment_speaker(seg, ref=False)
        anchor = None
        if not is_unassigned_speaker(label) and label in mapping:
            overlap, index = max((
                (_overlap_duration(float(seg["start_sec"]), float(seg["end_sec"]),
                                   float(ref["start_sec"]), float(ref["end_sec"])), -i)
                for i, ref in enumerate(refs) if _segment_speaker(ref, ref=True) == mapping[label]
            ), default=(0.0, 0))
            if overlap > 0:
                anchor = -index
        previous = last.get(label)
        if anchor is not None and previous and previous[0] == anchor:
            target = previous[1]
            breaks = set(accumulate(map(_clause_length, _clauses(refs[anchor].get("text", "")))))
            joiner = "、" if sum(map(_clause_length, _clauses(target.get("text", "")))) in breaks else " "
            target["text"] = f"{target.get('text', '')}{joiner}{seg.get('text', '')}"
            target["end_sec"] = max(float(target["end_sec"]), float(seg["end_sec"]))
        else:
            merged.append(dict(seg))
            last[label] = (anchor, merged[-1])
    return merged


def _compute_independent_checks(
    ref_segments: list[dict],
    hyp_segments: list[dict],
    excluded: list[tuple[float, float]],
) -> dict:
    """重要語の有無と別に、未発話の数量・否定・訂正順・話者別の最終値を正解との差で数える。"""
    skipped = _merge_intervals(excluded + [
        (float(s["start_sec"]), float(s["end_sec"])) for s in ref_segments if s.get("scorable") is False
    ])

    def scored(seg: dict, regions: list[tuple[float, float]]) -> bool:
        start, end = float(seg["start_sec"]), float(seg["end_sec"])
        return seg.get("scorable") is not False and (end <= start or bool(_subtract_intervals(start, end, regions)))

    refs = _canonical_speakers([s for s in ref_segments if scored(s, excluded)], ref=True)
    unscorable = [s for s in ref_segments if s.get("scorable") is False]

    def closeness(hyp: dict, turns: list[dict]) -> tuple[float, int]:
        """時間の重なりの割合、次に本文の近さで、最も近い発話との近さを返す。重ならなければ (0, 0)。"""
        start, end = float(hyp["start_sec"]), float(hyp["end_sec"])
        found = [(0.0, 0)]
        for turn in turns:
            overlap = _overlap_duration(start, end, float(turn["start_sec"]), float(turn["end_sec"]))
            if overlap > 0:
                union = max(end, float(turn["end_sec"])) - min(start, float(turn["start_sec"]))
                edits = edit_distance(normalize_text(turn.get("text", "")), normalize_text(hyp.get("text", "")))[0]
                found.append((overlap / union, -edits))
        return max(found, key=lambda item: (item[0] > 0, item))

    def heard_from_scored_turn(hyp: dict) -> bool:
        # 採点対象外の時間に重なっても、採点対象の発話に対応する認識は残す（正解側にもその発話が残る）。
        near = closeness(hyp, refs)
        other = closeness(hyp, unscorable)
        return near[0] > 0 and (other[0] == 0 or near >= other)

    hyps = _canonical_speakers(
        [s for s in hyp_segments if scored(s, excluded) and (scored(s, skipped) or heard_from_scored_turn(s))],
        ref=False,
    )

    drugs = {
        str(kw["term"]) for seg in ref_segments for kw in seg.get("keywords", []) if kw.get("kind") == "drug"
    }
    mapping = find_optimal_speaker_mapping(refs, hyps, excluded)
    hyps = _merge_split_utterances(refs, hyps, mapping)
    unspoken = negation = 0
    for cluster_refs, cluster_hyps in _time_clusters(refs, hyps):
        ref_q, _, ref_neg, _, _ = _parse_speech(_joined(cluster_refs), drugs)
        hyp_q, _, hyp_neg, _, _ = _parse_speech(_joined(cluster_hyps), drugs)
        unspoken += sum((Counter(hyp_q) - Counter(ref_q)).values())
        negation += int(ref_neg != hyp_neg)

    order = final_mismatch = 0
    for speaker in {_segment_speaker(s, ref=True) for s in refs}:
        if is_unassigned_speaker(speaker):
            continue
        ref_q, ref_negated, _, _, ref_drugs = _parse_speech(
            _joined([s for s in refs if _segment_speaker(s, ref=True) == speaker]), drugs,
        )
        hyp_q, hyp_negated, _, _, hyp_drugs = _parse_speech(
            _joined([s for s in hyps if mapping.get(_segment_speaker(s, ref=False)) == speaker]), drugs,
        )
        order += int(ref_q != hyp_q and Counter(ref_q) == Counter(hyp_q))
        # 否定されていない値を薬と単位ごとに後の値で上書きし、最後の値だけを比べる。
        ref_final = {(drug, unit): value for (value, unit), no, drug in zip(ref_q, ref_negated, ref_drugs) if not no}
        hyp_final = {(drug, unit): value for (value, unit), no, drug in zip(hyp_q, hyp_negated, hyp_drugs) if not no}
        final_mismatch += sum(ref_final.get(key) != hyp_final.get(key) for key in set(ref_final) | set(hyp_final))

    return {
        "unspoken_quantity": unspoken,
        "negation_mismatch": negation,
        "correction_order_mismatch": order,
        "speaker_final_value_mismatch": final_mismatch,
    }


def score_utterance_recognition(ref_text: str, hyp_text: str, *, drug_terms) -> dict:
    """1発話の CER・薬名の欠落と偽挿入・数値単位の誤り・否定の脱落と挿入を数える。

    ``drug_terms`` は評価前に固定した薬名の一覧で、長い名前から重ならないように照合する。欠落の分母は
    正解にある薬名、偽挿入の分母は正解に無い薬名。否定の脱落は正解にだけある否定（分母は正解の否定の数）、
    挿入は認識にだけある否定（分母は否定の無い節の数）で、対象の入れ替わりは両方に数える。
    正解が空（全無音）の CER は ``None``。
    """
    ref_norm, hyp_norm = normalize_text(ref_text), normalize_text(hyp_text)
    edits, _, _, insertions = edit_distance(ref_norm, hyp_norm)
    terms = sorted({normalize_text(term) for term in drug_terms} - {""}, key=lambda t: (-len(t), t))
    pattern = re.compile("|".join(map(re.escape, terms)) or r"(?!)")
    spoken, heard = set(pattern.findall(ref_norm)), set(pattern.findall(hyp_norm))
    ref_q, _, ref_neg, affirmative, _ = _parse_speech(ref_text, terms)
    hyp_q, _, hyp_neg, _, _ = _parse_speech(hyp_text, terms)
    return {
        "ref_chars": len(ref_norm),
        "edits": edits,
        "inserted_chars": insertions,
        "cer": (edits / len(ref_norm)) if ref_norm else None,
        "no_recognition": bool(ref_norm) and not hyp_norm,
        "drug_total": len(spoken),
        "drug_omitted": len(spoken - heard),
        "drug_insertion_opportunities": len(terms) - len(spoken),
        "drug_inserted": len(heard - spoken),
        "number_unit_total": len(ref_q),
        "number_unit_missing": sum((Counter(ref_q) - Counter(hyp_q)).values()),
        "number_unit_inserted": sum((Counter(hyp_q) - Counter(ref_q)).values()),
        "negation_total": sum(ref_neg.values()),
        "negation_dropped": sum((ref_neg - hyp_neg).values()),
        "negation_insertion_opportunities": affirmative,
        "negation_inserted": sum((hyp_neg - ref_neg).values()),
    }


def score_partial_stream(speech_start_sec: float, events: list[dict]) -> dict:
    """1発話の表示列 ``[{"shown_at_sec", "text"}]`` から最初の文字・安定までの時間と訂正回数を返す。"""
    shown = sorted(events, key=lambda e: float(e["shown_at_sec"]))
    # 画面の書換えを数えるので、認識の等価判定の正規化は掛けない。
    texts = [str(e.get("text") or "") for e in shown]
    first = next((i for i, text in enumerate(texts) if text.strip()), None)
    if first is None:
        return {"first_char_latency_sec": None, "stable_latency_sec": None, "correction_count": 0}
    stable = len(texts) - 1
    while stable > 0 and texts[stable - 1] == texts[-1]:
        stable -= 1
    return {
        "first_char_latency_sec": float(shown[first]["shown_at_sec"]) - speech_start_sec,
        # 最後に消えた表示は安定とみなさない。
        "stable_latency_sec": (float(shown[stable]["shown_at_sec"]) - speech_start_sec) if texts[-1].strip() else None,
        "correction_count": sum(not after.startswith(before) for before, after in zip(texts, texts[1:])),
    }


def score_live_speaker(ref_segments: list[dict], events: list[dict]) -> dict:
    """録音中の話者表示 ``[{"utterance_id", "shown_at_sec", "speaker"}]`` を表示時点の割当で採点する。"""
    speakers = {
        s["utterance_id"]: str(_segment_speaker(s, ref=True)) for s in ref_segments
        if s.get("scorable") is not False and not is_unassigned_speaker(_segment_speaker(s, ref=True))
    }
    shown: dict[str, str] = {}  # 発話ごとの、その時点の表示ラベル
    bound: dict[str, str] = {}  # 表示ラベル → 正解話者
    history: dict[str, list[tuple[float, bool, bool]]] = {}
    extra = 0
    for event in sorted(events, key=lambda e: (float(e["shown_at_sec"]), str(e["utterance_id"]))):
        uid, label = event["utterance_id"], event.get("speaker")
        if uid not in speakers:
            extra += 1
            continue
        unassigned = is_unassigned_speaker(label)
        if unassigned:
            shown.pop(uid, None)
        else:
            shown[uid] = label
        bound = {
            name: speaker for name, speaker in bound.items()
            if any(current == name and speakers[other] == speaker for other, current in shown.items())
        }
        # 今回の表示を先に結び、解けて空いた分はほかの表示中の発話で結び直す。
        for other in ([] if unassigned else [uid]) + list(shown):
            if shown[other] not in bound and speakers[other] not in bound.values():
                bound[shown[other]] = speakers[other]
        at = float(event["shown_at_sec"])
        correct = not unassigned and bound.get(label) == speakers[uid]
        history.setdefault(uid, []).append((at, correct, unassigned))
        # 対応が変わると、書き換えていない表示中の発話の正誤も変わる。
        for other, current in shown.items():
            now_correct = bound.get(current) == speakers[other]
            if other != uid and history[other][-1][1] != now_correct:
                history[other].append((at, now_correct, False))

    delays: list[float] = []
    initial_wrong = initial_unassigned = final_wrong = switches = 0
    for rows in history.values():
        initial_unassigned += int(rows[0][2])
        initial_wrong += int(not rows[0][1] and not rows[0][2])
        final_wrong += int(not rows[-1][1])
        switches += sum(before[1] != after[1] for before, after in zip(rows, rows[1:]))
        if not rows[0][1] and rows[-1][1]:
            stable = len(rows) - 1
            while rows[stable - 1][1]:
                stable -= 1
            delays.append(rows[stable][0] - rows[0][0])
    return {
        "utterance_count": len(speakers),
        "not_shown_count": len(speakers) - len(history),
        "extra_event_count": extra,
        "initial_misattributed_count": initial_wrong,
        "initial_unassigned_count": initial_unassigned,
        "final_wrong_count": final_wrong,
        "correctness_switch_count": switches,
        "correction_delays_sec": sorted(delays),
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
    checks = _compute_independent_checks(ref_segments, hyp_segments, excluded)
    critical_terms["independent_checks"] = checks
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
    hold_reasons.extend(f"critical_{name}" for name, count in checks.items() if count > 0)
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
