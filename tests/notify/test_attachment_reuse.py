"""Prove Slack file reuse across collected receipts, edits and reply histories."""
import pytest

from notify_attachment_reuse import AttachmentHistory


def _entry():
    return {"part_id": "attach:0001", "attachment_id": 1, "name": "caption.txt",
            "sha256": "a" * 64, "bytes": 9, "caption": "synthetic"}


def _history(*events):
    entry = _entry()
    pid, sha = entry["part_id"], entry["sha256"]
    proofs = [(pid, 1, sha, 9, "original.txt", kind, revision, edit, upload)
              for kind, revision, edit, upload in events]
    return AttachmentHistory(
        latest={pid: ("remote", sha)}, attachment_ids={1}, remotes={(pid, sha): {"remote"}},
        file_attachment_ids={1}, receipt_counts={"remote": len(proofs)},
        identities={"remote": proofs}, owner_message_id="parent")


@pytest.mark.parametrize("collected,native,manual,allowed", [
    (1, 2, 3, True),
    (2, 2, 3, False),  # a native edit must follow collection
    (1, 3, 3, False),  # and precede the manual edit
    (1, 4, 3, False),
    (4, 2, 3, False),
])
def test_collected_upload_requires_an_intervening_native_edit(collected, native, manual, allowed):
    history = _history(("collected", collected, False, False),
                       ("file", native, True, False),
                       ("operator_edit", manual, True, False))
    entry = _entry()
    assert history.bind(entry, transport="slack", update=True) is allowed
    if allowed:
        assert entry["name"] == "original.txt" and entry["prior_remote_id"] == "remote"


def test_parent_does_not_hide_an_uncertain_reply_upload():
    parent = _history(("file", 1, False, True))
    child = AttachmentHistory()
    entry = _entry()
    assert parent.bind(entry, transport="slack", update=False, child=child)
    assert entry["prior_owner_message_id"] == "parent"
    child.uncertain.add(("attachment", 1))
    assert not parent.bind(_entry(), transport="slack", update=False, child=child)
