"""意味解析ジョブが試行に数えない保留を同じ入力で続けた回数を数え、上限で失敗として止める。

クラウド側の保留（メンバーごとの有料単位・引継ぎ・ローカル経路の拒否など）は
試行回数を消費しない。保留の原因が解けないまま同じ入力で選ばれ続けると、
ジョブは終わらず、パスごとに Jev の確認や同じ結果の書込みを繰り返し得る。
ここでは連続回数をジョブの payload に持ち、上限に達したら理由コードを付けて
failed に落とす。回数は defer と同じ UPDATE で書く（呼出元の CAS がそのまま柵になる）。

同じ入力の判定は payload の世代・ソース世代・人や自動の再試行ID・実行世代・
試行上限の組で行い、どれかが変われば回数は0から数え直す。再投入・人の再試行・
``revive_failed`` の書込み側は変えずに済む。
"""
from __future__ import annotations

import json

from mcs_util import loads_dict, payload_hash
import semantic_transport

# payload に持つ回数の置き場所
PAYLOAD_KEY = "unsent_defers"
# 連続して数えたこの回数で failed に落とす。保留中の再選択は1分から1時間間隔なので、
# 十数分から半日ほど同じ保留が続いたジョブを止める。止めたジョブは revive_failed が
# 6時間後から最大5回まで戻すので、1入力あたりの保留は最大でこの6倍になる。保留の
# たびに判定の変わった監査の対が書かれても、usable_summary_pair が新しい順に読む
# 100行の窓に収まる。
LIMIT = 12
# 上限で止めたジョブの fetch_jobs.reason_code
REASON = "semantic_unsent_defer_limit"
# 数える保留: メンバー単位のクラウド保留とローカル経路の拒否（試行を消費しない）。
# LLM 停止・GPU の順番待ち・パス時間切れ・入力保留・予算待ちは数えない。
COUNTED_STAGES = frozenset(semantic_transport.MEMBER_HOLD_STAGES)
# 同じ入力かどうかを決める payload の項目
_SERIES_FIELDS = ("generation", "source_generation", "retry_command_id",
                  "execution_generation", "manual_attempt_limit")


def counted(status, diagnostics: dict) -> bool:
    """この結果が、試行に数えずに数える保留かどうか。"""
    cause = diagnostics.get("not_sent") or diagnostics.get("code")
    return status in ("deferred", "deferred_backoff") and cause in COUNTED_STAGES


def series_key(payload: dict) -> str:
    """同じ入力の保留が続いているかを判定する鍵。"""
    return payload_hash([payload.get(field) for field in _SERIES_FIELDS])


def current_count(payload: dict) -> int:
    """今の入力について記録済みの連続回数（別の入力の記録は0）。"""
    entry = payload.get(PAYLOAD_KEY) if isinstance(payload, dict) else None
    if not isinstance(entry, dict) or entry.get("key") != series_key(payload):
        return 0
    value = entry.get("count")
    return value if type(value) is int and value >= 0 else 0


def next_payload(payload_raw: str, hold: bool) -> tuple[str | None, int]:
    """この結果で保存する payload と新しい回数。

    数える保留なら回数を1増やす。それ以外の結果は連続が途切れたので記録を消す。
    書き換えが要らないときは None を返す（payload を変えない）。"""
    payload = loads_dict(payload_raw)
    if payload is None:
        return None, 0
    if hold:
        count = current_count(payload) + 1
        payload[PAYLOAD_KEY] = {"key": series_key(payload), "count": count}
    elif PAYLOAD_KEY in payload:
        payload.pop(PAYLOAD_KEY)
        count = 0
    else:
        return None, 0
    return json.dumps(payload, ensure_ascii=False, sort_keys=True), count


_HEALTH_SQL = (
    "SELECT COUNT(*),COALESCE(MAX(json_extract(payload,'$." + PAYLOAD_KEY + ".count')),0) "
    "FROM fetch_jobs WHERE kind='semantic' AND state='pending' "
    # CASE order keeps json_extract away from malformed payloads
    "AND CASE WHEN json_valid(payload) THEN json_type(payload,'$." + PAYLOAD_KEY + ".count')='integer' "
    "AND json_extract(payload,'$." + PAYLOAD_KEY + ".count')>0 ELSE 0 END")


def health_detail(db, read) -> dict:
    """health の semantic_jobs に添える件数（判定には使わない）。None は読めなかった。

    ``read`` は health の上限つき読取り（呼出元の bounded_health_read）。"""
    try:
        jobs, highest = read(lambda _check: tuple(db.execute(_HEALTH_SQL).fetchone()))
    except Exception:
        jobs = highest = None
    return {"unsent_defer_pending": jobs, "unsent_defer_max": highest,
            "unsent_defer_limit": LIMIT}
