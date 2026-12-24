"""薬局の確定操作で使う「薬剤師か」と、採用薬などの共有の一覧を直せる人の判定を1か所にまとめる。"""
from __future__ import annotations

from homecare_auth import require_level
from homecare_records import actor_is_admin, qualifications, require_actor

PHARMACIST = "pharmacy.pharmacist"
# Who may change the office's shared lists (adopted drugs, usage presets) besides an administrator (#1084 design 3.13).
MASTER_EDITORS = (PHARMACIST, "core.clerk")


def require_pharmacist(db, actor, registry):
    """The actor must be active staff holding the qualification the module declares for a pharmacist's visit.

    A pharmacist's confirmation also needs a signed-in session (#452)."""
    require_level("clinical_confirm")
    require_actor(db, actor)
    needed = registry.done_requires.get("pharmacy.home_visit") or (PHARMACIST,)
    if not set(qualifications(db, actor)) & set(needed):
        raise ValueError("pharmacist_required")


def can_edit_master(db, actor):
    """事業所の共有一覧を変更できる職員か。"""
    return actor_is_admin(db, actor) or not set(MASTER_EDITORS).isdisjoint(qualifications(db, actor))


def require_master_editor(db, actor):
    """An administrator, a pharmacist or a clerk; core.other alone or no qualification is refused (not_qualified)."""
    if not can_edit_master(db, actor):
        raise ValueError("not_qualified")
