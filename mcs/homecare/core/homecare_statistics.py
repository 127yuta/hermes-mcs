"""Aggregate optional cooperation records without returning identities."""
import sqlite3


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


# Section labels for the office screen. They travel in the response payload because
# profession-specific text may not be hardcoded in the shared screen script.
COOP_LABELS = {"enrollment": "在宅協力薬局の登録", "settlement": "協力薬局への依頼と精算",
               "unavailable": "協力薬局の台帳を参照できません。"}


def office_counts(db):
    """Keep missing module tables distinct from observed zeros on older installations."""
    try:
        return cooperation_counts(db)
    except sqlite3.Error:
        return {}
