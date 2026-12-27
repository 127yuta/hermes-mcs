"""The pharmacy module's table classification for the schema contract (#935)."""
from __future__ import annotations

from homecare_schema_contract import APPEND_ONLY, CHILD, MUTABLE_ROOT, PROJECTION, Table

_PREDATES_TIMESTAMPS = "predates the created_at/updated_at convention; recorded as a deviation, not rewritten"
_COOPERATION_AUDIT = "audited as pharmacy.cooperation.* through the import actor"
_ABBREVIATED_INDEXES = "indexes use an abbreviated table prefix (coop_/rx_lines), predating the <table>_* convention"

TABLES = {
    "pharmacy_home_observations": Table(APPEND_ONLY),
    "pharmacy_life_rules": Table(APPEND_ONLY),
    "pharmacy_life_exceptions": Table(APPEND_ONLY),
    "pharmacy_change_reasons": Table(MUTABLE_ROOT, audit="audited as pharmacy.change-reason.*"),
    "pharmacy_onsite_checks": Table(APPEND_ONLY),
    "pharmacy_hearing_indexes": Table(PROJECTION),
    "pharmacy_wish_goals": Table(APPEND_ONLY),
    "pharmacy_goal_reports": Table(APPEND_ONLY),
    "pharmacy_hearing_uses": Table(APPEND_ONLY),
    "pharmacy_life_events": Table(APPEND_ONLY),
    "pharmacy_problem_choices": Table(APPEND_ONLY),
    "pharmacy_intervention_rounds": Table(APPEND_ONLY),
    "pharmacy_report_copies": Table(APPEND_ONLY),
    "pharmacy_wishes": Table(APPEND_ONLY),
    "pharmacy_state_reviews": Table(APPEND_ONLY),
    "pharmacy_hearing_facts": Table(APPEND_ONLY),
    "pharmacy_brief_digests": Table(PROJECTION),
    "pharmacy_discharge_entries": Table(APPEND_ONLY),
    "pharmacy_problems": Table(MUTABLE_ROOT, audit="audited as pharmacy.problem.*"),
    "pharmacy_problem_links": Table(MUTABLE_ROOT, audit="audited as pharmacy.problem.link and unlink"),
    "pharmacy_problem_revisions": Table(APPEND_ONLY),
    "pharmacy_intervention_outcomes": Table(APPEND_ONLY),
    "pharmacy_rx_entry_stats": Table(PROJECTION),
    "pharmacy_prep_reasons": Table(APPEND_ONLY),
    "pharmacy_patient_prep_defaults": Table(APPEND_ONLY),
    "pharmacy_residual_uses": Table(MUTABLE_ROOT, audit="pharmacy.residual.use and cancel-use"),
    "pharmacy_residual_items": Table(MUTABLE_ROOT, audit="pharmacy.residual.save, take-back and remove"),
    "pharmacy_residual_checks": Table(MUTABLE_ROOT, audit="pharmacy.residual.check"),
    "pharmacy_checklist_decisions": Table(APPEND_ONLY),
    "pharmacy_prescriptions": Table(MUTABLE_ROOT, audit="audited as pharmacy.prescription.*"),
    "pharmacy_prescription_lines": Table(CHILD, allow=("naming.index",), note=_ABBREVIATED_INDEXES),
    # Rewritten with the lines on every save (#1084); audited inside the prescription's before/after.
    "pharmacy_prescription_prep_groups": Table(CHILD),
    "pharmacy_prescription_prep_members": Table(CHILD),
    "pharmacy_prescription_mixes": Table(CHILD),
    "pharmacy_rx_sources": Table(MUTABLE_ROOT, audit="audited as pharmacy.source.* for the operator merge/unmerge/backfill; row creation is automatic when a prescription links a source"),
    # Removing keeps the row (#1084); adding again clears removed_at.
    "pharmacy_adopted_drugs": Table(MUTABLE_ROOT, audit="audited as pharmacy.adopted-drug.*"),
    # Removing keeps the row (active 0); 0025 inserts general usages with no staff as their author (#1084).
    "pharmacy_usage_presets": Table(MUTABLE_ROOT, audit="audited as pharmacy.usage-preset.*"),
    # 0050 で core の patient_coverages へ写した元の行（#1186）。読み書きせず、写しの控えとして残す。
    "pharmacy_patient_coverages": Table(APPEND_ONLY),
    "pharmacy_care_reviews": Table(APPEND_ONLY),
    "pharmacy_visit_tasks": Table(APPEND_ONLY),
    # 「薬歴へ写した」の印と打ち消し（0045）。文は持たない。
    "pharmacy_chart_copies": Table(APPEND_ONLY),
    "pharmacy_count_exceptions": Table(MUTABLE_ROOT, audit="audited as pharmacy.count_exception.*",
                                       allow=("mutable_root.created_at", "mutable_root.updated_at"),
                                       note=_PREDATES_TIMESTAMPS),
    "pharmacy_care_plans": Table(MUTABLE_ROOT, audit="audited as care_plan.*"),
    "pharmacy_care_plan_revisions": Table(APPEND_ONLY),
    "pharmacy_visit_records": Table(MUTABLE_ROOT, audit="audited as visit_record.* with content snapshots in pharmacy_visit_record_revisions"),
    "pharmacy_visit_record_choices": Table(APPEND_ONLY),
    "pharmacy_visit_record_revisions": Table(APPEND_ONLY),
    "pharmacy_reports": Table(MUTABLE_ROOT, audit="audited as report.*"),
    "pharmacy_building_confirmations": Table(MUTABLE_ROOT, audit="audited as building.confirm",
                                             allow=("mutable_root.created_at", "mutable_root.updated_at"),
                                             note=_PREDATES_TIMESTAMPS),
    "pharmacy_cooperation_enrollments": Table(MUTABLE_ROOT, audit=_COOPERATION_AUDIT,
                                             allow=("naming.index",), note=_ABBREVIATED_INDEXES),
    "pharmacy_cooperation_cases": Table(MUTABLE_ROOT, audit=_COOPERATION_AUDIT,
                                        allow=("naming.index",), note=_ABBREVIATED_INDEXES),
    "pharmacy_cooperation_direct_contacts": Table(MUTABLE_ROOT, audit=_COOPERATION_AUDIT,
                                                  allow=("naming.index",), note=_ABBREVIATED_INDEXES),
    "pharmacy_cooperation_incidents": Table(MUTABLE_ROOT, audit=_COOPERATION_AUDIT,
                                            allow=("naming.index",), note=_ABBREVIATED_INDEXES),
    "pharmacy_cooperation_patient_profiles": Table(MUTABLE_ROOT, audit=_COOPERATION_AUDIT,
                                                   allow=("naming.index",), note=_ABBREVIATED_INDEXES),
    "pharmacy_cooperation_events": Table(APPEND_ONLY, allow=("naming.index",),
                                         note=_ABBREVIATED_INDEXES + "; the update guard is conditional: "
                                              "content columns are immutable while the import still updates "
                                              "patient_id/case_id/match_state as matching proceeds"),
    "pharmacy_inquiries": Table(MUTABLE_ROOT, audit="audited as pharmacy.inquiry.*"),
    "pharmacy_rx_receipts": Table(MUTABLE_ROOT, audit="audited as pharmacy.receipt.*"),
    "pharmacy_supply_adjustments": Table(MUTABLE_ROOT, audit="audited as pharmacy.supply.*"),
    "pharmacy_supply_observations": Table(MUTABLE_ROOT, audit="audited as pharmacy.supply-observation.save"),
    "pharmacy_drug_links": Table(MUTABLE_ROOT, audit="audited as pharmacy.drug-link.*"),
    "pharmacy_change_causes": Table(MUTABLE_ROOT, audit="audited as pharmacy.change-cause.*"),
    "pharmacy_cooperation_import_state": Table(PROJECTION),
    # The pending-message queue is transient operational state: rows are imported, matched and cleared.
    "pharmacy_cooperation_pending_messages": Table(PROJECTION, allow=("naming.index",), note=_ABBREVIATED_INDEXES),
    "pharmacy_visit_run_details": Table(CHILD),
    "pharmacy_visit_episodes": Table(MUTABLE_ROOT, audit="audited as pharmacy.episode.*"),
    "pharmacy_episode_events": Table(APPEND_ONLY),
    "pharmacy_dispensing_orders": Table(MUTABLE_ROOT, audit="audited as pharmacy.dispensing.*"),
    "pharmacy_dispensing_events": Table(APPEND_ONLY),
    "pharmacy_work_items": Table(MUTABLE_ROOT, audit="audited as pharmacy.work_item.*"),
    # Removing keeps the row (removed_at); choosing the same text again clears it (#1429).
    "pharmacy_read_usage_mappings": Table(MUTABLE_ROOT, audit="audited as pharmacy.read-mapping.*"),
}

