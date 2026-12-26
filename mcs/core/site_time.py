"""The site's fixed UTC+09:00 (JST) offset for modules that do not keep their own copy.

care_search, llm/cloud_usage_accounting, notify_signal_text, views/followup_items,
homecare/core/homecare_inference_runs, homecare/pharmacy/pharmacy_cooperation and
(as _JST) homecare/core/homecare_history, ops/local_chat/local_chat_update and
ops/update/update_reservation still define the same fixed offset, and
mcs_queries, summary_schedule and private_previsit keep their own
ZoneInfo("Asia/Tokyo") copy. bounded_http, semantic_store and ops/cloud_cli add
the raw nine-hour offset in their day-boundary arithmetic.
mcs_queries and cloud_usage_accounting are semantic pipeline modules: an edit
to either needs a meaning-contract decision (ci/meaning_contract_gate.py). The
candidate witness (semantic_candidate) compares their upper-case constants by
value, so importing this fixed offset into cloud_usage_accounting keeps its
value, while replacing mcs_queries' ZoneInfo with it changes the value and would
restale stored candidates."""
from datetime import timedelta, timezone

JST = timezone(timedelta(hours=9))


def observation_timestamp(value):
    """Return a valid stored observation time, otherwise unknown (None)."""
    return (value if type(value) in (int, float)
            and 0 < value < 253402214400 else None)
