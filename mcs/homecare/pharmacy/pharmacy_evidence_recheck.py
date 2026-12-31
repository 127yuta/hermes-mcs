"""処方作業の再開時に、採用した根拠の変更だけを対象・軸ごとに返す。"""
from collections import defaultdict
from datetime import datetime
from math import isfinite

AXES = ("packaging", "dates", "current_quantity", "old_packet_impact")
_SCOPES = {"prescriptions": AXES, "counts": AXES[2:3], "observations": AXES[3:],
           "inquiries": AXES, "changes": AXES, "visits": AXES[1:], "supply": AXES[1:3]}
_KEYS = {"prescriptions": "prescription_id", "counts": "item_key", "observations": "observation_id",
         "inquiries": "inquiry_id", "changes": "change_id", "visits": "visit_id"}
_GROUPS = {"shared_group_ids": "propagated_shared_group", "shared_rp_ids": "propagated_shared_rp"}
_RANK = {"unchanged": 0, "changed": 1, "uncomparable": 2}
_CHECKED = {"confirmed_at", "checked_at", "rechecked_at", "reviewed_at", "last_verified_at"}
_ANSWER = "version status answered_at answer_digest reflected_version reflected_scope cancelled_at withdrawn"
_COUNT = {"quantity_changed": "quantity remaining", "unit_changed": "unit", "scope_changed": "scope confirmed_scope candidate_lines",
          "place_changed": "storage place place_kind", "version_changed": "version effective_version valid_version visit_version",
          "observed_at_changed": "observed_at recorded_at visit_date",
          "count_state_changed": "reuse taken_at taken_quantity recounted_on recount_unclear recount_order_revision cleared reasons removals"}


def _id(value):
    return type(value) is int or isinstance(value, str) and bool(value.strip())


def linked_positions(targets):
    """保存位置ごとに、調剤群・混合・剤を共有して直接・間接につながる位置の集合を返す。"""
    # 調剤群と剤は同じ番号でも別なので、種類を添えて引く。
    keys = {t["position"]: [(field, value) for field in _GROUPS for value in t[field]] for t in targets}
    members = defaultdict(list)
    for position, items in keys.items():
        for key in items:
            members[key].append(position)
    linked = {}
    for start in keys:
        if start in linked:
            continue
        found, queue = {start}, [start]
        for position in queue:
            for key in keys[position]:
                for peer in members.pop(key, ()):
                    if peer not in found:
                        found.add(peer)
                        queue.append(peer)
        linked.update(dict.fromkeys(found, frozenset(found)))
    return linked


def _stamp(value):
    if type(value) in (int, float) and isfinite(value):
        return True, value
    dt = datetime.fromisoformat(value)
    return (True, dt.timestamp()) if dt.tzinfo else (False, dt)


def _boundary(a, b):
    for key, why in (("patient_id", "patient_changed"), ("staff_id", "staff_changed"), ("staff_role", "role_changed")):
        if not _id(a.get(key)) or type(a[key]) is not type(b.get(key)) or a[key] != b[key]:
            return why
    for snap in (a, b):
        if snap.get("authorized") is not True or snap.get("permission_revoked"):
            return "permission_revoked"
        if snap.get("source_in_scope") is not True or not _id(snap.get("source_key")) or a.get("source_key") != b.get("source_key"):
            return "out_of_source_scope"
        if snap.get("registered") is not True:
            return "unregistered"
        status = snap.get("fetch_status")
        if status != "ok":
            return {"forbidden": "permission_revoked", "out_of_scope": "out_of_source_scope", "stale": "stale_response",
                    "unregistered": "unregistered"}.get(str(status), "fetch_failed")
    bounds = [v for v in (a.get("request_seq"), a.get("response_seq"), b.get("request_seq"), b.get("min_response_seq")) if v is not None]
    seq = b.get("response_seq")
    if (bounds or seq is not None) and (not all(type(n) is int for n in [*bounds, seq]) or any(seq < n for n in bounds)):
        return "stale_response"
    if b.get("fetched_at") is not None or b.get("resumed_at") is not None:
        try:
            aware, when = _stamp(b.get("fetched_at"))
            dates = (b.get("resumed_at"), a.get("captured_at"))
            if any(zone != aware or when < t for zone, t in map(_stamp, (v for v in dates if v is not None))):
                return "stale_response"
        except (ValueError, TypeError, OverflowError):
            return "stale_response"


