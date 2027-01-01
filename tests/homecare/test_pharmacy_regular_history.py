"""今回の処方日より前の定期と、登録・照会の元行を合成処方だけで照合する。"""
from dataclasses import replace
from email.message import Message
from io import BytesIO
from itertools import product
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import urlencode

from homecare_records import InvalidFields
import homecare_sessions
from homecare_store import Conflict, transaction
import homecare_testkit as kit
import local_chat_homecare as hc
import mcs_local_chat as chat
import pharmacy_change_impact as impact
import pharmacy_medication_review as review
from pharmacy_paper_lifecycle import history_for_prescription
import pharmacy_prescriptions as prescriptions
import pharmacy_regular_history as regular_history
import pharmacy_sources as sources
from rx_separate_testkit import separate_decision
import rx_testkit
from test_pharmacy_medication_changes import _World, _copy, _drug, _item, _packing, _ref, _world
import test_pharmacy_paper_trace as trace


FIRST, MIDDLE, NOW = "2026-12-01", "2026-12-15", "2026-12-25"


class _Routes:
    """一時DBで職員のセッションを作り、ソケットを開かずに常駐画面の入出力を通す。"""
    def __init__(self, db, actor, patient):
        self.patient = patient
        self.login = f"staff{actor}@example.invalid"
        self.server = SimpleNamespace(server_port=8765, tailnet_host="synthetic.example.invalid",
                                      homecare=Path(db.execute("PRAGMA database_list").fetchone()["file"]),
                                      homecare_registry=kit.REGISTRY, snapshot=None, allowed=None, route_settings=None,
                                      csrf="synthetic-csrf")
        with transaction(db):
            db.execute("UPDATE staff SET tailscale_login=? WHERE staff_id=?", (self.login, actor))
            self.cookie = homecare_sessions.create_session(db, actor, self.login)
        staff = homecare_sessions.resolve(db, self.cookie, self.login)
        self.csrf = hc.browser_csrf(self.server.csrf, self.cookie, staff)

    def request(self, path, body=None, *, status=200, drop_response=False):
        handler = chat.ChatHandler.__new__(chat.ChatHandler)
        handler.server, handler.serve_peer = self.server, True
        handler.path = "/api/hc/pharmacy/" + path
        handler.headers = Message()
        raw = json.dumps(body).encode() if body is not None else b""
        handler.rfile = BytesIO(raw)
        for key, value in (("Host", self.server.tailnet_host), ("Origin", "https://" + self.server.tailnet_host),
                           ("Content-Type", "application/json"), ("Content-Length", str(len(raw))),
                           (chat.IDENTITY, self.login), ("Cookie", f"{hc.SESSION_COOKIE}={self.cookie}"),
                           ("X-MCS-CSRF", self.csrf)):
            handler.headers[key] = value
        if drop_response:
            # コミット後の本文送信だけを失敗させ、常駐画面の切断処理を通す。
            assert body is not None
            handler.send_response, handler.send_header, handler.end_headers = Mock(), Mock(), Mock()
            handler.wfile = Mock()
            handler.wfile.write.side_effect = BrokenPipeError
            handler.do_POST()
            handler.send_response.assert_called_once_with(status)
            handler.wfile.write.assert_called_once()
            assert handler.close_connection
            return None
        replies = []
        handler._send = lambda code, data=b"", *args, **kwargs: replies.append((code, data))
        if body is None:
            handler.do_GET()
        else:
            handler.do_POST()
        (code, data), = replies
        assert code == status, (code, status)
        return json.loads(data) if data and data.startswith(b"{") else None

    def read(self, *, status=200, **params):
        query = urlencode({"patient": self.patient, "part": "previous-regular", **params}, doseq=True)
        return self.request("prescriptions?" + query, status=status)

    def preview(self, body, *, status=200):
        return self.request("prescription.preview", body, status=status)


