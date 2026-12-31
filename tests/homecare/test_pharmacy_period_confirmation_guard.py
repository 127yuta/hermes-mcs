"""合成した入力だけで、処方登録時の期間選択と再送を照合する。"""
from copy import deepcopy
from dataclasses import replace
from itertools import product

from mcs_util import payload_hash
import pharmacy_instructions as instructions
from pharmacy_period_confirmation_guard import can_resend, decide, review
from rx_testkit import line

KEY = "1800000000000-synthetic_request"
PROOF = dict(status="confirmed", confirmed_by=1, evidence_date="2026-01-01", evidence_version="synthetic")
STAFF = dict(actor=1, staff_id=1, active=True, pharmacist=True, read_only=False, resident=True,
             write_level="clinical_confirm", operation="create", generation=1, auto_used=False, state="ready")
CLERK = dict(pharmacist=False)
NORMAL = dict(resident=False, staff_id=None, write_level="nonclinical_write")
CHANGES = [dict(actor=2, staff_id=2), CLERK, NORMAL, dict(active=False), dict(read_only=True),
           dict(write_level="clinical_draft"), dict(generation=2), dict(patient_revision=2),
           dict(partial_answer=2), dict(residual_cancelled=True), dict(stop_revision=2), dict(read_revision=2)]


def form(*origins):
    lines = [line(f"合成薬{i}", i, days=7, started_on="2026-01-02", ended_on="2026-01-08") for i, _ in enumerate(origins, 1)]
    values = dict(patient_id=7, issued_on="2026-01-01", prescription_kind="regular",
                  lines=lines, prep_groups=[], mixes=[], instructions=[])
    return dict(values=values, expected_patient_version=3), [dict(origin=o) for o in origins]


def instruction(scope="line", number=1, kind="schedule"):
    target = dict(scope=scope) if scope == "prescription" else dict(scope=scope, number=number)
    kind = {"group": "packing", "mix": "mixing"}.get(scope, kind)
    value = {"schedule": dict(pattern="daily"), "packing": dict(method="one_pack"), "mixing": dict(method="compound"),
             "processing": dict(method="crush", confirmation=dict(PROOF)), "narcotic_pca": dict(confirmation=dict(PROOF)),
             "continuous_infusion": dict(applied_at="2026-01-01T08:00")}[kind]
    return dict(kind=kind, status="confirmed", targets=[target], origin=dict(kind="manual"), value=value)


def test_origin_and_authority_matrix():
    cases = [("manual", "manual"), ("auto",), ("auto", "manual"), ("manual_retype_auto",),
             ("batch_reference",), ("unknown_draft",), (None,)]
    roles = [({}, True, True), (CLERK, True, False), (NORMAL, True, False),
             (dict(write_level="clinical_draft"), True, False), (dict(read_only=True), False, False),
             (dict(resident=True, staff_id=None), False, False)]
    for origins, (role, register, confirm) in product(cases, roles):
        body, sources = form(*origins)
        current = review(body, sources, STAFF | role)
        assert (current.can_register, current.can_confirm) == (register, confirm)
        assert current.initial_checked == (confirm and set(origins) == {"manual"})
        assert current.periods[0].protected == (origins[0] != "auto")
        assert current.verb(False) == ("register" if register else None)
        assert current.verb(True) == ("register_and_confirm" if confirm else None)
        for checked in (True, False):
            result = decide(current, current, checked=checked)
            assert result.verb == current.verb(checked)
            assert result.confirm_periods == (checked and confirm)
        switched = review(body, sources, STAFF | role | dict(actor=2, staff_id=2))
        assert decide(current, switched, checked=True).invalidated
    assert not review(*form("manual"), STAFF | dict(auto_used=True)).initial_checked