def _rows(seq):
    if not isinstance(seq, (list, tuple)) or not all(isinstance(r, dict) for r in seq):
        raise ValueError("invalid_evidence")
    return seq


def _ids(values):
    if not isinstance(values, (list, tuple, set, frozenset)) or not all(map(_id, values)):
        raise ValueError("invalid_evidence")
    return set(values)


def _position(row, key="line_no"):
    return row.get(key) if row.get(key) is not None else row.get("position" if key == "line_no" else "line_no")


def _match(row, targets, links, rx=None):
    hits = _ids(row.get("target_ids", ())) & targets.keys()
    for field in _GROUPS.keys() & row.keys():
        shared = _ids(row[field])
        hits.update(k for k, t in targets.items() if shared.intersection(t.get(field, ())))
    refs = [*_rows(row.get("targets", ())), *_rows((row.get("packet") or {}).get("members", ()))]
    if "candidate_lines" in row:
        owner = row.get("prescription_id", rx)
        for line in row["candidate_lines"]:
            ref = line if isinstance(line, dict) else {"line_no": line}
            if not _id(ref.get("prescription_id", owner)) or not _id(_position(ref)):
                raise ValueError("ambiguous_source")
            refs.append({"prescription_id": owner, **ref})
    elif not refs and not any(k in row for k in ("target_ids", "targets")):
        refs = [dict(row, prescription_id=row[k]) for k in ("prescription_id", "reflected_prescription_id",
                                                             "basis_prescription_id") if row.get(k) is not None] or [row]
    for item in (row, *refs):
        if _id(item.get("item_key")):
            hits.update(k for k, t in targets.items() if item["item_key"] == t.get("item_key"))
            hits.update(links.get(item["item_key"], ()))
    for ref in refs:
        rid, line, drug = ref.get("prescription_id"), _position(ref), ref.get("drug_key")
        field = "position" if ref.get("line_no") is None else "line_no"
        if _id(rid) or _id(drug):
            hits.update(k for k, t in targets.items() if (rid is None or _id(rid) and rid == t.get("prescription_id"))
                        and (line is None or _id(line) and line == _position(t, field))
                        and (drug is None or _id(drug) and drug == t.get("drug_key")))
    return hits


def _fields(row, names):
    return tuple(row.get(k) for k in names.split())


def _index(snap, section, targets, links, visits, days):
    raw = snap.get(section)
    state = raw.get("state") if isinstance(raw, dict) else "known" if raw is not None else "missing"
    if state != "known":
        raise ValueError({"missing": "source_missing", "forbidden": "source_forbidden", "unfetched": "source_unfetched",
                          "out_of_scope": "out_of_source_scope"}.get(str(state), "source_unavailable"))
    items, indexed, seen = raw.get("items") if isinstance(raw, dict) else raw, {}, set()
    rx = raw.get("prescription_id") if isinstance(raw, dict) else None
    for row in _rows(items):
        field = _KEYS.get(section) or ("adjustment_id" if "adjustment_id" in row else "observation_id")
        key = field, row.get(field)
        if not _id(key[1]) or key in indexed and section != "inquiries":
            raise ValueError("invalid_evidence")
        tids = _match(row, targets, {} if section == "counts" else links, rx if rx is not None else snap.get("prescription_id"))
        if section == "counts":
            links[key[1]].update(tids)
        if section in ("observations", "counts") and _id(row.get("visit_id")):
            visits[row["visit_id"]].update(tids)
        if section == "visits":
            tids.update(visits[key[1]] & targets.keys())
        if section == "prescriptions" and _id(row.get("issued_on")):
            days[row.get("source_key", snap["source_key"]), row["issued_on"]].update(tids)
        if section == "observations" and row.get("supersedes") is not None:
            parent = row["supersedes"]
            if not _id(parent) or parent in seen or parent == key[1]:
                raise ValueError("invalid_evidence")
            seen.add(parent)
        if key in indexed:
            other, matched = indexed[key]
            ids = {v for v in (row.get("reflected_prescription_id"), other.get("reflected_prescription_id")) if v is not None}
            if _fields(row, _ANSWER) != _fields(other, _ANSWER) or len(ids) > 1:
                raise ValueError("inquiry_conflict")
            row = dict(other, reflected_prescription_id=next(iter(ids), None))
            tids.update(matched)
        indexed[key] = row, tids
    return indexed


