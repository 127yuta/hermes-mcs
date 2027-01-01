"""The core's table classification for the schema contract (#935); the lint is in homecare_schema_contract.

Exemptions are visible on purpose: an ``allow`` entry with its ``note`` means the table deviates from
its kind today, why that is tolerated, and that the gap is a hardening candidate rather than a pattern
to copy. ``updated_at``/``created_at`` deviations mean the table predates the convention.
"""
from __future__ import annotations

from homecare_schema_contract import APPEND_ONLY, AUDIT, CHILD, MUTABLE_ROOT, PROJECTION, Table

_PREDATES_TIMESTAMPS = "predates the created_at/updated_at convention; recorded as a deviation, not rewritten"
_NO_UPDATED_AT = "predates the updated_at convention; recorded as a deviation, not rewritten"

# Migrations 0042 and 0045 were applied to deployed ledgers before the index naming rule; renaming
# an index needs a new migration, so the original names stay recorded here.
_DEVELOPER_LOGIN = ("the parent is the update.developers entry of config.json, matched by tailscale_login: "
                    "an outside developer has no staff row to reference")
_APPLIED_INDEX_NAMES = "index names predate the naming rule and are already applied to deployed ledgers"

TABLES = {
    "contact_topic_links": Table(APPEND_ONLY),
    # The operational audit trail itself.
    "audit_events": Table(AUDIT),
    # Versioned, audited entities.
    "patients": Table(MUTABLE_ROOT, audit="audited as patient.*"),
    "staff": Table(MUTABLE_ROOT, audit="audited as staff.*"),
    "visits": Table(MUTABLE_ROOT, audit="audited as visit.*"),
    "visit_rounds": Table(MUTABLE_ROOT, audit="audited as visit_round.*"),
    "visit_series": Table(MUTABLE_ROOT, audit="audited as series.*",
                          allow=("mutable_root.updated_at",), note=_NO_UPDATED_AT),
    "facilities": Table(MUTABLE_ROOT, audit="audited as facility.*"),
    "facility_contacts": Table(MUTABLE_ROOT, audit="audited as facility_contact.*"),
    "organizations": Table(MUTABLE_ROOT, audit="audited as organization.*"),
    "tags": Table(MUTABLE_ROOT, audit="audited as tag.*"),
    "organization_contacts": Table(MUTABLE_ROOT, audit="audited as organization_contact.*"),
    "patient_absences": Table(MUTABLE_ROOT, audit="audited as absence.*"),
    # 保険の別（#1186）。
    "patient_coverages": Table(MUTABLE_ROOT, audit="audited as coverage.* (<module>.coverage.* through a module's route)",
                               allow=("mutable_root.created_at", "mutable_root.updated_at"),
                               note="keeps the columns of the module table its rows were copied from, which recorded no timestamps"),
    "patient_allergies": Table(MUTABLE_ROOT, audit="audited as allergy.*"),
    "patient_conditions": Table(MUTABLE_ROOT, audit="audited as condition.*"),
    "patient_keypersons": Table(MUTABLE_ROOT, audit="audited as keyperson.*"),
    "patient_meetings": Table(MUTABLE_ROOT, audit="audited as meeting.*"),
    "patient_organizations": Table(MUTABLE_ROOT, audit="audited as patient_organization.*"),
    "patient_residencies": Table(MUTABLE_ROOT, audit="audited as residency.*",
                                 allow=("mutable_root.created_at", "mutable_root.updated_at"),
                                 note=_PREDATES_TIMESTAMPS),
    "patient_preferences": Table(MUTABLE_ROOT, audit="audited as preferences.update",
                                 allow=("mutable_root.created_at", "mutable_root.updated_at"),
                                 note=_PREDATES_TIMESTAMPS),
    "staff_availability": Table(MUTABLE_ROOT, audit="audited as availability.update",
                                allow=("mutable_root.created_at", "mutable_root.updated_at"),
                                note=_PREDATES_TIMESTAMPS),
    "staff_devices": Table(MUTABLE_ROOT, audit="tracked through the append-only staff_device_events log rather than audit_events",
                           allow=("mutable_root.version", "mutable_root.created_at", "mutable_root.updated_at"),
                           note="carries revision/changed_at instead of the standard version/created_at/updated_at"),
    "staff_events": Table(MUTABLE_ROOT, audit="audited as staff_event.*"),
    # 夜間・休日の当番（#695）。種類・割当は版つきで監査され、交代の申し出は決済で一度だけ記録へ移る。
    "duty_kinds": Table(MUTABLE_ROOT, audit="audited as duty_kind.*"),
    "duty_assignments": Table(MUTABLE_ROOT, audit="audited as duty.*"),
    "duty_swaps": Table(MUTABLE_ROOT, audit="audited as duty_swap.*"),
    # 職員の勤務の表（#656）。種類は符号で持ち、日ごとの割当は直した日だけ行になる。
    "shift_kinds": Table(MUTABLE_ROOT, audit="audited as shift_kind.*"),
    "staff_shifts": Table(MUTABLE_ROOT, audit="audited as shift.*"),
    "patient_external_ids": Table(MUTABLE_ROOT, audit="audited as external-id.*"),
    "external_patient_intakes": Table(MUTABLE_ROOT, audit="audited as external-intake.*"),
    "import_batches": Table(MUTABLE_ROOT, audit="audited as import-batch.*"),
    "import_records": Table(MUTABLE_ROOT, audit="audited as import-record.*"),
    "suggestions": Table(MUTABLE_ROOT, audit="audited as suggestion.*",
                         allow=("mutable_root.updated_at",),
                         note="content is immutable once written (trigger-guarded); status transitions carry "
                              "version but the table predates the updated_at convention"),
    "tenant_messages": Table(MUTABLE_ROOT, audit="audited as tenant_message.*"),
    "tenant_tasks": Table(MUTABLE_ROOT, audit="audited as tenant_task.*"),
    "external_visits": Table(MUTABLE_ROOT, audit="audited as external_visit.*",
                             allow=("mutable_root.updated_at",), note=_NO_UPDATED_AT),
    "homecare_settings": Table(MUTABLE_ROOT, audit="audited as settings.update"),
    # 事業所の休業日・祝日と、年ごとの登録確認（#1178）。
    "office_calendar": Table(MUTABLE_ROOT, audit="audited as office_calendar.save and .remove"),
    "office_calendar_years": Table(MUTABLE_ROOT, audit="audited as office_calendar.confirm_year and .unconfirm_year"),
    # 文書の表し方の改善候補（#1113）と、その根拠にした修正の記録の番号。
    "document_adaptation_proposals": Table(MUTABLE_ROOT, audit="audited as document_adaptation.*"),
    "document_adaptation_evidence": Table(CHILD),
    # 承認した表し方を生成に使う規則の版（#1114）。
    "document_adaptation_rules": Table(APPEND_ONLY),
    # 利用者ごとの工程（#1190）と、状態を変えた記録。
    "patient_workflows": Table(MUTABLE_ROOT, audit="audited as workflow.start and .advance"),
    "patient_workflow_events": Table(APPEND_ONLY),
    # 他の事業所から受け取った文書の写しの受領（#1181）。
    "received_documents": Table(APPEND_ONLY),
    # 患者・家族へ交付した文書の記録（#1344）。
    "delivered_documents": Table(APPEND_ONLY),
    # そのうち指示書だけが持つ項目（#1182）。
    "received_orders": Table(APPEND_ONLY),
    # 連絡した事実の記録（#655）。誤りは打ち消しの行で直す。
    "contact_logs": Table(APPEND_ONLY),
    # 施設・関係機関へ伝えた事実と、その人が確かめた事実の記録（#1185）。誤りは打ち消しの行で直す。
    "communications": Table(APPEND_ONLY),
    "communication_confirmations": Table(APPEND_ONLY),
    "contact_log_visits": Table(APPEND_ONLY),
    "documents": Table(MUTABLE_ROOT, audit="audited as document.*"),
    "visit_transcripts": Table(MUTABLE_ROOT, audit="audited as transcription.state"),
    "visit_transcript_segments": Table(CHILD),
    # 停止済み録音ジョブの構成固定・保留・試行管理（#1674）。
    "visit_transcript_jobs": Table(CHILD),
    # 発言番号を維持した話者分離結果と発言内区間（#1672）。
    "visit_transcript_diarizations": Table(MUTABLE_ROOT, audit="audited as audio.diarization.*"),
    "visit_transcript_speaker_spans": Table(CHILD),
    # 訪問中の印と確認再開状態（#1691 #1692）。
    "visit_audio_marks": Table(APPEND_ONLY),
    "visit_transcript_reviews": Table(MUTABLE_ROOT, audit="audited as audio.review.*"),
    # 話者役割・発言話者例外（原音期限・撤回時に匿名対応と表示名を物理消去する子表）・原文保持訂正の追記台帳（#1693 #1695）。
    "visit_transcript_speaker_roles": Table(CHILD),
    "visit_transcript_segment_speakers": Table(CHILD),
    "visit_transcript_corrections": Table(APPEND_ONLY),
    # 訪問の録音の区間（#1421）。消しても行は残し、消した日時と理由の符号を持つ。
    "visit_audio": Table(MUTABLE_ROOT, audit="audited as audio.*"),
    # Written once; immutable or constrained by triggers.
    "output_events": Table(APPEND_ONLY),
    "output_event_chain": Table(APPEND_ONLY),
    "patient_mcs_links": Table(APPEND_ONLY),
    "patient_team_reviews": Table(APPEND_ONLY),
    "patient_mcs_link_sources": Table(APPEND_ONLY),
    "schedule_handovers": Table(APPEND_ONLY),
    # 録音の同意（#1421）: 患者ごとに行を足すだけで、最新の行が効く。
    "audio_consents": Table(APPEND_ONLY),
    # 話者分離の独立同意（#1671）: 患者ごとに行を足すだけで、最新の行が効く。
    "audio_diarization_consents": Table(APPEND_ONLY),
    "visit_audio_refusals": Table(APPEND_ONLY),
    "meeting_audio_refusals": Table(APPEND_ONLY),
    # Confirmed document versions, and the record of handing one to its recipient (corrected by reversal rows).
    "document_versions": Table(APPEND_ONLY),
    "document_provisions": Table(APPEND_ONLY),
    # How each inference candidate ended at confirmation, without any text (#1111).
    "document_feedback": Table(APPEND_ONLY),
    "visit_carryovers": Table(APPEND_ONLY),
    "visit_carryover_marks": Table(APPEND_ONLY),
    "visit_carryover_rechecks": Table(APPEND_ONLY),
    "visit_batch_items": Table(APPEND_ONLY),
    "visit_points": Table(APPEND_ONLY, note="only outdated can transition from 0 to 1 after an address change"),
    "visit_map_updates": Table(APPEND_ONLY, note="only pending requests can be cancelled or receive a final result"),
    "visit_batches": Table(APPEND_ONLY,
                           allow=("append_only.delete_guard",),
                           note="updates are constrained to the revert transition by trigger; deletes are "
                                "unguarded though never performed in code — a hardening candidate"),
    "staff_device_events": Table(APPEND_ONLY,
                                 allow=("append_only.update_guard", "append_only.delete_guard"),
                                 note="written once and never mutated in code, but the guarding triggers were "
                                      "never added — a hardening candidate"),
    # Rows owned by a parent entity; the parent's version and audit cover them.
    "mcs_patient_channels": Table(CHILD, allow=("naming.index",), note=_APPLIED_INDEX_NAMES),
    "patient_professionals": Table(CHILD, allow=("naming.index",), note=_APPLIED_INDEX_NAMES),
    "patient_professional_sources": Table(CHILD),
    "care_team": Table(CHILD),
    "developer_links": Table(CHILD, allow=("child.foreign_key",), note=_DEVELOPER_LOGIN),
    "developer_sessions": Table(CHILD, allow=("child.foreign_key",), note=_DEVELOPER_LOGIN),
    "facility_units": Table(CHILD),
    "followup_item_marks": Table(CHILD,
                                 allow=("naming.index",),
                                 note="the idx_-prefixed index predates the <table>_* naming convention"),
    "monthly_review_marks": Table(CHILD),
    "notice_acks": Table(CHILD),
    "patient_allergy_none": Table(CHILD),
    "patient_files": Table(CHILD),
    "patient_meeting_staff": Table(CHILD),
    "patient_profiles": Table(CHILD),
    "patient_tags": Table(CHILD),
    "report_favorites": Table(CHILD),
    "schedule_check_dismissals": Table(CHILD),
    "schedule_output_summaries": Table(CHILD),
    "staff_bookmarks": Table(CHILD),
    "staff_duties": Table(CHILD),
    "staff_enrollments": Table(CHILD),
    "staff_identities": Table(CHILD),
    "staff_notification_prefs": Table(CHILD),
    "staff_notifications": Table(CHILD),
    "staff_passkeys": Table(CHILD),
    "staff_qualifications": Table(CHILD),
    "staff_sessions": Table(CHILD),
    "tenant_message_acks": Table(CHILD),
    "tenant_message_mentions": Table(CHILD),
    "tenant_message_reactions": Table(CHILD),
    "tenant_task_comments": Table(CHILD),
    "visit_memos": Table(CHILD),
    "visit_series_exceptions": Table(CHILD),
    "visit_staff": Table(CHILD),
    # Derived or operational state: rebuildable or transient, carrying no audit contract.
    "patient_locations": Table(PROJECTION),
    "facility_locations": Table(PROJECTION),
    # Disputed chart membership derived from complete MCS observations.
    "mcs_chart_reviews": Table(PROJECTION),
    "notification_sync_state": Table(PROJECTION),
    # Answered create requests kept for a day so a resent form returns the same answer.
    "write_requests": Table(PROJECTION),
    # One generation run's evidence IDs and versions, without text; ended runs are deleted after 30 days.
    "document_sessions": Table(PROJECTION),
    # 会議の文字記録から作った要約と、分割して処理した途中の結果。文字記録から作り直せる。
    "visit_transcript_meeting_summaries": Table(PROJECTION),
}

