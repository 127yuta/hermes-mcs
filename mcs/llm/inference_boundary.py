"""The facility-level local-only restriction every external inference send shares (#2052).

A facility that declares ``inference.local_only: true`` in its config keeps patient information
off every external inference, evaluation and body-carrying telemetry path, however the provider
keys and cloud routes are configured. The judgment is one function read at send time and again
when a stored unit resumes, so no use — extraction, attachment OCR, semantic analysis, summary,
quality checking, audio, documents or question answering — can drift onto its own reading.

The restriction governs inference only. The normal collection of MCS posts, the integrations a
person permitted and every manual input path are unaffected, and nothing in an existing
configuration is migrated: an absent or malformed block is no restriction at all."""
from __future__ import annotations

# The refusal code cloud_send_admission classifies: a definitive stop, so the unit continues
# locally instead of waiting for a cloud that this facility never uses.
LOCAL_ONLY = "local_only"

_USES = (
    "extraction",        # 投稿の抽出
    "attachment_ocr",    # 添付の読取
    "semantic",          # 意味解析
    "summary",           # 要約
    "quality_check",     # 品質確認
    "audio",             # 音声（契約上すでに外部送信しないが、同じ判定を読む）
    "document",          # 文書
    "question_answering",  # 質問応答
)


def local_only(cfg) -> bool:
    """Whether the facility restricts patient information to local inference.

    Only an explicit boolean true restricts. A missing or malformed block restricts nothing and
    is reported by config validation, never silently treated as either choice."""
    if not isinstance(cfg, dict):
        return False
    block = cfg.get("inference")
    return isinstance(block, dict) and block.get("local_only") is True


def send_refusal(cfg):
    """The refusal code an external send stops with, or None when inference may be sent."""
    return LOCAL_ONLY if local_only(cfg) else None


def manual_path(use: str) -> str:
    """The manual route a use falls back to while the restriction holds.

    The restriction never dead-ends work: every use keeps its manual input path, and the reason
    names the setting so the operator can tell it apart from a failure."""
    assert use in _USES, use
    return ("inference.local_only が有効なため外部推論には送信しません。"
            "ローカル推論が使えない間は手入力で続けられます")


def uses():
    """The inference uses this judgment covers, for tests and documentation drift checks."""
    return _USES
