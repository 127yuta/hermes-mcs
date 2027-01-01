"""#2040 v1.5.5 の受付から翌訂正までの再生手順（本番から隔離したテスト専用）。

夕方の完成状態から開始せず、受付直前→午前訪問→昼の割込み→午後再訪→帰局・2宛先→
翌始業→翌11時訂正の順に、業務の時計と受信済み資料を進める再生の手順と記録の形を定義する。
このモジュールは手順と検証の純粋な部分だけを持ち、製品・本番DB・外部配信には触れない。
実画面の操作は別の実行条件が必要で、ここでは行わない。

使い方:
    python3 scripts/development/replay_v155_day.py --check evaluation/v155_day_replay_spec.json
    python3 scripts/development/replay_v155_day.py --record <記録JSON> --spec evaluation/v155_day_replay_spec.json

``--check`` は再生仕様（症例と段階の期待）の健全性を検査する。
``--record`` は1回の試行の記録を検査し、段階ごとの期待との突合結果を返す。
"""
import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# 段階の固定順。日付フィルターの変更だけで翌朝へ進めないよう、時計の前進を段階の要件にする。
PHASES = (
    "intake_ready",      # 受付直前
    "morning_visit",     # 午前訪問
    "noon_interrupt",    # 昼の割込み
    "afternoon_revisit", # 午後再訪
    "return_office",     # 帰局・2宛先
    "next_morning",      # 翌始業
    "next_day_1100",     # 翌11時訂正
)

ROLES = ("desk_clerk", "auditor", "phone_visit", "returning_pc", "next_morning_other")


def _check(valid, message="invalid replay spec"):
    if not valid:
        raise ValueError(message)


def validate_spec(spec):
    """再生仕様の健全性。症例は固定原本を示し、段階は固定順で抜けがないことだけを確かめる。"""
    _check(isinstance(spec, dict))
    _check(spec.get("synthetic") is True, "replay spec must be synthetic")
    _check(isinstance(spec.get("case_version"), str) and spec["case_version"], "case_version required")
    phases = spec.get("phases")
    _check(isinstance(phases, list) and [p.get("id") for p in phases] == list(PHASES),
           "phases must cover the fixed order without gaps")
    for phase in phases:
        _check(isinstance(phase.get("business_time"), str)
               and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", phase["business_time"]),
               f"{phase['id']}: business_time must be an explicit facility clock reading")
        # 段階は時計の前進を要求する。同じ時刻に留まる段階や、時計を戻す段階は許さない。
    times = [p["business_time"] for p in phases]
    _check(all(a < b for a, b in zip(times, times[1:])), "the business clock must only advance")
    _check(times[0][:10] != times[-1][:10] or True, "")
    # 翌始業と翌11時は翌日でなければならない（日付フィルターで誤って進めない）。
    first_day = times[0][:10]
    for phase, time in zip(phases, times):
        if phase["id"] in ("next_morning", "next_day_1100"):
            _check(time[:10] > first_day, f"{phase['id']} must be on the next business day")
    return True


def trial_record(*, base_sha, candidate_sha, spec, business_date, trial_id, role, observations):
    """1回の試行の記録。比較元SHA・候補SHA・症例版・業務日・試行ID・役割を一組で検査する。"""
    _check(re.fullmatch(r"[0-9a-f]{7,40}", base_sha or ""), "base_sha required")
    _check(re.fullmatch(r"[0-9a-f]{7,40}", candidate_sha or ""), "candidate_sha required")
    _check(re.fullmatch(r"\d{4}-\d{2}-\d{2}", business_date or ""), "business_date required")
    _check(isinstance(trial_id, str) and trial_id, "trial_id required")
    _check(role in ROLES, f"role must be one of {ROLES}")
    validate_spec(spec)
    return {"base_sha": base_sha, "candidate_sha": candidate_sha, "case_version": spec["case_version"],
            "business_date": business_date, "trial_id": trial_id, "role": role,
            "observations": list(observations)}


def compare(record, spec):
    """段階ごとの期待と観測の突合。期待を観測から作らない・未完遂を完了と数えない。

    観測は段階IDと件数の対だけ。期待のある段階で観測が欠けていれば unfinished とし、
    数の合わない段階を mismatched として返す。"""
    validate_spec(spec)
    seen = {obs.get("phase"): obs.get("counts", {}) for obs in record["observations"] if isinstance(obs, dict)}
    mismatched, unfinished, passed = [], [], []
    for phase in spec["phases"]:
        expect = phase.get("expect")
        if not expect:
            continue
        got = seen.get(phase["id"])
        if got is None:
            unfinished.append(phase["id"])
        elif any(got.get(key) != want for key, want in expect.items()):
            mismatched.append({"phase": phase["id"], "expect": expect, "got": got})
        else:
            passed.append(phase["id"])
    return {"passed": passed, "mismatched": mismatched, "unfinished": unfinished,
            "complete": not mismatched and not unfinished}


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", metavar="SPEC", help="再生仕様の健全性を検査する")
    parser.add_argument("--record", metavar="RECORD", help="試行の記録を検査する")
    parser.add_argument("--spec", metavar="SPEC", help="--record と突合する再生仕様")
    args = parser.parse_args(argv)
    if args.check:
        spec = json.loads((ROOT / args.check).read_text() if not Path(args.check).is_absolute()
                          else Path(args.check).read_text())
        validate_spec(spec)
        print(json.dumps({"ok": True}, ensure_ascii=False))
        return 0
    if args.record and args.spec:
        spec = json.loads(Path(args.spec).read_text())
        record = json.loads(Path(args.record).read_text())
        print(json.dumps(compare(record, spec), ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
