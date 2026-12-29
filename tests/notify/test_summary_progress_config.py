"""Private summary clicks retain the configured extraction generation in patient context navigation."""
import notify_action_views
import notify_views
from notify_testkit import CFG, NOW, ORIGIN, _delivered_card, _token_for, led

__all__ = ["led"]


def test_private_summary_click_passes_current_config(led, monkeypatch):
    spec = _delivered_card(led)
    cfg = {**CFG, "local_llm": {"model": "synthetic-model"},
           "extract": {"patient_context": {"enabled": True, "publication": True}}}
    seen = []
    original = notify_views.patient_context_list

    def capture(db, project_id, section, *, cfg, **kwargs):
        seen.append((project_id, section, cfg))
        return original(db, project_id, section, cfg=cfg, **kwargs)

    monkeypatch.setattr(notify_views, "patient_context_list", capture)
    card = dict(led.db.execute("SELECT * FROM notification_cards").fetchone())
    result = notify_action_views._act_view(
        led.db, {"actor": "discord:1001", "origin": dict(ORIGIN, message_id="m-9")},
        card, "summary", {}, NOW, cfg=cfg, params={"token": _token_for(spec, "summary")},
    )
    assert result["action"] == "list"
    assert seen == [(card["project_id"], "background", cfg)]
