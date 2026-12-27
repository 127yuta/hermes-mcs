"""在宅ケアの記録の状態遷移（#934）。遷移表の形と判定、共通部分が持つ記録の表。

職種モジュールの記録の表は、そのモジュールが ``Module.transitions`` で宣言する。状態を変える処理は
``allows`` に尋ねる。宣言だけでは何も止まらず、尋ねない処理は制限されない。何を理由にどのエラーを返すかは、各処理が決める。
``status`` を直接比べている処理は、遷移ではなく「いま編集や出力ができる状態か」を確かめているので、表へ移さない。
"""

# 訪問はどの状態からも変えられる: 実施・中止の取消し（予定へ戻す）、実施した訪問の中止、中止した訪問の実施。
# ここを狭めるときは、まとめ操作の取消し（homecare_visit_batches.revert）が元の状態へ戻せるかを先に決める。
VISIT = {"planned": frozenset({"done", "cancelled"}), "done": frozenset({"planned", "cancelled"}),
         "cancelled": frozenset({"planned", "done"})}
VISIT_LABELS = {"planned": "予定", "done": "実施", "cancelled": "中止"}
SUGGESTION = {"pending": frozenset({"adopted", "rejected"}), "adopted": frozenset(), "rejected": frozenset()}
# 文書は確定すると下書きへ戻らない。直すときは確定版を残したまま訂正（correcting）に入り、新しい版として確定する。
# 訂正をやめると、版を増やさずに確定へ戻る。
# 取り下げ（discarded）は一度も確定していない下書きだけで、元へは戻さない。
DOCUMENT = {"draft": frozenset({"confirmed", "discarded"}), "confirmed": frozenset({"correcting"}),
            "correcting": frozenset({"confirmed"}), "discarded": frozenset()}
# 文書の表し方の改善候補（#1113）。決めた候補と期限の切れた候補は戻さず、必要なら新しい候補として出し直す。
DOCUMENT_ADAPTATION = {"proposed": frozenset({"approved", "dismissed", "expired"}), "approved": frozenset(),
                       "dismissed": frozenset(), "expired": frozenset()}
CORE = {"core.visit": VISIT, "core.suggestion": SUGGESTION, "core.document": DOCUMENT,
        "core.document_adaptation": DOCUMENT_ADAPTATION}


def well_formed(table) -> bool:
    """遷移表の形: 状態 -> 変えてよい先の集合。先もすべて表にある状態で、自分自身は含まない。"""
    return bool(table) and all(isinstance(targets, frozenset) and targets <= set(table) - {state}
                               for state, targets in table.items())


def described(table) -> dict[str, list[str]]:
    """``table`` を JSON にできる形で返す。変えてよい先は、表に書いた状態の順に並べる。"""
    return {state: [target for target in table if target in targets] for state, targets in table.items()}


def allows(table, current, target) -> bool:
    """``table`` で ``current`` から ``target`` へ変えてよいか。知らない状態からはどこへも変えない。"""
    return target in table.get(current, ())


# 追記や閲覧を自己遷移にしない。現在の記録から可能な操作と監査先だけを表す。
# 同じ相手にもう一度渡すときも新しい行を作る。打ち消しの行は reverses で元の行を示す。
# 出力は output_events 自体が監査記録。再発行も新しい出力として記録し、前の行を変更しない。
RECORD_ACTIONS = {
    "core.handover": {"new": {"handover.record": "handover.record"},
                      "recorded": {"handover.reverse": "handover.record"}, "reversed": {}, "reversal": {}},
    "core.output": {"new": {"output": "output_events"}, "issued": {"output": "output_events"}},
    "core.file": {"new": {"file.upload": "file.add"},
                  "active": {"file.view": "file.view", "file.withdraw": "file.withdraw"}, "withdrawn": {}},
}


def record_actions():
    """画面には操作名だけを返す。職員の権限と閲覧範囲は別に確かめる。"""
    return {record: {state: list(actions) for state, actions in table.items()}
            for record, table in RECORD_ACTIONS.items()}


def require_record_action(record, state, action):
    """書込み前に操作を照合し、監査の種類を返す。利用できないファイルの存在は明かさない。"""
    event = RECORD_ACTIONS.get(record, {}).get(state, {}).get(action)
    if not event:
        raise ValueError("not_found")
    return event
