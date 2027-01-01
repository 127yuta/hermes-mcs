"""#2066 訪問中の照合の検証。合成の断片だけを使う。"""
import visit_record_collation as vc


def test_consent_is_purpose_specific_and_recording_does_not_cover_diarization():
    consents = {"recording": {"granted": True}}
    assert vc.consent_allows(consents, "voice", "recording") is True
    assert vc.consent_allows(consents, "voice", "speaker_diarization") is False  # 別同意が要る
    assert vc.consent_allows(consents, "voice", "secondary_use") is False  # 別目的は不可
    consents["speaker_diarization"] = {"granted": True}
    consents["secondary_use"] = {"granted": True}
    assert vc.consent_allows(consents, "voice", "speaker_diarization") is True
    assert vc.consent_allows({}, "voice", "recording") is False


def test_collation_states_are_separate():
    assert vc.collation_state({"installed": False}) == "not_installed"
    assert vc.collation_state({"run": False}) == "not_run"
    assert vc.collation_state({"run": True, "error": True}) == "match_failed"
    assert vc.collation_state({"run": True, "matches": False}) == "mismatch"
    assert vc.collation_state({"run": True, "matches": True}) == "matched"


def test_unknown_speaker_duplicate_corrected_mismatch_are_on_hold():
    assert vc.adoption_hold({"speaker": "unknown"}) == "unknown_speaker"
    assert vc.adoption_hold({"speaker": "patient", "duplicate": True}) == "duplicate"
    assert vc.adoption_hold({"speaker": "patient", "corrected": True}) == "corrected"
    assert vc.adoption_hold({"speaker": "patient", "quantity_mismatch": True}) == "quantity_mismatch"
    assert vc.adoption_hold({"speaker": "patient"}) is None


def test_fields_save_with_source_and_version_only():
    frag = {"text": "合成", "source_id": "s1", "source_version": "v1"}
    out = vc.save_field(frag, "memo")
    assert out["source_version"] == "v1"
    assert vc.save_field({"text": "x", "source_id": "s1"}, "memo") is None  # 版なしは保存しない


def test_offline_manual_entry_stays_explicit_and_no_device_residue():
    assert vc.offline_entry_state(False) == "unsaved_manual"  # 未保存を明示
    assert vc.offline_entry_state(True) == "saved"
    assert vc.device_residue_after_resume() == ()
