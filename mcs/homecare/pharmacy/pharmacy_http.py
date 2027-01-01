"""The pharmacy module's query, publication, MCS access and JSON body limits under api/hc/pharmacy/."""
from homecare_http import HttpRoutes

_UNLINKED = "cooperation/events/unlinked"

ROUTES = HttpRoutes(
    part_fields={
        "dispensing.order": {
            "pharmacist-diff": frozenset({"id", "patient", "part", "actor", "prescription", "prescription_version"}),
            "handoff": frozenset({"id", "patient", "part", "actor", "prescription", "prescription_version", "version"}),
        },
        "change-impact": {"packets": frozenset({"patient", "part", "prescription", "version", "actor", "revision"})},
        "prescriptions": {
            "medication-changes": frozenset({"patient", "part", "id", "version", "on", "timing"}),
            "dispensing-handoff": frozenset({"patient", "part", "id", "version", "order", "actor"}),
            "source-comparison": frozenset({"patient", "part", "id", "version", "actor", "revision"}),
        },
    },
    read_fields={
        "discharge": frozenset({"patient", "sources", "observations", "history", "post", "version", "actor", "scope",
                                "part", "prescription", "position", "through", "current", "current_version", "revision"}),
        "problem": frozenset({"patient", "id", "version", "plan", "order", "kind", "from", "to", "offset", "history", "actor"}),
        "problem-sources": frozenset({"patient", "id", "version", "link", "kind", "offset", "actor", "source_id", "row_key"}),
        "outstanding-visits": frozenset({"through", "scope", "actor", "staff", "task", "method", "offset"}),
        "change-impact": frozenset({"patient", "prescription", "version", "actor", "revision", "offset",
                                    "detail", "id"}),
        "change-reasons": frozenset({"patient", "prescription", "version", "position", "inquiry",
                                     "choices", "actor", "scope"}),
        "change-worklist": frozenset({"date", "scope", "actor", "owner", "offset", "visits", "unscheduled"}),
        "deliveries": frozenset({"order", "patient", "actor"}),
        "residual-handovers": frozenset({"patient", "item", "actor"}),
        "my-interventions": frozenset({"actor", "scope", "from", "to", "as_of", "aggregate", "revision",
                                       "filter", "closure", "offset", "patient", "detail", "source"}),
        "outcomes": frozenset({"actor", "patient", "filter", "planned", "carryovers", "offset", "source",
                                "id", "record", "all_records"}),
        "hearing-organization": frozenset({"patient", "visit", "version", "scope", "actor"}),
        "hearing-reuse": frozenset({
            "patient", "visit", "id", "operation_id", "impact", "document", "version", "confirmed_version", "actor", "scope",
        }),
        "hearings": frozenset({"patient", "visit", "id", "purpose", "sources", "actor", "scope"}),
        "transcript-usage-context": frozenset({"patient", "visit", "audio", "version", "segment", "selections", "actor"}),
        "transcript-claims": frozenset({"patient", "visit", "fact_ids", "actor"}),
        "transcript-leftover": frozenset({"patient", "visit", "fact", "fact_ids", "prescription_id", "actor"}),
        "transcript-night-prn": frozenset({"patient", "visit", "fact_ids", "actor"}),
        "transcript-followup": frozenset({
            "patient", "visit", "part", "fact", "fact_ids", "record", "record_id", "audio",
            "target_visit", "target_visit_id", "include_closed", "operation_id", "actor",
        }),
        "transcript-candidates": frozenset({
            "patient", "visit", "audio", "transcript_version", "version", "scope", "include_deferred", "use_inference", "actor",
        }),
        "onsite-checks": frozenset({"patient", "visit", "version", "scope", "actor", "handoff"}),
        "problem-candidates": frozenset({"patient", "problem", "version", "kind", "key", "scope", "actor", "offset"}),
        "state-review": frozenset({"patient", "detail", "history", "archive", "scope", "actor"}),
        "wishes": frozenset({"patient", "select", "revision", "id", "offset", "scope", "actor"}),
        "wish-goals": frozenset({"patient", "problem", "revision", "use", "version", "select",
                                 "scope", "actor"}),
        "report-status": frozenset({"actor", "scope", "from", "to", "patient_id", "visit_id"}),
        "reports": frozenset({"patient_id", "summary"}),
        "visit-report-materials": frozenset({"record_id"}),
        "dispensing.board": frozenset({
            "status", "offset", "step", "due_on", "patient", "prescription", "active", "focus_patient", "focus_prescription",
        }),
        "receipts.entry-backlog": frozenset({"actor", "offset", "assignment", "scope"}),
        "work-items": frozenset({
            "patient", "id", "on", "episode", "status", "assignee", "before", "offset",
            "through", "scope", "actor", "order", "overdue", "completed_on", "unrecorded",
        }),
        "usage-candidates": frozenset({"q", "patient_id", "code_system", "drug_code", "rp_index", "exclude_id", "master", "form"}),
    },
    # A preview names one record. Its arguments are not accepted on an ordinary list or materials read.
    preview_fields={
        "reports": frozenset({"preview", "actor", "patient_id", "record_id", "record_version", "visit_version"}),
        "visit-report-materials": frozenset({"preview", "actor", "record_id"}),
    },
    refresh_import=frozenset({_UNLINKED}),
    record_item_rooms={_UNLINKED: ("offset",)},
    pin_publication=frozenset({
        "matching.review", "matching.link", "inquiry.answer", "problem.link", "problem.decide", "discharge.save",
        "state.confirm", "state.baseline", "state.review", "state.resolve",
    }),
    large_json=frozenset({"prescription.create", "prescription.update", "prescription.preview"}),
)
