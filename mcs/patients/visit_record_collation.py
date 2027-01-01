"""訪問中の音声・メモ・写真と事前候補を同じ記録欄で照合する契約（#2066）。

本人・家族・職員の発言と既存4系統の根拠を区別し、音声・話者分離・写真の目的と同意を
別々に確認する。不明話者・重複・訂正・数量不一致は採用保留とし、引用元と版を欄単位で
同時保存する。ローカル推論の停止や圏外では手入力を維持して未保存を明示し、帰局後の再開で
端末に患者資料を残さない。録音同意だけで話者分離や別目的利用を許可しない。
"""
from __future__ import annotations

# 発言者の区別。本人・家族・職員と不明話者を分ける。
SPEAKERS = ("patient", "family", "staff", "unknown")

# 系統の根拠。音声・メモ・写真・事前候補を区別する。
EVIDENCE_KINDS = ("voice", "memo", "photo", "prior_candidate")

# 同意の種類。別々に確認し、録音同意で話者分離や別目的を許可しない。
CONSENT_KINDS = ("recording", "speaker_diarization", "photo", "secondary_use")

# 採用保留の理由。
HOLD_REASONS = ("unknown_speaker", "duplicate", "corrected", "quantity_mismatch")


# 証拠の種類と同意の鍵の対応。音声の録音同意は recording で、話者分離や別目的は別。
_CONSENT_KEY = {"voice": "recording", "photo": "photo"}


def consent_allows(consents, kind, purpose):
    """目的と同意を別々に確認する。同意のない種類・目的は使えない。"""
    if not isinstance(consents, dict):
        return False
    grant = consents.get(_CONSENT_KEY.get(kind, kind))
    if not isinstance(grant, dict) or grant.get("granted") is not True:
        return False
    if purpose == "secondary_use" and consents.get("secondary_use", {}).get("granted") is not True:
        return False  # 録音同意だけで別目的利用を許可しない
    if kind == "voice" and purpose == "speaker_diarization":
        return consents.get("speaker_diarization", {}).get("granted") is True
    return True


def collation_state(entry):
    """照合の状態。未導入・未実行・照合失敗・実行して不一致を区別する。"""
    if not isinstance(entry, dict):
        return "not_run"
    if entry.get("installed") is False:
        return "not_installed"
    if entry.get("run") is not True:
        return "not_run"
    if entry.get("error") is True:
        return "match_failed"
    if entry.get("matches") is False:
        return "mismatch"
    return "matched"


def adoption_hold(fragment):
    """不明話者・重複・訂正・数量不一致は採用保留。理由を返す。"""
    if not isinstance(fragment, dict):
        return "unknown_speaker"
    if fragment.get("speaker") == "unknown":
        return "unknown_speaker"
    if fragment.get("duplicate") is True:
        return "duplicate"
    if fragment.get("corrected") is True:
        return "corrected"
    if fragment.get("quantity_mismatch") is True:
        return "quantity_mismatch"
    return None


def save_field(fragment, field):
    """引用元と版を欄単位で同時保存する。版のない引用は保存しない。"""
    if not fragment.get("source_id") or not fragment.get("source_version"):
        return None
    return {"field": field, "text": fragment.get("text"), "source_id": fragment["source_id"],
            "source_version": fragment["source_version"]}


def offline_entry_state(saved):
    """ローカル推論の停止や圏外では手入力を維持して未保存を明示する。"""
    return "saved" if saved is True else "unsaved_manual"


def device_residue_after_resume():
    """帰局後の再開で端末に患者資料を残さない明示。"""
    return ()