def _unique(rows, field, numbered=False):
    result = {r.get(field, i if numbered else None): r for i, r in enumerate(_rows(rows), 1)}
    if len(result) != len(rows) or not all(map(_id, result)):
        raise ValueError("invalid_evidence")
    return result


def _diff(section, a, b):
    old, new = a or {}, b or {}
    if section == "counts":
        left, right = (_unique(r.get("uses", ()), "use_id") for r in (old, new))
        if not a or not b:
            return ["count_added" if b else "evidence_cancelled"]
        reasons = [r for r, names in _COUNT.items() if _fields(a, names) != _fields(b, names)]
        if left != right:
            cancelled = any(u.get("cancelled_at") and not left.get(k, {}).get("cancelled_at") for k, u in right.items())
            reasons.append("use_cancelled" if cancelled else "uses_changed")
        if _fields(a, "removed visit_status") != _fields(b, "removed visit_status"):
            reasons.append("evidence_cancelled" if b.get("removed") or b.get("visit_status") == "cancelled" else "count_state_changed")
        return reasons
    if section == "inquiries":
        if a and b and _fields(a, _ANSWER + " reflected_prescription_id") == _fields(b, _ANSWER + " reflected_prescription_id"):
            return []
        if not b or b.get("withdrawn") or b.get("cancelled_at") or b.get("status") == "withdrawn":
            return ["inquiry_cancelled"]
        if b.get("status") in ("answered", "answered_pending") or b.get("status") == "sent" and b.get("answered_at"):
            return ["inquiry_answered_pending"]
        return ["inquiry_partial_answer" if b.get("status") == "partial" else "inquiry_changed" if a else "inquiry_added"]
    if section == "observations":
        if not a or not b or b.get("cancelled") and not old.get("cancelled"):
            return ["observation_added" if not a and not new.get("cancelled") else "observation_cancelled"]
        before, after = a.get("packet") or {}, b.get("packet") or {}
        members = [sorted(_rows(p.get("members", ())), key=lambda r: repr(sorted(r.items()))) for p in (before, after)]
        reasons = ["packet_members_changed"] if members[0] != members[1] else []
        if before.get("packets_per_dose") != after.get("packets_per_dose"):
            reasons.append("packets_per_dose_changed")
        if _fields(a, "observed_at recorded_visit_date visit_date") != _fields(b, "observed_at recorded_visit_date visit_date"):
            reasons.append("observed_at_changed")
        if b.get("stale") and not a.get("stale"):
            reasons.append("observation_stale")
        names = "starts_on ends_on timing result place place_kind source current witnessed targets stale cancelled visit_cancelled"
        names += " version current_visit_version impact_digest"
        if _fields(a, names) != _fields(b, names) or _fields(before, "starts_on ends_on") != _fields(after, "starts_on ends_on"):
            reasons.append("old_packet_revised")
        return reasons
    if not b or b.get("status") == "cancelled" and old.get("status") != "cancelled":
        return ["evidence_cancelled"]
    if section == "prescriptions":
        fields = (("instruction_version instruction_digest receipt_instruction", "receipt_instruction_changed"),
                  ("issued_on voided_at cancelled status prep_groups mixes instructions onetime rp_numbers", "prescription_changed"),
                  ("medication_changes superseded_by paper_origin dispensed_on source_id", "prescription_changed"),
                  ("received_at prescription_kind institution department prescriber issued_on_basis", "prescription_changed"),
                  ("lines", "lines_changed"), ("version content_digest", "prescription_changed"))
        return ["prescription_added"] if not a else next(([r] for f, r in fields if _fields(a, f) != _fields(b, f)), [])
    if section == "visits":
        visit = "visit_date status state leftover_none has_report visit_version check_version record_version target_ids"
        return ["visit_changed"] if not a or _fields(a, visit) != _fields(b, visit) else []
    if all(old.get(k) == new.get(k) for k in (old.keys() | new.keys()) - _CHECKED):
        return []
    if section == "supply":
        return ["supply_changed"]
    if b.get("cancelled") or b.get("voided_at"):
        return ["evidence_cancelled"]
    if b.get("retroactive") or b.get("kind") == "retroactive_correction":
        return ["retroactive_correction"]
    new_kind = {"stop": "new_discontinuation", "discontinuation": "new_discontinuation", "future_change": "future_change_added"}
    return ["change_updated" if a else new_kind.get(b.get("kind"), "change_added")]


