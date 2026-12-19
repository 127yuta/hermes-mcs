"""The site's fixed UTC+09:00 (JST) offset for modules that do not keep their own copy.

cloud_usage_accounting, notify_signal_text, views/followup_items and
homecare/pharmacy (pharmacy_cooperation, pharmacy_cooperation_import) still
define the same fixed offset, and mcs_queries, summary_schedule and
private_previsit keep their own ZoneInfo copy. mcs_queries and
cloud_usage_accounting feed the extraction and semantic fingerprints, so moving
their copy would restale stored results."""
from datetime import timedelta, timezone

JST = timezone(timedelta(hours=9))
