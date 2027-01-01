"""Wire enabled occupations' local-chat adapters at the HTTP boundary, outside the ledger."""
from importlib import import_module


def _adapter(module):
    name = module.local_chat_adapter
    if name is None:
        return None
    try:
        return import_module(name)
    except ModuleNotFoundError as exc:
        if exc.name == name:
            return None
        raise


def _adapters(registry, *, enabled=True):
    if registry is None:
        return ()
    modules = registry.modules if enabled else registry.bundled
    return tuple(adapter for module in modules if (adapter := _adapter(module)) is not None)


def raw_post(route, registry):
    """Return the binary upload handler of an enabled module only for its exact declared route."""
    for adapter in _adapters(registry):
        if handler := getattr(adapter, "RAW_POSTS", {}).get(route):
            return handler
    return None


def signed_out(registry, staff_id):
    """Discard staff-bound state held by every shipped module adapter, including one just disabled."""
    for adapter in _adapters(registry, enabled=False):
        if discard := getattr(adapter, "signed_out", None):
            discard(staff_id)


def evidence(registry):
    """The enabled modules' patient-evidence sources; the core-owned ``chat`` source is never here."""
    return registry.evidence_sources
