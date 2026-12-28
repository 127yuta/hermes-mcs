"""意味解析ジョブが試行に数えない保留を同じ入力で続けた回数を数え、上限で失敗として止める。

クラウド側の保留（メンバーごとの有料単位・引継ぎ・ローカル経路の拒否など）は
試行回数を消費しない。保留の原因が解けないまま同じ入力で選ばれ続けると、
ジョブは終わらず、パスごとに Jev の確認や同じ結果の書込みを繰り返し得る。
ここでは連続回数をジョブの payload に持ち、上限に達したら理由コードを付けて
failed に落とす。回数は defer と同じ UPDATE で書く（呼出元の CAS がそのまま柵になる）。

同じ入力の判定は payload の世代・ソース世代・人や自動の再試行ID・実行世代・
試行上限と、そのパスで実効の実行世代（モデル・評価方針）の組で行い、どれかが
変われば回数は0から数え直す。再投入・人の再試行・自動再試行で新しい入力に
切り替える際は、次の実行を待たずに稼働状況にも反映するため古い回数を消す。
"""
from __future__ import annotations

import json

from ledger_semantic_sources import DISPATCH_RECHECK_KEY, UNSENT_DEFERS_KEY as PAYLOAD_KEY, reset_unsent_defers
from mcs_util import loads_dict, payload_hash
import semantic_transport

# 連続して数えたこの回数で failed に落とす。保留中の再選択は1分から1時間間隔なので、
# 十数分から半日ほど同じ保留が続いたジョブを止める。止めたジョブは revive_failed が
# 6時間後から最大5回まで戻すので、1入力あたりの保留は最大でこの6倍になる。保留の
# たびに判定の変わった監査の対が書かれても、usable_summary_pair が新しい順に読む
# 100行の窓に収まる。
LIMIT = 12
# 上限で止めたジョブの fetch_jobs.reason_code
REASON = "semantic_unsent_defer_limit"
# 数える保留: 入力を変えない限り解けないと送信経路が示したクラウド保留だけ。
# メンバーの有料単位の未確定・引継ぎ・ローカル経路の拒否のうち、そのパスの送信前拒否が
# すべて「同じ要求の確定済みの繰返し（settled_repeat）」か「終了した要求の引継ぎ待ち
# （parked）」だったもの（semantic_job_processor が diagnostics の unsent_settled に記録）。
# 予算上限や停止で次の送信を断られた保留（cloud_send_blocked。待つだけでは解けない停止は
# unsent_stopped の印を持ち、1時間待つが数えない）、別プロセスの送信待ち
# （worker_wait）、処理時間切れ（cloud_guard・cloud_deadline）、容量待ち（cloud_capacity）、
# LLM 停止・GPU の順番待ち・入力保留は、時間か設定で解け得るので数えない。
COUNTED_STAGES = frozenset({"cloud_unit_unresolved", "cloud_superseded_local",
                            semantic_transport.LOCAL_REFUSED_STAGE})
# 時間か設定で解け得る保留理由。この種の拒否は unsent の印を持たず unsent_settled を
# 取り消さないので、同じパスの別の対象にこれが1つでもあればそのパスは数えない。
_TRANSIENT_STAGES = (frozenset(semantic_transport.MEMBER_HOLD_STAGES) - COUNTED_STAGES) | {
    "cloud_budget_blocked", "cloud_deadline", "cloud_pricing_unverified", "cloud_owner_transaction"}
# 同じ入力かどうかを決める payload の項目（実効の実行世代は呼出元が別に渡す）
_SERIES_FIELDS = ("generation", "source_generation", "retry_command_id",
                  "execution_generation", "manual_attempt_limit")


def counted(status, diagnostics: dict) -> bool:
    """この結果が、試行に数えずに数える保留かどうか。

    ジョブ全体の停止（not_sent）があればその理由だけで判定する。なければ先頭の理由と、
    対象ごとに確定した保留理由（held_target_codes）のどれかが数える保留であればよい。
    空の要約の修復を断られた対象は、先頭の理由が audit_empty_unverified のままでも
    対象ごとの理由で数える。ただし同じパスのどれかの理由が時間で解け得る保留
    （容量待ち・時間切れ・予算待ちなど）なら、そのパスは数えない（連続が途切れる）。"""
    if status not in ("deferred", "deferred_backoff"):
        return False
    if (diagnostics.get("unsent_settled") is not True or diagnostics.get("unsent_worker_wait") is True
            or diagnostics.get("unsent_stopped") is True):
        return False
    not_sent = diagnostics.get("not_sent")
    if not_sent is not None:
        return not_sent in COUNTED_STAGES
    held = diagnostics.get("held_target_codes")
    causes = {diagnostics.get("code"), *(held.values() if isinstance(held, dict) else ())}
    return _TRANSIENT_STAGES.isdisjoint(causes) and not COUNTED_STAGES.isdisjoint(causes)


