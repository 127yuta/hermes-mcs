"""機能別の経路モジュールが宣言した経路・範囲の分類・エラー符号を、homecare_api の表へ合流させる（#1198）。

経路モジュールは次の5つを公開する。1つでも欠ければ import 時に止まる。handler は ``(db, params, ctx)``（write は
``(db, body, op, ctx)``）を受け取り、homecare_api を import しない。

- ``READS``・``WRITES``: ``homecare_registry.read``・``write`` で作る経路の表
- ``ROW_REFS``: 記録の id で患者を指す write の、行の引き方（homecare_api._WRITE_ROW_REFS と同じ形）
- ``DIRECT``: 患者を直接指すか、患者に触れない write（frozenset）
- ``ERRORS``: ブラウザへ返してよい固定の符号のうち、まだどこにも登録がないもの（frozenset）

経路モジュールを足すときは ``MODULES`` に1行足す。
ファイル名を ``route``（単数）にすると、careboard の CI 選定（ci_selection.py）が道路の経路の変更とみなす。
"""
from __future__ import annotations

import homecare_adaptation_routes
import homecare_calendar_routes
import homecare_communication_routes
import homecare_contact_routes
import homecare_coverage_routes
import homecare_delivered_routes
import homecare_facility_sheet_routes
import homecare_marks_routes
import homecare_received_routes
import homecare_registry
import homecare_retention_routes
import homecare_tag_routes
import homecare_transcript_routes
import homecare_workflow_routes

MODULES = (
    homecare_transcript_routes,
    homecare_calendar_routes,
    homecare_adaptation_routes,
    homecare_retention_routes,
    homecare_facility_sheet_routes,
    homecare_workflow_routes,
    homecare_received_routes,
    homecare_delivered_routes,
    homecare_marks_routes,
    homecare_contact_routes,
    homecare_communication_routes,
    homecare_tag_routes,
    homecare_coverage_routes,
)


def _new_names(table, known, added):
    """Refuse a name that is already registered: a later module must never replace a route or its scope check."""
    repeated = sorted(set(known) & set(added))
    if repeated:
        raise RuntimeError(f"duplicate {table}: {', '.join(repeated)}")
    return added


def merged(reads, writes, row_refs, direct, errors):
    """The core's five tables with every route module's part added, as new objects in the same order."""
    for module in MODULES:
        reads = {**reads, **_new_names("read", reads, module.READS)}
        writes = {**writes, **_new_names("write", writes, module.WRITES)}
        row_refs = {**row_refs, **_new_names("row reference", row_refs, module.ROW_REFS)}
        direct = direct | _new_names("direct write", direct, module.DIRECT)
        errors = errors | _new_names("error code", errors, module.ERRORS)
    # The core dispatcher only consumes the write reference index. Linking handlers check the room
    # themselves and must stay out of this index (see test_core_write_scope).
    for name, entry in reads.items():
        if entry["scope"] != homecare_registry.DEFAULT_SCOPE:
            raise RuntimeError(f"unsupported core read scope: {name}")
    for name, entry in writes.items():
        if entry["scope"] != homecare_registry.Scope(row_refs=row_refs.get(name, ())):
            raise RuntimeError(f"unsupported core write scope or mismatched row references: {name}")
    return reads, writes, row_refs, direct, errors
