"""管理者が確認した同梱医薬品マスターから辞書を作り、設定の変更分だけを返す。"""
from __future__ import annotations

from datetime import date
import hashlib
from pathlib import Path
import re
from types import SimpleNamespace

import drug_map
import import_drug_master as importer
import mcs_drug
import mcs_util


def _bundle():
    try:
        manifest, archive = mcs_drug.load_bundled_master(mcs_drug.BUNDLE)
        # Only a public HTTPS link is suitable for the settings response.
        if not re.fullmatch(r"https://[A-Za-z0-9.-]+/[A-Za-z0-9._~/-]*", manifest["terms"]["url"]):
            return None
        source = manifest.get("source", {})
        if not isinstance(source, dict) or source.get("url", importer.SOURCE_URL) != importer.SOURCE_URL:
            return None
        mcs_util.canonical(manifest)
        raw = importer.read_master_input(archive, importer.MAX_INPUT_BYTES)
        if hashlib.sha256(raw).hexdigest() == manifest["archive_sha256"]:
            return manifest
    except (ValueError, OSError, TypeError, RecursionError):
        pass
    return None


def _snapshot(cfg, today):
    manifest = _bundle()
    setting = cfg.get("drug_map")
    dictionary, error = drug_map.configured(cfg)
    mode = "invalid" if error else "off"
    current_edition = review_on = ""
    managed = setting is None
    current = False
    if dictionary is not None:
        mode = "on" if dictionary.approved else "reference"
        source = dictionary.source
        review_on = source.next_boundary_on or ""
        match = re.fullmatch(r"mhlw-y-([0-9]{8})-[0-9a-f]{12}", dictionary.dict_id)
        if match and source.url == importer.SOURCE_URL:
            current_edition = match[1]
            # A hand-selected file can be detached explicitly, never replaced.
            folder = Path(mcs_util.HOME).resolve() / "data" / "drug-map"
            managed = setting["path"] == str(folder / f"mhlw-y-{current_edition}-{dictionary.sha256[:12]}.json")
            as_of, boundary = mcs_drug._build_dates(source, today)
            current = (manifest is not None and as_of is not None
                       and (boundary is None or today < boundary)
                       and dictionary.dict_id == f"mhlw-y-{manifest['edition']}-{manifest['archive_sha256'][:12]}")
    state = {
        "mode": mode, "edition": manifest["edition"] if manifest else "",
        "rows": manifest["rows"] if manifest else 0,
        "terms_url": manifest["terms"]["url"] if manifest else "",
        "source_url": importer.SOURCE_URL if manifest else "",
        "review_on": review_on, "current_edition": current_edition,
        "current": current,
        "can_build": managed and manifest is not None and today >= importer.EDITION_DATE,
    }
    state["revision"] = mcs_util.payload_hash([
        setting, error, state, manifest, mcs_drug.BUNDLED_POLICY, today.isoformat(),
    ])
    return state, manifest, current


def view(cfg: dict) -> dict:
    """Return public dictionary metadata without private paths or staff identities."""
    return _snapshot(cfg, date.today())[0]


def changes_for(cfg: dict, changes: dict, actor: str) -> dict:
    """Prepare a private dictionary only for an explicitly reviewed, current selection."""
    if (not isinstance(changes, dict)
            or set(changes) != {"mode", "revision", "terms_confirmed", "policy_confirmed"}
            or changes["mode"] not in ("on", "reference", "off")
            or not mcs_util.valid_hash(changes["revision"])
            or type(changes["terms_confirmed"]) is not bool or type(changes["policy_confirmed"]) is not bool
            or not drug_map.valid_text(actor) or not actor.isprintable()):
        raise ValueError("invalid_dictionary_settings")
    today = date.today()
    state, manifest, current = _snapshot(cfg, today)
    if changes["revision"] != state["revision"]:
        raise RuntimeError("settings_changed")
    mode = changes["mode"]
    if mode == "off":
        if state["mode"] not in ("on", "reference"):
            raise ValueError("dictionary_unavailable")
        return {"drug_map": None}
    if not state["can_build"] or not changes["terms_confirmed"] or not changes["policy_confirmed"]:
        raise ValueError("dictionary_not_confirmed")
    if mode == state["mode"] and current:
        return {}
    args = SimpleNamespace(terms_checked_on=today.isoformat(), terms_record=None, confirmed_by=actor,
                           approved_by=actor if mode == "on" else None)
    try:
        result = mcs_drug.install_bundled(args, directory=mcs_drug.BUNDLE, home=mcs_util.HOME,
                                          reviewed_manifest=manifest)
    except (ValueError, OSError) as exc:
        if getattr(exc, "code", None) in ("bundle_changed_during_review", "source_hash_mismatch"):
            raise RuntimeError("settings_changed") from None
        raise ValueError("dictionary_unavailable") from None
    # Conversion may straddle midnight or an edit. Leave any private output
    # unlinked when the operator's review no longer applies.
    if view(cfg)["revision"] != state["revision"]:
        raise RuntimeError("settings_changed")
    pin = {"path": result["path"], "sha256": result["sha256"]}
    if result["state"] not in ("written", "present"):
        raise ValueError("dictionary_unavailable")
    built, error = drug_map.configured({"drug_map": pin})
    if error or built is None or built.approved != (mode == "on"):
        raise ValueError("dictionary_unavailable")
    return {"drug_map": pin}