# The core's part of the backup inventory: table -> the core migration that introduced it.
# homecare_backup_tables explains what listing a table here means.
# 暗号化前の作業用の写しだけで、本文の表を空にしてから親の状態を更新する。
OFFSITE_EXCLUDED = {
    "visit_transcript_segments": (
        "UPDATE visit_transcripts SET state='offsite_excluded',segment_count=0,version=version+1 "
        "WHERE state IN ('ready','queued','running','failed')"
    ),
    "visit_transcript_speaker_spans": (
        "UPDATE visit_transcript_diarizations "
        "SET state=CASE WHEN state IN ('none','ready','failed') THEN 'offsite_excluded' ELSE state END,"
        "segment_count=0,"
        "purged_at=CASE WHEN deleted_at IS NOT NULL AND purged_at IS NULL THEN updated_at ELSE purged_at END,"
        "version=version+1 "
        "WHERE state IN ('none','ready','failed') OR (deleted_at IS NOT NULL AND purged_at IS NULL)"
    ),
    "visit_audio_marks": "UPDATE visit_transcript_reviews SET last_mark_id=NULL WHERE last_mark_id IS NOT NULL",
    "visit_transcript_speaker_roles": "UPDATE visit_transcripts SET version=version WHERE 0",
    "visit_transcript_segment_speakers": "UPDATE visit_transcripts SET version=version WHERE 0",
    "visit_transcript_corrections": "UPDATE visit_transcripts SET version=version WHERE 0",
    "visit_transcript_meeting_summaries": "UPDATE visit_transcripts SET version=version WHERE 0",
}

