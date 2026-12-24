"""Retired extraction-contract constants for stall recognition.

Recognition only: these finite sets prove a stalled checkpoint was written
under a known retired generation of the chunk-context binding. They never
resume the old attempt — the caller builds an independent current frame and
runs the current request locally while every old row stays byte-identical.

A generation may also carry ``"material": true``. Only such marked
generations let an otherwise current, leaf-sealed final extraction count as
patient-context material (``material_contracts``); the mark is added only
after owner approval (2026-11-13: both shipped retired generations).

The separate published_scan_inputs table only reconstructs the binding of an
already published overview. It grants no resume, material or send permission.
"""
import functools
import hashlib
import json
from pathlib import Path

_CONTRACTS_PATH = Path(__file__).with_name("extract_llm_historical_contracts.json")
_KNOWN_OLD = None


@functools.lru_cache(maxsize=1)
def _published_scan_record_v12():
    doc = json.loads(_CONTRACTS_PATH.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or doc.get("contract") != "extract-llm-historical/v1":
        raise ValueError("historical_contracts_invalid")
    return doc["published_scan_inputs"]["12"]


@functools.lru_cache(maxsize=1)
def published_scan_input_v12():
    """The last generation-12 prompt and schema, for reproducing a scan's original input only."""
    record = _published_scan_record_v12()
    pair = (record["prompt_head"], record["schema"])
    digest = hashlib.sha256(json.dumps(pair, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    if digest != "8b3525ce7e7c7f23d3b3b4c6b41dc2772e5497be88fa72c571bd711c5593bb1c":
        raise ValueError("historical_contracts_invalid")
    return pair


@functools.lru_cache(maxsize=1)
def published_repair_head_v12():
    """The correction prompt used only to verify an existing generation-12 paid response."""
    head = _published_scan_record_v12()["repair_head"]
    if (not isinstance(head, str) or hashlib.sha256(head.encode()).hexdigest()
            != "510ba8d646b45446cfdd7cdb0864d0ea574d99e2109bfea8a367f3a580d76b77"):
        raise ValueError("historical_contracts_invalid")
    return head


def _load():
    doc = json.loads(_CONTRACTS_PATH.read_text(encoding="utf-8"))
    gens = doc.get("generations") if isinstance(doc, dict) else None
    if (not isinstance(doc, dict) or doc.get("contract") != "extract-llm-historical/v1"
            or not isinstance(gens, list) or not gens):
        raise ValueError("historical_contracts_invalid")
    out = []
    for gen in gens:
        if (not isinstance(gen, dict) or not isinstance(gen.get("id"), str) or not gen["id"]
                or not isinstance(gen.get("prompt_head"), str) or not gen["prompt_head"]
                or not isinstance(gen.get("schema"), dict)
                or type(gen.get("material", False)) is not bool):
            raise ValueError("historical_contracts_invalid")
        out.append((gen["id"], gen["prompt_head"], gen["schema"], gen.get("material", False)))
    return tuple(out)


def _loaded():
    global _KNOWN_OLD
    if _KNOWN_OLD is None:
        _KNOWN_OLD = _load()
    return _KNOWN_OLD


def known_old_contracts():
    """Finite (id, prompt_head, schema) sets retired before the live contract."""
    return tuple(gen[:3] for gen in _loaded())


def material_contracts():
    """Owner-approved retired (id, prompt_head, schema) sets usable as final material."""
    return tuple(gen[:3] for gen in _loaded() if gen[3])
