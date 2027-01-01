"""A broken receipt of one patient is not reported, or judged again, as another unit's history."""
from contextlib import nullcontext, redirect_stderr
import io
import json
import sqlite3
import time
from unittest.mock import patch

import anthropic_client
import cloud_backlog
import cloud_client
import cloud_inference
import cloud_policy
import cloud_usage_tally
from ledger import Ledger
from mcs_util import payload_hash
from semantic_testkit import _message, _patient

CFG = {'cloud_llm': {'mode': 'on', 'provider': 'anthropic', 'project_ids': [1, 2]}}
BROKEN, CLEAN = 1, 2   # patients; each has one message with the same number


class Cloud:
    """A temporary ledger and a stubbed provider: every request is answered and counted."""

    def __init__(self, path):
        self.path, self.calls = path, []
        self.client = anthropic_client.AnthropicClient

    def post(self, body, _timeout):
        self.calls.append(body)
        return 200, {}, json.dumps({
            'model': body['model'], 'stop_reason': 'end_turn',
            'content': [{'type': 'text', 'text': '{"synthetic":"answer"}'}],
            'usage': {'input_tokens': 10, 'output_tokens': 2}}).encode()

    def __enter__(self):
        cloud_inference._EVENT_LOG_STATE.clear()
        self.patches = [
            patch.object(cloud_inference, 'load_config', lambda: CFG),
            patch.object(cloud_inference.writer_lock, 'updater_state', lambda: (False, 1)),
            patch.object(cloud_policy, 'provider_key', lambda *_args: 'synthetic-key'),
            patch.object(cloud_policy, 'pricing_valid', lambda *_args, **_kwargs: True),
            patch.object(cloud_policy, 'send_route', lambda _route: True),
            patch.object(cloud_backlog, 'owner_alive', lambda: True),
            patch.object(cloud_backlog, 'request_slot', lambda *_args: nullcontext(True)),
            patch.object(anthropic_client, 'AnthropicClient',
                         lambda key, **kwargs: self.client(key, post_fn=self.post, **kwargs))]
        for item in self.patches:
            item.start()
        self.ledger = Ledger(self.path)
        for pid in (BROKEN, CLEAN):
            _patient(self.ledger, pid)
            self.ledger.save_messages([_message(pid, pid)])
        return self

    def __exit__(self, *_exc):
        self.ledger.close()
        for item in reversed(self.patches):
            item.stop()

    def unit(self, pid, key):
        return cloud_inference.CloudInferenceUnit(
            self.ledger, CFG, route='reextract', project_id=pid, message_id=pid, unit_key=key,
            deadline=time.monotonic() + 120, current=lambda: True, dispatch=lambda fn, **_kw: fn(),
            owner={'lease': 'synthetic'}, input_binding=payload_hash(key))

    def ask(self, unit, prompt):
        """(the error or answer, the logged history events) of one call."""
        log = io.StringIO()
        with redirect_stderr(log):
            try:
                outcome = unit(prompt, deadline=time.monotonic() + 60, max_tokens=100)
            except (cloud_client.CloudNotSent, cloud_inference.CloudFallback) as error:
                outcome = error
        events = [json.loads(line) for line in log.getvalue().splitlines()]
        return outcome, [event for event in events if event['event'] == 'cloud_history_read_error']

    def lose_reservation(self):
        """Leave the broken patient's settled result without its reservation."""
        with self.ledger.db:
            assert self.ledger.db.execute("DELETE FROM artifacts WHERE kind='cloud_usage_reserve' "
                                          "AND project_id=?", (BROKEN,)).rowcount == 1

    def rows(self):
        return [tuple(row) for row in self.ledger.db.execute("SELECT * FROM artifacts ORDER BY artifact_id")]


def _seeded(cloud):
    for pid in (BROKEN, CLEAN):
        outcome, events = cloud.ask(cloud.unit(pid, 'paid'), 'paid prompt')
        assert isinstance(outcome, dict) and not outcome.get('reused_response') and not events
    cloud.lose_reservation()


def _refused(cloud, unit, prompt):
    sent = len(cloud.calls)
    error, events = cloud.ask(unit, prompt)
    # The stop, its hold and its class are the same whichever receipt is broken.
    assert type(error) is cloud_client.CloudNotSent
    assert (error.kind, error.detail) == ('budget_exceeded', 'cloud_unit_unresolved')
    assert unit.refusal == ('history', 'receipt_inconsistent') and unit.possibly_sent
    assert len(cloud.calls) == sent
    return events


def test_the_log_separates_shared_totals_from_the_units_own_history(tmp_path):
    with Cloud(str(tmp_path / 'synthetic.db')) as cloud:
        _seeded(cloud)
        other, = _refused(cloud, cloud.unit(CLEAN, 'new'), 'new prompt')
        assert other['history_refusal'] == 'receipt_inconsistent'
        assert other['history_scope'] == 'shared_accounting'
        own, = _refused(cloud, cloud.unit(BROKEN, 'new'), 'new prompt')
        assert own['history_refusal'] == 'receipt_inconsistent' and 'history_scope' not in own
        # The clean patient's paid answer is still recovered without a send.
        sent = len(cloud.calls)
        answer, events = cloud.ask(cloud.unit(CLEAN, 'paid'), 'paid prompt')
        assert answer['reused_response'] is True and not events and len(cloud.calls) == sent