def test_missing_dates_never_fill_or_partially_confirm():
    for role, code in product(({}, CLERK, NORMAL), ("2", "5", "3")):  # 頓服・注射・外用
        body, sources = form("manual", "cleared")
        row = body["values"]["lines"][1] = line("合成薬2", 2, form=code, started_on=None, ended_on=None, days=None)
        before = deepcopy((body, sources))
        shown = review(body, sources, STAFF | role)
        assert shown.can_register and not shown.initial_checked and not shown.can_confirm
        assert shown.periods[1].started_on is shown.periods[1].ended_on is None
        assert shown.periods[1].protected and not decide(shown, shown, checked=True).confirm_periods
        assert before == (body, sources)
        row["started_on"] = "2026-01-04"
        sources[1]["origin"] = "manual"
        assert review(body, sources, STAFF | role).can_confirm == (not role)
    assert not review(*form(), STAFF).can_register
    for fields in (dict(started_on="2026-02-30"), dict(ended_on="2026-01-01"), dict(unreadable_direction=True)):
        body, origins = form("manual")
        body["values"]["lines"][0].update(fields)
        assert not review(body, origins, STAFF).can_confirm


def test_summary_counts_rps_and_keeps_uncertain_basis():
    body, origins = form("auto", "auto", "manual_retype_auto", "batch_reference", "unknown_draft")
    for row, no in zip(body["values"]["lines"], (1, 1, 2, 3, 4), strict=True):
        row["rp_no"] = no
    origins[3].update(previous_end="2026-01-01", basis="unconfirmed")
    current = review(body, origins, STAFF)
    assert (current.previous_rps, current.individual_rps) == (2, 1)
    p = current.periods[3]
    assert (p.started_on, p.ended_on, p.previous_end, p.basis) == ("2026-01-02", "2026-01-08", "2026-01-01", "unconfirmed")


def test_selection_expires_even_if_dates_return_to_same_values():
    body, origins = form("auto")
    before = review(body, origins, STAFF)
    blocked = [dict(state=s) for s in ("calculating", "expired", "unresolved", "edit", "partial", "outcome_unknown")]
    blocked += [dict(operation=op) for op in ("view", "update", "resend")]
    for change in blocked + CHANGES:
        current = review(body, origins, STAFF | change)
        if change in blocked:
            assert not current.can_register and not current.can_confirm
        result = decide(before, current, checked=True, request_key=KEY)
        assert result.invalidated and not result.confirm_periods and result.pending is result.verb is None
    for field, value in (("patient_id", 8), ("issued_on", "2026-01-02"), ("prescription_kind", "temporary")):
        changed = dict(body, values=body["values"] | {field: value})
        assert decide(before, review(changed, origins, STAFF), checked=True).invalidated
    body["expected_patient_version"] += 1
    assert decide(before, review(body, origins, STAFF), checked=True).invalidated


def test_authority_and_choice_are_not_coerced():
    for change in (dict(actor=True), dict(active=1), dict(staff_id=True), dict(staff_id=2),
                   dict(write_level="read_only"), dict(write_level="other"), dict(resident=1)):
        assert not review(*form("manual"), STAFF | change).can_register
    assert not review(*form("manual"), STAFF | dict(pharmacist=1)).can_confirm
    shown = review(*form("manual"), STAFF)
    for choice in (1, 0, "false", None):
        assert decide(shown, shown, checked=choice).verb is None
    assert decide(shown, shown, checked=True, request_key="bad").invalidated
    body, origins = form("manual")
    for change in (dict(actor=2), dict(id=3), dict(confirm_periods=True), dict(request_key=KEY)):
        assert not review(body | change, origins, STAFF).can_register
    assert not review(dict(body, dispensing_link={}), origins, STAFF | CLERK).can_register


def test_medication_change_authority_without_period_confirmation():
    body, origins = form("auto")
    confirmed = dict(role="new", position=1, relation="none", evidence="prescription",
                     starts_on="2026-01-02", confirmation="confirmed")
    pending = dict(confirmed, confirmation="pending", pending_reason="timing")
    for role, change in product(({}, CLERK, NORMAL), (confirmed, pending)):
        body["values"]["medication_changes"] = [change]
        context = STAFF | role
        shown = review(body, origins, context)
        allowed = not role or change == pending
        assert shown.can_register == allowed
        approved = decide(shown, shown, checked=False, request_key=KEY)
        retry = dict(context, operation="resend", state="outcome_unknown")
        assert can_resend(approved, dict(body, request_key=KEY), origins, retry, elapsed_ms=25) == allowed


