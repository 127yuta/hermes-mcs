"""台帳の短命な子プロセスで設定を再確認し、背景枠で一度だけ送る。"""
from contextlib import closing
import os
from pathlib import Path
import sys
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    import _mcs_path  # noqa: F401

import homecare_inference_contract as contract
import homecare_store
import local_llm
from mcs_util import canonical, load_config_checked, payload_hash, strict_json


def _invoke(code, purpose, data, target, deadline):
    prompt = purpose.prompt_text(contract.project(purpose, data))
    floor = local_llm.wire_floor(purpose.system + prompt, purpose.max_tokens)
    if len(prompt) > purpose.max_chars or floor + contract.WAIT > contract.LIMIT:
        return {"state": "too_long"}
    now = time.monotonic()
    deadline = min(deadline, now + floor + contract.WAIT)
    if now + floor >= deadline:
        return {"state": "busy"}
    with local_llm.call_route("homecare." + code):
        result = local_llm.formatted_chat(
            prompt, endpoint=target[0], model=target[1], system=purpose.system,
            fmt="schema", schema=purpose.schema, client_route="mcs.homecare",
            max_tokens=purpose.max_tokens, timeout=floor + contract.WAIT, deadline=deadline,
            turn_min_s=floor, before_retry=lambda *_: "invalid")
    if result.outcome == "busy" or (result.outcome == "admission"
                                    and result.response.get("admission") == "slot_busy"):
        return {"state": "busy"}
    if time.monotonic() >= deadline:
        return {"state": "timeout"}
    if result.outcome in ("unreachable", "unavailable", "transport", "not_sent", "admission"):
        return {"state": "unavailable"}
    if result.outcome != "answered":
        return {"state": "invalid"}
    try:
        answer = strict_json(result.response["text"])
    except (ValueError, RecursionError):
        return {"state": "invalid"}
    return {"state": "answered", "answer": answer} if type(answer) is dict else {"state": "invalid"}


def _run(request):
    import homecare_catalog

    root = Path(os.environ["MCS_ROOT"])
    deadline = time.monotonic() + request["remaining"]
    deadline = min(deadline, request.get("deadline", deadline))
    if (os.environ.get("MCS_LLM_WORK_CLASS") != "BACKLOG"
            or os.environ.get("MCS_LLM_RESERVE_REALTIME") != "1"
            or os.environ.get("MCS_LLM_SCHEDULE_DIR") != str(root / "data")):
        return {"state": "unavailable"}
    cfg = load_config_checked(wait=False)
    if cfg is None:
        return {"state": "unavailable"}
    registry = homecare_catalog.registry(homecare_catalog.configured(cfg))
    code = request["code"]
    with closing(homecare_store.connect_readonly(homecare_store.default_path(root))) as db:
        target = contract.resolve(db, registry, code, cfg, root)
        if contract.readiness(db, registry, code, cfg, root=root, target=target) != "ready":
            return {"state": "unavailable"}
        purpose = registry.inferences[code]
        if request["contract"] != purpose.digest() or request["target"] != payload_hash(target):
            return {"state": "unavailable"}
        if "source" in request:
            if not contract.uses_cloud(db, registry, code) or "data" in request:
                return {"state": "unavailable"}
            from homecare_inference_cloud import invoke
            return invoke(db, registry, cfg, root, code, request["source"], target, deadline)
        if contract.uses_cloud(db, registry, code):
            return {"state": "unavailable"}
    return _invoke(code, purpose, request["data"], target, deadline)


if __name__ == "__main__":
    try:
        raw = sys.stdin.buffer.read(16385)
        reply = _run(strict_json(raw)) if len(raw) <= 16384 else {"state": "too_long"}
        sys.stdout.buffer.write(canonical(reply))
    except Exception:
        # A traceback or the exception message may contain input or model output.
        sys.stdout.buffer.write(b'{"state":"unavailable"}')