def series_key(payload: dict, execution: str | None = None) -> str:
    """同じ入力の保留が続いているかを判定する鍵。

    ``execution`` はそのパスで実効の実行世代（runtime.execution_generation）。通常の
    取り込みジョブは payload に実行世代を持たないので、モデルや評価方針の変更で
    数え直すにはこれが要る。"""
    return payload_hash([[payload.get(field) for field in _SERIES_FIELDS], execution])


def current_count(payload: dict, execution: str | None = None) -> int:
    """今の入力と実行世代について記録済みの連続回数（別の入力・世代の記録は0）。"""
    entry = payload.get(PAYLOAD_KEY) if isinstance(payload, dict) else None
    if not isinstance(entry, dict) or entry.get("key") != series_key(payload, execution):
        return 0
    value = entry.get("count")
    return value if type(value) is int and value >= 0 else 0


def binding_digest(payload: dict) -> str:
    """実行記録と失敗ジョブの診断を結び付ける payload の digest（回数の記録を除く）。

    回数の記録は同じ入力についての drain 自身の帳簿で、入力ではない。回数を消す
    遷移（保留の後の retry など）で payload が変わっても、その回の実行記録が
    失敗の根拠として結び付いたままになる。記録を持たない payload では
    payload_hash と同じ値になる。"""
    return payload_hash({key: value for key, value in payload.items()
                         if key not in (PAYLOAD_KEY, DISPATCH_RECHECK_KEY)})


def reset(payload: dict) -> None:
    """Reset both defer markers for a new retry command."""
    reset_unsent_defers(payload)


def recheck_available(payload: dict, execution: str) -> bool:
    """Allow one dispatched gate recheck for this job input and execution."""
    return payload.get(DISPATCH_RECHECK_KEY) != series_key(payload, execution)


def next_payload(payload_raw: str, hold: bool,
                 execution: str | None = None, *, recheck=False) -> tuple[str | None, int]:
    """この結果で保存する payload と新しい回数。

    数える保留なら回数を1増やす。それ以外の結果は連続が途切れたので記録を消す。
    書き換えが要らないときは None を返す（payload を変えない）。"""
    payload = loads_dict(payload_raw)
    if payload is None:
        return None, 0
    if recheck:
        payload[DISPATCH_RECHECK_KEY] = series_key(payload, execution)
    if hold:
        count = current_count(payload, execution) + 1
        payload[PAYLOAD_KEY] = {"key": series_key(payload, execution), "count": count}
    elif PAYLOAD_KEY in payload or recheck:
        payload.pop(PAYLOAD_KEY, None)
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


# クラウドの要求は終わったが、ローカルLLMへ引き継げずに1時間ずつ待つ未処理ジョブ
# （reason_code=cloud_handover_refused）。事実の抽出では、同じメンバーの残りの要求も
# すべて終えたと証明できれば、次のパスが先頭のチャンクからローカルで作り直して解ける
# （cloud_request_guard.supersede_local_tx の restart_member）。残るのは、まだ回答が
# 届き得る要求や別ジョブの要求がある場合、作り直す前の世代に同じ本文の成功がある場合、出所を確かめられないローカルモデルの
# チャンクがある場合、事実はクラウドで完成し要約の要求だけが終わった場合。どれも
# ローカルの結果をクラウドの途中結果に継ぎ足さないための拒否
# （semantic_job_processor.local_fallback_allowed）。
_HANDOVER_SQL = ("SELECT COUNT(*) FROM fetch_jobs WHERE kind='semantic' AND state='pending' "
                 "AND reason_code=?")


def health_detail(db, read) -> dict:
    """health の semantic_jobs に添える件数（判定には使わない）。None は読めなかった。

    ``read`` は health の上限つき読取り（呼出元の bounded_health_read）。"""
    try:
        jobs, highest, handover = read(lambda _check: (
            *db.execute(_HEALTH_SQL).fetchone(),
            db.execute(_HANDOVER_SQL, (semantic_transport.HANDOVER_REFUSED_REASON,)).fetchone()[0]))
    except Exception:
        jobs = highest = handover = None
    return {"unsent_defer_pending": jobs, "unsent_defer_max": highest,
            "unsent_defer_limit": LIMIT, "handover_refused_pending": handover}
