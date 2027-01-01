"""訪問ごとの患者コンテキスト利用可否の共通判定（#2037）。

出発前・帰局・翌朝のどの画面でも、同じ職員・版・時点なら同じ利用可否と理由を返すための
純粋な変換層。既存の読取（設定診断・カバレッジ状態・公開版と生成中の版）を集約し、
処理中・一部可・利用可・取得済みの空・未取得・保留・停止・判定不能の語彙へ写す。

このモジュールは表示のための判定だけを行い、生成・公開・更新を起こさない。
DB・通信・時計へは触れず、入力は呼出側が認可と患者対応を確定したうえで渡す。
非公開の版の存在・内容・件数は返さない（件数も漏らさない）。
"""
from local_chat_vocabulary import ACQUISITION_STATES

# 共通の利用可否の語彙。順序は意味を持たない。
USABILITY_STATES = (
    "processing",       # 処理中
    "partial",          # 一部可
    "usable",           # 利用可
    "acquired_empty",   # 取得済みの空
    "unacquired",       # 未取得
    "held",             # 保留
    "stopped",          # 停止
    "indeterminate",    # 判定不能
)

STATE_JA = {
    "processing": "処理中",
    "partial": "一部利用可",
    "usable": "利用可",
    "acquired_empty": "取得済み（内容なし）",
    "unacquired": ACQUISITION_STATES["not_fetched"],
    "held": "保留",
    "stopped": "停止",
    "indeterminate": "判定不能",
}

# カバレッジ状態から処理中と読むもの。処理可能時刻は完了予定ではない。
_PROCESSING = frozenset((
    "scan_pending", "audit_pending", "summary_pending",
    "attachment_extraction_pending", "cloud_extraction_pending"))
# 保留と読むもの。
_HELD = frozenset(("held", "quality_held"))
# 取得済みの空と読むもの。
_EMPTY = frozenset(("empty", "excluded"))
# 未取得と読むもの。
_UNACQUIRED = frozenset(("unacquired", "incomplete", "acquisition_incomplete"))


def _fact_entry(fact):
    """事実1件の可否と理由。非公開の版にだけある事実は入力に含めないこと（存在自体を返さない）。

    ``usable`` は手動参照の可否、``auto_usable`` は自動採用の可否。時計不明や保留では
    自動採用だけが閉じ、公開済みの事実は原本として手動参照できる（#2079）。"""
    if not isinstance(fact, dict) or not isinstance(fact.get("key"), str):
        return None
    published = bool(fact.get("published"))
    superseded = bool(fact.get("superseded_in_progress"))
    if not published:
        # 公開版にない事実は利用できない。生成中の版にあっても採用しない。
        return {"key": fact["key"], "usable": False, "auto_usable": False, "manual_reference": False,
                "reason": "not_published"}
    if superseded:
        return {"key": fact["key"], "usable": True, "auto_usable": True, "manual_reference": True,
                "reason": "published_update_pending"}
    return {"key": fact["key"], "usable": True, "auto_usable": True, "manual_reference": True,
            "reason": "published"}