def test_shared_totals_refusal_is_not_judged_again_under_the_write_lock(tmp_path):
    with Cloud(str(tmp_path / 'synthetic.db')) as cloud:
        _seeded(cloud)
        unit = cloud.unit(CLEAN, 'new')
        _refused(cloud, unit, 'new prompt')
        before, statements = cloud.rows(), []
        cloud.ledger.db.set_trace_callback(statements.append)
        try:
            assert cloud_inference.supersede_refused(unit) is False
        finally:
            cloud.ledger.db.set_trace_callback(None)
        assert statements == [] and cloud.rows() == before
        # The write itself still refuses on its own check, so the early answer hides no permission.
        try:
            unit.supersede_local()
        except cloud_client.CloudError as error:
            assert error.detail == 'cloud_unit_unresolved'
        else:
            raise AssertionError('a replacement passed unverifiable totals')
        assert cloud.rows() == before


def test_the_units_own_refusal_and_the_next_call_are_still_judged(tmp_path):
    with Cloud(str(tmp_path / 'synthetic.db')) as cloud:
        _seeded(cloud)
        own, later = cloud.unit(BROKEN, 'new'), cloud.unit(CLEAN, 'new')
        _refused(cloud, own, 'new prompt')
        _refused(cloud, later, 'new prompt')
        judged = []
        with patch.object(cloud_inference.CloudInferenceUnit, 'supersede_local',
                          lambda unit, **_kwargs: judged.append(unit) or []):
            assert cloud_inference.supersede_refused(own) is False and judged == [own]
            # A later call that the unit's own receipts refuse is judged, not skipped.
            with cloud.ledger.db:
                cloud.ledger.db.execute("DELETE FROM artifacts WHERE kind='cloud_usage_reserve' "
                                        "AND project_id=?", (CLEAN,))
            _refused(cloud, later, 'new prompt')
            assert cloud_inference.supersede_refused(later) is False and judged == [own, later]


def test_unreadable_shared_totals_are_named_the_same_way(tmp_path):
    with Cloud(str(tmp_path / 'synthetic.db')) as cloud:
        _seeded(cloud)
        unit = cloud.unit(CLEAN, 'new')
        fault = anthropic_client.AnthropicError('pricing_unverified', 'usage_invalid')
        with patch.object(cloud_usage_tally, '_tally', side_effect=fault):
            error, (event,) = cloud.ask(unit, 'new prompt')
        assert type(error) is cloud_client.CloudNotSent and unit.refusal == ('history', 'unknown')
        assert event['history_scope'] == 'shared_accounting' and 'history_refusal' not in event
        assert cloud_inference.supersede_refused(unit) is False


def test_invalid_reservation_cost_is_a_shared_refusal_without_another_locked_read(tmp_path):
    with Cloud(str(tmp_path / 'synthetic.db')) as cloud:
        answer, events = cloud.ask(cloud.unit(BROKEN, 'paid'), 'paid prompt')
        assert isinstance(answer, dict) and not events
        with cloud.ledger.db:
            assert cloud.ledger.db.execute(
                "UPDATE artifacts SET meta=json_remove(meta,'$.max_cost_usd') "
                "WHERE kind='cloud_usage_reserve' AND project_id=?", (BROKEN,)).rowcount == 1
        unit = cloud.unit(CLEAN, 'new')
        before, sent = cloud.rows(), len(cloud.calls)
        error, (event,) = cloud.ask(unit, 'new prompt')
        assert type(error) is cloud_client.CloudNotSent and unit.refusal == ('history', 'unknown')
        assert unit.possibly_sent and len(cloud.calls) == sent
        assert event['error_category'] == 'value_error' and event.get('history_scope') == 'shared_accounting'
        with patch.object(cloud_inference.CloudInferenceUnit, 'supersede_local') as replace:
            assert cloud_inference.supersede_refused(unit) is False
            replace.assert_not_called()
        assert cloud.rows() == before


def test_transient_tally_errors_do_not_skip_the_normal_retry(tmp_path):
    with Cloud(str(tmp_path / 'synthetic.db')) as cloud:
        for failure in (sqlite3.OperationalError('synthetic'), ValueError('unrelated')):
            unit = cloud.unit(CLEAN, 'new')
            with patch.object(cloud_usage_tally, '_tally', side_effect=failure):
                error, (event,) = cloud.ask(unit, 'new prompt')
            assert type(error) is cloud_client.CloudNotSent and unit.possibly_sent
            assert 'history_scope' not in event and 'synthetic' not in str(event)
            assert not cloud.calls
            with patch.object(cloud_inference.CloudInferenceUnit, 'supersede_local', return_value=[]) as replace:
                assert cloud_inference.supersede_refused(unit) is False
                replace.assert_called_once()
