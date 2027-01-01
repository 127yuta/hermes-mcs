"""The pharmacy module's lightweight declaration of patient-state report items."""
from patient_state_contract import PatientStateItem, PatientStateModule

# Keep every historical key and the first display label used by the notification.  No item
# has a per-item cap today; the module cap is the historical rollup cap of 100 rows.
ITEMS = tuple(PatientStateItem(key, label) for key, label in (
    ("inquiry_result", "疑義照会結果"),
    ("storage_status", "薬剤保管状況"),
    ("storage_place", "薬剤保管場所"),
    ("medication_manager", "服薬管理者"),
    ("interaction_check", "重複・相互作用確認"),
    ("support_method", "服薬支援"),
    ("residual_quantity", "残薬"),
    ("missed_doses", "飲み忘れ"),
    ("followup", "次回確認事項"),
))

PATIENT_STATE = PatientStateModule("pharmacy", "服薬管理の報告", ITEMS, limit=100)