def test_resend_only_the_original_approved_request():
    cases = (({}, True), ({}, False), (CLERK, False), (NORMAL, False))
    for (role, checked), state in product(cases, ("ready", "outcome_unknown")):
        body, origins = form("auto")
        context = STAFF | role
        shown = review(body, origins, context)
        approved = decide(shown, shown, checked=checked, request_key=KEY)
        retry = dict(context, operation="resend", state=state)
        plain = dict(body, request_key=KEY)
        confirming = dict(plain, confirm_periods=True)
        request = confirming if checked else plain
        original = deepcopy(request)
        for elapsed, allowed in ((-1, False), (0, True), (72_000_000, True), (72_000_001, False), (False, False)):
            assert can_resend(approved, request, origins, retry, elapsed_ms=elapsed) is allowed
        for changed in (plain if checked else confirming, dict(request, request_key=KEY + "x"), dict(request_key=KEY),
                        dict(request, confirm_periods=1), dict(request, expected_patient_version=4),
                        dict(request, confirm_periods=False), dict(request, values=body["values"] | dict(patient_id=8))):
            assert not can_resend(approved, changed, origins, retry, elapsed_ms=1)
        for change in CHANGES + [dict(state="expired"), dict(operation="create"), dict(state="unresolved")]:
            if retry != retry | change:
                assert not can_resend(approved, request, origins, retry | change, elapsed_ms=1)
        assert not can_resend(decide(shown, shown, checked=checked), request, origins, retry, elapsed_ms=1)
        assert not can_resend(approved, request, [dict(origin="manual")], retry, elapsed_ms=1)
        assert request == original
        request["values"]["lines"][0]["days"] = 9
        assert not can_resend(approved, request, origins, retry, elapsed_ms=1)


def copied_form():
    body, origins = form("auto")
    previous = dict(deepcopy(body["values"]), prescription_id=8, version=1)
    body["values"]["copied_from"] = 8
    return dict(body, expected_source_version=1), origins, previous


def test_copied_schedule_matches_normalized_lines_but_resends_only_original():
    retry = dict(STAFF, operation="resend", state="outcome_unknown")
    origin = dict(kind="prescription", id=8, version=1)
    quantity = dict(amount="1.00", unit="錠", basis="product", meaning="single")
    cases = (None, [], [instruction()], [dict(instruction(), timings=["morning", "evening"])],
             [dict(instruction(), value=dict(pattern="daily", quantity=quantity))],
             [dict(instruction(), value=dict(pattern="weekdays", weekdays=["wed", "mon"]))])
    for copy, orders in product(({}, dict(regular_copy=dict(positions=[1]))), cases):
        body, origins, previous = copied_form()
        body["values"].update(copy)
        if orders is None:
            del body["values"]["instructions"]
        else:
            previous["instructions"] = instructions.clean(None, orders, 7, previous["lines"], [], [])
            body["values"]["instructions"] = [dict(i, origin=origin) for i in previous["instructions"]]
        full = review(body, origins, STAFF, source=previous)
        raw = deepcopy(body)
        if orders and orders != [instruction()]:
            raw["values"]["instructions"] = [dict(i, origin=origin) for i in orders]
        else:
            row = raw["values"]["lines"][0]
            row["dosage"] = dict(amount="1.00", unit="錠", potency="1")
            del row["direction"]["form_name"], row["direction"]["supplements"]
        compact = review(raw, origins, STAFF, source=previous)
        assert full.can_confirm and compact.can_confirm and full.bindings == compact.bindings
        approved = decide(compact, compact, checked=False, request_key=KEY)
        for sent, allowed in ((raw, True), (body, False)):
            assert can_resend(approved, dict(sent, request_key=KEY), origins, retry, source=previous, elapsed_ms=25) is allowed