BACKUP_TABLES = {
    "schema_migrations": 1,
    "staff": 1,
    "staff_qualifications": 1,
    "patients": 1,
    "care_team": 1,
    "patient_mcs_links": 1,
    "audit_events": 1,
    "visit_transcripts": 66,
    "visit_transcript_segments": 66,
    "visits": 2,
    "visit_carryovers": 62,
    "visit_carryover_marks": 62,
    "patient_absences": 8,
    "patient_locations": 3,
    "facilities": 5,
    "document_versions": 60,
    "document_provisions": 60,
    "audio_consents": 64,
    "visit_audio": 65,
    "visit_audio_refusals": 65,
    "patient_workflows": 70,
    "patient_workflow_events": 70,
    "received_documents": 73,
    "received_orders": 74,
    "contact_logs": 75,
    "communications": 76,
    "communication_confirmations": 76,
    "tags": 77,
    "patient_tags": 77,
    "visit_staff": 78,
    "patient_coverages": 79,
    "contact_log_visits": 80,
    "patient_team_reviews": 81,
    "patient_professional_sources": 81,
    "contact_topic_links": 83,
    "visit_carryover_rechecks": 84,
    "delivered_documents": 85,
    "audio_diarization_consents": 86,
    "visit_transcript_diarizations": 87,
    "visit_transcript_speaker_spans": 87,
    "visit_transcript_jobs": 88,
    "visit_audio_marks": 89,
    "visit_transcript_reviews": 89,
    "visit_transcript_speaker_roles": 90,
    "visit_transcript_segment_speakers": 90,
    "visit_transcript_corrections": 90,
    "meeting_audio_refusals": 91,
    "visit_transcript_meeting_summaries": 93,
}

