"""Check prior attachment deliveries before reusing a file or editing a caption."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import NamedTuple

from mcs_values import valid_hash


class _Proof(NamedTuple):
    """Named view of a same-thread identity from notify_attachment_identity."""

    part_id: str
    attachment_id: int
    sha256: str | None
    size: int | None
    name: str
    kind: str
    revision: int
    edit_only: bool
    uploaded: bool


_SEALED = ("file", "private_stage", "operator_verified")
_MANUAL = ("operator_edit", "private_operator_edit")
_FILE_KINDS = (*_SEALED, "collected", *_MANUAL)


def _edits_proven(sealed, collected, manual):
    """Each collected upload needs a later edit, and each manual edit an earlier upload."""
    # The latest collected record and earliest manual edit are the
    # strictest bounds. A witness for either covers the others on its side.
    if collected:
        last = max(p.revision for p in collected)
        if not any(p.edit_only and p.revision > last for p in sealed + manual):
            return False
    if not manual:
        return True
    first_edit = min(p.revision for p in manual)
    if any(p.uploaded and p.revision < first_edit for p in sealed + collected):
        return True
    if not collected:
        return False
    first_collected = min(p.revision for p in collected)
    return any(p.edit_only and first_collected < p.revision < first_edit for p in sealed)


@dataclass
class AttachmentHistory:
    """Receipts for one card. Unresolved attempts also count when choosing the owner."""

    latest: dict = field(default_factory=dict)
    attachment_ids: set = field(default_factory=set)
    remotes: dict = field(default_factory=dict)
    file_attachment_ids: set = field(default_factory=set)
    uncertain: set = field(default_factory=set)
    receipt_counts: dict = field(default_factory=dict)
    verified: dict = field(default_factory=dict)
    identities: dict = field(default_factory=dict)
    owner_message_id: str | None = None

    @classmethod
    def read(cls, db, card, verified, identities, *, as_parent=False):
        history = cls(verified=verified, identities=identities)
        for row in db.execute(
                """SELECT p.part_id, p.remote_id, p.payload_sha256, p.attachment_id,p.state
                   FROM notification_render_parts p
                   JOIN notification_renders r ON r.delivery_id=p.delivery_id
                   WHERE r.card_id=?
                     AND p.kind='attachment_part'
                     AND (p.state IN ('delivered','unknown')
                          OR (p.state='pending' AND r.state IN ('sending','delivered')))
                   ORDER BY r.render_rev, p.idx""", (card["card_id"],)):
            history._record(row)
        if as_parent:
            history.owner_message_id = card["message_id"]
            # A still-live parent may send later. Missing proof is not
            # permission for a reply to post that file independently.
            for row in db.execute(
                    "SELECT p.part_id,p.attachment_id FROM notification_render_parts p "
                    "JOIN notification_renders r ON r.delivery_id=p.delivery_id "
                    "WHERE r.card_id=? AND p.kind='attachment_part' "
                    "AND r.state IN ('queued','held','sending','unknown')",
                    (card["card_id"],)):
                history.uncertain.add(("part", row["part_id"]))
                history.uncertain.add(("attachment", row["attachment_id"]))
        return history

    def _record(self, row):
        pid, aid, rid = row["part_id"], row["attachment_id"], row["remote_id"]
        if row["state"] != "delivered" or not isinstance(rid, str) or not rid:
            self.uncertain.add(("part", pid))
            if type(aid) is int:
                self.uncertain.add(("attachment", aid))
            return
        sha = row["payload_sha256"]
        self.latest[pid] = (rid, sha)
        self.receipt_counts[rid] = self.receipt_counts.get(rid, 0) + 1
        self.remotes.setdefault((pid, sha), set()).add(rid)
        if type(aid) is int:
            self.attachment_ids.add(aid)
            if valid_hash(sha):
                self.file_attachment_ids.add(aid)

    def _uncertain(self, pid, aid):
        return ("part", pid) in self.uncertain or ("attachment", aid) in self.uncertain

    def tracks(self, pid, aid):
        return pid in self.latest or aid in self.attachment_ids or self._uncertain(pid, aid)

    def _proofs(self, rid):
        return [_Proof(*p) if p is not None else None for p in self.identities.get(rid, ())]

    def _matches_parent(self, entry, rid, sha):
        """Parent proof cannot hide a different or unproven upload by the reply."""
        pid, aid = entry["part_id"], entry["attachment_id"]
        if self._uncertain(pid, aid):
            return False
        own_rid, own_sha = self.latest.get(pid, (None, None))
        if not own_rid and aid not in self.attachment_ids:
            return True
        proofs = self._proofs(own_rid)
        expected = (pid, aid, entry.get("sha256"), entry.get("bytes"))
        return (own_rid == rid and own_sha == sha and bool(proofs)
                and len(proofs) == self.receipt_counts.get(own_rid)
                and self.remotes.get((pid, own_sha)) == {rid}
                and all(p is not None and p[:4] == expected and p.kind in ("file", "private_stage")
                        for p in proofs))

    def _caption_only(self, proofs, pid, aid, rid, sha):
        """Every receipt proves an unavailable-text post, with no file upload history."""
        return (sha is None and bool(proofs) and len(proofs) == self.receipt_counts.get(rid)
                and all(p is not None and p[:4] == (pid, aid, None, None)
                        and p.kind == "unavailable" for p in proofs)
                and len({p.name for p in proofs}) == 1
                and aid not in self.file_attachment_ids
                and not any(key == pid and valid_hash(old_sha) for key, old_sha in self.remotes))

    def _slack_upload(self, entry, rid, sha):
        """Prove an upload or the absence of one before preparing the next Slack file."""
        pid, aid = entry["part_id"], entry["attachment_id"]
        if self._uncertain(pid, aid):
            return False
        if not rid:
            return aid not in self.attachment_ids
        proofs = self._proofs(rid)
        if self._caption_only(proofs, pid, aid, rid, sha):
            return True
        expected = (pid, aid, entry.get("sha256"), entry.get("bytes"))
        if (not valid_hash(entry.get("sha256")) or type(entry.get("bytes")) is not int
                or entry["bytes"] < 0 or sha != entry["sha256"]
                or len(proofs) != self.receipt_counts.get(rid)
                or len(self.remotes.get((pid, sha), ())) != 1
                or any(p is None or p[:4] != expected or p.kind not in _FILE_KINDS for p in proofs)
                or len({p.name for p in proofs}) != 1):
            return False
        sealed = [p for p in proofs if p.kind in _SEALED]
        collected = [p for p in proofs if p.kind == "collected"]
        manual = [p for p in proofs if p.kind in _MANUAL]
        if not (sealed or collected and manual) or not _edits_proven(sealed, collected, manual):
            return False
        entry["name"] = (sealed or collected)[0].name
        # This flag only follows a receipt of an applied human approval.
        if any(p.kind == "operator_verified" for p in sealed):
            entry["operator_verified"] = True
        return True

    def _slack_caption(self, entry, rid, sha):
        """A Slack file id must never be used as the message id of a caption."""
        pid, aid = entry["part_id"], entry["attachment_id"]
        proofs = self._proofs(rid)
        if self._caption_only(proofs, pid, aid, rid, sha):
            entry["prior_remote_id"] = rid
            return True
        if (not proofs or len(proofs) != self.receipt_counts.get(rid)
                or any(p is None or p[:2] != (pid, aid)
                       or not (p.kind in _FILE_KINDS or p.kind == "unavailable"
                               and p.sha256 is None and p.size is None) for p in proofs)
                or len({p.name for p in proofs}) != 1
                or len({(p.sha256, p.size) for p in proofs if p.kind in _FILE_KINDS}) != 1):
            return False
        entry.update(prior_remote_id=rid, prior_kind="file")
        return True

    def bind(self, entry, *, transport, update, child=None) -> bool:
        """Set prior targets on a new entry and report whether the render may proceed."""
        pid, aid = entry["part_id"], entry["attachment_id"]
        rid, sha = self.latest.get(pid, (None, None))
        allowed = True
        if child is not None:
            allowed = child._matches_parent(entry, rid, sha)
            if entry.get("unavailable") and (rid or ("attachment", aid) in self.uncertain):
                allowed = False
        if transport == "slack" and not entry.get("unavailable"):
            if not self._slack_upload(entry, rid, sha):
                allowed = False
        if rid and entry.get("unavailable") and entry.get("caption"):
            if transport == "slack":
                if not self._slack_caption(entry, rid, sha):
                    allowed = False
            else:
                entry["prior_remote_id"] = rid
        elif rid and entry.get("sha256") and sha == entry["sha256"]:
            entry["prior_remote_id"] = rid
            if child is not None:
                entry["prior_owner_message_id"] = self.owner_message_id
            proven = self.verified.get(pid)
            if (update and child is None and proven and proven[:2] == (rid, sha)
                    and entry.get("caption") and entry["caption"] != proven[2]):
                entry["edit_only"] = True
        return allowed


def reuse_pruned_files(db, bindings):
    """Restore Slack file metadata only for the exact upload in the owner's receipts."""
    candidates = {}
    for owner, entry in bindings:
        if entry.get("unavailable"):
            rid, sha = owner.latest.get(entry["part_id"], (None, None))
            if rid and valid_hash(sha):
                candidates[entry["attachment_id"]] = (entry, sha)
    if not candidates:
        return
    for row in db.execute(
            "SELECT attachment_id,sha256,bytes FROM attachments WHERE state='pruned' "
            "AND attachment_id IN (SELECT value FROM json_each(?))",
            (json.dumps(list(candidates)),)):
        aid = row["attachment_id"]
        entry, sha = candidates[aid]
        if row["sha256"] != sha or type(row["bytes"]) is not int or row["bytes"] < 0:
            continue
        # Only the planned copy is changed. This required marker is never opened.
        del entry["unavailable"]
        entry.update(path=f"<pruned:{aid}>", sha256=sha, bytes=row["bytes"])