def test_previous_judgements_cannot_authorize_this_prescription():
    body, origins, previous = copied_form()
    values = body["values"]
    previous.update(period_confirmed_by=1, period_confirmed_at=1, preparation_confirmed=True)
    for source in (None, dict(previous, patient_id=8), dict(previous, version=2), dict(previous, prescription_id=9)):
        assert not review(body, origins, STAFF, source=source).can_register
    for kind in ("processing", "narcotic_pca", "continuous_infusion"):
        item = instruction(kind=kind)
        previous["instructions"] = [item]
        values["instructions"] = []
        clean = review(body, origins, STAFF, source=previous)
        assert clean.can_register and not clean.initial_checked and not decide(clean, clean, checked=False).confirm_periods
        pending = decide(clean, clean, checked=False, request_key=KEY)
        retry = dict(STAFF, operation="resend")
        assert can_resend(pending, dict(body, request_key=KEY), origins, retry, source=previous, elapsed_ms=1)
        assert not can_resend(pending, dict(body, request_key=KEY), origins, retry, source=dict(previous, version=2), elapsed_ms=1)
        for origin in ("prescription", "manual"):
            values["instructions"] = [dict(item, origin=dict(kind=origin))]
            original = deepcopy((body, origins, previous))
            assert not review(body, origins, STAFF, source=previous).can_register
            assert original == (body, origins, previous)
    for key in ("period_confirmed_by", "period_confirmed_at", "preparation_confirmed"):
        body, origins = form("manual")
        body["values"][key] = 1
        assert not review(body, origins, STAFF).can_register


def test_fresh_processing_check_needs_its_own_author():
    body, origins = form("auto")
    body["values"]["instructions"] = [instruction(kind="processing")]
    current = review(body, origins, STAFF)
    assert current.can_register and not current.initial_checked
    for change in (CLERK, NORMAL, dict(actor=2, staff_id=2)):
        assert not review(body, origins, STAFF | change).can_register


def test_recheck_only_instructions_bound_to_changed_courses():
    for scope in ("line", "rp", "group", "mix", "prescription", None):
        body, origins = form("auto", "auto", "manual")
        values = body["values"]
        values["prep_groups"] = [dict(group_no=1, kind="one_pack", positions=[1])]
        values["mixes"] = [dict(mix_no=1, rp_no=1)]
        for row in values["lines"][:2]:
            row.update(rp_no=1, mix_no=1)
        values["lines"][-1]["rp_no"] = 2
        values["instructions"] = [instruction(scope)] if scope else []
        omitted = review(body, origins, STAFF)
        values["prep_groups"][0]["timings"] = []
        values["mixes"][0]["ratio_text"] = ""
        assert omitted.can_confirm and omitted.bindings == review(body, origins, STAFF).bindings
        values["mixes"][0]["ratio_text"] = "1:1"
        original = deepcopy((body, origins))
        before = review(body, origins, STAFF)
        assert decide(omitted, before, checked=True).recheck_instructions == (scope == "mix")
        assert before.can_confirm and not decide(before, before, checked=True).recheck_instructions
        assert original == (body, origins)
        for field, value in (("days", 8), ("started_on", "2026-01-03"), ("ended_on", "2026-01-09"),
                             ("basis", "updated"), ("previous_end", "2026-01-01"), ("origin", "manual_retype_auto")):
            changed, sources = deepcopy(original)
            (changed["values"]["lines"][0] if field in values["lines"][0] else sources[0])[field] = value
            result = decide(before, review(changed, sources, STAFF), checked=True)
            assert result.invalidated and result.recheck_instructions == bool(scope)
        values["lines"][-1]["days"] = 9
        assert decide(before, review(body, origins, STAFF), checked=True).recheck_instructions == (scope == "prescription")


def test_target_replacement_and_unresolved_reference():
    body, origins = form("manual", "manual")
    values = body["values"]
    values["instructions"] = [instruction("group")]
    values["prep_groups"] = [dict(group_no=1, kind="one_pack", timings=[], positions=[1])]
    shown = review(body, origins, STAFF)
    values["prep_groups"][0]["positions"] = [2]
    assert decide(shown, review(body, origins, STAFF), checked=False).recheck_instructions
    values["prep_groups"] = []
    current = review(body, origins, STAFF)
    assert not current.can_register and decide(shown, current, checked=True).recheck_instructions


