"""#2041 操作数の比較計測の原票の検査（テスト専用・完全合成）。

旧新SHA・端末・実機/代替・手動/自動・役割・段階をそろえた試行の原票だけを比較対象にし、
経過と操作の内訳を検査する純粋な検査器。本文・実名・自由入力・音声・本番の画面は収集しない。
比較計算と判定は #1942、最終受入は #1853 の責務で、ここでは原票の受理と棄却だけを返す。
"""
import re

RESULTS = ("completed", "interrupted", "abandoned")
MISSING_REASONS = ("pending", "absent", "network", "permission", "interruption", "timeout", "withdrawn", "not_measured")
KINDS = ("real_device", "desktop_same_width", "dom", "substitute")
MODES = ("manual", "automated")
# 操作の内訳。自動fillの1回を人の打鍵数に換算しないよう、発生の単位を分ける。
OP_CLASSES = ("field_input", "reinput", "selection", "misoperation", "retry", "scroll", "navigation", "wait", "assistance")

REQUIRED = ("trial_id", "phase", "base_sha", "candidate_sha", "device", "os", "browser", "kind", "mode",
            "role", "operator_key", "experience", "width", "scale", "order_index", "started_at", "ended_at",
            "result", "events")


def _check(valid, message):
    if not valid:
        raise ValueError(message)


def validate_sheet(sheet):
    """原票1枚の受理検査。必須項と時計の単調性・逆行・重複イベントを検査し、理由つきで棄却する。

    返り値は {"ok": bool, "rejections": [理由,...]}。欠測は null（未測定）で表し、
    完遂して再入力がなければ 0 とする。0秒の成功例として中断を集計しない。"""
    rejections = []
    if not isinstance(sheet, dict):
        return {"ok": False, "rejections": ["not_a_sheet"]}
    for key in REQUIRED:
        if key not in sheet:
            rejections.append(f"missing:{key}")
    if rejections:
        return {"ok": False, "rejections": rejections}
    if not re.fullmatch(r"[0-9a-f]{7,40}", str(sheet["base_sha"])):
        rejections.append("base_sha malformed")
    if not re.fullmatch(r"[0-9a-f]{7,40}", str(sheet["candidate_sha"])):
        rejections.append("candidate_sha malformed")
    if sheet["kind"] not in KINDS:
        rejections.append("kind unknown")
    if sheet["mode"] not in MODES:
        rejections.append("mode unknown")
    if sheet["result"] not in RESULTS:
        rejections.append("result unknown")
    events = sheet["events"]
    if not isinstance(events, list):
        rejections.append("events not a list")
        events = []
    # 同一機では単調時計。逆行・終了後のイベントは不正。
    times = [event.get("at") for event in events if isinstance(event, dict)]
    if any(not isinstance(at, (int, float)) for at in times):
        rejections.append("event time missing")
    elif any(a > b for a, b in zip(times, times[1:])):
        rejections.append("clock reversed")
    if isinstance(sheet["started_at"], (int, float)) and isinstance(sheet["ended_at"], (int, float)):
        if sheet["ended_at"] < sheet["started_at"]:
            rejections.append("ended before started")
        late = [at for at in times if isinstance(at, (int, float)) and at > sheet["ended_at"]]
        if late:
            rejections.append("event after end")
        # 経過1秒で単一担当の実作業40秒は不正: イベントの総占有が経過を大きく超えないこと。
        if sheet["mode"] == "manual" and sheet["result"] == "completed":
            busy = sum(event.get("duration_ms", 0) for event in events if isinstance(event, dict))
            span_ms = (sheet["ended_at"] - sheet["started_at"]) * 1000
            if span_ms >= 0 and busy > span_ms * 4:
                rejections.append("busy time far exceeds elapsed")
    # 重複イベント（同一時刻・同一対象・同一種別の連続）は二重計上として不正。
    signatures = [(event.get("at"), event.get("target"), event.get("op")) for event in events if isinstance(event, dict)]
    if len(signatures) != len(set(signatures)):
        rejections.append("duplicate event")
    return {"ok": not rejections, "rejections": rejections}


def classify_events(sheet):
    """操作総数の内訳。項目入力・再入力・選択を分け、誤操作・再試行・スクロール・画面移動・待ち・支援は別内訳。

    IME変換中と無変更のイベントは数えない。自動fillは1発生として人の打鍵数に換算しない。"""
    counts = {key: 0 for key in OP_CLASSES}
    counts["automated_fill"] = 0
    for event in sheet.get("events") or []:
        if not isinstance(event, dict):
            continue
        if event.get("ime_composing") or event.get("unchanged"):
            continue
        op = event.get("op")
        if op == "automated_fill":
            counts["automated_fill"] += 1
        elif op in counts:
            counts[op] += 1
    return counts


def pairing(sheets):
    """比較のペア検査。同一症例・段階・対象・権限・サイズで、実装同士だけを比べる。

    比較対象外（設計図・違う症例・前後逆・片側だけ途中終了・入力途中）は理由つきで返す。
    自動操作の記録自体は捨てない。"""
    pairs, excluded = [], []
    by_key = {}
    for sheet in sheets:
        key = (sheet.get("trial_id"), sheet.get("phase"), sheet.get("width"), sheet.get("role"))
        by_key.setdefault(key, []).append(sheet)
    for key, group in by_key.items():
        bases = [s for s in group if s.get("run") == "base"]
        candidates = [s for s in group if s.get("run") == "candidate"]
        for base in bases:
            match = next((c for c in candidates if c.get("order_index") == base.get("order_index")), None)
            if match is None:
                excluded.append({"trial_id": key[0], "phase": key[1], "reason": "counterpart missing"})
                continue
            if base.get("kind") == "dom" or match.get("kind") == "dom":
                excluded.append({"trial_id": key[0], "phase": key[1], "reason": "not an implementation pair"})
            elif base.get("result") != "completed" or match.get("result") != "completed":
                excluded.append({"trial_id": key[0], "phase": key[1], "reason": "incomplete run"})
            else:
                pairs.append((base, match))
    return {"pairs": pairs, "excluded": excluded}
