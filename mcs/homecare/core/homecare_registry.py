"""The declarative route-registry contract shared by the core and module homecare APIs (#933).

A route is one entry in a plain dict: reads map their route name to a ``read`` entry, writes map
their op name to a ``write`` entry. Adding a route means adding one entry and its handler; the
dispatcher in ``homecare_api`` / the module api never grows a branch. The metadata mirrors the
current actor requirement and transaction shape of each route — it does not introduce a permission
model (that is v1.12.0's #940).
"""
from __future__ import annotations

import sqlite3
from types import SimpleNamespace


def read(handler, *, actor="none"):
    """One read route's entry: the handler takes ``(db, params, ctx)`` inside a ledger snapshot."""
    return {"handler": handler, "actor": actor, "transactional": False, "idempotent": True, "kind": "read"}


def write(handler, *, actor="required", transactional=True, idempotent=False):
    """One write op's entry: the handler takes ``(db, body, ctx)``.

    ``transactional`` records that the op's writes happen inside one transaction (the handler or its
    domain functions open it; the dispatcher itself never opens one, so file and network work stays
    outside). ``idempotent`` records that repeating the same request cannot double-apply.
    """
    return {"handler": handler, "actor": actor, "transactional": transactional,
            "idempotent": idempotent, "kind": "write"}


def context(**values):
    """The dispatch context handed to every handler: registry, scope and snapshot collaborators."""
    return SimpleNamespace(**values)


def initial_reads(db, ctx, reads, requests):
    """Run a fixed, server-owned set of first pages in the caller's read transaction."""
    result = {}
    for name, params in requests.items():
        spec = reads[name]
        if spec["kind"] != "read" or spec["actor"] != "none" or spec["transactional"] or not spec["idempotent"]:
            raise RuntimeError("invalid_initial_read")
        try:
            page = spec["handler"](db, params, ctx)
        except (sqlite3.Error, ValueError, OverflowError, OSError):
            # The individual section will make its normal request and show a local retry on failure.
            continue
        result[name] = {"params": params, "data": page}
    return result


def describe(reads, writes):
    """The machine-readable route list of one api: names and metadata, without the handler closures."""
    return {"reads": {name: {key: value for key, value in sorted(entry.items()) if key != "handler"}
                      for name, entry in sorted(reads.items())},
            "writes": {name: {key: value for key, value in sorted(entry.items()) if key != "handler"}
                       for name, entry in sorted(writes.items())}}