def usability(config, coverage, *, published=None, generating=False, facts=(),
             visit=None, evaluation_time=None, scope_lost=False, clock_known=True,
             has_next_process_time=False):
    """訪問での利用可否を共通の語彙で返す。

    引数:
      config       : ``config_diagnosis`` の返り値（設定の診断）。
      coverage     : ``_inference_coverage`` 系の状態名。不明・欠損は None。
      published    : 公開版の識別（版やID）。公開版がなければ None。
      generating   : 公開版より新しい版を生成中なら True。生成中の版の内容は採用しない。
      facts        : 公開対象の事実の列（``{"key", "published", "superseded_in_progress"}``）。
                     非公開の版にだけある事実は含めない。
      visit        : ``{"visit_id", "created_at", "version"}``。別訪問の結果を流用しないための照合情報。
      evaluation_time : 評価時点（秒）。判定はこの時点に対して行う。
      scope_lost   : 共有失効・権限縮小・対象外の部屋など閲覧可能範囲を外れたなら True。
      clock_known  : 評価時点の時計を信頼できないなら False。
      has_next_process_time : 次回処理可能時刻があるか（時刻そのものは返さない）。

    返り値:
      state        : USABILITY_STATES のいずれか。
      reason       : 状態の理由（状態名またはカバレッジ状態・設定の指定元）。再確認は変わった根拠だけにするための手掛かり。
      facts        : 事実ごとの可否と理由の列。部分成功を全件成功に数えない。
      usable_count / total_count : 利用可の事実数と全体数。
      update_pending : 公開版より新しい版を生成中か（内容は採用しない旨の表示に使う）。
      next_process_time_known : 次回処理可能時刻の有無。完了予定時刻ではない。
      resolution_key : 訪問ID＋作成時刻＋版＋評価時点の照合情報。別訪問・別職員の結果と混ぜないための鍵。

    判定不能を待機完了にしない: カバレッジ不明・設定不正・時計不明・範囲外は indeterminate であり、
    いずれも processing や usable には読み替えない。
    """
    resolution_key = None
    if isinstance(visit, dict) and visit.get("visit_id"):
        resolution_key = {
            "visit_id": visit["visit_id"],
            "created_at": visit.get("created_at"),
            "version": visit.get("version"),
            "evaluation_time": evaluation_time,
            "source_version": published,
        }
    entries = [entry for entry in (_fact_entry(fact) for fact in facts) if entry]
    base = {
        "facts": entries,
        "update_pending": bool(generating),
        "next_process_time_known": bool(has_next_process_time),
        "resolution_key": resolution_key,
    }

    def done(state, reason):
        usable_count = sum(1 for entry in entries if entry["usable"])
        return {**base, "state": state, "reason": reason,
                "usable_count": usable_count, "total_count": len(entries)}

    # 閲覧可能範囲・時計・設定の健全性を先に確定する。不明なまま先へ進まない。
    if scope_lost:
        # 範囲外では事実・件数・旧リンクを返さない。利用可と読める断片を残さないため、
        # 事実の列は空・件数の鍵は省略・照合鍵も外す（#2079）。
        return {"state": "indeterminate", "reason": "scope_lost", "facts": [],
                "update_pending": False, "next_process_time_known": False, "resolution_key": None}
    if not clock_known:
        # 時計不明では自動採用を閉じるが、公開済みの事実は原本の手動参照に残す。
        entries = [{**entry, "auto_usable": False} for entry in entries]
        base["facts"] = entries
        return done("indeterminate", "clock_unknown")
    if not isinstance(config, dict) or config.get("invalid"):
        return done("indeterminate", "config_invalid")
    effective = config.get("effective") or {}
    if effective.get("enabled") is False:
        return done("stopped", "generation_stopped")
    if coverage is None or not isinstance(coverage, str):
        return done("indeterminate", "coverage_unknown")

    if coverage in _PROCESSING:
        # 公開版があればその事実だけ利用できる（一部可または利用可）。生成中の版は採用しない。
        if published is not None:
            return done("partial" if any(not entry["usable"] for entry in entries) and entries else "usable",
                        coverage)
        return done("processing", coverage)
    if coverage in _HELD:
        entries = [{**entry, "auto_usable": False} for entry in entries]
        base["facts"] = entries
        return done("held", coverage)
    if coverage in _EMPTY:
        return done("acquired_empty", coverage)
    if coverage in _UNACQUIRED:
        return done("unacquired", coverage)
    if coverage in ("failed",):
        # 失敗は成功に数えない。公開版があっても利用可否は個々の事実で判断する。
        if published is not None:
            return done("partial" if entries else "indeterminate", coverage)
        return done("indeterminate", coverage)
    if coverage == "complete":
        if published is None:
            # 完了と記録されているのに公開版が読めないのは矛盾なので、利用可とは言わない。
            return done("indeterminate", "publication_missing")
        if entries and any(not entry["usable"] for entry in entries):
            return done("partial", coverage)
        return done("usable", coverage)
    if coverage in ("out_of_scope", "off"):
        return done("stopped", coverage)
    # dependency_gap・quality_unknown・その他の未知の状態は、待機の完了にも利用可にも読み替えない。
    return done("indeterminate", coverage)


def authorized(config, coverage, *, scope, **kwargs):
    """認可済みの範囲検査を先に要求する一括読取の境界（#2079）。

    ``scope`` は呼出側が患者・職員・有効職種・許可範囲・目的・部屋と入居履歴を検査した結果で、
    ``{"patient_id", "staff_id", "purpose", "verified": True}`` を持つ。検査が欠けた入力は
    範囲外と同じ空の答えを返す（失敗は閉じる）。この関数自体は読取だけで、監査以外の書込みをしない。
    同一の進行中リクエスト（resolution_key）だけが結果を共有し、職員の交代や別訪問では再認可する。
    """
    verified = (isinstance(scope, dict) and scope.get("verified") is True
                and type(scope.get("patient_id")) is int and type(scope.get("staff_id")) is int
                and isinstance(scope.get("purpose"), str) and scope["purpose"])
    if not verified:
        return {"state": "indeterminate", "reason": "scope_lost", "facts": [],
                "update_pending": False, "next_process_time_known": False, "resolution_key": None}
    result = usability(config, coverage, **kwargs)
    result["scope"] = {"patient_id": scope["patient_id"], "staff_id": scope["staff_id"],
                       "purpose": scope["purpose"]}
    return result