# The module's part of the backup inventory: table -> the pharmacy migration that introduced it.
# homecare_backup_tables explains what listing a table here means.
BACKUP_TABLES = {
    "pharmacy_prescriptions": 1,
    "pharmacy_prescription_lines": 1,
    "pharmacy_prescription_prep_groups": 20,
    "pharmacy_prescription_prep_members": 20,
    "pharmacy_prescription_mixes": 20,
    "pharmacy_adopted_drugs": 21,
    "pharmacy_supply_adjustments": 22,
    "pharmacy_visit_run_details": 48,
    "pharmacy_visit_episodes": 24,
    "pharmacy_episode_events": 24,
    "pharmacy_work_items": 24,
    "pharmacy_usage_presets": 25,
    "pharmacy_rx_receipts": 31,
    "pharmacy_inquiries": 32,
    "pharmacy_residual_items": 34,
    "pharmacy_residual_checks": 34,
    "pharmacy_visit_record_choices": 35,
    "pharmacy_dispensing_orders": 36,
    "pharmacy_dispensing_events": 36,
    "pharmacy_residual_uses": 37,
    "pharmacy_checklist_decisions": 38,
    "pharmacy_drug_links": 39,
    "pharmacy_patient_prep_defaults": 40,
    "pharmacy_prep_reasons": 41,
    "pharmacy_read_usage_mappings": 42,
    "pharmacy_rx_entry_stats": 43,
    "pharmacy_chart_copies": 45,
    "pharmacy_change_causes": 46,
    "pharmacy_supply_observations": 49,
    "pharmacy_discharge_entries": 53,
    "pharmacy_problems": 54,
    "pharmacy_problem_links": 54,
    "pharmacy_problem_revisions": 54,
    "pharmacy_intervention_outcomes": 55,
    "pharmacy_hearing_facts": 57,
    "pharmacy_state_reviews": 58,
    "pharmacy_wishes": 59,
    "pharmacy_home_observations": 60,
    "pharmacy_life_rules": 61,
    "pharmacy_life_exceptions": 61,
    "pharmacy_change_reasons": 62,
    "pharmacy_onsite_checks": 63,
    "pharmacy_wish_goals": 65,
    "pharmacy_goal_reports": 65,
    "pharmacy_hearing_uses": 66,
    "pharmacy_life_events": 67,
    "pharmacy_problem_choices": 68,
    "pharmacy_intervention_rounds": 69,
    "pharmacy_report_copies": 70,
}

