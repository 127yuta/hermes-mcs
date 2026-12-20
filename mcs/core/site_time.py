"""The site's fixed UTC+09:00 (JST) offset for modules that do not keep their own copy.

llm/cloud_usage_accounting, notify_signal_text, views/followup_items and
homecare/pharmacy (pharmacy_cooperation, pharmacy_cooperation_import) still
define the same fixed offset, and mcs_queries, summary_schedule and
private_previsit keep their own ZoneInfo("Asia/Tokyo") copy.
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