def test_copy_source_identity_is_strict_and_does_not_mutate_inputs():
    malformed = (None, False, True, 0, -1, 2**63, "1", [], {})
    for field, explicit in product(("patient_id", "prescription_id", "version"), (True, False)):
        body, origins, previous = copied_form()
        if not explicit:
            body.pop("expected_source_version")
        # Make True and 1.0 numerically equal to the requested identity even
        # for patient and prescription IDs, not just the edition.
        previous[field] = 1
        if field == "patient_id":
            body["values"]["patient_id"] = 1
        elif field == "prescription_id":
            body["values"]["copied_from"] = 1
        for source in (dict(previous, **{field: value}) for value in (*malformed, 1.0)):
            before = deepcopy((body, origins, source))
            shown = review(body, origins, STAFF, source=source)
            assert (shown.can_register, shown.can_confirm, shown.initial_checked) == (False, False, False)
            for checked in (False, True):
                assert shown.verb(checked) is None
                decision = decide(shown, shown, checked=checked, request_key=KEY)
                assert decision.invalidated and decision.verb is decision.pending is None
                assert not decision.confirm_periods
            assert (body, origins, source) == before
        del previous[field]
        assert not review(body, origins, STAFF, source=previous).can_register
    for source in (None, False, 1, "unknown", [], {}):
        body, origins, _ = copied_form()
        assert not review(body, origins, STAFF, source=source).can_register


def test_copy_source_refuses_resend_even_with_matching_old_receipt():
    retry = dict(STAFF, operation="resend", state="outcome_unknown")
    for field, value in (("patient_id", 7.0), ("prescription_id", 8.0), ("version", True), ("version", 1.0),
                         ("version", None)):
        body, origins, previous = copied_form()
        if value is None:
            # The old request may omit an expected edition; the actual
            # source must still identify one.
            body.pop("expected_source_version")
        normal = review(body, origins, STAFF, source=previous)
        assert normal.can_register and normal.can_confirm
        source = dict(previous, **{field: value})
        if value is None:
            del source[field]
        invalid = review(body, origins, STAFF, source=source)
        assert not invalid.can_register
        for checked in (False, True):
            approved = decide(normal, normal, checked=checked, request_key=KEY)
            request = dict(body, request_key=KEY)
            if checked:
                request["confirm_periods"] = True
            before = deepcopy((request, origins, source))
            assert can_resend(approved, request, origins, retry, source=previous, elapsed_ms=1)
            assert not can_resend(approved, request, origins, retry, source=source, elapsed_ms=1)
            # An older approval could bind the same invalid source bytes.
            # Even if its digest matches, the current pure guard must refuse.
            old_receipt = replace(approved, pending=payload_hash([invalid.digest, KEY, checked]))
            assert not can_resend(old_receipt, request, origins, retry, source=source, elapsed_ms=1)
            assert (request, origins, source) == before


def test_copy_source_legacy_requested_edition_omission_and_valid_roles():
    for edition, mode, role in product((1, 2**63 - 1), ("explicit", "omitted", "null"), ({}, CLERK, NORMAL)):
        body, origins, previous = copied_form()
        previous.update(patient_id=2**63 - 1, prescription_id=2**63 - 1, version=edition)
        body["values"].update(patient_id=previous["patient_id"], copied_from=previous["prescription_id"])
        if mode == "omitted":
            body.pop("expected_source_version")
        else:
            body["expected_source_version"] = edition if mode == "explicit" else None
        origins[0]["origin"] = "manual_retype_auto"
        context = STAFF | role
        before = deepcopy((body, origins, previous, context))
        current = review(body, origins, context, source=previous)
        assert current.can_register and current.can_confirm == (not role)
        assert not current.initial_checked and current.periods[0].protected
        selected = decide(current, current, checked=False, request_key=KEY)
        assert selected.verb == "register"
        retry = dict(context, operation="resend", state="outcome_unknown")
        assert can_resend(selected, dict(body, request_key=KEY), origins, retry, source=previous, elapsed_ms=1)
        assert not review(body, origins, context, source=dict(previous, patient_id=7)).can_register
        assert not review(body, origins, context, source=dict(previous, prescription_id=8)).can_register
        assert not review(body, origins, context, source=dict(previous, void_kind="wrong_patient")).can_register
        if mode == "explicit":
            other_edition = 2 if edition == 1 else 1
            assert not review(body, origins, context, source=dict(previous, version=other_edition)).can_register
        assert (body, origins, previous, context) == before
