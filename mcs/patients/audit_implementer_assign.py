"""監査欄の未指定の実施者を任意操作で自分にする契約（#2089）。

有効な操作者が実際に確認を担当する場合だけ、「未指定の実施者を自分にする（n件）」を
任意操作として置く。対象項目を見せ、初期値は空、既指定者は保持する。適用を取り消したら
この操作で変えた未修正の欄だけを戻す。別人の指定や最終監査者の自動設定はしない。
結果・該当なしの理由・患者照合・例外承認・再確認時刻は入力しない。設定で禁止された
同一者監査は無効のまま。操作だけでサーバーへ保存しない。
"""
from __future__ import annotations

ASSIGN_OPERATION = "assign_unspecified_to_self"


def operation_available(operator, *, actually_confirms, same_person_prohibited=False, is_preparer=False):
    """操作を置けるか。有効な操作者が実際に確認を担当する場合だけ。

    同一者監査が禁止されていて、操作者が調剤の準備者なら置けない。"""
    if not isinstance(operator, str) or not operator:
        return False
    if actually_confirms is not True:
        return False
    if same_person_prohibited and is_preparer:
        return False  # 同一者禁止時に入力不可を維持
    return True


def targets(items):
    """未指定の項目だけが対象。既指定者は保持し、対象にしない。"""
    return [item for item in (items or ())
            if isinstance(item, dict) and item.get("implementer") in (None, "")]


def apply(items, operator):
    """未指定の欄にだけ操作者を入れる。既指定は保持し、結果や理由には触れない。

    返り値: {"items": 新しい列, "changed": 変更した項目のidの列}。初期値は空で、
    操作者の明示操作がなければ何も変えない。"""
    out, changed = [], []
    for item in items or ():
        if not isinstance(item, dict):
            continue
        row = dict(item)
        if row.get("implementer") in (None, "") and row.get("result") in (None, ""):
            # 結果の入っていない未指定の項目だけ。結果だけ済の項目は対象にしない
            row["implementer"] = operator
            changed.append(row.get("id"))
        out.append(row)
    return {"items": out, "changed": changed}


def revert(items, changed_ids, original_operator):
    """適用の取消。この操作で変えた未修正の欄だけを戻す。

    適用後に人が修正した欄（implementer が操作者から変わった欄）は戻さない。"""
    ids = set(changed_ids or ())
    out = []
    for item in items or ():
        row = dict(item)
        if row.get("id") in ids and row.get("implementer") == original_operator:
            row["implementer"] = None
        out.append(row)
    return out


def never_auto_final_auditor():
    """最終監査者の自動設定をしない明示。"""
    return True


def no_server_save_on_operation():
    """操作だけでサーバーへ保存しない明示。保存は既存の明示操作を通る。"""
    return True


def inputs_not_touched():
    """この操作が入力しない欄。結果・該当なしの理由・患者照合・例外承認・再確認時刻。"""
    return ("result", "not_applicable_reason", "patient_match", "exception_approval",
            "recheck_time")