def _compare(a, b, targets, board):
    links, visits, failed = defaultdict(set), defaultdict(set), set()
    for section, axes in _SCOPES.items():
        selected = {k for k, t in targets.items() if section in t.get("adopted_sources", _SCOPES)}
        if not selected and targets and section not in ("counts", "observations"):
            continue
        try:
            left = _index(a, section, targets, links, visits, days := defaultdict(set))
            right = _index(b, section, targets, links, visits, defaultdict(set))
            for key in sorted(left.keys() | right.keys(), key=repr):
                old, before = left.get(key, (None, set()))
                new, after = right.get(key, (None, set()))
                scope = set().union(*(_ids(r.get("axes", ())) for r in (old, new) if r)) or axes
                if set(scope) - set(AXES):
                    raise ValueError("invalid_evidence")
                tids = before | after
                if (section == "visits" and failed & {"observations", "counts"}
                        or section == "observations" and "counts" in failed
                        and any("item_key" in t for r in (old, new) if r for t in r.get("targets", ()))):
                    raise ValueError("ambiguous_source")
                try:
                    reasons = _diff(section, old, new) or (["scope_changed"] if before != after else [])
                except (ValueError, TypeError, AttributeError):
                    reasons = ["invalid_evidence"]
                if section == "prescriptions":
                    if not old:
                        peers = days.get((new.get("source_key", b["source_key"]), new.get("issued_on")), set())
                        if peers or new.get("same_day_sheet"):
                            reasons = ["same_day_sheet_added"]
                            tids.update(peers)
                    elif reasons == ["lines_changed"]:
                        def affected(rx):
                            rows = _rows(rx.get("lines", ()))
                            field = "position" if rows and all(_id(r.get("position")) for r in rows) else "line_no"
                            indexed = _unique(rows, field, numbered=True)
                            return {k: indexed.get(_position(targets[k], field)) for k in tids}
                        l_rows, r_rows = affected(old), affected(new)
                        tids = {k for k in tids if l_rows[k] is None or l_rows[k] != r_rows[k]}
                        reasons = ["prescription_changed"]
                ref = {"kind": "count" if section == "counts" else key[0].removesuffix("_id"), "id": key[1]}
                for tid in tids & selected:
                    for axis in scope:
                        if reasons:
                            cell = board[tid][axis]
                            status = "uncomparable" if "invalid_evidence" in reasons else "changed"
                            cell["status"] = max(cell["status"], status, key=_RANK.get)
                            cell["reasons"].extend(r for r in reasons if r not in cell["reasons"])
                            cell["evidence_refs"].append(ref)
        except (ValueError, TypeError, AttributeError, KeyError) as exc:
            if not targets:
                raise
            failed.add(section)
            for tid in selected:
                for axis in axes:
                    board[tid][axis].update(status="uncomparable", reasons=[str(exc) if type(exc) is ValueError else "invalid_evidence"],
                                            evidence_refs=[])


