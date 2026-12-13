"""Aggregate the home-care register and optional cooperation records without returning identities."""
import sqlite3

import homecare_visits


def patient_counts(db, day):
    """Count people once across visit kinds; a planned visit today is a next visit."""
    return dict(db.execute(
        """WITH upcoming AS (
               SELECT DISTINCT patient_id FROM visits WHERE status='planned' AND visit_date>=?
           ), assigned AS (
               SELECT DISTINCT patient_id FROM care_team JOIN staff USING(staff_id)
               WHERE ended_at IS NULL AND active=1
           )
           SELECT count(*) AS registered,
                  count(*) FILTER (WHERE status='active') AS active_patients,
                  count(*) FILTER (WHERE status='suspended') AS suspended,
                  count(*) FILTER (WHERE status='ended') AS ended,
                  count(*) FILTER (WHERE status='active' AND u.patient_id IS NULL) AS no_next,
                  count(*) FILTER (WHERE status='active' AND a.patient_id IS NULL) AS no_team
           FROM patients p LEFT JOIN upcoming u ON u.patient_id=p.patient_id
           LEFT JOIN assigned a ON a.patient_id=p.patient_id""", (day,)).fetchone())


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


def office_counts(db, day):
    """Keep missing module tables distinct from observed zeros on older installations."""
    counts = {}
    for query, params in ((homecare_visits.office_visit_counts, (day,)), (patient_counts, (day,)),
                          (cooperation_counts, ())):
        try:
            counts.update(query(db, *params))
        except sqlite3.Error:
            continue
    if "visited_month" in counts:
        people = counts["visited_month"]
        counts["visits_per_patient"] = round(counts["done_month"] / people, 2) if people else None
    return counts