class TestRegularPaper(TestCase):
    def test_old_hold_does_not_follow_the_other_identical_paper_row(self):
        def course(rp):
            return [f"101,{rp},1,,14", f"111,{rp},1,,１日１回朝食後　服用,1",
                    f"201,{rp},1,1,2,690000001,合成薬A錠５ｍｇ,1,1,錠"]

        for changed, kept in ((1, 2), (2, 1)):
            with self.subTest(changed=changed):
                case = trace.TestPaperTrace()
                self.addCleanup(case.doCleanups)
                case.setUp()
                paper = case.cases["paper"]
                (raw, _), = paper.symbols
                header = raw.decode("shift_jis").split("\r\n101,", 1)[0].split("\r\n")
                pair = trace._raw([*header, *course(1), *course(2)])
                case.cases["pair"] = replace(paper, symbols=((pair, None),))
                old = case.save(case.request("pair", row_ids=(1, 2), prescription_kind="regular"))
                w = _World(case.db, staff_and_patient=(case.actor, case.pid))
                lines = old["lines"].copy()
                line = lines[changed - 1]
                lines[changed - 1] = dict(line, usage="１日１回夕食後　服用", timings=["evening"],
                                          direction=dict(line["direction"], code="1011040000000000"))
                current = w.update(old, lines=lines, prep_groups=[], mixes=[], paper_origin=old["paper_origin"])
                assert w.regular(NOW)[0]["positions"] == [1, 2]
                hold = _item("hold", previous=_ref(old, changed), start=NOW)
                saved = w.update(current, medication_changes=[hold])
                for edition in (old, current, saved):
                    assert edition["paper_origin"]["trace"]["row_ids"] == [1, 2]
                for items in (w.regular(NOW), w.read(part="previous-regular", issued_on=NOW)["items"]):
                    item, = items
                    assert item["positions"] == [1, 2]
                    unchanged = item["rows"][kept - 1]
                    assert unchanged["checks"] == [{"timing": "morning", "status": "eligible", "reasons": []}]
                    assert not unchanged["references"]

                # 旧版に対応表がなければ、同じ表示順から原本行を推測しない。
                def untraced(raw):
                    record = json.loads(raw)
                    if record["version"] == old["version"]:
                        record["paper_origin"].pop("trace")
                    return record

                with patch.object(impact, "_audit_record", untraced):
                    held, = w.regular(NOW)
                    assert held["positions"] == [changed]
                    assert held["rows"][kept - 1]["checks"][0]["reasons"] == ["previous_changed"]

    def paper_history(self, kind):
        case = trace.TestPaperTrace()
        self.addCleanup(case.doCleanups)
        case.setUp()
        request = case.request(kind, prescription_kind="regular")
        old = prescriptions.create(case.db, dict(request["values"], issued_on=FIRST), actor=case.actor)
        return case, _Routes(case.db, case.actor, case.pid), old, request

    def timed_copy(self, row_ids):
        case = trace.TestPaperTrace()
        self.addCleanup(case.doCleanups)
        case.setUp()
        screen = _Routes(case.db, case.actor, case.pid)
        request = case.request("repeated_paper", timed=True, row_ids=(1, 2), excluded=(3,), prescription_kind="regular")
        source = case.save(request)
        values = {key: source[key] for key in ("patient_id", "institution", "department", "prescription_kind",
                                                "lines", "prep_groups", "mixes")}
        values.update(issued_on="2027-01-02", copied_from=source["prescription_id"], copy_row_ids=row_ids)
        return case, screen, source, {"values": values, "expected_source_version": source["version"]}

    def coded_copy(self):
        case, screen, source, body = self.timed_copy([1, 2])
        body["values"]["lines"] = [dict(source["lines"][0])]
        body["values"]["copy_row_ids"] = [1]
        first = case.save(body)
        assert first["lines"][0].get("portion_codes")
        assert not first.get("paper_origin")
        return case, screen, first

    def manual_copy_correction(self, case, first):
        manual = {key: value for key, value in first["lines"][0].items() if key != "portion_codes"}
        fields = {"lines": [manual], "prep_groups": [], "mixes": [], "copy_row_ids": [None]}
        edit = {"id": first["prescription_id"], "expected_version": first["version"], "values": fields}
        corrected = case.save(edit)
        assert not corrected["lines"][0].get("portion_codes")
        return corrected

    def test_untraced_copy_manual_row_accepts_a_stop_or_hold_of_the_coded_source_row(self):
        for relation in ("stop", "hold"):
            with self.subTest(relation=relation):
                case, screen, first = self.coded_copy()
                corrected = self.manual_copy_correction(case, first)
                change = _item(relation, previous=_ref(first), start="2027-01-06")
                edit = {"id": corrected["prescription_id"], "expected_version": corrected["version"],
                        "values": {"medication_changes": [change]}}
                shown = screen.preview(edit)
                saved = screen.request("prescription.update", dict(edit, expected_digest=shown["digest"]))["record"]
                assert saved["medication_changes"][0]["previous"] == _ref(first)

    def test_untraced_copy_manual_row_keeps_a_saved_stop_or_hold_editable(self):
        for relation in ("stop", "hold"):
            with self.subTest(relation=relation):
                case, screen, first = self.coded_copy()
                key = first["prescription_id"]
                manual = {key_: value for key_, value in first["lines"][0].items() if key_ != "portion_codes"}
                change = _item(relation, previous=_ref(first), start="2027-01-06")
                fields = {"lines": [manual], "prep_groups": [], "mixes": [], "copy_row_ids": [None],
                          "medication_changes": [change]}
                first_edit = {"id": key, "expected_version": first["version"], "values": fields}
                shown = screen.preview(first_edit)
                corrected = screen.request("prescription.update", dict(first_edit, expected_digest=shown["digest"]))["record"]
                edit = {"id": key, "expected_version": corrected["version"],
                        "values": {"note": "合成再訂正", "medication_changes": [change]}}
                shown = screen.preview(edit)
                saved = screen.request("prescription.update", dict(edit, expected_digest=shown["digest"]))["record"]
                assert saved["medication_changes"][0]["previous"] == _ref(first)

    def test_untraced_copy_rejects_an_older_edition_row_that_is_still_retained(self):
        for relation in ("stop", "hold"):
            with self.subTest(relation=relation):
                case, screen, _, body = self.timed_copy([1, 2])
                body["values"]["instructions"] = [_packing(2)]
                first = case.save(body)
                key = first["prescription_id"]
                noted = case.save({"id": key, "expected_version": first["version"], "values": {"note": "合成訂正"}})
                change = _item(relation, previous=_ref(first, 2))
                fields = {"lines": noted["lines"], "prep_groups": [], "mixes": [], "copy_row_ids": [1, 2],
                          "instructions": noted["instructions"], "medication_changes": [change]}
                edit = {"id": key, "expected_version": noted["version"], "values": fields}
                assert screen.preview(edit, status=400)["fields"] == ["medication_changes.1.previous"]
                assert screen.request("prescription.update", edit, status=400)["fields"] == ["medication_changes.1.previous"]

    def test_untraced_legacy_paper_rejects_an_older_edition_row_that_is_still_retained(self):
        for relation in ("stop", "hold"):
            with self.subTest(relation=relation):
                case = trace.TestPaperTrace()
                self.addCleanup(case.doCleanups)
                case.setUp()
                screen = _Routes(case.db, case.actor, case.pid)
                body = case.request("paper", timed=True, row_ids=(1,), prescription_kind="regular")
                origin = dict(case.write("preview", body)["paper_origin"])
                origin.pop("trace")
                values = dict(body["values"], paper_origin=origin, instructions=[_packing(1)])
                digest = prescriptions.draft(case.db, values)["digest"]
                first = prescriptions.create(case.db, values, actor=case.actor, expected_digest=digest)
                key = first["prescription_id"]
                assert first["lines"][0].get("portion_codes")
                with transaction(case.db):
                    case.db.execute("UPDATE pharmacy_prescription_lines SET dosage=json_remove(dosage,'$.portion_codes') "
                                    "WHERE prescription_id=?", (key,))
                first = prescriptions.prescription(case.db, key)
                assert "portion_codes" not in first["lines"][0]
                assert "trace" not in first["paper_origin"]
                assert any(first["paper_origin"]["lines"][0].get("portion_codes") or ())
                w = _World(case.db, staff_and_patient=(case.actor, case.pid))
                noted = w.update(first, note="合成訂正")
                assert noted["version"] == 2 and "portion_codes" not in noted["lines"][0]
                change = _item(relation, previous=_ref(first), start=NOW)
                edit = {"id": key, "expected_version": noted["version"], "values": {"medication_changes": [change]}}

                def legacy(raw):
                    record = json.loads(raw)
                    if record.get("prescription_id") == key and record.get("version") == first["version"]:
                        for line in record.get("lines", ()):
                            line.pop("portion_codes", None)
                    return record

                with patch.object(impact, "_audit_record", legacy):
                    assert screen.preview(edit, status=400)["fields"] == ["medication_changes.1.previous"]
                    assert screen.request("prescription.update", edit, status=400)["fields"] == [
                        "medication_changes.1.previous"]

    def test_untraced_legacy_paper_releases_a_row_whose_known_paper_codes_changed(self):
        for with_instructions, later, relation in product((False, True), (False, True), ("stop", "hold")):
            with self.subTest(with_instructions=with_instructions, later=later, relation=relation):
                case = trace.TestPaperTrace()
                self.addCleanup(case.doCleanups)
                case.setUp()
                screen = _Routes(case.db, case.actor, case.pid)
                body = case.request("paper", timed=True, row_ids=(1,), prescription_kind="regular")
                origin = dict(case.write("preview", body)["paper_origin"])
                origin.pop("trace")
                values = dict(body["values"], paper_origin=origin)
                if with_instructions:
                    values["instructions"] = [_packing(1)]
                digest = prescriptions.draft(case.db, values)["digest"]
                first = prescriptions.create(case.db, values, actor=case.actor, expected_digest=digest)
                key = first["prescription_id"]
                with transaction(case.db):
                    case.db.execute("UPDATE pharmacy_prescription_lines SET dosage=json_remove(dosage,'$.portion_codes') "
                                    "WHERE prescription_id=?", (key,))
                corrected = json.loads(json.dumps(first["paper_origin"]))
                codes = corrected["lines"][0]["portion_codes"]
                corrected["lines"][0]["portion_codes"] = list(reversed(codes))
                assert corrected["lines"][0]["portion_codes"] != codes
                fields = {"paper_origin": corrected}
                version = 1

                def legacy(raw):
                    record = json.loads(raw)
                    if record.get("prescription_id") == key and record.get("version") == 1:
                        for line in record.get("lines", ()):
                            line.pop("portion_codes", None)
                    return record

                with patch.object(impact, "_audit_record", legacy):
                    if later:
                        edit = {"id": key, "expected_version": version, "values": fields}
                        shown = screen.preview(edit)
                        noted = screen.request("prescription.update",
                                               dict(edit, expected_digest=shown["digest"]))["record"]
                        assert not noted["lines"][0].get("portion_codes")
                        version, fields = noted["version"], {}
                    change = _item(relation, previous=_ref(first), start=NOW)
                    edit = {"id": key, "expected_version": version,
                            "values": dict(fields, medication_changes=[change])}
                    shown = screen.preview(edit)
                    saved = screen.request("prescription.update", dict(edit, expected_digest=shown["digest"]))[
                        "record"]
                assert saved["medication_changes"][0]["previous"] == _ref(first)
                assert not saved["lines"][0].get("portion_codes")
                assert saved["paper_origin"]["lines"][0]["portion_codes"] == list(reversed(codes))

    def test_untraced_legacy_paper_ignores_codes_when_either_side_is_ambiguous(self):
        for with_instructions, relation in product((False, True), ("stop", "hold")):
            with self.subTest(with_instructions=with_instructions, relation=relation):
                case = trace.TestPaperTrace()
                self.addCleanup(case.doCleanups)
                case.setUp()
                screen = _Routes(case.db, case.actor, case.pid)
                body = case.request("paper", timed=True, row_ids=(1,), prescription_kind="regular")
                origin = dict(case.write("preview", body)["paper_origin"])
                origin.pop("trace")
                line = dict(body["values"]["lines"][0], started_on=FIRST)
                lines = [line, dict(line, rp_no=2, started_on=MIDDLE)]
                values = dict(body["values"], lines=lines, paper_origin=origin)
                if with_instructions:
                    values["instructions"] = [_packing(1)]
                digest = prescriptions.draft(case.db, values)["digest"]
                first = prescriptions.create(case.db, values, actor=case.actor, expected_digest=digest)
                key = first["prescription_id"]
                assert len(first["lines"]) == 2
                assert all(not row.get("portion_codes") for row in first["lines"])
                w = _World(case.db, staff_and_patient=(case.actor, case.pid))
                noted = w.update(first, note="合成訂正")
                assert noted["version"] == 2
                with transaction(case.db):
                    case.db.execute("DELETE FROM pharmacy_prescription_lines WHERE prescription_id=? AND position=2", (key,))
                before = prescriptions.prescription(case.db, key)
                assert len(before["lines"]) == 1 and not before["lines"][0].get("portion_codes")
                assert "trace" not in before["paper_origin"]
                assert any(before["paper_origin"]["lines"][0].get("portion_codes") or ())
                change = _item(relation, previous=_ref(first), start=NOW)
                edit = {"id": key, "expected_version": noted["version"], "values": {"medication_changes": [change]}}

                assert screen.preview(edit, status=400)["fields"] == ["medication_changes.1.previous"]
                assert screen.request("prescription.update", edit, status=400)["fields"] == [
                    "medication_changes.1.previous"]

    def test_untraced_paper_adding_codes_to_the_paper_only_keeps_the_current_row(self):
        for relation in ("stop", "hold"):
            with self.subTest(relation=relation):
                case = trace.TestPaperTrace()
                self.addCleanup(case.doCleanups)
                case.setUp()
                screen = _Routes(case.db, case.actor, case.pid)
                body = case.request("paper", timed=True, prescription_kind="regular")
                origin = case.write("preview", body)["paper_origin"]
                origin.pop("trace")
                codes = origin["lines"][0].pop("portion_codes")
                values = dict(body["values"], paper_origin=origin)
                first = prescriptions.create(case.db, values, actor=case.actor,
                                             expected_digest=prescriptions.draft(case.db, values)["digest"])
                assert not first["lines"][0].get("portion_codes")
                assert not first["paper_origin"]["lines"][0].get("portion_codes")
                origin["lines"][0]["portion_codes"] = codes
                change = _item(relation, previous=_ref(first), start=NOW)
                edit = {"id": first["prescription_id"], "expected_version": 1,
                        "values": {"paper_origin": origin, "medication_changes": [change]}}
                assert screen.preview(edit, status=400)["fields"] == ["medication_changes.1.previous"]
                assert screen.request("prescription.update", edit, status=400)["fields"] == [
                    "medication_changes.1.previous"]

    def test_untraced_legacy_paper_does_not_reuse_an_exactly_matched_current_row(self):
        for relation, delete_coded in product(("stop", "hold"), (True, False)):
            with self.subTest(relation=relation, delete_coded=delete_coded):
                case = trace.TestPaperTrace()
                self.addCleanup(case.doCleanups)
                case.setUp()
                screen = _Routes(case.db, case.actor, case.pid)
                body = case.request("paper", timed=True, row_ids=(1,), prescription_kind="regular")
                origin = dict(case.write("preview", body)["paper_origin"])
                origin.pop("trace")
                line = dict(body["values"]["lines"][0], started_on=FIRST)
                values = dict(body["values"], lines=[line, dict(line, rp_no=2)], paper_origin=origin)
                digest = prescriptions.draft(case.db, values)["digest"]
                first = prescriptions.create(case.db, values, actor=case.actor, expected_digest=digest)
                key = first["prescription_id"]
                assert len(first["lines"]) == 2
                assert all(not row.get("portion_codes") for row in first["lines"])
                codes = first["paper_origin"]["lines"][0]["portion_codes"]

                def coded_dosage(position, portion_codes):
                    row = case.db.execute("SELECT dosage FROM pharmacy_prescription_lines "
                                          "WHERE prescription_id=? AND position=?", (key, position)).fetchone()
                    dosage = json.loads(row["dosage"])
                    dosage["portion_codes"] = portion_codes
                    return json.dumps(dosage, ensure_ascii=False, separators=(",", ":"))

                with transaction(case.db):
                    case.db.execute("UPDATE pharmacy_prescription_lines SET dosage=? "
                                    "WHERE prescription_id=? AND position=1",
                                    (coded_dosage(1, codes), key))
                w = _World(case.db, staff_and_patient=(case.actor, case.pid))
                noted = w.update(first, note="合成訂正")
                assert noted["version"] == 2
                with transaction(case.db):
                    case.db.execute("UPDATE pharmacy_prescription_lines SET position=60 "
                                    "WHERE prescription_id=? AND position=1", (key,))
                    case.db.execute("UPDATE pharmacy_prescription_lines SET position=1,rp_no=1 "
                                    "WHERE prescription_id=? AND position=2", (key,))
                    case.db.execute("UPDATE pharmacy_prescription_lines SET position=2,rp_no=2,dosage=? "
                                    "WHERE prescription_id=? AND position=60",
                                    (coded_dosage(60, list(reversed(codes))), key))
                    if delete_coded:
                        case.db.execute("DELETE FROM pharmacy_prescription_lines WHERE prescription_id=? AND position=2",
                                        (key,))
                current = prescriptions.prescription(case.db, key)
                assert not current["lines"][0].get("portion_codes")
                if delete_coded:
                    assert len(current["lines"]) == 1
                else:
                    assert current["lines"][1].get("portion_codes") == list(reversed(codes))
                removed = _item(relation, previous=_ref(first, 1), start=NOW)
                retained = _item(relation, previous=_ref(first, 2), start=NOW)
                base = {"id": key, "expected_version": noted["version"]}
                removed_edit = dict(base, values={"medication_changes": [removed]})
                retained_edit = dict(base, values={"medication_changes": [retained]})

                def legacy(raw):
                    record = json.loads(raw)
                    if record.get("prescription_id") == key and record.get("version") == first["version"]:
                        record["lines"][0]["portion_codes"] = codes
                    return record

                with patch.object(impact, "_audit_record", legacy):
                    shown = screen.preview(removed_edit)
                    assert screen.preview(retained_edit, status=400)["fields"] == ["medication_changes.1.previous"]
                    assert screen.request("prescription.update", retained_edit, status=400)["fields"] == [
                        "medication_changes.1.previous"]
                    saved = screen.request("prescription.update", dict(removed_edit, expected_digest=shown["digest"]))[
                        "record"]
                    assert saved["medication_changes"][0]["previous"] == _ref(first, 1)
                    assert not saved["lines"][0].get("portion_codes")
                    again = {"id": key, "expected_version": saved["version"]}
                    with self.subTest(target="retained"):
                        wrong = dict(again, values={"medication_changes": [retained],
                                                   "medication_withdrawals": [{"number": 1, "reason": "correction"}]})
                        assert screen.preview(wrong, status=400)["fields"] == ["medication_changes.1.previous"]
                        assert screen.request("prescription.update", wrong, status=400)["fields"] == [
                            "medication_changes.1.previous"]
                    with self.subTest(target="removed"):
                        resend = dict(again, values={"note": "合成再訂正",
                                                     "medication_changes": saved["medication_changes"]})
                        shown = screen.preview(resend)
                        updated = screen.request("prescription.update", dict(resend, expected_digest=shown["digest"]))
                        assert updated["record"]["medication_changes"] == saved["medication_changes"]

    def test_corrections_follow_each_timed_copy_link_and_never_reconnect_manual_rows(self):
        case, screen, source, body = self.timed_copy([1, 2])
        current = case.save(body)
        key = current["prescription_id"]
        first, second = current["lines"]

        def correct(before, lines, ids, expected):
            edit = {"id": key, "expected_version": before["version"],
                    "values": {"lines": lines, "prep_groups": [], "mixes": [], "copy_row_ids": ids}}
            shown = screen.preview(dict(edit, regular_references={}))
            matches = shown.pop("regular_references")["matches"]
            assert "copy_row_ids" not in shown and shown == screen.preview(edit)
            saved = case.save(edit, expected_digest=shown["digest"])
            assert "copy_row_ids" not in saved
            assert screen.read(current=key, current_version=saved["version"])["matches"] == matches
            for match, pos in zip(matches, expected, strict=True):
                if pos is None:
                    assert match["source"] is None and match["reasons"] == ["unlinked_copy_row"]
                else:
                    assert match["source"] == {**_ref(source, pos), "stored_position": pos}
            return saved

        current = correct(current, [first], [1], [1])
        current = correct(current, [first, second], [1, None], [1, None])
        swapped = [dict(second, rp_no=1), dict(first, rp_no=2)]
        current = correct(current, swapped, [2, 1], [None, 1])
        current = correct(current, [first, second], [2, 1], [1, None])
        edited = case.save({"id": key, "expected_version": current["version"], "values": {"note": "合成訂正"}})
        assert impact._saved_prescription(case.db, edited, current["version"]) == current
        matches = screen.read(current=key, current_version=edited["version"])["matches"]
        assert matches[0]["source"]["position"] == 1 and matches[1]["reasons"] == ["unlinked_copy_row"]

    def test_explicit_manual_correction_wins_even_if_the_lines_did_not_change(self):
        case, screen, source, body = self.timed_copy([1, 2])
        current = case.save(body)
        key = current["prescription_id"]
        fields = {"lines": current["lines"], "copy_row_ids": [1, None], "prep_groups": [], "mixes": []}
        edit = {"id": key, "expected_version": current["version"], "values": fields}
        shown = screen.preview(dict(edit, regular_references={}))
        copied, manual = shown["regular_references"]["matches"]
        assert copied["source"] == {**_ref(source), "stored_position": 1}
        assert manual == {"position": 2, "source": None, "reasons": ["unlinked_copy_row"]}
        saved = case.save(edit, expected_digest=shown["digest"])
        assert screen.read(current=key, current_version=saved["version"])["matches"] == [copied, manual]

    def test_timed_regular_copy_requires_the_links_of_every_correction(self):
        for days in (14, 7):
            with self.subTest(days=days):
                case, screen, source, body = self.timed_copy([1, 2])
                day = body["values"]["issued_on"]
                item, = review.read(case.db, case.pid, {"part": "previous-regular", "on": day})["items"]
                body["expected_previous_key"] = item["source_key"]
                body["values"]["regular_copy"] = {"on": day, "through": day, "revision": item["revision"],
                                                   "positions": [1, 2]}
                current = case.save(body)
                key = current["prescription_id"]
                first, second = current["lines"]
                assert second["days"] == 14 and first["portion_codes"] and not second.get("portion_codes")
                values = {"lines": [first, dict(second, days=days)], "prep_groups": [], "mixes": [],
                          "copy_row_ids": [1, None]}
                edit = {"id": key, "expected_version": 1, "values": values}
                shown = screen.preview(dict(edit, regular_references={}))
                saved = case.save(edit, expected_digest=shown["digest"])
                matches = screen.read(current=key, current_version=saved["version"])["matches"]
                assert matches == shown["regular_references"]["matches"]
                assert matches[0]["source"] == {**_ref(source), "stored_position": 1}
                assert matches[1] == {"position": 2, "source": None, "reasons": ["unlinked_copy_row"]}

                # 旧版は作成時の regular_copy だけを記録し、訂正時の copy_row_ids を保存していない。
                def legacy(raw):
                    record = json.loads(raw)
                    if record["version"] == 2:
                        assert record.pop("copy_row_ids") == [1, None]
                    return record

                with patch.object(impact, "_audit_record", legacy):
                    held = screen.read(current=key, current_version=2)["matches"]
                    assert all(m["source"] is None and m["reasons"] == ["unlinked_copy_row"] for m in held)
                    later = dict(edit, expected_version=2, values=dict(values, copy_row_ids=[1, 2]))
                    check = screen.preview(dict(later, regular_references={}))
                    assert check["regular_references"]["matches"] == held
                    revised = case.save(later, expected_digest=check["digest"])
                    assert screen.read(current=key, current_version=revised["version"])["matches"] == held

    def test_timed_copy_keeps_verified_rows_across_duration_and_metadata_changes(self):
        case, screen, source, body = self.timed_copy([1, 2])
        current = case.save(body)
        key = current["prescription_id"]
        lines = [dict(line, started_on=current["issued_on"], days=7) for line in current["lines"]]
        values = {"lines": lines, "copy_row_ids": [1, 2], "prep_groups": [], "mixes": []}
        edit = {"id": key, "expected_version": 1, "values": values}
        shown = screen.preview(dict(edit, regular_references={}))
        expected = [{"position": i, "source": {**_ref(source, i), "stored_position": i}, "reasons": []} for i in (1, 2)]
        assert shown["regular_references"]["matches"] == expected
        saved = case.save(edit, expected_digest=shown["digest"])
        noted = prescriptions.update(case.db, key, {"note": "合成訂正"}, actor=case.actor, expected_version=saved["version"])
        confirmed = prescriptions.confirm_periods(case.db, key, actor=case.actor, expected_version=noted["version"],
                                                  registry=kit.REGISTRY)
        voided = prescriptions.void(case.db, key, "entry_error", "", actor=case.actor, expected_version=confirmed["version"])
        restored = prescriptions.restore(case.db, key, "合成再有効化", actor=case.actor, expected_version=voided["version"])
        assert screen.read(current=key, current_version=restored["version"])["matches"] == expected

    def test_stop_on_the_copied_edition_survives_a_duration_correction_until_withdrawn(self):
        case, screen, source, body = self.timed_copy([1, 2])
        day, later = body["values"]["issued_on"], "2027-01-15"

        def copy(rx, item, issued, positions, *, legacy=False):
            request = {"on": issued, "through": issued, "revision": item["revision"], "positions": positions}
            if not legacy:
                request["issued_on"] = issued
            values = dict(body["values"], issued_on=issued, copied_from=rx["prescription_id"], regular_copy=request,
                          lines=[rx["lines"][pos - 1] for pos in positions], copy_row_ids=positions)
            return {"values": values, "expected_source_version": rx["version"], "expected_previous_key": item["source_key"]}

        item, = screen.read(issued_on=day)["items"]
        current = case.save(copy(source, item, day, [1, 2]))
        key = current["prescription_id"]
        first, second = current["lines"]
        assert first["portion_codes"] and second["days"] == 14
        fields = {"lines": [first, dict(second, days=7)], "prep_groups": [], "mixes": [], "copy_row_ids": [1, 2]}
        edit = {"id": key, "expected_version": 1, "values": fields}
        normal = screen.preview(dict(edit, regular_references={}))["regular_references"]["matches"]
        assert [m["source"]["position"] for m in normal] == [1, 2]
        fields["medication_changes"] = [_item("stop", previous=_ref(current, 2), start=day)]
        shown = screen.preview(dict(edit, regular_references={}))
        held = [normal[0], {"position": 2, "source": None, "reasons": ["previous_changed"]}]
        assert shown["regular_references"]["matches"] == held
        revised = screen.request("prescription.update", dict(edit, expected_digest=shown["digest"]))["record"]
        assert screen.read(current=key, current_version=2)["matches"] == held
        params = {"part": "medication-changes", "id": key, "version": 2, "on": day}
        event, = review.read(case.db, case.pid, params)["events"]
        assert not event["issues"] and event["before"]["version"] == 1
        assert all(event["timings"][slot] == {"state": "active", "applies": "none"} for slot in ("morning", "evening"))
        for legacy in (False, True):
            item, = (screen.read(on=later) if legacy else screen.read(issued_on=later))["items"]
            assert item["positions"] == [1] and not item["rows"][0]["references"]
            assert item["rows"][1]["references"] == [{"prescription_id": key, "version": 2, "number": 1}]
            assert item["rows"][1]["checks"] == [{"timing": slot, "status": "review", "reasons": ["previous_changed"]}
                                                  for slot in ("morning", "evening")]
            valid = screen.preview(copy(revised, item, later, [1], legacy=legacy))
            both = copy(revised, item, later, [1, 2], legacy=legacy)
            assert screen.preview(both, status=400)["fields"] == ["regular_copy.positions"]
            with self.assertRaises(InvalidFields) as rejected:
                case.save(both, expected_digest=valid["digest"])
            assert rejected.exception.fields == ["regular_copy.positions"]

        withdraw = {"medication_changes": [], "medication_withdrawals": [{"number": 1, "reason": "withdrawn"}]}
        clear = {"id": key, "expected_version": 2, "values": withdraw}
        shown = screen.preview(dict(clear, regular_references={}))
        assert shown["regular_references"]["matches"] == normal
        restored = screen.request("prescription.update", dict(clear, expected_digest=shown["digest"]))["record"]
        assert screen.read(current=key, current_version=3)["matches"] == normal
        item, = screen.read(issued_on=later)["items"]
        assert item["positions"] == [1, 2]
        assert case.save(copy(restored, item, later, [1, 2]))["copied_from"] == key

    def test_history_copy_keeps_the_checked_row_ids_of_timed_and_manual_lines(self):
        case, screen, saved, body = self.timed_copy([1, None])
        body["regular_references"] = {}
        preview = screen.preview(body)
        copied, manual = preview["regular_references"]["matches"]
        assert copied["source"] == {**_ref(saved), "stored_position": 1}
        assert manual["source"] is None and manual["reasons"] == ["unlinked_copy_row"]
        both = dict(body, values=dict(body["values"], copy_row_ids=[1, 2]))
        assert screen.preview(both)["regular_references"]["matches"][1]["source"]["position"] == 2
        body.pop("regular_references")
        current = case.save(body, expected_digest=preview["digest"])
        key = current["prescription_id"]
        assert "copy_row_ids" not in current
        assert screen.read(current=key, current_version=1)["matches"] == [copied, manual]
        # 旧版の作成記録は公開した処方と同じで、時点のない2行目が手入力かを復元できない。
        with patch.object(impact, "_audit_record", return_value=current):
            legacy = screen.read(current=key, current_version=1)["matches"]
            assert all(not row["source"] and row["reasons"] == ["unlinked_copy_row"] for row in legacy)
        edit = {"id": key, "expected_version": 1, "values": {"note": "合成訂正"}}
        checked = screen.preview(dict(edit, regular_references={}))
        assert checked["regular_references"]["matches"] == [copied, manual]
        corrected = case.save(edit, expected_digest=checked["digest"])
        assert screen.read(current=key, current_version=corrected["version"])["matches"] == [copied, manual]

    def test_preview_requires_the_same_scan_and_keeps_the_read_available(self):
        case, screen, old, request = self.paper_history("paper")
        ordinary = screen.preview(request)
        shown = screen.preview(dict(request, regular_references={}))
        match, = shown.pop("regular_references")["matches"]
        assert match["source"] == {**_ref(old), "stored_position": 1}
        assert shown == ordinary
        other = kit.patient(case.db, case.actor)["patient_id"]
        wrong = dict(request, values=dict(request["values"], patient_id=other), regular_references={})
        assert screen.preview(wrong, status=400)["error"] == "scan_expired"
        saved = case.save(request, expected_digest=ordinary["digest"])
        assert saved["entry_method"] == "read"
        edit = {"id": saved["prescription_id"], "expected_version": saved["version"], "values": {"note": "合成訂正"}}
        correction = screen.preview(dict(edit, regular_references={}))
        assert correction.pop("regular_references")["current_version"] == saved["version"]
        assert correction == screen.preview(edit)
        assert correction["three_layer"]["layers"]["registered"]["header"]["version"] is None

    def test_paper_qr_references_registered_lines_and_holds_unverified_fill(self):
        for paper in ("paper", "divided", "refill"):
            with self.subTest(paper=paper):
                case, screen, original, request = self.paper_history(paper)
                shown = screen.preview(dict(request, regular_references={}))
                current = case.save(request, expected_digest=shown["digest"])
                assert current["entry_method"] == "read"
                match, = screen.read(current=current["prescription_id"], current_version=current["version"])["matches"]
                assert shown["regular_references"]["matches"] == [match]
                if paper == "paper":
                    assert match["source"] == {**_ref(original), "stored_position": 1}
                else:
                    assert not match["source"] and match["reasons"] == ["fill_review"]

    def test_paper_correction_and_resubmission_use_the_basis_that_will_be_saved(self):
        case, screen, old, request = self.paper_history("paper")
        current = case.save(request)
        key = current["prescription_id"]
        original = current["paper_origin"]
        amended = dict(original, expires_on=NOW)
        for fields, corrected in (({"paper_origin": dict(original, basis="corrected")}, False),
                                  ({"paper_origin": amended}, True), ({"paper_origin": amended}, True),
                                  ({"note": "合成訂正"}, True)):
            edit = {"id": key, "expected_version": current["version"], "values": fields}
            shown = screen.preview(dict(edit, regular_references={}))
            match, = shown.pop("regular_references")["matches"]
            assert shown == screen.preview(edit)
            current = case.save(edit, expected_digest=shown["digest"])
            assert screen.read(current=key, current_version=current["version"])["matches"] == [match]
            if corrected:
                assert current["paper_origin"]["basis"] == "corrected"
                assert match == {"position": 1, "source": None, "reasons": ["fill_review"]}
            else:
                assert current["paper_origin"] == original
                assert match["source"] == {**_ref(old), "stored_position": 1}
        assert len(history_for_prescription(case.db, key)) == 2

    def _paper_copy(self, request, source, item, **window):
        terms = {"on": NOW, "through": NOW, **window, "revision": item["revision"], "positions": [1]}
        values = dict(request["values"], issued_on=NOW, lines=source["lines"], prep_groups=[], mixes=[],
                      copied_from=source["prescription_id"], regular_copy=terms)
        return {"values": values, "expected_source_version": item["version"], "expected_previous_key": item["source_key"]}

    def _reject_paper_copy(self, case, screen, body, approved):
        assert screen.preview(body, status=400)["fields"] == ["regular_copy.positions"]
        with self.assertRaises(InvalidFields) as caught:
            case.save(body, expected_digest=approved)
        assert caught.exception.fields == ["regular_copy.positions"]

    def test_previous_regular_rechecks_paper_instructions_before_preview_and_save(self):
        for kind, legacy in product(("paper", "divided", "refill"), (False, True)):
            with self.subTest(kind=kind, legacy=legacy):
                case, screen, _, request = self.paper_history(kind)
                approved = screen.preview(request)["digest"]
                saved = case.save(request, expected_digest=approved)
                key = saved["prescription_id"]
                params = {"on": NOW} if legacy else {"issued_on": NOW}

                if kind == "paper":
                    normal, = screen.read(**params)["items"]
                    assert normal["positions"] == [1] and not normal["fill_basis"]["review"]
                    assert normal.get("issues") == (None if legacy else [])
                    approved = screen.preview(self._paper_copy(request, saved, normal, **params))["digest"]
                    amended = dict(saved["paper_origin"], expires_on=NOW)
                    saved = case.save({"id": key, "expected_version": 1, "values": {"paper_origin": amended}})
                    assert saved["paper_origin"]["basis"] == "corrected"
                item, = screen.read(**params)["items"]
                assert item["fill_basis"]["review"] and not item["positions"]
                assert item["issues"] == [{"reason": "fill_review", "issued_on": saved["issued_on"],
                                           "prescription_id": key, "version": saved["version"]}]
                assert item["review_count"] == 1 and item["rows"][0]["status"] == "review"
                assert all(check["reasons"] == ["fill_review"] for check in item["rows"][0]["checks"])
                self._reject_paper_copy(case, screen, self._paper_copy(request, saved, item, **params), approved)
                assert case.db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == 2

    def test_regular_copy_checks_the_saved_basis_even_when_do_needs_no_choice(self):
        case, screen, _, request = self.paper_history("paper")
        # 読取セッションを使わずに原指示を入力した初版も、定期照合では原本確認を要する。
        paper = case.write("preview", request)["paper_origin"]
        paper.pop("trace")
        saved = case.save({"values": dict(request["values"], paper_origin=paper)})
        assert saved["paper_origin"]["basis"] == "corrected"
        for params in ({"issued_on": NOW}, {"on": NOW}):
            item, = screen.read(**params)["items"]
            assert not item["fill_basis"]["review"] and not item["positions"]
            assert item["issues"] == [{"reason": "fill_review", "issued_on": saved["issued_on"],
                                       "prescription_id": saved["prescription_id"], "version": 1}]

    def test_legacy_first_day_checks_every_fill_without_reselecting_the_last_paper(self):
        for order in (("refill", "paper"), ("paper", "refill"), ("divided", "refill", "paper"), ("paper",)):
            with self.subTest(order=order):
                case, screen, old, request = self.paper_history(order[0])
                day = request["values"]["issued_on"]
                approved = screen.preview(request)["digest"]
                papers = [case.save(request, expected_digest=approved)]
                for kind in order[1:]:
                    request = case.request(kind, prescription_kind="regular")
                    papers.append(case.save(request, **separate_decision(screen.preview(request))))
                last = papers[-1]
                pending = [rx for kind, rx in zip(order, papers, strict=True) if kind != "paper"]

                def source(on, through, expected, checks):
                    item, = screen.read(on=on, through=through)["items"]
                    assert item["prescription_id"] == expected["prescription_id"]
                    assert item["positions"] == ([] if checks else [1])
                    self.assertCountEqual(item.get("issues", []), [
                        {"reason": "fill_review", "issued_on": day, "prescription_id": rx["prescription_id"],
                         "version": rx["version"]} for rx in checks])
                    return item

                source(MIDDLE, "2026-12-16", old, [])
                source(MIDDLE, day, old, pending)
                source(day, day, last, pending)
                source("2026-12-18", NOW, last, [] if order[-1] == "paper" else [last])
                item = source(day, NOW, last, pending)
                body = self._paper_copy(request, last, item, on=day)
                if not pending:
                    assert case.save(body)["copied_from"] == last["prescription_id"]
                    continue
                assert item["fill_basis"]["review"] and item["review_count"] == 1
                assert all(check["reasons"] == ["fill_review"] for check in item["rows"][0]["checks"])
                self._reject_paper_copy(case, screen, body, approved)
                assert case.db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == 1 + len(order)

    def test_correcting_a_first_day_peer_invalidates_the_legacy_copy_and_holds_the_issued_reference(self):
        case, screen, _, request = self.paper_history("paper")
        day = request["values"]["issued_on"]
        first = case.save(request)
        # 先に登録した通常紙の14日分で、最後に登録した7日分の候補を置き換えない。
        manual = {"values": dict(request["values"], lines=[dict(first["lines"][0], days=7)])}
        last = case.save(manual, **separate_decision(screen.preview(manual)))
        item, = screen.read(on=day, through=NOW)["items"]
        assert item["positions"] == [1] and item["prescription_id"] == last["prescription_id"]
        assert item["rows"][0]["line"]["days"] == 7
        body = self._paper_copy(manual, last, item, on=day)
        approved = screen.preview(body)["digest"]
        corrected = case.save({"id": first["prescription_id"], "expected_version": first["version"],
                               "values": {"paper_origin": dict(first["paper_origin"], expires_on=NOW)}})
        issue = {"reason": "fill_review", "issued_on": day, "prescription_id": first["prescription_id"],
                 "version": corrected["version"]}
        held, = screen.read(on=day, through=NOW)["items"]
        assert held["revision"] != item["revision"] and held["positions"] == [] and held["issues"] == [issue]
        with self.assertRaises(Conflict):
            case.save(body, expected_digest=approved)
        self._reject_paper_copy(case, screen, self._paper_copy(manual, last, held, on=day), approved)
        issued, = screen.read(issued_on=MIDDLE, regular_window=f"{day},{NOW}")["items"]
        assert issued["positions"] == [] and issue in issued["issues"]
        check = {"values": dict(request["values"], issued_on=MIDDLE), "regular_references": {"on": day, "through": NOW}}
        match, = screen.preview(check)["regular_references"]["matches"]
        assert match["source"] is None and "fill_review" in match["reasons"]

    def test_window_checks_the_fill_of_each_renewal_before_copying(self):
        for kind, legacy in product(("divided", "refill", "paper"), (False, True)):
            with self.subTest(kind=kind, legacy=legacy):
                case, screen, old, request = self.paper_history(kind)
                day = request["values"]["issued_on"]
                params = {"on": MIDDLE} if legacy else {"on": MIDDLE, "issued_on": MIDDLE}

                def source(through):
                    item, = screen.read(**params, through=through)["items"]
                    return item

                initial = source(day)
                copy = {**params, "through": day, "revision": initial["revision"], "positions": [1]}
                values = dict(request["values"], issued_on=MIDDLE, lines=[dict(old["lines"][0], started_on=day)],
                              prep_groups=[], mixes=[], copied_from=old["prescription_id"], regular_copy=copy)
                body = {"values": values, "expected_source_version": old["version"],
                        "expected_previous_key": initial["source_key"]}
                approved = screen.preview(body)["digest"]
                current = case.save(request)
                assert source("2026-12-16")["positions"] == [1]
                renewed = source(day)
                assert initial["revision"] != renewed["revision"]
                with self.assertRaises(Conflict):
                    case.save(body, expected_digest=approved)
                copy["revision"] = renewed["revision"]
                if kind == "paper":
                    assert renewed["positions"] == [1]
                    assert renewed.get("issues") == (None if legacy else [])
                    assert case.save(body)["copied_from"] == old["prescription_id"]
                    continue
                issue = {"reason": "fill_review", "issued_on": day,
                         "prescription_id": current["prescription_id"], "version": current["version"]}
                assert renewed["positions"] == [] and renewed["issues"] == [issue]
                assert source("2026-12-18")["issues"] == [issue]
                self._reject_paper_copy(case, screen, body, approved)
                manual = dict(request["values"], issued_on=MIDDLE)
                refs = screen.preview({"values": manual, "regular_references": {"through": day}})["regular_references"]
                assert refs["matches"] == [{"position": 1, "source": None, "reasons": ["fill_review"]}]
                prescriptions.void(case.db, current["prescription_id"], "entry_error", "",
                                   expected_version=current["version"], actor=case.actor)
                assert source(day)["positions"] == [1]