def _summarize(targets, board):
    groups = {key: defaultdict(list) for key in _GROUPS}
    for k, target in targets.items():
        for field, buckets in groups.items():
            for group in _ids(target.get(field, ())):
                buckets[group].append(k)
    for axis in AXES:
        direct = {k: axes[axis]["status"] for k, axes in board.items()}
        for src in sorted((k for k in direct if direct[k] != "unchanged"), key=repr):
            queue, seen = [src], {src}
            for k in queue:
                peers = {p: reason for field, reason in _GROUPS.items()
                         for group in targets[k].get(field, ()) for p in groups[field][group] if p not in seen}
                seen.update(peers)
                queue.extend(peers)
                for dest, reason in peers.items():
                    if _RANK[direct[dest]] < _RANK[direct[src]]:
                        cell = board[dest][axis]
                        cell["status"] = max(cell["status"], direct[src], key=_RANK.get)
                        cell["propagated_from"].append(src)
                        if reason not in cell["reasons"]:
                            cell["reasons"].append(reason)
    rows = {}
    for k, axes in board.items():
        keep = {ax: cell["status"] == "unchanged" for ax, cell in axes.items()}
        rows[k] = dict(target_id=k, axes=axes, status=max((v["status"] for v in axes.values()), key=_RANK.get),
                       recheck_pending_proposals=not all(keep.values()), preserve_confirmed_manual=keep,
                       invalidated_axes=[ax for ax in AXES if not keep[ax]],
                       confirmed_manual_preserved=[ax for ax in AXES if keep[ax] and ax in targets[k].get("confirmed_manual_axes", ())])
    for buckets in groups.values():
        for group, ids in buckets.items():
            scope = {ax: dict(status=max((board[k][ax]["status"] for k in ids), key=_RANK.get),
                              affected_targets=[k for k in ids if ax in rows[k]["invalidated_axes"]]) for ax in AXES}
            buckets[group] = dict(target_ids=ids, axes=scope, status=max((rows[k]["status"] for k in ids), key=_RANK.get))
    return rows, dict(groups["shared_group_ids"]), dict(groups["shared_rp_ids"])


def compare_snapshots(adopted, current):
    """中断時に採用した対象に限り、復帰後の記録を照合する。"""
    closed = dict(status="uncomparable", comparable=False, revision_changed=None, targets={}, groups={}, shared_rps={})
    try:
        if reason := _boundary(adopted, current):
            return dict(closed, boundary_reasons=[reason])
        targets = _unique(adopted["targets"], "target_id")
        for item in targets.values():
            if _ids(item.get("confirmed_manual_axes", ())) - set(AXES) or _ids(item.get("adopted_sources", ())) - _SCOPES.keys():
                raise ValueError
        board = {k: {axis: dict(status="unchanged", reasons=[], evidence_refs=[], propagated_from=[]) for axis in AXES}
                 for k in targets}
        _compare(adopted, current, targets, board)
        rows, groups, rps = _summarize(targets, board)
    except (TypeError, ValueError, AttributeError, KeyError):
        return dict(closed, boundary_reasons=["invalid_snapshot"])
    status = max((r["status"] for r in rows.values()), key=_RANK.get, default="unchanged")
    changed = adopted.get("revision") != current.get("revision") if status != "uncomparable" else None
    return dict(status=status, comparable=status != "uncomparable", revision_changed=changed,
                boundary_reasons=[], targets=rows, groups=groups, shared_rps=rps)