# Not counted: the inventory was fixed before these were considered for it, and adding one changes the
# saved format. A new table goes here or into BACKUP_TABLES; the tests refuse one that is in neither.
# Moving a table from here to BACKUP_TABLES makes backup_evidence refuse every inventory saved while the
# table existed uncounted, unless that older shape is added to its _HOMECARE_ORIGINAL_TABLES.
BACKUP_UNCOUNTED = frozenset({
    "developer_links", "developer_sessions", "duty_assignments", "duty_kinds", "duty_swaps", "document_adaptation_evidence",
    "document_adaptation_proposals", "document_adaptation_rules", "document_feedback", "document_sessions", "documents",
    "external_visits", "facility_contacts", "facility_locations", "facility_units", "followup_item_marks",
    "homecare_settings", "mcs_chart_reviews", "mcs_patient_channels", "monthly_review_marks", "notice_acks",
    "notification_sync_state", "office_calendar", "office_calendar_years", "organization_contacts", "organizations", "output_event_chain",
    "output_events",
    "patient_allergies", "patient_allergy_none", "patient_conditions", "patient_files",
    "patient_keypersons", "patient_mcs_link_sources", "patient_meeting_staff", "patient_meetings",
    "patient_organizations", "patient_preferences", "patient_professionals", "patient_profiles",
    "patient_residencies", "report_favorites", "schedule_check_dismissals", "schedule_handovers",
    "schedule_output_summaries", "staff_availability", "staff_bookmarks", "staff_device_events",
    "staff_devices", "staff_duties", "staff_enrollments", "staff_events", "staff_identities", "shift_kinds", "staff_shifts", "patient_external_ids", "external_patient_intakes", "import_batches", "import_records",
    "staff_notification_prefs", "staff_notifications", "staff_passkeys", "staff_sessions", "suggestions",
    "tenant_message_acks", "tenant_message_mentions", "tenant_message_reactions", "tenant_messages",
    "tenant_task_comments", "tenant_tasks", "visit_batch_items", "visit_batches", "visit_map_updates",
    "visit_memos", "visit_points", "visit_rounds", "visit_series", "visit_series_exceptions",
    "write_requests",
})