# Not counted: the inventory was fixed before these were considered for it, and adding one changes the
# saved format. A new table goes here or into BACKUP_TABLES; the tests refuse one that is in neither.
# Moving a table from here to BACKUP_TABLES makes backup_evidence refuse every inventory saved while the
# table existed uncounted, unless that older shape is added to its _HOMECARE_ORIGINAL_TABLES.
BACKUP_UNCOUNTED = frozenset({
    "pharmacy_hearing_indexes", "pharmacy_brief_digests",  # Rebuilt from current evidence, no clinical text.
    "pharmacy_building_confirmations", "pharmacy_care_plan_revisions", "pharmacy_care_plans",
    "pharmacy_care_reviews", "pharmacy_cooperation_cases", "pharmacy_cooperation_direct_contacts",
    "pharmacy_cooperation_enrollments", "pharmacy_cooperation_events", "pharmacy_cooperation_import_state",
    "pharmacy_cooperation_incidents", "pharmacy_cooperation_patient_profiles",
    "pharmacy_cooperation_pending_messages", "pharmacy_count_exceptions", "pharmacy_patient_coverages",
    "pharmacy_reports", "pharmacy_rx_sources", "pharmacy_visit_record_revisions",
    "pharmacy_visit_records", "pharmacy_visit_tasks",
})