class TestRegularHistory(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.db = kit.connect(Path(folder) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))

    def choices(self, day=NOW, **params):
        return self.w.read(part="previous-regular", issued_on=day, **params)

    def source(self, day=NOW, **params):
        item, = self.choices(day, **params)["items"]
        return item

    def copy(self, item, lines, positions, **params):
        request = _copy(self.w, item, NOW, lines, positions=positions)
        request["values"]["regular_copy"].update({"issued_on": NOW, **params})
        return request

    def matches(self, current, **params):
        return self.w.read(part="previous-regular", current=current["prescription_id"],
                           current_version=current["version"], **params)["matches"]

    def preview_and_save(self, screen, body):
        shown = screen.preview(dict(body, regular_references={}))
        refs = shown.pop("regular_references")
        approved = self.w.request(**body)
        assert approved["expected_digest"] == shown["digest"]
        operation = "prescription.update" if "id" in body else "prescription.create"
        saved = screen.request(operation, approved)["record"]
        edition = {"current": saved["prescription_id"], "current_version": saved["version"]}
        assert screen.read(**edition) == {**refs, **edition}
        return saved, refs

    def test_five_query_fields_preserve_used_rows_range_and_checked_edition(self):
        w = self.w
        old = w.create(FIRST, [_drug("A"), _drug("B", 2)])
        temp = w.create(MIDDLE, [_drug("C")], kind="temporary")
        screen = _Routes(self.db, w.actor, w.pid)
        used = f"{temp['prescription_id']},{old['prescription_id']}:1:1"
        on, through = "2026-12-26", "2026-12-29"
        window = f"{on},{through}"
        result = screen.read(issued_on=NOW, used=used, regular_window=window)
        assert result == self.choices(on=on, through=through, used=used)
        source, = result["items"]
        assert source["positions"] == [2] and source["used_positions"] == [1]
        request = self.copy(source, [_drug("B", started_on=on), _drug("A", 2)], [2, None],
                            on=on, through=through, used=used)
        shown = screen.preview(dict(request, regular_references={}))
        refs = shown.pop("regular_references")
        assert shown == screen.preview(request)
        copied, manual = refs["matches"]
        assert copied["source"] == {**_ref(old, 2), "stored_position": 2}
        assert manual["source"] is None and manual["reasons"] == ["unlinked_copy_row"]
        for override in ({"used": ""}, {"on": NOW}, {"through": on}):
            assert screen.preview(dict(request, regular_references=override), status=400)["fields"] == ["regular_references"]
        save = w.request(**request)
        assert save["expected_digest"] == shown["digest"]
        current = screen.request("prescription.create", save)["record"]
        assert current["copy_origin"] == {"kind": "previous_do", "source_version": old["version"]}
        key = current["prescription_id"]
        stored = screen.read(current=key, current_version=current["version"], regular_window=window)
        assert stored == dict(refs, current=key, current_version=current["version"])
        assert screen.read(current=key, current_version=2, regular_window=window, status=409)["error"] == "version_conflict"
        update = {"id": key, "expected_version": current["version"], "values": {"issued_on": "2026-12-26"}}
        corrected = screen.preview(dict(update, regular_references={}))
        assert corrected["regular_references"] == stored
        screen.preview(dict(update, expected_version=2, regular_references={}), status=409)

    def test_e01_to_e06_resident_staff_see_the_same_regular_rows_and_timing_boundaries(self):
        from test_pharmacy_medication_changes import _timeline

        self.enterContext(patch("mcs_util.load_config", return_value={}))
        clerk = kit.staff(self.db, self.w.actor)["staff_id"]
        screens = [_Routes(self.db, staff, self.w.pid) for staff in (clerk, self.w.actor)]
        for case, day, positions in (("E01", "04", [1]), ("E02", "04", [1]), ("E03", "09", [1, 3]),
                                     ("E04", "09", [1, 3]), ("E05", "09", [3]), ("E06", "04", [2])):
            with self.subTest(case=case):
                self.w.pid = kit.patient(self.db, self.w.actor)["patient_id"]
                rx = _timeline(self.w, case)
                for screen in screens:
                    screen.patient = self.w.pid
                    source, = screen.read(on="2027-01-" + day)["items"]
                    assert source["prescription_id"] == rx["prescription_id"]
                    assert source["positions"] == positions
                    if case == "E06":
                        assert screen.read(on="2027-01-06")["items"][0]["positions"] == [1, 2]
                    if case in ("E03", "E04", "E05"):
                        for date, applies in (("06", "both" if case == "E03" else "after"),
                                              ("09", "review" if case == "E05" else "before")):
                            event, = screen.read(part="medication-changes", id=rx["prescription_id"],
                                                 version=rx["version"], on="2027-01-" + date)["events"]
                            assert event["timings"]["morning"]["applies"] == applies
                            assert event["timings"]["evening"]["applies"] == "none"

    def test_resident_medication_detail_scopes_actor_timing_and_a_hold_reason(self):
        w = self.w
        old = w.create(FIRST, [_drug("A", started_on=FIRST)])
        screen = _Routes(self.db, w.actor, w.pid)
        reason = screen.request("change-reason.create", {
            "patient": w.pid, "prescription_id": old["prescription_id"], "prescription_version": 1,
            "position": 1, "change_kind": "stop", "reason_kind": "assessment", "assessment": "合成の評価",
            "confirmation": "confirmed", "expected_head": 0})["record"]
        hold = _item("hold", previous=_ref(old), start=MIDDLE, ends_on=NOW, timings=["morning"],
                     evidence="change_reason", reason_id=reason["reason_id"], reason_version=reason["version"])
        rx = w.create(MIDDLE, [_drug("B", started_on=MIDDLE)], kind="temporary", changes=[hold])
        key = rx["prescription_id"]
        params = {"part": "medication-changes", "id": key, "version": rx["version"], "on": NOW}
        event, = screen.read(**params)["events"]
        assert not event["issues"] and len(event["timings"]) == 5
        assert event["timings"]["morning"]["state"] == "active"
        for slot, state in (("morning", "active"), ("evening", "unaffected")):
            scoped, = screen.read(**params, timing=slot)["events"]
            assert scoped["timings"] == {slot: event["timings"][slot]} and scoped["timings"][slot]["state"] == state
        for invalid in ({"timing": "unknown"}, {"timing": ["morning", "evening"]}, {"unused": 1},
                        {"actor": w.actor}, {"timing": "morning", "offset": 1}, {"part": "other", "timing": "morning"}):
            screen.read(**{**params, **invalid}, status=400)
        screen.read(**dict(params, version=99), status=409)
        other = kit.patient(self.db, w.actor)["patient_id"]
        assert screen.read(**params, patient=other, status=400)["error"] == "not_found"
        clerk = kit.staff(self.db, w.actor)["staff_id"]
        for context in (None, {"staff_id": w.actor, "auth_method": "none"}, {"staff_id": clerk, "auth_method": "session"}):
            with self.assertRaisesRegex(ValueError, "bad_request"):
                kit.homecare_api.read(self.db, "pharmacy/prescriptions", dict(params, patient=w.pid, actor=str(w.actor)),
                                      registry=kit.REGISTRY, actor_context=context)
        request = {"id": key, "expected_version": rx["version"]}
        office = _Routes(self.db, clerk, w.pid)
        assert office.request("prescription.confirm-periods", request, status=400)["error"] == "pharmacist_required"
        saved = screen.request("prescription.confirm-periods", request)["record"]
        assert saved["period_confirmed_by"] == w.actor
        screen.request("change-reason.remove", {"patient": w.pid, "id": reason["reason_id"], "expected_version": 1,
                                                "withdrawal": "合成の訂正"})
        event, = screen.read(**dict(params, version=saved["version"]))["events"]
        assert event["issues"] == ["reason_unavailable"]
        assert event["timings"]["morning"]["applies"] == "review"
        kit.links.link(self.db, w.pid, 11, actor=w.actor)
        screen.server.allowed = set()
        assert screen.read(**params, status=400)["error"] == "project_not_allowed"

    def test_resident_confirmation_rechecks_previous_after_the_dialog_opened(self):
        w = self.w
        for action in ("correction", "entry_error", "wrong_patient", "timings", "direction"):
            with self.subTest(action=action):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                screen = _Routes(self.db, w.actor, w.pid)
                old = w.create(FIRST, [_drug("A", started_on=FIRST)])
                hold = _item("hold", previous=_ref(old), start=MIDDLE, ends_on=NOW, timings=["morning"])
                rx = w.create(MIDDLE, [_drug("B", started_on=MIDDLE)], kind="temporary",
                              changes=[_item(role="new", start=NOW), hold])
                params = {"part": "medication-changes", "id": rx["prescription_id"], "version": rx["version"], "on": NOW}
                event = screen.read(**params)["events"][0]
                assert event["number"] == 2 and not event["issues"]
                request = {"id": rx["prescription_id"], "expected_version": rx["version"]}
                if action == "correction":
                    changed = w.request({"lines": [_drug("A", amount="2", started_on=FIRST)], "prep_groups": [], "mixes": []},
                                        editing=old)
                    screen.request("prescription.update", changed)
                elif action in ("timings", "direction"):
                    with transaction(self.db):
                        self.db.execute(f"UPDATE pharmacy_prescription_lines SET {action}=? WHERE prescription_id=?",
                                        ("[" if action == "timings" else "{}", old["prescription_id"]))
                else:
                    screen.request("prescription.void", {"id": old["prescription_id"], "expected_version": old["version"],
                                                         "kind": action})
                event = screen.read(**params)["events"][0]
                if action in ("timings", "direction"):
                    assert event["before"]["line"]["unreadable_direction"] is True
                    assert event["issues"] == ["unreadable_direction"]
                    assert event["timings"]["morning"]["state"] == "unavailable"
                else:
                    assert "previous_changed" in event["issues"]
                assert event["timings"]["morning"]["applies"] == "review"
                if action == "wrong_patient":
                    assert event["before"] is None
                refused = screen.request("prescription.confirm-periods", request, status=409)
                assert refused["error"] == "version_conflict" and refused["fields"] == ["medication_changes.2.previous"]
                unchanged = prescriptions.prescription(self.db, rx["prescription_id"])
                assert unchanged["version"] == rx["version"] and unchanged["period_confirmed_at"] is None

    def test_period_confirmation_rechecks_the_archived_direction_and_timings(self):
        w = self.w
        screen = _Routes(self.db, w.actor, w.pid)
        old = w.create(FIRST, [_drug("A", started_on=FIRST), _drug("B", 2, started_on=MIDDLE)])
        current = w.update(old, lines=[_drug("B", started_on=MIDDLE)], prep_groups=[], mixes=[])
        hold = _item("hold", previous=_ref(old), start=MIDDLE)
        saved = w.update(current, medication_changes=[hold])
        request = {"id": saved["prescription_id"], "expected_version": saved["version"]}
        assert not w.detail(saved, NOW)["events"][0]["issues"]

        # 確定画面を開いた後、第1版の1行目だけが壊れた状態を展開前のJSONで再現する。
        read_record = impact._audit_record
        timings = '"timings": ["morning"]'
        direction = '"direction": ' + json.dumps(old["lines"][0]["direction"], sort_keys=True)
        supplements = '"supplements": []'

        def damaged(raw):
            record = json.loads(raw)
            if record["version"] == old["version"]:
                raw = json.dumps(record, sort_keys=True)
                assert field in raw
                raw = raw.replace(field, broken, 1)
            return read_record(raw)

        for field, broken in (
            (timings, '"timings": ["invalid"]'),
            (timings, '"timings": ["morning", "morning"]'),
            (direction, '"direction": {}'),
            (timings, '"timings": ["evening"], ' + timings),
            (direction, '"direction": null, ' + direction),
            (supplements, '"supplements": [{"kind":"3","text":"隔日"}], ' + supplements),
            (supplements, r'"supplemen\u0074s": [], ' + supplements),
            (supplements, '"supplements": [{"kind":"5","kind":"3","text":"隔日"}]'),
            (supplements, '"extra": 1e999, ' + supplements),
        ):
            with self.subTest(broken=broken), patch.object(impact, "_audit_record", damaged):
                historical = w.detail(old, NOW)["lines"]
                assert historical[0]["line"]["unreadable_direction"] is True
                assert historical[0]["line"]["timings" if field == timings else "direction"] is None
                assert not historical[1]["line"].get("unreadable_direction")
                event, = w.detail(saved, NOW)["events"]
                assert event["before"]["line"]["unreadable_direction"] is True
                assert event["issues"] == ["unreadable_direction"]
                assert event["timings"]["morning"] == {"state": "unavailable", "applies": "review"}
                refused = screen.request("prescription.confirm-periods", request, status=409)
                assert refused["error"] == "version_conflict" and refused["fields"] == ["medication_changes.1.previous"]
                assert prescriptions.prescription(self.db, request["id"]) == saved
        confirmed = screen.request("prescription.confirm-periods", request)["record"]
        assert confirmed["period_confirmed_by"] == w.actor

    def assert_timing_conflict(self, screen, saved, *slots):
        key, version = saved["prescription_id"], saved["version"]
        params = {"part": "medication-changes", "id": key, "version": version, "on": NOW}
        event, = screen.read(**params)["events"]
        assert event["issues"] == ["unreadable_direction"]
        for slot in slots:
            assert event["timings"][slot] == {"state": "unavailable", "applies": "review"}
        request = {"id": key, "expected_version": version}
        refused = screen.request("prescription.confirm-periods", request, status=409)
        assert refused["error"] == "version_conflict" and refused["fields"] == ["medication_changes.1.previous"]
        assert prescriptions.prescription(self.db, key) == saved
        assert screen.read(**params)["events"] == [event]

    def test_inconsistent_daily_count_cannot_make_a_hold_apply_at_every_timing(self):
        w = self.w
        screen = _Routes(self.db, w.actor, w.pid)
        a = dict(_drug("A", started_on=FIRST), timings=["morning", "evening"])
        old = w.create(FIRST, [a, _drug("B", 2, started_on=MIDDLE)])
        hold = _item("hold", previous=_ref(old), start=MIDDLE)
        saved = w.update(old, lines=[_drug("B", started_on=MIDDLE)], prep_groups=[], mixes=[], medication_changes=[hold])
        self.assert_timing_conflict(screen, saved, *review.SLOTS)
        local = w.create(MIDDLE, [a], changes=[dict(hold, previous={"position": 1})])
        self.assert_timing_conflict(screen, local, *review.SLOTS)

    def test_omitted_daily_count_still_checks_the_original_dose_and_declared_count(self):
        w = self.w
        twice = ["morning", "evening"]
        for fields, slots, valid in (
            ({"single": "1"}, twice, False),
            ({"amount": "3", "portions": ["1", "2"]}, ["morning"], False),
            ({"supplements": [{"kind": "5", "text": "1日1回"}]}, twice, False),
            ({"supplements": [{"kind": "5", "text": "1日1回。"}]}, twice, False),
            ({"supplements": [{"kind": "5", "text": "毎日1回"}]}, twice, False),
            ({"supplements": [{"kind": "5", "text": "１ 日 １ 回 ．"}]}, twice, False),
            ({"supplements": [{"kind": "7", "text": "1回1錠"}]}, twice, False),
            ({"supplements": [{"kind": "7", "text": "１回量：１錠。"}]}, twice, False),
            ({"supplements": [{"kind": "7", "text": "1 回につき 1錠"}]}, twice, False),
            ({"single": "1/2"}, twice, True),
            ({"amount": "3", "portions": ["1", "2"]}, twice, True),
            ({"supplements": [{"kind": "5", "text": "１日２回"}]}, twice, True),
            ({"supplements": [{"kind": "5", "text": "1日1回まで"}]}, twice, True),
            ({"supplements": [{"kind": "5", "text": "毎日１回まで。"}]}, twice, True),
            ({"supplements": [{"kind": "5", "text": "毎日２回。"}, {"kind": "7", "text": "１回量：１／２錠。"}]}, twice, True),
            ({"supplements": [{"kind": "7", "text": "1回1/2錠"}]}, twice, True),
            ({"supplements": [{"kind": "7", "text": "1回1錠"}]}, [], True),
            ({"single": "1"}, [], True),
        ):
            with self.subTest(fields=fields, slots=slots):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                screen = _Routes(self.db, w.actor, w.pid)
                line = dict(_drug("A", started_on=FIRST, **fields), per_day=None, timings=slots)
                old = w.create(FIRST, [line, _drug("B", 2, started_on=MIDDLE)])
                hold = _item("hold", previous=_ref(old), start=MIDDLE)
                saved = w.update(old, lines=[_drug("B", started_on=MIDDLE)], prep_groups=[], mixes=[], medication_changes=[hold])
                event, = w.detail(saved, NOW)["events"]
                assert event["before"]["line"]["per_day"] is None
                if not valid:
                    self.assert_timing_conflict(screen, saved, *review.SLOTS)
                    continue
                assert not event["issues"] and event["slots"]["before"] == slots
                request = {"id": saved["prescription_id"], "expected_version": saved["version"]}
                assert screen.request("prescription.confirm-periods", request)["record"]["period_confirmed_by"] == w.actor

    def test_only_the_original_rp_determines_whether_a_single_dose_is_shared(self):
        w = self.w
        for kind, text, shared, valid in (("7", "1回1錠", True, True), ("7", "1回1錠", False, False),
                                          ("5", "毎日1回。", True, False)):
            with self.subTest(kind=kind, shared=shared):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                screen = _Routes(self.db, w.actor, w.pid)
                notes = [{"kind": kind, "text": text}]
                old_lines = [dict(_drug(key, supplements=notes), timings=["morning", "evening"], per_day=None)
                             for key in ("AB" if shared else "A")]
                # 新旧の剤番号は同じでも、複数の薬が同じ剤にあるのは片方の版だけ。
                old = w.create(FIRST, old_lines)
                hold = _item("hold", previous=_ref(old, len(old_lines)), start=MIDDLE)
                current = [_drug(key, started_on=MIDDLE) for key in ("C" if shared else "CD")]
                saved = w.update(old, lines=current, prep_groups=[], mixes=[], medication_changes=[hold])
                if not valid:
                    self.assert_timing_conflict(screen, saved, *review.SLOTS)
                    continue
                event, = w.detail(saved, NOW)["events"]
                assert not event["issues"] and event["slots"]["before"] == ["morning", "evening"]
                request = {"id": saved["prescription_id"], "expected_version": saved["version"]}
                assert screen.request("prescription.confirm-periods", request)["record"]["period_confirmed_by"] == w.actor

    def test_incomplete_archived_line_cannot_turn_a_morning_hold_into_an_all_day_hold(self):
        w = self.w
        screen = _Routes(self.db, w.actor, w.pid)
        morning = _drug("A", usage="１日１回朝食後　服用", code="1011000400000000")
        old = w.create(FIRST, [dict(morning, timings=[]), _drug("B", 2, started_on=MIDDLE)])
        hold = _item("hold", previous=_ref(old), start=MIDDLE)
        saved = w.update(old, lines=[_drug("B", started_on=MIDDLE)], prep_groups=[], mixes=[], medication_changes=[hold])
        event, = w.detail(saved, NOW)["events"]
        assert not event["issues"] and event["slots"]["before"] == ["morning"]
        read_record = impact._audit_record

        def damaged(raw):
            record = read_record(raw)
            if record["version"] == old["version"]:
                line = record["lines"][0]
                if field == "code":
                    line["direction"]["code"] = int(line["direction"]["code"])
                elif field == "missing_code":
                    del line["direction"]["code"]
                else:
                    del line[field]
            return record

        for field in ("code", "missing_code", "direction", "dosage", "timings", "per_day"):
            with self.subTest(field=field), patch.object(impact, "_audit_record", damaged):
                self.assert_timing_conflict(screen, saved, *review.SLOTS)

    def test_saved_timing_and_boundaries_must_still_match_the_previous_edition(self):
        w = self.w
        read_record = impact._audit_record

        def moved(raw):
            record = read_record(raw)
            if record["version"] == 1:
                record["lines"][0]["timings"] = ["evening"]
            return record

        for selection, affected in (({"timings": ["morning"]}, "morning"), ({"first_timing": "morning"}, "evening"),
                                    ({"ends_on": NOW, "last_timing": "morning"}, "evening")):
            with self.subTest(selection=selection):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                screen = _Routes(self.db, w.actor, w.pid)
                old = w.create(FIRST, [_drug("A")])
                hold = _item("hold", previous=_ref(old), start=MIDDLE, **selection)
                saved = w.update(old, lines=[_drug("B", started_on=MIDDLE)], prep_groups=[], mixes=[], medication_changes=[hold])
                assert not w.detail(saved, NOW)["events"][0]["issues"]
                with patch.object(impact, "_audit_record", moved):
                    self.assert_timing_conflict(screen, saved, affected)

    def test_master_edition_change_preserves_explicit_times_but_cannot_supply_missing_ones(self):
        w = self.w
        screen = _Routes(self.db, w.actor, w.pid)
        morning = _drug("A", usage="１日１回朝食後　服用", code="1011000400000000")
        old = w.create(FIRST, [dict(morning, timings=[]), dict(morning, rp_no=2)])
        for position, selected in ((1, ["morning"]), (1, []), (2, ["morning"])):
            with self.subTest(position=position, selected=selected):
                hold = _item("hold", previous=_ref(old, position), start=MIDDLE, timings=selected)
                saved = w.create(MIDDLE, [_drug("B", started_on=MIDDLE)], kind="temporary", changes=[hold])
                event, = w.detail(saved, NOW)["events"]
                assert not event["issues"] and event["slots"]["before"] == ["morning"]
                with patch("pharmacy_usage_master.EDITION", "20991231"):
                    if position == 1:
                        self.assert_timing_conflict(screen, saved, *(selected or review.SLOTS))
                    else:
                        assert w.detail(saved, NOW)["events"] == [event]
                        request = {"id": saved["prescription_id"], "expected_version": saved["version"]}
                        assert screen.request("prescription.confirm-periods", request)["record"]["period_confirmed_by"] == w.actor

    def test_unspecified_times_and_a_change_of_timing_can_still_be_confirmed(self):
        w = self.w
        screen = _Routes(self.db, w.actor, w.pid)
        clock = rx_testkit.line("合成薬B", 2, code="1032Z00000000000", usage="１日２回決まった時刻に　服用",
                                supplements=[{"kind": "5", "text": "8時と20時"}], days=14)
        old = w.create(FIRST, [dict(_drug("A"), timings=[]), clock, _drug("C", 3)])
        changes = [_item("hold", previous=_ref(old, n), start=MIDDLE) for n in (1, 2)]
        changes.append(_item("resume", role="continue", previous=_ref(old, 3), start=MIDDLE, first_timing="evening"))
        saved = w.update(old, lines=[_drug("C", slots=("evening",), started_on=MIDDLE)], prep_groups=[], mixes=[],
                         medication_changes=changes)
        events = w.detail(saved, NOW)["events"]
        assert [event["slots"]["before"] for event in events] == [[], [], ["morning"]]
        assert all(not event["issues"] for event in events)
        request = {"id": saved["prescription_id"], "expected_version": saved["version"]}
        assert screen.request("prescription.confirm-periods", request)["record"]["period_confirmed_by"] == w.actor

    def test_ambiguous_audit_fields_cannot_identify_a_prescription_edition(self):
        w = self.w
        old = w.create(FIRST, [_drug("A")])
        current = w.update(old, note="合成訂正")

        def duplicate(key):
            return json.dumps({key: old[key]})[:-1] + "," + json.dumps(old)[1:]

        for key in ("patient_id", "prescription_id", "version", "lines"):
            with self.subTest(key=key):
                assert not impact._audit_record(duplicate(key))
        assert set(impact.archived_prescriptions(self.db, current)) == {1}
        # 同じ版が2件あれば、片方だけが読めても採用しない。
        with transaction(self.db):
            self.db.execute(
                "INSERT INTO audit_events(at,actor_staff_id,kind,entity_id,after_json) VALUES(?,?,?,?,?)",
                (old["created_at"], w.actor, "pharmacy.prescription.create", old["prescription_id"], duplicate("lines")))
        assert not impact.archived_prescriptions(self.db, current)

    def test_temporary_preview_names_only_the_same_source_regular_for_medication_review(self):
        w = self.w
        screen = _Routes(self.db, w.actor, w.pid)
        before = _drug("A", slots=("morning", "noon"), interval_days=2)
        after = _drug("A", slots=("morning", "evening"), interval_days=2)
        injection = rx_testkit.line("合成注射薬", 2, form="5", unit="袋", drug_code="690000003", route="intravenous")
        old = w.create(FIRST, [before, injection])
        w.create("2026-12-02", [before], kind="temporary")
        w.create("2026-12-03", [before], department="合成外科")
        w.create(NOW, [before])
        values = w.values(MIDDLE, [after, dict(injection, route="subcutaneous")], kind="temporary")
        ref = {field: old[field] for field in ("prescription_id", "version", "issued_on", "institution", "department")}
        shown = screen.preview({"values": values})
        assert shown["comparison_state"] == "temporary" and shown["previous"] is shown["expected_next"] is None
        assert not shown["differences"] and shown["medication_previous"] == ref
        assert "regular_references" not in shown and "medication_changes" not in shown
        assert screen.preview({"values": dict(values, issued_on=FIRST)})["medication_previous"] == ref
        for changed in ({"lines": [_drug("B")]}, {"institution": "別の合成診療所"}, {"issued_on": "2026-11-30"},
                        {"patient_id": kit.patient(self.db, w.actor)["patient_id"]}):
            assert "medication_previous" not in screen.preview({"values": {**values, **changed}})
        regular = screen.preview({"values": dict(values, prescription_kind="regular")})
        assert regular["previous"] == ref and "medication_previous" not in regular
        saved = screen.request("prescription.create", w.request(values))["record"]
        assert "medication_changes" not in saved and "medication_previous" not in saved
        edit = {"id": saved["prescription_id"], "expected_version": 1, "values": {"note": "合成の訂正"}}
        assert screen.preview(edit)["medication_previous"] == ref
        w.update(old, note="合成の更新")
        assert screen.preview(edit)["medication_previous"] == dict(ref, version=2)
        screen.request("prescription.void", {"id": old["prescription_id"], "expected_version": 2, "kind": "entry_error"})
        assert "medication_previous" not in screen.preview(edit)

    def test_moving_the_issue_date_cannot_pick_a_same_day_peer_by_id(self):
        w = self.w
        for index in (0, 1):
            with self.subTest(index=index):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                papers = [w.create(FIRST, [_drug("A")]) for _ in range(2)]
                edited, other = papers[index], papers[1 - index]
                screen = _Routes(self.db, w.actor, w.pid)
                body = {"id": edited["prescription_id"], "expected_version": 1, "values": {"issued_on": NOW}}
                saved, refs = self.preview_and_save(screen, body)
                assert refs["matches"][0]["source"] is None
                assert refs["matches"][0]["reasons"] == ["multiple_papers"]
                assert refs["unresolved"] == [{"reason": "multiple_papers", "prescription_id": other["prescription_id"],
                                               "version": other["version"], "issued_on": FIRST}]
                later = dict(body, expected_version=saved["version"], values={"note": "合成訂正"})
                revised, checked = self.preview_and_save(screen, later)
                assert checked["matches"] == refs["matches"] and checked["unresolved"] == refs["unresolved"]
                newer = w.create(MIDDLE, [_drug("A")])
                assert self.matches(revised)[0]["source"] == {**_ref(newer), "stored_position": 1}

    def test_moving_a_single_regular_prescription_preserves_the_previous_source(self):
        w = self.w
        prior = w.create(FIRST, [_drug("A")])
        edited = w.create(MIDDLE, [_drug("A")])
        w.create(MIDDLE, [_drug("A")], department="合成別科")
        screen = _Routes(self.db, w.actor, w.pid)
        body = {"id": edited["prescription_id"], "expected_version": 1, "values": {"issued_on": NOW}}
        saved, refs = self.preview_and_save(screen, body)
        assert not refs["unresolved"] and refs["matches"][0]["source"] == {**_ref(prior), "stored_position": 1}
        with patch.object(impact, "_audit_record", return_value={}):
            held = screen.read(current=saved["prescription_id"], current_version=saved["version"])
            assert held["unresolved"] == [{"reason": "unreadable"}] and not held["matches"][0]["source"]

    def test_all_same_day_renewals_in_the_window_count_for_eligibility_and_revision(self):
        w = self.w
        day, through = "2026-12-27", "2026-12-29"
        for order in ("BA", "AB", "AA"):
            with self.subTest(order=order):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                w.create(FIRST, [_drug("A")])
                before_window = self.source(through="2026-12-26")
                initial = self.source(through=through)
                request = self.copy(initial, [_drug("A")], [1], through=through)
                approved = w.request(**request)
                first = w.create(day, [_drug(order[0])])
                assert self.source(through=through)["positions"] == ([1] if order[0] == "A" else [])
                last = w.create(day, [_drug(order[1])])
                held = self.source(through=through)
                assert held["positions"] == [] and held["review_count"] == 1
                assert held["issues"] == [{"reason": "multiple_papers", "issued_on": day,
                                           "prescription_id": rx["prescription_id"], "version": 1} for rx in (first, last)]
                assert self.source(through="2026-12-26") == before_window
                assert w.regular(NOW, through=through)[0]["positions"] == ([1] if order[1] == "A" else [])
                revised = w.update(first, note="合成訂正")
                changed = self.source(through=through)
                assert changed["revision"] != held["revision"] and changed["issues"][0]["version"] == revised["version"]
                with self.assertRaises(Conflict):
                    w.write("prescription.preview", request)
                with self.assertRaises(Conflict):
                    w.write("prescription.create", approved)
                with self.assertRaises(InvalidFields):
                    w.request(**self.copy(changed, [_drug("A")], [1], through=through))

    def test_preview_is_opt_in_and_preserves_the_selected_history_and_digest(self):
        w = self.w
        first = w.create(FIRST, [_drug("A")])
        latest = w.create(MIDDLE, [_drug("A"), _drug("B", 2)])
        self.db.execute("UPDATE pharmacy_prescription_lines SET position=8 WHERE position=2")
        screen = _Routes(self.db, w.actor, w.pid)
        before = self.db.execute("PRAGMA data_version").fetchone()[0]
        body = {"values": w.values(NOW, [_drug("B"), _drug("A", 2)])}
        with patch.object(review, "regular_references", side_effect=AssertionError("unexpected lookup")):
            ordinary = screen.preview(body)
        used = f"{latest['prescription_id']}:1:1"
        shown = screen.preview(dict(body, regular_references={"used": used}))
        refs = shown.pop("regular_references")
        assert shown == ordinary and "regular_references" not in ordinary
        assert refs["current"] is refs["current_version"] is None and refs["patient_id"] == w.pid
        b, a = refs["matches"]
        assert b["source"] == {**_ref(latest, 2), "stored_position": 8}
        assert a["source"] is None and a["reasons"] == ["already_used"]
        old = _copy(w, first, NOW, [_drug("A")])
        chosen = _copy(w, latest, NOW, [_drug("A")])
        for request in (old, {"values": chosen["values"]}):
            answer = screen.preview(dict(request, regular_references={}))
            match, = answer.pop("regular_references")["matches"]
            assert answer == screen.preview(request)
            assert match["source"] is None and match["reasons"] == ["other_copy_origin"]
        match, = screen.preview(dict(chosen, regular_references={}))["regular_references"]["matches"]
        assert match["source"] == {**_ref(latest), "stored_position": 1}
        screen.preview(dict(chosen, expected_source_version=2, regular_references={}), status=409)
        assert self.db.execute("PRAGMA data_version").fetchone()[0] == before
        saved = w.write("prescription.create", w.request(**chosen))["record"]
        assert self.matches(saved) == [match]

    def test_preview_and_saved_references_check_the_entire_start_window(self):
        w = self.w
        old = w.create(FIRST, [_drug("A")])
        change = "2026-12-28"
        w.create(change, [_drug("C")], kind="temporary",
                 changes=[_item("stop", previous=_ref(old), start=change)])
        screen = _Routes(self.db, w.actor, w.pid)
        body = {"values": w.values(NOW, [_drug("A")]), "regular_references": {}}
        assert screen.preview(body)["regular_references"]["matches"][0]["source"]["prescription_id"] == old["prescription_id"]
        body["regular_references"] = {"on": "2026-12-26", "through": change}
        match, = screen.preview(body)["regular_references"]["matches"]
        assert match["source"] is None and "intervening_change" in match["reasons"]
        current = w.create(NOW, [_drug("A")])
        result = screen.read(current=current["prescription_id"], current_version=current["version"],
                             regular_window=f"2026-12-26,{change}")
        assert result["matches"] == [match]

    def test_draft_replaces_the_saved_changes_including_withdrawals_for_each_row(self):
        self._check_stop(local=False)

    def test_confirmed_new_row_overrides_only_its_own_regular_reference_until_withdrawn(self):
        w = self.w
        for mode in ("manual", "regular_copy", "correction"):
            with self.subTest(mode=mode):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                lines = [_drug("A"), _drug("A", 2, slots=("evening",))]
                old = w.create(FIRST, lines)
                screen = _Routes(self.db, w.actor, w.pid)
                changes = [_item(role="new", start=NOW), _item(role="continue", position=2, start=NOW)]
                if mode == "correction":
                    current = w.create(NOW, lines)
                    body = {"id": current["prescription_id"], "expected_version": 1, "values": {}}
                elif mode == "regular_copy":
                    body = self.copy(self.source(), lines, [1, 2])
                else:
                    body = {"values": w.values(NOW, lines)}
                body["values"]["medication_changes"] = changes
                saved, refs = self.preview_and_save(screen, body)
                assert refs["matches"] == [{"position": 1, "source": None, "reasons": ["new"]},
                                           {"position": 2, "source": {**_ref(old, 2), "stored_position": 2}, "reasons": []}]
                edit = {"id": saved["prescription_id"], "expected_version": saved["version"],
                        "values": {"medication_changes": changes[1:],
                                   "medication_withdrawals": [{"number": 1, "reason": "wrong_target"}]}}
                _, cleared = self.preview_and_save(screen, edit)
                assert [m["source"]["position"] for m in cleared["matches"]] == [1, 2]

    def test_stop_on_the_current_row_blocks_only_that_row_in_preview_and_after_save(self):
        self._check_stop(local=True)

    def _check_stop(self, *, local):
        w = self.w
        for mode in ("manual", "regular_copy", "correction"):
            with self.subTest(mode=mode):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                lines = [_drug("A"), _drug("A", 2, slots=("evening",)) if local else _drug("B", 2)]
                old = w.create(FIRST, lines)
                stop = _item("stop", previous={"position": 1} if local else _ref(old), start=NOW)
                reasons = ["stop"] if local else ["intervening_change", "stop"]
                withdraw = [{"number": 1, "reason": "wrong_target"}]
                if mode == "correction":
                    original = w.create(NOW, lines, changes=[dict(stop, previous=_ref(old, 2))])
                    request = {"id": original["prescription_id"], "expected_version": original["version"],
                               "values": {"medication_changes": [stop], "medication_withdrawals": withdraw}}
                elif mode == "regular_copy":
                    request = self.copy(self.source(), lines, [1, 2])
                    request["values"]["medication_changes"] = [stop]
                else:
                    request = {"values": w.values(NOW, lines, changes=[stop])}
                preview = w.write("prescription.preview", dict(request, regular_references={}))
                matches = preview["regular_references"]["matches"]
                assert matches == [{"position": 1, "source": None, "reasons": reasons},
                                   {"position": 2, "source": {**_ref(old, 2), "stored_position": 2}, "reasons": []}]
                body = w.request(**request)
                assert body["expected_digest"] == preview["digest"]
                operation = "prescription.update" if mode == "correction" else "prescription.create"
                saved = w.write(operation, body)["record"]
                event, = w.detail(saved, NOW)["events"]
                assert event["timings"]["morning"] == {"state": "active", "applies": "none"}
                assert self.matches(saved) == matches
                if mode == "correction":
                    edit = {"id": saved["prescription_id"], "expected_version": saved["version"],
                            "values": {"note": "合成訂正"}, "regular_references": {}}
                    assert w.write("prescription.preview", edit)["regular_references"]["matches"] == matches
                    edit["values"] = {"medication_changes": [], "medication_withdrawals": withdraw}
                    cleared = w.write("prescription.preview", edit)["regular_references"]["matches"]
                    assert [match["source"]["position"] for match in cleared] == [1, 2]
                    assert self.matches(w.update(saved, **edit["values"])) == cleared

    def test_current_stop_applies_only_when_the_start_window_reaches_its_first_timing(self):
        w = self.w
        lines = [_drug("A", slots=("morning", "evening"))]
        old = w.create(FIRST, lines)
        day = "2026-12-28"
        stop = _item("stop", previous={"position": 1}, start=day, timings=["evening"])
        draft = {"values": w.values(NOW, lines, changes=[stop]), "regular_references": {"through": day}}
        matches = w.write("prescription.preview", draft)["regular_references"]["matches"]
        assert matches == [{"position": 1, "source": None, "reasons": ["stop"]}]
        saved = w.create(NOW, lines, changes=[stop])
        assert self.matches(saved)[0]["source"] == {**_ref(old), "stored_position": 1}
        assert self.matches(saved, through=day) == matches

    def test_duration_edit_checks_only_the_named_timing_after_reordering_each_kind_of_stop(self):
        w = self.w
        day = "2026-12-20"
        for target in ("earlier", "current", "external"):
            with self.subTest(target=target):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                lines = [_drug("A"), _drug("A", 2, slots=("evening",), days=14), _drug("B", 3)]
                old = w.create(FIRST, lines)
                current = w.create(MIDDLE, lines)
                stop = _item("stop", previous=_ref(current, 2), start=day, timings=["evening"])
                fields = {"lines": [dict(lines[1], days=7, rp_no=1), dict(lines[0], rp_no=2), lines[2]],
                          "prep_groups": [], "mixes": []}
                if target == "external":
                    w.create(day, [_drug("Z")], kind="temporary", changes=[stop])
                else:
                    fields["medication_changes"] = [dict(stop, previous={"position": 1}) if target == "current" else stop]
                edit = {"id": current["prescription_id"], "expected_version": 1, "values": fields}
                preview = w.write("prescription.preview", dict(edit, regular_references={"through": day}))
                saved = w.update(current, **fields)
                matches = self.matches(saved, through=day)
                assert matches == preview["regular_references"]["matches"]
                reason = "stop" if target == "current" else "previous_changed"
                assert matches[0] == {"position": 1, "source": None, "reasons": [reason]}
                assert [m["source"]["position"] for m in matches[1:]] == [1, 3]
                source = self.source()
                assert source["positions"] == [2, 3]
                assert source["rows"][0]["checks"][0]["reasons"] == [reason]
                if target != "external":
                    early = self.matches(saved, through="2026-12-19")
                    assert early[0]["source"] == {**_ref(old, 2), "stored_position": 2}

    def test_prior_hold_uses_each_slot_and_does_not_restore_the_row_at_expiry(self):
        w = self.w
        lines = [_drug("A", slots=("morning", "evening"))]
        w.create(FIRST, lines)
        prior = w.create(MIDDLE, lines)
        hold = _item("hold", previous=_ref(prior), start=NOW, first_timing="evening", ends_on=NOW)
        saved = w.update(prior, lines=[dict(lines[0], days=7)], prep_groups=[], mixes=[], medication_changes=[hold])
        assert self.matches(saved)[0]["source"]["position"] == 1
        assert self.matches(saved, through=NOW)[0]["reasons"] == ["previous_changed"]
        assert self.source("2026-12-24")["positions"] == [1]
        assert self.source()["rows"][0]["checks"] == [
            {"timing": "morning", "status": "eligible", "reasons": []},
            {"timing": "evening", "status": "review", "reasons": ["previous_changed"]}]
        assert self.source("2026-12-26")["positions"] == []

    def test_uncertain_or_missing_prior_row_is_never_replaced_by_its_current_number(self):
        w = self.w
        w.create(FIRST, [_drug("A"), _drug("B", 2)])
        prior = w.create(MIDDLE, [_drug("A"), _drug("A", 2, days=14), _drug("B", 3)])
        stop = _item("stop", previous=_ref(prior, 2), start=MIDDLE)
        lines = [_drug("A", days=7), _drug("B", 2)]
        saved = w.update(prior, lines=lines, prep_groups=[], mixes=[], medication_changes=[stop])
        # 旧版のAは日数を除くと区別できない。旧2行目と同じ番号のBへは移さない。
        held = self.matches(saved)
        assert held[0]["source"] is None and held[0]["reasons"] == ["previous_changed"]
        assert held[1]["source"]["position"] == 2 and self.source()["positions"] == [2]
        with patch.object(impact, "archived_prescriptions", return_value={}):
            result = self.choices()
            assert not result["items"] and result["unresolved"] == [{"reason": "unreadable"}]
            assert all(not m["source"] and m["reasons"] == ["unreadable"] for m in self.matches(saved))

    def test_old_stop_does_not_follow_a_name_or_a_product_alone(self):
        w = self.w
        for prior_line, held in ((dict(_drug("A"), drug_code="690000003"), False),
                                 (_drug("A", amount="2"), False), (dict(_drug("A"), timings=[]), True)):
            with self.subTest(line=prior_line):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                lines = [_drug("A"), _drug("B", 2)]
                w.create(FIRST, lines)
                prior = w.create(MIDDLE, [prior_line, lines[1]])
                stop = _item("stop", previous=_ref(prior), start=MIDDLE)
                saved = w.update(prior, lines=lines, prep_groups=[], mixes=[], medication_changes=[stop])
                first, second = self.matches(saved)
                assert second["source"]["position"] == 2
                if held:
                    assert not first["source"] and first["reasons"] == ["previous_changed"]
                    assert self.source()["positions"] == [2]
                else:
                    assert first["source"]["position"] == 1 and self.source()["positions"] == [1, 2]

    def test_external_stop_follows_the_product_and_timing_after_the_current_edition_changes(self):
        w = self.w
        lines = [_drug("A"), _drug("B", 2), _drug("A", 3, slots=("evening",))]
        old = w.create(FIRST, lines)
        current = w.create(MIDDLE, lines)
        day = "2026-12-20"
        change = w.create(day, [_drug("Z")], kind="temporary", changes=[_item("stop", previous=_ref(current), start=day)])
        assert self.matches(current, through="2026-12-19")[0]["source"]["position"] == 1
        stopped = self.matches(current, on=NOW)
        assert stopped[0] == {"position": 1, "source": None, "reasons": ["stop"]}
        assert [match["source"]["position"] for match in stopped[1:]] == [2, 3]

        for fields, order in (({"note": "合成訂正"}, [1, 2, 3]),
                              ({"lines": [dict(line, rp_no=i) for i, line in enumerate(reversed(lines), 1)],
                                "prep_groups": [], "mixes": []}, [3, 2, 1])):
            edit = {"id": current["prescription_id"], "expected_version": current["version"], "values": fields}
            shown = w.write("prescription.preview", dict(edit, regular_references={"on": NOW}))
            matches = shown["regular_references"]["matches"]
            revised = w.update(current, **fields)
            with self.assertRaises(Conflict):
                self.matches(current, on=NOW)
            assert self.matches(revised, on=NOW) == matches
            source = self.source()
            for match, position in zip(matches, order, strict=True):
                if position == 1:
                    assert match["source"] is None and match["reasons"] == ["previous_changed"]
                    assert source["rows"][match["position"] - 1]["checks"][0]["reasons"] == match["reasons"]
                else:
                    assert match["source"] == {**_ref(old, position), "stored_position": position}
                    assert match["position"] in source["positions"]
            current = revised
        key = change["prescription_id"]
        voided = prescriptions.void(self.db, key, "entry_error", "", expected_version=change["version"], actor=w.actor)
        assert [match["source"]["position"] for match in self.matches(current, on=NOW)] == [3, 2, 1]
        prescriptions.restore(self.db, key, "合成再有効化", expected_version=voided["version"], actor=w.actor)
        assert self.matches(current, on=NOW) == matches

    def test_explicit_previous_cannot_be_replaced_by_a_different_matching_line_or_prescription(self):
        w = self.w
        for target in ("position", "department", "prescription", "version"):
            with self.subTest(target=target):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                old = w.create(MIDDLE, [_drug("A"), _drug("A", 2, slots=("evening",)), _drug("B", 3)])
                if target in ("department", "prescription"):
                    department = "合成別科" if target == "department" else old["department"]
                    previous = _ref(w.create(FIRST, [_drug("A")], department=department))
                else:
                    previous = _ref(old, 2 if target == "position" else 1)
                change = _item(role="continue", previous=previous, start=NOW)
                values = w.values(NOW, [_drug("A"), _drug("B", 2)], changes=[change])
                shown = w.write("prescription.preview", {"values": values, "regular_references": {}})
                matches = shown["regular_references"]["matches"]
                reason = "superseded" if target == "version" else "conflict"
                assert matches == [{"position": 1, "source": None, "reasons": [reason]},
                                   {"position": 2, "source": {**_ref(old, 3), "stored_position": 3}, "reasons": []}]
                saved = w.write("prescription.create", w.request(values))["record"]
                assert self.matches(saved) == matches
                if target == "version":
                    old = w.update(old, note="合成訂正")
                    matches = self.matches(saved)
                    assert matches[0]["source"] is None and {"previous_changed", "conflict"} <= set(matches[0]["reasons"])
                    assert matches[1]["source"] == {**_ref(old, 3), "stored_position": 3}
                edit = {"id": saved["prescription_id"], "expected_version": saved["version"],
                        "values": {"note": "合成訂正"}, "regular_references": {}}
                assert w.write("prescription.preview", edit)["regular_references"]["matches"] == matches
                edit["values"] = {"medication_changes": [],
                                  "medication_withdrawals": [{"number": 1, "reason": "wrong_target"}]}
                cleared = w.write("prescription.preview", edit)["regular_references"]["matches"]
                assert cleared[0]["source"] == {**_ref(old), "stored_position": 1}
                assert self.matches(w.update(saved, **edit["values"])) == cleared

    def test_correction_reports_conflict_without_replacing_the_chosen_older_prescription(self):
        w = self.w
        old = w.create(FIRST, [_drug("A")])
        w.create(MIDDLE, [_drug("A")])
        current = w.create(NOW, [_drug("A")])
        screen = _Routes(self.db, w.actor, w.pid)
        change = _item(role="continue", previous=_ref(old), start=NOW, timings=[])
        edit = {"id": current["prescription_id"], "expected_version": current["version"],
                "values": {"medication_changes": [change]}}
        saved, refs = self.preview_and_save(screen, edit)
        assert (refs["patient_id"], refs["current"], refs["current_version"]) == (w.pid, edit["id"], 1)
        assert refs["matches"] == [{"position": 1, "source": None, "reasons": ["conflict"]}]
        assert saved["medication_changes"] == [change]

    def test_regular_window_is_exclusive_and_does_not_change_legacy_on_or_the_query_limit(self):
        w = self.w
        old = w.create(NOW, [_drug("A")])
        screen = _Routes(self.db, w.actor, w.pid)
        key = old["prescription_id"]
        assert screen.read(on=NOW)["items"] == w.regular(NOW)
        assert screen.read(issued_on=NOW)["items"] == []
        assert "revision" not in screen.read(issued_on="")["items"][0]
        window = f"{FIRST},{NOW}"
        for raw in ("", FIRST, f"{NOW},{FIRST}", f"{FIRST},2026-02-30", f"{window},", [window, window]):
            screen.read(issued_on=NOW, regular_window=raw, status=400)
        for params in ({}, {"issued_on": ""}, {"on": FIRST}, {"issued_on": NOW, "on": FIRST},
                       {"issued_on": NOW, "through": NOW}, {"current": key}, {"current_version": 1},
                       {"part": "medication-changes", "on": FIRST}, {"part": "other", "issued_on": NOW}):
            screen.read(regular_window=window, status=400, **params)
        screen.request("prescriptions?" + urlencode({"patient": w.pid, "previous": "1", "regular_window": window}),
                       status=400)
        screen.read(issued_on=NOW, on=FIRST, through=NOW, used=str(key), status=400)
        screen.read(current=key, current_version=1, used=str(key), status=400)
        screen.read(current=key, current_version=1, issued_on=NOW, status=400)

    def test_preview_checks_patient_scope_session_and_clinical_permission_before_reference_lookup(self):
        w = self.w
        old = w.create(FIRST, [_drug("A")])
        other = kit.patient(self.db, w.actor)["patient_id"]
        screen = _Routes(self.db, w.actor, w.pid)
        body = {"values": w.values(NOW, [_drug("A")]), "regular_references": {}}
        key = old["prescription_id"]
        for raw in (True, None, [], {"patient": other}, {"issued_on": FIRST}, {"current": key},
                    {"used": [key]}, {"on": None}, {"through": "2026-02-29"}, {"through": FIRST}):
            assert screen.preview(dict(body, regular_references=raw), status=400)["fields"] == ["regular_references"]
        for token, status in ((f"{key}:2:1", 409), (f"{key}:1:2", 400), (f"{key}:1", 400)):
            screen.preview(dict(body, regular_references={"used": token}), status=status)
        wrong = dict(body, values=dict(body["values"], patient_id=other))
        assert screen.preview(dict(wrong, regular_references={"used": str(key)}), status=400)["error"] == "not_found"
        assert screen.read(patient=other, current=key, current_version=1, status=400)["error"] == "not_found"
        clerk = kit.staff(self.db, w.actor)["staff_id"]
        office = _Routes(self.db, clerk, w.pid)
        kit.links.link(self.db, w.pid, 11, actor=w.actor)
        screen.server.allowed = {11}
        assert screen.preview(body)["regular_references"]["matches"][0]["source"]["prescription_id"] == key
        with patch.object(review, "regular_references", side_effect=AssertionError("unscoped lookup")):
            wrong["values"]["copied_from"] = key
            assert screen.preview(wrong, status=400)["error"] == "project_not_allowed"
            screen.server.allowed = set()
            assert screen.preview(body, status=400)["error"] == "project_not_allowed"
            assert screen.read(issued_on=NOW, status=400)["error"] == "project_not_allowed"
            clinical = dict(body, values=dict(body["values"], medication_changes=[_item(start=NOW)]))
            assert office.preview(clinical, status=400)["error"] == "pharmacist_required"
            office.preview(dict(body, actor=w.actor), status=403)
            office.server.read_only = True
            office.preview(body, status=403)

    def test_intervening_prescription_has_its_own_edition_and_row_numbers(self):
        w = self.w
        regular = w.create(FIRST, [_drug("A")])
        other = w.create(MIDDLE, [_drug("B", days=2), _drug("C", 2, days=2)], kind="temporary")
        before = self.db.total_changes
        item = self.source()
        assert self.db.total_changes == before
        assert item["prescription_id"] == regular["prescription_id"]
        assert item["positions"] == [1] and item["excluded_count"] == item["review_count"] == 0
        assert item["skipped_count"] == len(item["skipped"]) == 2
        for number, row in enumerate(item["skipped"], 1):
            assert (row["prescription_id"], row["version"], row["issued_on"]) == (
                other["prescription_id"], other["version"], MIDDLE)
            assert row["reason"] == "temporary_prescription" and row["position"] == number
            assert row["line"]["drug_name"] == other["lines"][number - 1]["drug_name"]

    def test_last_temporary_remains_the_ordinary_do_and_regular_uses_one_edition(self):
        w = self.w
        old = w.create(FIRST, [_drug("A"), _drug("B", 2, days=3)],
                       changes=[_item(position=2, start=FIRST, ends_on="2026-12-03")])
        temp = w.create(MIDDLE, [_drug("C", days=3)], kind="temporary")
        before = self.db.total_changes
        used = str(temp["prescription_id"])
        source = self.source(used=used)
        assert w.read(previous="1")["previous"][0]["prescription_id"] == temp["prescription_id"]
        assert not w.regular(NOW, used=used)
        assert (source["prescription_id"], source["rp_count"], source["drug_count"]) == (old["prescription_id"], 2, 2)
        assert source["positions"] == [1] and source["excluded_count"] == 1
        assert source["rows"][1]["position"] == 2 and source["rows"][1]["status"] == "excluded"
        assert source["skipped"][0]["prescription_id"] == temp["prescription_id"]
        assert self.db.total_changes == before
        request = self.copy(source, [_drug("A", days=14)], [1], used=used)
        preview = w.write("prescription.preview", request)
        assert preview["previous"]["prescription_id"] == old["prescription_id"]
        assert preview["regular_copy"]["positions"] == [1]
        record = w.write("prescription.create", w.request(**request))["record"]
        assert record["copied_from"] == old["prescription_id"] and record["period_confirmed_by"] is None
        assert record["copy_origin"] == {"kind": "previous_do", "source_version": old["version"]}
        assert record["lines"][0]["days"] == 14 and len(record["lines"]) == 1
        assert not record.get("medication_changes") and self.matches(record)[0]["source"]["position"] == 1

    def test_issue_date_is_independent_of_the_inclusive_start_window(self):
        w = self.w
        old = w.create(FIRST, [_drug("A")])
        same = w.create(NOW, [_drug("B")])
        w.create("2027-01-05", [_drug("C")])
        assert w.regular(NOW)[0]["prescription_id"] == same["prescription_id"]
        selected = self.source(on="2026-12-26", through="2026-12-29")
        assert selected["prescription_id"] == old["prescription_id"] and not selected["positions"]
        assert "same_day" in {ref["reason"] for ref in selected["issues"]}
        assert self.source(MIDDLE)["positions"] == [1]
        blank = self.source("")
        assert blank["positions"] == [] and "revision" not in blank
        assert "issued_on_required" in {ref["reason"] for ref in blank["issues"]}
        with self.assertRaises(ValueError):
            self.choices("2026-02-29")

    def test_used_rows_are_versioned_and_cannot_be_reused_or_substituted(self):
        w = self.w
        old = w.create(FIRST, [_drug("A"), _drug("B", 2)])
        ident = old["prescription_id"]
        used = f"{ident}:1:1"
        source = self.source(used=used)
        assert source["positions"] == [2] and source["used_positions"] == [1]
        assert not self.source(used=str(ident))["positions"]
        with self.assertRaises(Conflict):
            self.source(used=f"{ident}:2:1")
        with self.assertRaises(ValueError):
            self.source(used=f"{ident}:1:3")
        with self.assertRaises(Conflict):
            w.request(**self.copy(source, [_drug("B")], [2]))
        with self.assertRaises(InvalidFields):
            w.request(**self.copy(source, [_drug("A")], [1], used=used))
        result = w.write("prescription.create", w.request(**self.copy(source, [_drug("B")], [2], used=used)))
        assert result["record"]["lines"][0]["drug_name"] == "合成薬B"

    def test_corrected_used_row_blocks_its_series_but_not_the_next_ordinary_do(self):
        w = self.w
        first = w.create(FIRST, [_drug("A")])
        second = w.create(MIDDLE, [_drug("B")], institution="合成別院")
        screen = _Routes(self.db, w.actor, w.pid)
        source = next(row for row in self.choices()["items"] if row["prescription_id"] == first["prescription_id"])
        saved = w.write("prescription.create", w.request(**self.copy(source, [_drug("A")], [1])))["record"]
        used = f"{saved['prescription_id']},{first['prescription_id']}:1:1"
        latest, = w.read(previous="1", used=str(saved["prescription_id"]))["previous"]
        body = _copy(w, latest, NOW, [_drug("B")], institution=second["institution"])
        body["expected_previous_key"] = f"source:{second['source_id']}"
        preview = dict(body, regular_references={"used": used})
        original = screen.preview(preview)
        changed = w.update(first, note="合成訂正")
        assert screen.preview(preview) == original
        # 先に登録した今回分と重ならない日でも、訂正済みの処方からは写せない。
        day = "2026-12-20"
        choices = {item["prescription_id"]: item for item in screen.read(issued_on=day, used=used)["items"]}
        assert choices[second["prescription_id"]]["positions"] == [1]
        held = choices[first["prescription_id"]]
        assert held["positions"] == []
        assert held["issues"] == [{"reason": "previous_changed", "prescription_id": first["prescription_id"],
                                   "issued_on": FIRST, "version": changed["version"]}]
        for issued in ("0001-01-01", "2026-12-10"):
            assert screen.read(issued_on=issued, used=used, status=409)["error"] == "version_conflict"
        same = {"values": w.values(NOW, [_drug("A")]), "regular_references": {"used": used}}
        assert screen.preview(same, status=409)["error"] == "version_conflict"
        wrong_key = dict(preview, expected_previous_key=held["source_key"])
        assert screen.preview(wrong_key, status=409)["error"] == "version_conflict"
        assert screen.preview(dict(preview, regular_references={"used": f"{first['prescription_id']}:3:1"}),
                              status=409)["error"] == "version_conflict"
        registered, refs = self.preview_and_save(screen, body)
        assert registered["copied_from"] == second["prescription_id"]
        assert registered["copy_origin"] == {"kind": "previous_do", "source_version": second["version"]}
        assert refs == original["regular_references"]
        assert refs["matches"][0]["source"] == {**_ref(second), "stored_position": 1}

    def test_manual_addition_never_claims_a_used_row_even_after_correction(self):
        w = self.w
        old = w.create(FIRST, [_drug("A"), _drug("B", 2)])
        used = f"{old['prescription_id']}:1:1"
        request = self.copy(self.source(used=used), [_drug("B"), _drug("A", 2)], [2, None], used=used)
        current = w.write("prescription.create", w.request(**request))["record"]
        copied, manual = self.matches(current)
        assert copied["source"]["position"] == 2 and manual["reasons"] == ["unlinked_copy_row"]
        corrected = w.update(current, lines=[_drug("A"), _drug("B", 2)], prep_groups=[], mixes=[])
        manual, copied = self.matches(corrected)
        assert copied["source"]["position"] == 2 and manual["reasons"] == ["unlinked_copy_row"]
        with self.assertRaises(Conflict):
            self.matches(current)

    def test_void_or_cleared_name_preserves_the_next_do_but_never_releases_used_rows(self):
        w = self.w
        screen = _Routes(self.db, w.actor, w.pid)
        for void in (True, False):
            with self.subTest(void=void):
                screen.patient = w.pid = kit.patient(self.db, w.actor)["patient_id"]
                earlier = w.create("2026-11-30", [_drug("A")])
                first = w.create(FIRST, [_drug("A")])
                source = self.source()
                original = self.copy(source, [_drug("A")], [1])
                saved = w.write("prescription.create", w.request(**original))["record"]
                second = w.create(MIDDLE, [_drug("B")], institution="合成別院")
                latest, = w.read(previous="1", used=str(saved["prescription_id"]))["previous"]
                body = _copy(w, latest, NOW, [_drug("B")], institution=second["institution"])
                body["expected_previous_key"] = f"source:{second['source_id']}"
                key = first["prescription_id"]
                used = f"{saved['prescription_id']},{key}:1:1"
                preview = dict(body, regular_references={"used": used})
                before = screen.preview(preview)
                if void:
                    changed = prescriptions.void(self.db, key, "entry_error", "", expected_version=1, actor=w.actor)
                else:
                    changed = w.update(first, institution="")
                assert screen.preview(preview) == before
                assert before["regular_references"]["matches"][0]["source"] == {**_ref(second), "stored_position": 1}
                choices = screen.read(issued_on="2026-12-20", used=used)["items"]
                by_id = {row["prescription_id"]: row for row in choices}
                assert by_id[second["prescription_id"]]["positions"] == [1]
                held = by_id[earlier["prescription_id"]]
                assert not held["positions"] and "previous_changed" in {i["reason"] for i in held["issues"]}
                same = {"values": w.values(NOW, [_drug("A")]), "regular_references": {"used": used}}
                assert screen.preview(same, status=409)["error"] == "version_conflict"
                screen.preview(original, status=409)
                screen.preview(dict(preview, regular_references={"used": f"{key}:1:2"}), status=400)
                screen.preview(dict(preview, regular_references={"used": f"{key}:3:1"}), status=409)
                screen.preview(dict(preview, expected_previous_key=source["source_key"]), status=409)
                other = kit.patient(self.db, w.actor)["patient_id"]
                screen.read(patient=other, issued_on=NOW, used=f"{key}:1:1", status=400)
                registered, refs = self.preview_and_save(screen, body)
                assert registered["copied_from"] == second["prescription_id"] and refs == before["regular_references"]
                if void:
                    prescriptions.restore(self.db, key, "合成復元", expected_version=changed["version"], actor=w.actor)
                else:
                    w.update(changed, institution=first["institution"])
                restored = screen.read(issued_on="2026-12-20", used=used)["items"]
                assert not next(item for item in restored if item["prescription_id"] == key)["positions"]

    def test_wrong_patient_void_is_never_an_acceptable_used_reference(self):
        w = self.w
        old = w.create(FIRST, [_drug("A")])
        w.create(MIDDLE, [_drug("B")], institution="合成別院")
        key = old["prescription_id"]
        prescriptions.void(self.db, key, "wrong_patient", "合成取消", expected_version=1, actor=w.actor)
        for used in (str(key), f"{key}:1:1"):
            with self.assertRaisesRegex(ValueError, "not_found"):
                self.choices(used=used)

    def test_same_day_ambiguity_unknown_kind_and_other_departments(self):
        w = self.w
        w.create(FIRST, [_drug("A")])
        w.create(FIRST, [_drug("B")])
        other = w.create(FIRST, [_drug("C")], department="合成別科")
        w.create(MIDDLE, [_drug("D")], kind="")
        items = self.choices()["items"]
        assert len(items) == 2
        distinct = next(row for row in items if row["prescription_id"] == other["prescription_id"])
        assert distinct["positions"] == [1]
        held = next(row for row in items if row is not distinct)
        assert not held["positions"] and {"multiple_papers", "kind_unknown"} <= {r["reason"] for r in held["issues"]}

    def test_merged_spellings_do_not_authorize_a_different_department_or_an_unknown_source(self):
        w = self.w
        target = w.create(FIRST, [_drug("A")])
        alias = w.create(MIDDLE, [_drug("B")], institution="合成旧院")
        sources.merge(self.db, alias["source_id"], target["source_id"], "合成統合", expected_version=1, actor=w.actor)
        source = self.source()
        assert source["prescription_id"] == alias["prescription_id"] and source["positions"] == [1]
        request = self.copy(source, [_drug("B")], [1])
        w.request(**request)
        request["values"]["department"] = "合成別科"
        with self.assertRaises(Conflict):
            w.request(**request)
        different = w.create("2026-12-20", [_drug("C")], department="合成別科")
        sources.merge(self.db, different["source_id"], target["source_id"], "合成統合", expected_version=1, actor=w.actor)
        source, same = self.choices()["items"]
        assert source["prescription_id"] == different["prescription_id"]
        assert not source["positions"] and "department_changed" in {ref["reason"] for ref in source["issues"]}
        assert same["prescription_id"] == alias["prescription_id"] and same["positions"] == [1]
        w.pid = kit.patient(self.db, w.actor)["patient_id"]
        w.create(FIRST, [_drug("A")], institution="", department="")
        assert not self.source()["positions"] and self.source()["issues"][0]["reason"] == "source_unknown"

    def test_old_name_selects_the_newest_merged_edition_and_its_hold_only_within_the_department(self):
        w = self.w
        for unreadable in (False, True):
            with self.subTest(unreadable=unreadable):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                suffix = "甲" if unreadable else "乙"
                old = w.create(FIRST, [_drug("A")], institution="合成旧院" + suffix)
                other = w.create(FIRST, [_drug("C")], institution="合成外来" + suffix, department="合成別科")
                latest = w.create(MIDDLE, [_drug("B")], institution="合成新院" + suffix)
                for row in (old, other):
                    sources.merge(self.db, row["source_id"], latest["source_id"], "合成統合",
                                  expected_version=1, actor=w.actor)
                if unreadable:
                    self.db.execute("UPDATE pharmacy_prescription_lines SET mix_no=1 WHERE prescription_id=?",
                                    (latest["prescription_id"],))
                screen = _Routes(self.db, w.actor, w.pid)
                for day in ("", NOW):
                    result = screen.read(issued_on=day)
                    entry, = [row for row in result["unresolved" if unreadable else "items"]
                              if row["department"] == latest["department"]]
                    assert {row["prescription_id"] for row in result["items"] + result["unresolved"]} == {
                        latest["prescription_id"], other["prescription_id"]}
                    assert entry["source_aliases"] == [old["institution"]]
                    assert entry["prescription_id"] == latest["prescription_id"]
                    assert entry["effective_source_id"] == latest["source_id"]
                if unreadable:
                    body = {"values": w.values(NOW, [_drug("B")])}
                else:
                    body = self.copy(entry, [_drug("B")], [1])
                body["values"]["institution"] = "合成　旧院" + suffix
                saved, refs = self.preview_and_save(screen, body)
                assert saved["institution"] == "合成　旧院" + suffix
                if unreadable:
                    assert refs["matches"][0]["reasons"] == ["unreadable"]
                    assert refs["unresolved"][0]["prescription_id"] == latest["prescription_id"]
                else:
                    assert saved["copied_from"] == latest["prescription_id"]
                    assert refs["matches"][0]["source"] == {**_ref(latest), "stored_position": 1}

    def test_merged_department_never_displaces_or_interrupts_the_matching_regular(self):
        w = self.w
        screen = _Routes(self.db, w.actor, w.pid)
        for kind, day in product(("regular", "temporary", ""), (FIRST, MIDDLE, NOW, "2026-12-27")):
            with self.subTest(kind=kind, day=day):
                screen.patient = w.pid = kit.patient(self.db, w.actor)["patient_id"]
                name = "合成診療所" + kind + day
                old = w.create(FIRST, [_drug("A")], institution=name)
                other = w.create(day, [_drug("A")], kind=kind, institution=name, department="合成別科")
                sources.merge(self.db, other["source_id"], old["source_id"], "合成統合", expected_version=1, actor=w.actor)
                latest, = w.read(previous="1")["previous"]
                assert latest["prescription_id"] == other["prescription_id"]
                for issued in ("", NOW):
                    result = screen.read(issued_on=issued, **({"through": "2026-12-28"} if issued else {}))
                    item, = [row for row in result["items"] if row["department"] == old["department"]]
                    assert item["prescription_id"] == old["prescription_id"]
                    assert item["source_key"] == f"source:{old['source_id']}"
                assert item["positions"] == [1] and not item["skipped"] and not item["issues"]
                request = self.copy(item, [_drug("A")], [1], through="2026-12-28")
                request["values"].update(institution=name, department="合成　内科")
                if day == NOW:
                    # 前回の定期を選べても、今回の同日別紙の確認は省けない。
                    request["registration_choice"] = separate_decision(screen.preview(request))["registration_choice"]
                saved, refs = self.preview_and_save(screen, request)
                assert saved["copied_from"] == old["prescription_id"]
                assert refs["matches"] == [{"position": 1, "source": {**_ref(old), "stored_position": 1}, "reasons": []}]
                assert not refs["unresolved"]

    def test_explicit_stop_from_a_merged_department_still_holds_its_target(self):
        w = self.w
        old = w.create(FIRST, [_drug("A"), _drug("B", 2)])
        stop = _item("stop", previous=_ref(old), start=MIDDLE)
        other = w.create(MIDDLE, [_drug("C")], kind="temporary", department="合成別科", changes=[stop])
        sources.merge(self.db, other["source_id"], old["source_id"], "合成統合", expected_version=1, actor=w.actor)
        item = self.source()
        assert item["prescription_id"] == old["prescription_id"] and item["positions"] == [2]
        assert not item["issues"] and not item["skipped"]
        assert "stop" in item["rows"][0]["checks"][0]["reasons"]

    def test_intervening_stop_only_marks_the_named_timing(self):
        old = self.w.create(FIRST, [_drug("A", slots=("morning", "evening"), amount="2"), _drug("B", 2)])
        stop = _item("stop", previous=_ref(old), start=MIDDLE, timings=["morning"])
        self.w.create(MIDDLE, [_drug("C")], kind="temporary", changes=[stop])
        item = self.source()
        assert item["positions"] == [2]
        checks = {row["timing"]: row for row in item["rows"][0]["checks"]}
        assert "intervening_change" in checks["morning"]["reasons"]
        assert checks["evening"]["status"] == "eligible"
        assert item["rows"][1]["checks"][0]["status"] == "eligible"

    def test_expired_replacement_and_stop_do_not_block_an_unrelated_product(self):
        w = self.w
        old = w.create(FIRST, [_drug("A"), _drug("B", 2), _drug("C", 3)])
        changed = w.create(MIDDLE, [_drug("A", amount="2", days=3)], kind="temporary",
                           changes=[_item("replace", previous=_ref(old), start=MIDDLE, ends_on="2026-12-17"),
                                    _item("stop", previous=_ref(old, 2), start=MIDDLE)])
        item = self.source()
        assert item["positions"] == [3]
        for row in item["rows"][:2]:
            assert row["status"] == "review" and "intervening_change" in row["checks"][0]["reasons"]
            assert row["references"][0]["prescription_id"] == changed["prescription_id"]
        assert self.matches(w.create(NOW, [_drug("C"), _drug("B", 2)]))[0]["source"]["position"] == 3

    def test_explicit_intervening_total_with_a_known_end_still_requires_review(self):
        w = self.w
        old = w.create(FIRST, [_drug("A", started_on=FIRST, ended_on="2026-12-28"), _drug("B", 2)])
        w.create(MIDDLE, [_drug("A", amount="2", days=3)], kind="temporary",
                 changes=[_item("total", previous=_ref(old), start=MIDDLE, ends_on="2026-12-17")])
        assert w.regular(NOW)[0]["positions"] == [1, 2]
        source = self.source()
        assert source["positions"] == [2] and source["rows"][0]["checks"][0]["reasons"] == ["intervening_change"]

    def test_unlinked_more_recent_spelling_and_same_day_only_are_unresolved(self):
        w = self.w
        same = w.create(NOW, [_drug("A")])
        result = self.choices()
        assert not result["items"] and result["unresolved"][0]["prescription_id"] == same["prescription_id"]
        draft = w.values(NOW, [_drug("B")])
        refs = w.write("prescription.preview", {"values": draft, "regular_references": {}})["regular_references"]
        assert refs["unresolved"] == [{"reason": "same_day", "prescription_id": same["prescription_id"],
                                       "version": same["version"], "issued_on": NOW}]
        assert refs["matches"] == [{"position": 1, "source": None, "reasons": ["same_day"]}]
        w.create(FIRST, [_drug("B")])
        latest = w.create(MIDDLE, [_drug("C")])
        self.db.execute("UPDATE pharmacy_prescriptions SET source_id=NULL WHERE prescription_id=?",
                        (latest["prescription_id"],))
        items = self.choices("2026-12-23")["items"]
        assert len(items) == 2 and all(not row["positions"] for row in items)
        assert all("source_unknown" in {issue["reason"] for issue in row["issues"]} for row in items)

    def test_regular_copy_checks_the_single_dose_only_for_a_single_drug_rp(self):
        w = self.w
        notes = [{"kind": "7", "text": "1回1錠"}]
        lines = [dict(_drug(key, supplements=notes), timings=["morning", "evening"], per_day=None)
                 for key in "AB"]
        w.create(FIRST, lines)
        source = self.source()
        assert source["positions"] == [1, 2] and not source["review_count"]
        legacy, = w.regular(NOW)
        screen = _Routes(self.db, w.actor, w.pid)
        screen.preview(_copy(w, legacy, NOW, lines, positions=[1, 2]))
        screen.preview(self.copy(source, lines, [1, 2]))

    def test_regular_copy_and_references_hold_only_the_inconsistent_frequency(self):
        w = self.w
        screen = _Routes(self.db, w.actor, w.pid)
        twice = ["morning", "evening"]
        lines = [dict(_drug("A", single="1"), per_day=None, timings=twice),
                 dict(_drug("B", 2, single="1/2"), per_day=None, timings=twice)]
        old = w.create(FIRST, lines)
        source = self.source()
        assert source["positions"] == [2] and source["review_count"] == 1 and not source["issues"]
        assert source["rows"][0]["checks"] == [
            {"timing": slot, "status": "review", "reasons": ["timing_count"]} for slot in twice]
        legacy, = w.regular(NOW)
        assert legacy["positions"] == [2] and legacy["rows"][0]["checks"] == source["rows"][0]["checks"]
        legacy_copy = _copy(w, legacy, NOW, lines, positions=[1, 2])
        assert screen.preview(legacy_copy, status=400)["fields"] == ["regular_copy.positions"]
        edited = dict(lines[1], rp_no=1, dosage=lines[0]["dosage"])
        for copy in (_copy(w, legacy, NOW, [edited], positions=[2]), self.copy(source, [edited], [2])):
            assert screen.preview(copy, status=400)["fields"] == ["regular_copy.positions"]
        corrected = dict(edited, dosage=dict(edited["dosage"], amount="2"))
        screen.preview(_copy(w, legacy, NOW, [corrected], positions=[2]))
        invalid = self.copy(source, lines, [1, 2])
        assert screen.preview(invalid, status=400)["fields"] == ["regular_copy.positions"]
        good = self.copy(source, [dict(lines[1], rp_no=1)], [2])
        approved = w.request(**good)
        refused = screen.request("prescription.create", {**approved, **invalid}, status=400)
        assert refused["fields"] == ["regular_copy.positions"]
        assert len(w.read()["items"]) == 1
        # 手入力した行が元行と同じ矛盾を含んでも、一致とは扱わない。
        body = self.copy(source, lines, [None, 2])
        saved, refs = self.preview_and_save(screen, body)
        assert saved["copy_origin"] == {"kind": "previous_do", "source_version": old["version"]}
        assert refs["matches"] == [
            {"position": 1, "source": None, "reasons": ["timing_count"]},
            {"position": 2, "source": {**_ref(old, 2), "stored_position": 2}, "reasons": []}]

    def test_swap_morning_and_evening_and_change_only_days_or_period(self):
        w = self.w
        old = w.create(FIRST, [_drug("A"), _drug("A", 2, slots=("evening",))])
        self.db.execute("UPDATE pharmacy_prescription_lines SET position=8 WHERE position=2")
        source = self.source()
        orders = [_drug("A", slots=("evening",), days=14, started_on=NOW), _drug("A", 2, days=7)]
        with self.assertRaises(InvalidFields):
            w.request(**self.copy(source, orders, [1, 2]))
        request = self.copy(source, orders, [2, 1])
        current = w.write("prescription.create", w.request(**request))["record"]
        matches = self.matches(current)
        assert matches[0]["source"] == {**_ref(old, 2), "stored_position": 8}
        assert matches[1]["source"] == {**_ref(old), "stored_position": 1}

    def test_no_weak_match_after_edit_or_duplicate_and_no_automatic_registration(self):
        w = self.w
        old = w.create(FIRST, [_drug("A")])
        source = self.source()
        for row in (_drug("A", unit="包"), _drug("A", amount="2"), _drug("A", usage="合成別用法"),
                    dict(_drug("A"), drug_name="合成薬A別規格"), dict(_drug("A"), drug_code="690000002"),
                    _drug("A", slots=("evening",))):
            with self.subTest(order=row):
                with self.assertRaises(InvalidFields) as caught:
                    w.request(**self.copy(source, [row], [1]))
                assert "regular_copy.positions" in caught.exception.fields
                draft = prescriptions.draft(self.db, w.values(NOW, [row]))
                match, = review.regular_references(self.db, w.pid, draft)["matches"]
                assert not match["source"] and match["reasons"] == ["no_unique_match"]
        duplicate = [_drug("A"), _drug("A", 2, days=7)]
        with self.assertRaises(InvalidFields):
            w.request(**self.copy(source, duplicate, [1, None]))
        assert len(w.read()["items"]) == 1
        current = w.create(NOW, duplicate)
        assert all(row["reasons"] == ["ambiguous_line"] for row in self.matches(current))
        assert old["prescription_id"] != current["prescription_id"]

    def test_equal_daily_amount_does_not_hide_changed_portions_or_injection_route(self):
        w = self.w
        split = _drug("A", slots=("morning", "evening"), portions=["1", "2"], amount="3")
        injection = _drug("B", 2, days=None, form="5", route="subcutaneous", administration="合成投与")
        w.create(FIRST, [split, injection])
        source = self.source()
        assert source["positions"] == [1, 2]
        changed = [dict(split, dosage=dict(split["dosage"], portions=["2", "1"])), dict(injection, route="intravenous")]
        with self.assertRaises(InvalidFields):
            w.request(**self.copy(source, changed, [1, 2]))
        draft = prescriptions.draft(self.db, w.values(NOW, changed))
        assert all(match["reasons"] == ["no_unique_match"]
                   for match in review.regular_references(self.db, w.pid, draft)["matches"])
        saved = w.create(NOW, [split, injection])
        assert [match["source"]["position"] for match in self.matches(saved)] == [1, 2]

    def test_latest_missing_product_and_chosen_history_never_fall_back_or_retarget(self):
        w = self.w
        first = w.create(FIRST, [_drug("A"), _drug("B", 2)])
        latest = w.create(MIDDLE, [_drug("B")])
        for n in range(21):
            w.create(f"2027-01-{n + 1:02}", [_drug("C")], kind="temporary")
        assert w.read()["more"] and self.source()["prescription_id"] == latest["prescription_id"]
        historic = w.write("prescription.create", w.request(**_copy(w, first, NOW, [_drug("A"), _drug("B", 2)])))["record"]
        assert historic["copied_from"] == first["prescription_id"] and historic["copy_origin"]["kind"] == "history"
        assert all(m["reasons"] == ["other_copy_origin"] for m in self.matches(historic))
        manual = w.create("2026-12-20", [_drug("A"), _drug("B", 2)])
        a, b = self.matches(manual)
        assert not a["source"] and b["source"]["prescription_id"] == latest["prescription_id"]

    def test_unreadable_edition_holds_only_its_own_series_in_preview_and_saved_references(self):
        w = self.w
        target = w.create(FIRST, [_drug("A")], institution="合成　診療所")
        broken = w.create(MIDDLE, [_drug("A")], institution="合成旧院")
        sources.merge(self.db, broken["source_id"], target["source_id"], "合成の統合", expected_version=1, actor=w.actor)
        w.create(MIDDLE, [_drug("C")], department="合成別科", kind="temporary")
        self.db.execute("UPDATE pharmacy_prescription_lines SET mix_no=1 WHERE prescription_id=?",
                        (broken["prescription_id"],))
        issue = {"reason": "unreadable", "prescription_id": broken["prescription_id"],
                 "version": broken["version"], "issued_on": MIDDLE}
        assert self.choices()["unresolved"] == [{
            **issue, "institution": broken["institution"], "department": broken["department"],
            "effective_source_id": target["source_id"], "merged_institution": target["institution"],
            "merged_department": target["department"]}]
        screen = _Routes(self.db, w.actor, w.pid)
        for department, reason in (("合成 内科", "unreadable"), ("合成別科", "no_previous_regular")):
            values = w.values(NOW, [_drug("A")], department=department)
            _, refs = self.preview_and_save(screen, {"values": values})
            assert refs["unresolved"] == ([issue] if reason == "unreadable" else [])
            assert refs["matches"] == [{"position": 1, "source": None, "reasons": [reason]}]

    def test_unlinked_history_can_explain_a_hold_but_never_supply_a_row(self):
        w = self.w
        for name, broken in (("合成診療所", True), ("合成旧院", True), ("合成診療所", False)):
            with self.subTest(name=name, broken=broken):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                old = w.create(FIRST, [_drug("A")])
                key = old["prescription_id"]
                # 「合成旧院」は今回の保存まで処方元の一覧にもない。
                self.db.execute("UPDATE pharmacy_prescriptions SET source_id=NULL, institution=? WHERE prescription_id=?",
                                (name, key))
                if broken:
                    self.db.execute("UPDATE pharmacy_prescription_lines SET mix_no=1 WHERE prescription_id=?", (key,))
                reason = "unreadable" if broken else "source_unknown"
                issue = {"reason": reason, "prescription_id": key, "version": old["version"], "issued_on": FIRST}
                choices = self.choices()
                if broken:
                    assert not choices["items"] and choices["unresolved"] == [
                        {**issue, "institution": name, "department": "合成内科", "effective_source_id": None}]
                else:
                    item, = choices["items"]
                    assert not item["positions"] and item["issues"] == [issue]
                screen = _Routes(self.db, w.actor, w.pid)
                values = w.values(NOW, [_drug("A")], institution=name, department="合成 内科")
                saved, refs = self.preview_and_save(screen, {"values": values})
                assert refs["unresolved"] == [issue]
                assert refs["matches"] == [{"position": 1, "source": None, "reasons": [reason]}]
                edit = {"id": saved["prescription_id"], "expected_version": saved["version"],
                        "values": {"note": "合成訂正"}, "regular_references": {}}
                assert screen.preview(edit)["regular_references"]["unresolved"] == [issue]

    def test_unreadable_direction_holds_the_edition_before_matching_any_line(self):
        w = self.w
        w.create(FIRST, [_drug("A"), _drug("B")])
        old = w.create(MIDDLE, [_drug("A"), _drug("B")])
        self.db.execute("UPDATE pharmacy_prescription_lines SET direction='{}' WHERE prescription_id=? AND position=1",
                        (old["prescription_id"],))
        # 前回Doと同じく処方全体を候補から外す。古い定期や、読み取れる2行目だけを写さない。
        previous = w.read(previous="1")
        assert previous["previous"] == [] and previous["previous_omitted"] == "latest"
        issue = {"reason": "unreadable", "prescription_id": old["prescription_id"],
                 "version": old["version"], "issued_on": MIDDLE}
        choices = self.choices()
        assert choices["items"] == [] and choices["omitted"] == "latest"
        assert choices["unresolved"] == [{**issue, "institution": old["institution"], "department": old["department"],
                                          "effective_source_id": old["source_id"]}]
        values = w.values(NOW, [_drug("A"), _drug("B"), _drug("C")])
        _, refs = self.preview_and_save(_Routes(self.db, w.actor, w.pid), {"values": values})
        assert refs["unresolved"] == [issue]
        assert refs["matches"] == [{"position": n, "source": None, "reasons": ["unreadable"]} for n in (1, 2, 3)]

    def test_merge_does_not_transfer_an_unreadable_edition_to_another_department(self):
        w = self.w
        target = w.create(FIRST, [_drug("C")], kind="temporary")
        old = w.create(MIDDLE, [_drug("A")], institution="合成旧院", department="合成別科")
        sources.merge(self.db, old["source_id"], target["source_id"], "合成統合", expected_version=1, actor=w.actor)
        self.db.execute("UPDATE pharmacy_prescription_lines SET mix_no=1 WHERE prescription_id=?", (old["prescription_id"],))
        issue, = self.choices()["unresolved"]
        assert issue["department"] == "合成別科" and issue["merged_department"] == "合成内科"
        screen = _Routes(self.db, w.actor, w.pid)
        _, refs = self.preview_and_save(screen, {"values": w.values(NOW, [_drug("A")])})
        assert not refs["unresolved"]
        assert refs["matches"] == [{"position": 1, "source": None, "reasons": ["no_previous_regular"]}]

    def test_void_restore_and_unreadable_latest_never_fall_back_while_effective(self):
        w = self.w
        first = w.create(FIRST, [_drug("A")])
        last = w.create(MIDDLE, [_drug("B")])
        key = last["prescription_id"]
        old = self.source()
        voided = prescriptions.void(self.db, key, "entry_error", "", expected_version=last["version"], actor=w.actor)
        assert self.source()["prescription_id"] == first["prescription_id"]
        revived = prescriptions.restore(self.db, key, "合成再有効化", expected_version=voided["version"], actor=w.actor)
        assert self.source()["version"] == revived["version"] and self.source()["revision"] != old["revision"]
        with self.assertRaises(Conflict):
            w.request(**self.copy(old, [_drug("B")], [1]))
        self.db.execute("UPDATE pharmacy_prescription_lines SET direction='{}' WHERE prescription_id=?", (key,))
        result = self.choices()
        assert not any(item["positions"] for item in result["items"])
        assert any(r["reason"] == "unreadable" and r["prescription_id"] == key
                   for r in result["unresolved"] + [r for item in result["items"] for r in item["issues"]])
        self.db.execute("UPDATE pharmacy_prescription_lines SET timings='[' WHERE prescription_id=?", (key,))
        result = self.choices()
        assert not result["items"] and result["unresolved"][0]["reason"] == "unreadable"

    def test_recheck_source_date_access_and_intervening_changes_at_save(self):
        w = self.w
        old = w.create(FIRST, [_drug("A")])
        source = self.source()
        request = self.copy(source, [_drug("A")], [1])
        body = w.request(**request)
        with self.assertRaises(InvalidFields):
            w.request(**self.copy(source, [_drug("A")], [1], issued_on=MIDDLE))
        with self.assertRaises(Conflict):
            w.request(**{**request, "expected_previous_key": "source:1000"})
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.choices(allowed=set())
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            w.write("prescription.create", body, allowed=set())
        other = kit.patient(self.db, w.actor)["patient_id"]
        with self.assertRaisesRegex(ValueError, "not_found"):
            self.matches(old, patient=other)
        with self.assertRaisesRegex(ValueError, "not_found"):
            self.choices(patient=other, used=str(old["prescription_id"]))
        with self.assertRaisesRegex(ValueError, "copy_not_allowed"):
            w.request(**dict(request, values=dict(request["values"], patient_id=other)))
        w.create(MIDDLE, [_drug("Z")], kind="temporary", changes=[_item("hold", start=MIDDLE, previous=_ref(old))])
        with self.assertRaises(Conflict):
            w.write("prescription.create", body)
        assert not self.source()["positions"] and len(w.read()["items"]) == 2

    def test_unreadable_stored_change_cannot_authorize_an_older_review(self):
        w = self.w
        old = w.create(FIRST, [_drug("A")])
        temp = w.create(MIDDLE, [_drug("B")], kind="temporary")
        request = self.copy(self.source(), [_drug("A")], [1])
        approved = w.request(**request)
        for item in ({}, None, _item(start=MIDDLE, position=2, timings=[]),
                     _item("stop", previous=_ref(old), start=MIDDLE, timings=["invalid"])):
            self.db.execute("UPDATE pharmacy_prescriptions SET medication_changes=? WHERE prescription_id=?",
                            (json.dumps([item]), temp["prescription_id"]))
            result = self.choices()
            assert not result["items"] and result["unresolved"] == [{"reason": "unreadable"}]
            draft = {"values": w.values(NOW, [_drug("A")]), "regular_references": {}}
            refs = w.write("prescription.preview", draft)["regular_references"]
            assert refs["matches"] == [{"position": 1, "source": None, "reasons": ["unreadable"]}]
            assert refs["unresolved"] == result["unresolved"]
            with self.assertRaises(Conflict):
                w.write("prescription.preview", request)
            with self.assertRaises(Conflict):
                w.write("prescription.create", approved)

    def test_missing_row_of_another_prescription_cannot_revive_the_stopped_source(self):
        w = self.w
        old = w.create(FIRST, [_drug("A")])
        request = self.copy(self.source(), [_drug("A")], [1])
        approved = w.request(**request)
        stop = _item("stop", previous=_ref(old), start=MIDDLE)
        change = w.create(MIDDLE, [_drug("B")], kind="temporary", changes=[stop])
        assert self.source()["positions"] == []
        self.db.execute("UPDATE pharmacy_prescriptions SET medication_changes=? WHERE prescription_id=?",
                        (json.dumps([dict(stop, previous=_ref(old, 2), timings=[])]), change["prescription_id"]))
        event, = w.detail(change, NOW)["events"]
        assert event["issues"] == ["missing_row"]
        result = self.choices()
        assert not result["items"] and result["unresolved"] == [{"reason": "unreadable"}]
        with self.assertRaises(Conflict):
            w.write("prescription.preview", request)
        with self.assertRaises(Conflict):
            w.write("prescription.create", approved)
        draft = {"values": w.values(NOW, [_drug("A")]), "regular_references": {}}
        matches = w.write("prescription.preview", draft)["regular_references"]["matches"]
        assert matches == [{"position": 1, "source": None, "reasons": ["unreadable"]}]
        assert self.matches(w.create(NOW, [_drug("A")])) == matches

    def test_row_numbers_are_checked_against_the_referenced_edition_after_a_correction(self):
        w = self.w
        morning, evening = _drug("A"), _drug("A", 2, slots=("evening",))
        old = w.create(FIRST, [morning, evening])
        stop = _item("stop", previous=_ref(old, 2), start=MIDDLE)
        w.create(MIDDLE, [_drug("B")], kind="temporary", changes=[stop])
        edited = w.update(old, lines=[dict(evening, rp_no=1)], prep_groups=[], mixes=[])
        source = self.source()
        assert source["version"] == edited["version"] and source["positions"] == []
        assert source["rows"][0]["checks"][0]["reasons"] == ["previous_changed"]
        w.update(edited, lines=[morning], prep_groups=[], mixes=[])
        assert self.source()["positions"] == [1]

    def test_one_or_sixty_products_in_the_same_number_of_queries(self):
        w = self.w
        counts = []
        for n in (1, 60):
            w.pid = kit.patient(self.db, w.actor)["patient_id"]
            lines = [dict(_drug("A"), drug_code=str(690000001 + i), drug_name=f"合成薬{i}") for i in range(n)]
            w.create(FIRST, lines)
            current = w.create(NOW, list(reversed(lines)))
            reads = []
            self.db.set_trace_callback(lambda q: reads.append(1) if q.lstrip().upper().startswith(("SELECT", "WITH")) else None)
            try:
                matches = self.matches(current)
            finally:
                self.db.set_trace_callback(None)
            assert [m["source"]["position"] for m in matches] == list(range(n, 0, -1))
            counts.append(len(reads))
        assert counts[0] == counts[1] > 0

    def test_whole_row_previous_do_does_not_auto_return_short_term_or_replaced_drugs(self):
        w = self.w
        # E01: 定期処方に臨時薬Cが含まれる状態で通常の全行前回Doを実行し定期保存しても、次回候補でCを自動復帰させない。
        a, c = _drug("A", 1, days=28), _drug("C", 2, days=3)
        temp_c = _item("none", role="temporary", position=2, start=FIRST, ends_on="2026-12-03")
        rx1 = w.create(FIRST, [a, c], changes=[temp_c])
        assert self.source(MIDDLE)["positions"] == [1]
        whole = {"values": dict(w.values(MIDDLE, [a, c]), copied_from=rx1["prescription_id"]),
                 "expected_source_version": rx1["version"]}
        rx2 = w.write("prescription.create", w.request(**whole))["record"]
        cand = self.source(NOW)
        assert cand["prescription_id"] == rx2["prescription_id"]
        assert cand["positions"] == [1]
        assert cand["rows"][1]["status"] == "review" and cand["rows"][1]["checks"][0]["reasons"] == ["continuation_unknown"]

        # 2回連続の全行前回Doでも臨時薬Cは自動で定期復帰しない。
        whole2 = {"values": dict(w.values("2027-01-12", [a, c]), copied_from=rx2["prescription_id"]),
                  "expected_source_version": rx2["version"]}
        rx3 = w.write("prescription.create", w.request(**whole2))["record"]
        cand2 = self.source("2027-01-20")
        assert cand2["prescription_id"] == rx3["prescription_id"] and cand2["positions"] == [1]
        assert cand2["rows"][1]["checks"][0]["reasons"] == ["continuation_unknown"]

        # 明示的に「継続」と確認した版では、正規の定期薬として引き継げる。
        confirm_c = _item("none", role="continue", position=2, start="2027-01-12")
        w.update(rx3, lines=[a, c], prep_groups=[], mixes=[], medication_changes=[confirm_c])
        assert self.source("2027-01-20")["positions"] == [1, 2]

        # E05: 期間限定置換の旧行・置換行を全行前回Doで複製しても、定期薬Zだけを適格としAの2行は保留する。
        w.pid = kit.patient(self.db, w.actor)["patient_id"]
        a1 = _drug("A", 1, days=28)
        a2 = dict(_drug("A", 2, days=3), dose="2錠", daily_quantity=2, dosage={**a1["dosage"], "amount": "2", "single": "2"})
        z = _drug("Z", 3, days=28)
        rep = _item("replace", role="temporary", position=2, previous={"position": 1}, start=FIRST, ends_on="2026-12-03")
        e5_1 = w.create(FIRST, [a1, a2, z], changes=[rep])
        e5_whole = {"values": dict(w.values(MIDDLE, [a1, a2, z]), copied_from=e5_1["prescription_id"]),
                    "expected_source_version": e5_1["version"]}
        e5_2 = w.write("prescription.create", w.request(**e5_whole))["record"]
        e5_cand = self.source(NOW)
        assert e5_cand["prescription_id"] == e5_2["prescription_id"] and e5_cand["positions"] == [3]
        assert all("continuation_unknown" in e5_cand["rows"][i]["checks"][0]["reasons"] for i in (0, 1))

        # 臨時処方そのものを全行前回Doで定期登録した場合も、複製行は自動で定期候補にしない。
        w.pid = kit.patient(self.db, w.actor)["patient_id"]
        c1 = _drug("C", 1, days=3)
        t1 = w.create(FIRST, [c1], kind="temporary")
        t_whole = {"values": dict(w.values(MIDDLE, [c1]), copied_from=t1["prescription_id"]),
                   "expected_source_version": t1["version"]}
        t2 = w.write("prescription.create", w.request(**t_whole))["record"]
        t_cand = self.source(NOW)
        assert t_cand["prescription_id"] == t2["prescription_id"] and t_cand["positions"] == []
        assert t_cand["rows"][0]["checks"][0]["reasons"] == ["continuation_unknown"]

        # 複製元に同薬・同用量の定期行と臨時行が混在し、全行前回Do後に1行だけ残した場合も自動で定期復帰させない。
        w.pid = kit.patient(self.db, w.actor)["patient_id"]
        d_reg, d_tmp = _drug("D", 1, days=28), _drug("D", 2, days=3)
        dup_tmp = _item("none", role="temporary", position=2, start=FIRST, ends_on="2026-12-03")
        dup1 = w.create(FIRST, [d_reg, d_tmp], changes=[dup_tmp])
        dup_whole = {"values": dict(w.values(MIDDLE, [dict(d_tmp, rp_no=1)]), copied_from=dup1["prescription_id"]),
                     "expected_source_version": dup1["version"]}
        dup2 = w.write("prescription.create", w.request(**dup_whole))["record"]
        dup_cand = self.source(NOW)
        assert dup_cand["prescription_id"] == dup2["prescription_id"] and dup_cand["positions"] == []
        assert dup_cand["rows"][0]["checks"][0]["reasons"] == ["continuation_unknown"]

        # 2段複製で用量・時点を変えても、途中版の監査記録が欠けても、自処方の旧版を指す休止でも自動で定期復帰させない。
        w.pid = kit.patient(self.db, w.actor)["patient_id"]
        a_ch, c_ch = _drug("A", 1, days=28), _drug("C", 2, days=3)
        c_ch2 = dict(c_ch, dose="2錠", daily_quantity=2, dosage={**c_ch["dosage"], "amount": "2", "single": "2"})
        ch1 = w.create(FIRST, [a_ch, c_ch], changes=[_item("none", role="temporary", position=2, start=FIRST, ends_on="2026-12-03")])
        ch2 = w.write("prescription.create", w.request(
            values=dict(w.values(MIDDLE, [a_ch, c_ch]), copied_from=ch1["prescription_id"]), expected_source_version=ch1["version"]))["record"]
        ch3 = w.write("prescription.create", w.request(
            values=dict(w.values("2027-01-12", [a_ch, c_ch2]), copied_from=ch2["prescription_id"]), expected_source_version=ch2["version"]))["record"]
        assert self.source("2027-01-20")["positions"] == [1]
        # 途中版（v2）の監査記録が欠損した場合は未確認の全行を保留する。
        ch3_v2 = w.update(ch3, lines=[a_ch, c_ch2], prep_groups=[], mixes=[], note="v2")
        w.update(ch3_v2, lines=[a_ch, c_ch2], prep_groups=[], mixes=[], note="v3")
        orig_audited = regular_history.audited_prescriptions

        def drop_v2(db, rx, upto, **kw):
            ed = orig_audited(db, rx, upto, **kw)
            if rx["prescription_id"] == ch3["prescription_id"]:
                ed.pop(2, None)
            return ed

        with patch.object(regular_history, "audited_prescriptions", side_effect=drop_v2):
            assert self.source("2027-01-20")["positions"] == []
        # 自処方の旧版（v1）を指す休止が v3 に登録されている場合も全行複製後に保留する。
        w.pid = kit.patient(self.db, w.actor)["patient_id"]
        o_a, o_c = _drug("A", 1, days=28), _drug("C", 2, days=28)
        old1 = w.create(FIRST, [o_a, o_c])
        old2 = w.update(old1, lines=[o_a, dict(o_c, days=14)], prep_groups=[], mixes=[])
        old3 = w.update(old2, lines=[o_a, dict(o_c, days=14)], prep_groups=[], mixes=[],
                        medication_changes=[_item("hold", previous={"prescription_id": old1["prescription_id"], "version": 1, "position": 2},
                                                  start=FIRST, ends_on="2026-12-03")])
        old_copy = w.write("prescription.create", w.request(
            values=dict(w.values(MIDDLE, [o_a, dict(o_c, days=14)]), copied_from=old3["prescription_id"]),
            expected_source_version=old3["version"]))["record"]
        old_cand = self.source(NOW)
        assert old_cand["prescription_id"] == old_copy["prescription_id"] and old_cand["positions"] == [1]
        assert old_cand["rows"][1]["checks"][0]["reasons"] == ["continuation_unknown"]
