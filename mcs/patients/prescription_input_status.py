"""受取ごとの処方入力・監査の状態対応と最短の復帰の契約（#2084）。

受取ID・現行版ごとに、入力待ち・入力済み未指図・監査待ち・差戻し・調剤不要・準備済みを
既存の読取から対応付ける。確定済みの指図を未完へ戻さず、未入力は受取へ、未指図は処方へ、
再監査は指図へ最短で戻す。1件の指図だけで訪問全体を完了表示しない。患者コンテキストには
状態と権限内の参照だけを渡す。
"""
from __future__ import annotations

# 受取ごとの状態。既存の読取の語彙に対応付ける。
STATUSES = ("input_pending", "entered_unordered", "audit_pending", "returned",
            "dispensing_unneeded", "prepared")

# 戻り先。最短で該当欄へ戻る。
RETURN_TARGETS = {"input_pending": "receipt", "entered_unordered": "prescription",
                  "audit_pending": "prescription", "returned": "instruction",
                  "dispensing_unneeded": "receipt", "prepared": "receipt"}


def status_of(row):
    """既存の読取の行から状態を対応付ける。確定済みの指図は prepared で、未完へ戻さない。

    入力がなければ input_pending、入力済みで指図がなければ entered_unordered、
    差戻しがあれば returned、監査が済んで調剤不要なら dispensing_unneeded、
    指図が確定していれば prepared。"""
    if not isinstance(row, dict):
        return None
    if row.get("returned") is True:
        return "returned"
    if row.get("instruction_confirmed") is True:
        if row.get("dispensing") is False:
            return "dispensing_unneeded"
        return "prepared"
    if row.get("entered") is True:
        if row.get("ordered") is True:
            return "audit_pending"
        return "entered_unordered"
    return "input_pending"


def map_statuses(rows):
    """受取ID・現行版ごとの状態。版の古い行は対象にしない。"""
    out = {}
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        if row.get("current") is not True:
            continue
        key = (row.get("receipt_id"), row.get("version"))
        status = status_of(row)
        if key[0] is not None and status is not None:
            out[key] = status
    return out


def return_target(status):
    """最短の戻り先。未入力は受取へ、未指図は処方へ、再監査は指図へ。"""
    return RETURN_TARGETS.get(status)


def demote_confirmed(status):
    """確定済みの指図を未完へ戻さない。prepared / dispensing_unneeded は戻せない。"""
    return status not in ("prepared", "dispensing_unneeded")


def visit_complete(statuses):
    """1件の指図だけで訪問全体を完了にしない。すべての受取が prepared か
    dispensing_unneeded のときだけ完了。"""
    values = list(statuses.values()) if isinstance(statuses, dict) else list(statuses or ())
    if not values:
        return False
    return all(s in ("prepared", "dispensing_unneeded") for s in values)


def context_view(status, *, authorized):
    """患者コンテキストに渡すのは状態と権限内の参照だけ。権限がなければ参照を落とす。"""
    view = {"status": status, "reference": None}
    if authorized is True and status in STATUSES:
        view["reference"] = f"status:{status}"
    return view
