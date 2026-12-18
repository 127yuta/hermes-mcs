"""Aggregate optional module records without returning identities."""
import sqlite3

_PHARMACY_COOP_TABLES = ("pharmacy_cooperation_enrollments", "pharmacy_cooperation_cases")

# Section labels for optional profession modules. They travel in the response payload
# because profession-specific text may not be hardcoded in the shared screen script.
COOP_LABELS = {
    "enrollment": "在宅協力薬局の登録",
    "settlement": "協力薬局への依頼と精算",
    "unavailable": "協力薬局の台帳を参照できません。",
}


def _table_exists(db, name):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _has_tables(db, names):
    return all(_table_exists(db, name) for name in names)


def cooperation_counts(db):
    """Current enrollment and case states, independent of billing eligibility or payment amounts."""
    counts = dict(db.execute(
        """SELECT count(*) AS coop_total,
                  count(*) FILTER (WHERE status='active') AS coop_active,
                  count(*) FILTER (WHERE status='preparing') AS coop_preparing,
                  count(*) FILTER (WHERE status='suspended') AS coop_suspended,
                  count(*) FILTER (WHERE status='ended') AS coop_ended,
                  count(*) FILTER (WHERE status IN ('active','preparing') AND contracted=0) AS coop_contract,
                  count(*) FILTER (WHERE status IN ('active','preparing') AND patient_explained=0) AS coop_patient,
                  count(*) FILTER (WHERE status IN ('active','preparing') AND professions_explained=0) AS coop_team,
                  count(*) FILTER (WHERE status IN ('active','preparing') AND initial_document_delivered=0) AS coop_doc
           FROM pharmacy_cooperation_enrollments""").fetchone())
    counts.update(db.execute(
        """SELECT count(*) AS cases_total,
                  count(DISTINCT patient_id) AS cases_people,
                  count(*) FILTER (WHERE status='requested') AS cases_requested,
                  count(*) FILTER (WHERE status='accepted') AS cases_accepted,
                  count(*) FILTER (WHERE status='declined') AS cases_declined,
                  count(*) FILTER (WHERE status='reported') AS cases_reported,
                  count(*) FILTER (WHERE status='settled') AS cases_settled,
                  count(*) FILTER (WHERE status='cancelled') AS cases_cancelled,
                  count(*) FILTER (WHERE status IN ('requested','accepted') AND urgency='high') AS cases_urgent,
                  count(*) FILTER (WHERE status IN ('reported','settled') AND settlement_status='unconfirmed') AS cases_unconfirmed,
                  count(*) FILTER (WHERE status IN ('reported','settled') AND settlement_status='invoiced') AS cases_invoiced,
                  count(*) FILTER (WHERE status IN ('reported','settled') AND settlement_status='paid') AS cases_paid
           FROM pharmacy_cooperation_cases""").fetchone())
    return counts


def _pharmacy_coop_provider(db):
    if not _has_tables(db, _PHARMACY_COOP_TABLES):
        return {}
    return cooperation_counts(db)


MODULE_STATS_PROVIDERS = {
    "pharmacy": {
        "tables": _PHARMACY_COOP_TABLES,
        "labels": COOP_LABELS,
        "collect": _pharmacy_coop_provider,
    },
}


def module_labels(module_name="pharmacy", db=None):
    """Return section labels for a module when available (or unconditionally when db is omitted)."""
    spec = MODULE_STATS_PROVIDERS.get(module_name)
    if not spec:
        return None
    if db is not None:
        try:
            if not _has_tables(db, spec["tables"]):
                return None
        except sqlite3.Error:
            return None
    return dict(spec["labels"])


def module_counts(db, modules=("pharmacy",)):
    """Aggregate counts from registered optional module providers, skipping absent tables."""
    out = {}
    for name in modules:
        spec = MODULE_STATS_PROVIDERS.get(name)
        if not spec:
            continue
        try:
            out.update(spec["collect"](db))
        except sqlite3.Error:
            continue
    return out


def office_counts(db, modules=("pharmacy",)):
    """Keep missing module tables distinct from observed zeros on older installations."""
    return module_counts(db, modules=modules)
