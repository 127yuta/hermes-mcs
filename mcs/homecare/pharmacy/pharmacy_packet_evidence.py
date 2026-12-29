"""#1777 の現物観察・実包契約から変更対象薬の実包根拠を読取専用で照合し、包数候補と未確認を分離する。"""
from __future__ import annotations

from collections import defaultdict

import homecare_links
import homecare_records as records
from mcs_util import positive
import pharmacy_home_observations as home
from pharmacy_state_comparisons import unobserved
from pharmacy_usage import TIMING_WORDS

_LINE_KEYS = ("prescription_id", "prescription_version", "position", "instruction_version")
_TIMING_ORDER = {name: idx for idx, name in enumerate(TIMING_WORDS)}
_UNKNOWN_PLACES = {"不詳", "場所不明", "確認できず", "?", "？"}
_CONFLICT_NON_PACKET = {"empty_packet", "unclear_result"}
_DIRECT_SET_PLACE = {"legacy_without_packet", "packet_count_unknown", "timing_unknown"}


def _line_sort(key):
    return (key[0], key[1], key[2], -1 if key[3] is None else key[3])


def _line_dict(key):
    return dict(zip(_LINE_KEYS, key))


def _unique_refs(refs):
    return list({(r["observation_id"], r["version"]): r for r in sorted(refs, key=lambda r: (r["observation_id"], r["version"]))}.values())


def _try_line_key(item):
    return tuple(item[k] for k in _LINE_KEYS) if isinstance(item, dict) and set(item) == set(_LINE_KEYS) and all(positive(item[k]) for k in _LINE_KEYS[:3]) and (item["instruction_version"] is None or positive(item["instruction_version"])) else None


def _normalize_inputs(target_lines, slots):
    keys = {_try_line_key(item) for item in target_lines} if isinstance(target_lines, (list, tuple)) and target_lines else {None}
    if None in keys or not isinstance(slots, (list, tuple)) or not slots:
        raise records.InvalidFields(["target_lines" if None in keys else "slots"])
    seen = set()
    for s in slots:
        pair = ((s["day"], s["timing"]) if isinstance(s, dict) and set(s) == {"day", "timing"}
                else tuple(s) if isinstance(s, (list, tuple)) and len(s) == 2 else None)
        if not pair or not records.calendar_date(pair[0]) or pair[1] not in TIMING_WORDS:
            raise records.InvalidFields(["slots"])
        seen.add(pair)
    return sorted(keys, key=_line_sort), sorted(seen, key=lambda p: (p[0], _TIMING_ORDER[p[1]]))


def _place_key(row):
    cleaned = row["place"].strip() if isinstance(row.get("place"), str) else ""
    return None if not cleaned or unobserved(cleaned.casefold()) or cleaned in _UNKNOWN_PLACES else (row.get("place_kind") or "other", cleaned)


def _obs_ref(row):
    p = row.get("packet")
    return {"observation_id": row["observation_id"], "version": row["version"], "packet_id": p.get("packet_id") if isinstance(p, dict) else None}


def _match_targets_list(row, target_set):
    matched = set()
    for t in row.get("targets") or ():
        if t.get("prescription_id") is not None:
            base = (t.get("prescription_id"), t.get("prescription_version"), t.get("position"))
            matched.update({(*base, t["instruction_version"])} & target_set if "instruction_version" in t else (k for k in target_set if k[:3] == base))
    return sorted(matched, key=_line_sort)


def _match_row_targets(row, target_set):
    packet = row.get("packet")
    if isinstance(packet, dict) and isinstance(packet.get("members"), list):
        members = [_try_line_key(m) for m in packet["members"]]
        if any(m is None for m in members):
            return [], ()
        mt = tuple(sorted(set(members), key=_line_sort))
        return [k for k in mt if k in target_set], mt
    return _match_targets_list(row, target_set), ()


def _unconfirmed_reason(row, member_tuple):
    start, end, packet = row.get("starts_on", ""), row.get("ends_on", ""), row.get("packet")
    for failed, reason in ((row.get("stale") or row.get("visit_cancelled"), "stale_observation"), (not (records.calendar_date(start) and records.calendar_date(end) and start <= end), "period_unknown"),
                           (row.get("timing") not in TIMING_WORDS, "timing_unknown"), (_place_key(row) is None, "place_unknown"), (row.get("source") != "direct", "not_direct"),
                           (row.get("result") == "empty", "empty_packet"), (row.get("result") != "set", "unclear_result"), (not isinstance(packet, dict), "legacy_without_packet"),
                           (isinstance(packet, dict) and packet.get("packets_per_dose") is None, "packet_count_unknown")):
        if failed:
            return reason
    count, ps, pe = packet.get("packets_per_dose"), packet.get("starts_on"), packet.get("ends_on")
    return None if (isinstance(packet.get("packet_id"), str) and packet["packet_id"] and type(count) is int and 1 <= count <= 20
                    and member_tuple and records.calendar_date(ps) and records.calendar_date(pe) and start <= ps <= pe <= end) else "unclear_result"


def _slot_ranges(row, slots):
    start, end, timing = row.get("starts_on", ""), row.get("ends_on", ""), row.get("timing")
    if not (records.calendar_date(start) and records.calendar_date(end) and start <= end):
        return None, [], (timing not in TIMING_WORDS or any(s[1] == timing for s in slots))
    obs_slots, packet = [s for s in slots if start <= s[0] <= end and (timing not in TIMING_WORDS or s[1] == timing)], row.get("packet")
    if isinstance(packet, dict) and records.calendar_date(packet.get("starts_on")) and records.calendar_date(packet.get("ends_on")) and start <= packet["starts_on"] <= packet["ends_on"] <= end:
        ps, pe = packet["starts_on"], packet["ends_on"]
        return [s for s in obs_slots if ps <= s[0] <= pe], [s for s in obs_slots if not (ps <= s[0] <= pe)], True
    return obs_slots, [], True


def _add_unconf(place_unconf, top_unconf, pkey, day, timing, reason, targets, refs):
    rec = {"day": day, "timing": timing, "reason": reason, "target_lines": [_line_dict(k) for k in targets], "observations": _unique_refs(refs)}
    if pkey is not None:
        place_unconf[pkey].append(rec)
    top_unconf.append({**rec, "place_kind": pkey[0] if pkey else None, "place": pkey[1] if pkey else None})


def _overlap_closure(all_place_refs):
    target_places = defaultdict(set)
    for _, pk, _, ms, _ in all_place_refs:
        for k in ms:
            target_places[k].add(pk)
    overlap = {k for k, pks in target_places.items() if len(pks) > 1}
    ov_idx = {i for i, (_, _, _, ms, _) in enumerate(all_place_refs) if overlap.intersection(ms)}
    while ov_idx:
        ov_targets, ov_pm = {k for i in ov_idx for k in all_place_refs[i][3]}, defaultdict(set)
        for i in ov_idx:
            ov_pm[all_place_refs[i][1]].update(all_place_refs[i][2])
        added = {j for j, (_, pk, mems, ms, _) in enumerate(all_place_refs)
                 if j not in ov_idx and (ov_targets.intersection(ms) or ov_pm[pk].intersection(mems))}
        if not added:
            break
        ov_idx.update(added)
    return [all_place_refs[i] for i in sorted(ov_idx)]


def _resolve_place_packets(slot, pkey, items, contradictions, pkt_unknowns, place_unconf, top_unconf, unresolved):
    dedup = {}
    for item in items:
        key = (item[1], item[0]["packet"]["packets_per_dose"])
        if key not in dedup or item[0]["observation_id"] > dedup[key][0]["observation_id"]:
            dedup[key] = item
    unique = list(dedup.values())
    conflicted = {idx for i in range(len(unique)) for j in range(i + 1, len(unique)) if set(unique[i][1]) & set(unique[j][1]) for idx in (i, j)}
    if conflicted:
        targets = sorted({k for idx in conflicted for k in unique[idx][2]}, key=_line_sort)
        unresolved.update(targets)
        _add_unconf(place_unconf, top_unconf, pkey, slot[0], slot[1], "conflicting_packets", targets, [unique[i][3] for i in conflicted])
    clean = []
    for idx, item in enumerate(unique):
        if idx in conflicted:
            continue
        unk_hits = [u for u in pkt_unknowns[(slot, pkey)] if set(item[1]) & set(u[0])]
        contras = {c for k in item[2] for pk_key in (pkey, None) for c in contradictions[(slot, pk_key, k)]}
        if unk_hits or contras:
            unresolved.update(item[2])
            refs = [item[3], *(u[2] for u in unk_hits), *({"observation_id": c[1], "version": c[2], "packet_id": c[3]} for c in contras)]
            reason = sorted(c[0] for c in contras)[0] if contras else "packet_count_unknown"
            _add_unconf(place_unconf, top_unconf, pkey, slot[0], slot[1], reason, item[2], refs)
            for other_pk in sorted({c[4] for c in contras if c[4] is not None and c[4] != pkey}):
                place_unconf[other_pk].append({"day": slot[0], "timing": slot[1], "reason": reason, "target_lines": [_line_dict(k) for k in item[2]], "observations": _unique_refs(refs)})
        else:
            clean.append(item)
    return clean


def _build_places(place_cands, place_unconf, target_set):
    places, all_copacked, total_packets, has_cands = [], set(), 0, False
    for pkey in sorted(set(place_cands) | set(place_unconf)):
        cands, unconf = place_cands[pkey], place_unconf[pkey]
        p_slots = sorted({(c["day"], c["timing"]) for c in cands} | {(u["day"], u["timing"]) for u in unconf if u["day"] and u["timing"]}, key=lambda p: (p[0], _TIMING_ORDER[p[1]]))
        p_targets = sorted({_try_line_key(t) for c in cands for t in c["matched_targets"]} | {_try_line_key(t) for u in unconf for t in u["target_lines"]}, key=_line_sort)
        p_copacked = sorted({_try_line_key(t) for c in cands for t in c["copacked_lines"]}, key=_line_sort)
        all_copacked.update(p_copacked)
        p_count = sum(c["packets"] for c in cands) if cands else None
        if cands:
            has_cands, total_packets = True, total_packets + p_count
        slot_targets = defaultdict(set)
        for c in cands:
            slot_targets[(c["day"], c["timing"])].update(_try_line_key(t) for t in c["matched_targets"])
        places.append({"place_kind": pkey[0], "place": pkey[1], "slots": [{"day": d, "timing": t} for d, t in p_slots], "target_lines": [_line_dict(k) for k in p_targets],
                       "confirmed_copacked_lines": [_line_dict(k) for k in p_copacked], "confirmed_slot_count": sum(1 for ts in slot_targets.values() if ts == target_set),
                       "candidate_packet_count": p_count, "candidates": cands, "unconfirmed": unconf})
    return places, all_copacked, total_packets if has_cands else None


def evaluate(patient_id, rows, target_lines, slots):
    """取得済みの現在観察行から対象包数候補と未確認範囲を副作用なく照合する。"""
    norm_targets, norm_slots = _normalize_inputs(target_lines, slots)
    target_set = set(norm_targets)
    slot_packets, slot_unconf = defaultdict(lambda: defaultdict(list)), defaultdict(list)
    contradictions, pkt_unknowns = defaultdict(set), defaultdict(list)
    place_cands, place_unconf, top_unconf = defaultdict(list), defaultdict(list), []
    periodless, deferred_periodless = defaultdict(set), []
    for row in rows:
        if row.get("patient_id") != patient_id or not row.get("current") or row.get("cancelled") or row.get("timing") == "prn":
            continue
        matched, member_tuple = _match_row_targets(row, target_set)
        target_matched = _match_targets_list(row, target_set) if isinstance(row.get("packet"), dict) else matched
        all_matched = sorted(set(matched) | set(target_matched), key=_line_sort)
        if not all_matched:
            continue
        non_packet = [k for k in target_matched if k not in set(matched)]
        reason = _unconfirmed_reason(row, member_tuple)
        main_slots, extra_slots, applies = _slot_ranges(row, norm_slots)
        if not applies:
            continue
        pkey, ref = _place_key(row), _obs_ref(row)
        is_direct, is_direct_set = row.get("source") == "direct", row.get("source") == "direct" and row.get("result") == "set"
        if main_slots is None:
            timing = row.get("timing") if row.get("timing") in TIMING_WORDS else None
            if is_direct and reason == "period_unknown":
                _add_unconf(place_unconf, top_unconf, pkey, None, timing, reason, all_matched, [ref])
                for k in all_matched:
                    periodless[k].add(timing)
            else:
                deferred_periodless.append((pkey, reason, all_matched, timing, ref))
            continue
        if reason in (None, "packet_count_unknown"):
            for slot in main_slots:
                if matched and reason is None:
                    slot_packets[slot][pkey].append((row, member_tuple, matched, ref))
                elif matched:
                    if pkey is not None and member_tuple:
                        pkt_unknowns[(slot, pkey)].append((member_tuple, matched, ref))
                    slot_unconf[slot].append((pkey, reason, matched, member_tuple, ref, is_direct_set))
                if non_packet:
                    slot_unconf[slot].append((pkey, "legacy_without_packet", non_packet, (), ref, is_direct_set))
            for slot in extra_slots:
                slot_unconf[slot].append((pkey, "legacy_without_packet", all_matched, (), ref, is_direct_set))
        else:
            c_pkey = None if is_direct and row.get("result") == "unclear" else pkey
            for slot in main_slots + extra_slots:
                if reason != "stale_observation" and (reason in _CONFLICT_NON_PACKET and pkey is not None or is_direct and (reason in ("timing_unknown", "place_unknown") or row.get("result") == "unclear")):
                    for k in all_matched:
                        contradictions[(slot, c_pkey, k)].add((reason, row["observation_id"], row["version"], ref["packet_id"], pkey))
                slot_unconf[slot].append((pkey, reason, all_matched, member_tuple, ref, is_direct_set))

    confirmed_slots, emitted_deferred = 0, set()
    for slot in norm_slots:
        day, timing = slot
        all_place_refs = [("pkt", pk, frozenset(it[1]), it[2], it[3]) for pk, its in slot_packets[slot].items() for it in its] + [
            ("unconf", pk, frozenset(mt or ms), ms, ref) for pk, rsn, ms, mt, ref, dset in slot_unconf[slot] if pk and dset and rsn in _DIRECT_SET_PLACE]
        ov = _overlap_closure(all_place_refs)
        ov_pkts = {(pk, mems, r["observation_id"], r["version"]) for kind, pk, mems, _, r in ov if kind == "pkt"}
        unresolved, surviving = set(), {}
        if ov:
            all_refs, ov_targets = _unique_refs(r for _, _, _, _, r in ov), sorted({k for _, _, _, ms, _ in ov for k in ms}, key=_line_sort)
            unresolved.update(ov_targets)
            _add_unconf(place_unconf, top_unconf, None, day, timing, "place_overlap", ov_targets, all_refs)
            for pkey in sorted({pk for _, pk, _, _, _ in ov}):
                place_unconf[pkey].append({"day": day, "timing": timing, "reason": "place_overlap", "observations": all_refs,
                                           "target_lines": [_line_dict(k) for k in sorted({k for _, pk, _, ms, _ in ov if pk == pkey for k in ms}, key=_line_sort)]})
        for pkey, items in sorted(slot_packets[slot].items()):
            clean = _resolve_place_packets(slot, pkey, [it for it in items if (pkey, frozenset(it[1]), it[3]["observation_id"], it[3]["version"]) not in ov_pkts],
                                           contradictions, pkt_unknowns, place_unconf, top_unconf, unresolved)
            if clean:
                surviving[pkey] = clean
        confirmed = set()
        for pkey, items in sorted(surviving.items()):
            for row, members, matched, _ in items:
                if not unresolved.intersection(matched):
                    place_cands[pkey].append({"day": day, "timing": timing, "packets": row["packet"]["packets_per_dose"], "observation_id": row["observation_id"],
                                              "version": row["version"], "packet_id": row["packet"]["packet_id"], "visit_id": row["visit_id"], "observed_at": row["observed_at"],
                                              "matched_targets": [_line_dict(k) for k in matched], "copacked_lines": [_line_dict(k) for k in members if k not in target_set],
                                              "members": [_line_dict(k) for k in members]})
                    confirmed.update(matched)
        handled, seen_unconf, covered = confirmed | unresolved, set(), set()
        for pkey, reason, matched, _, ref, _ in sorted(slot_unconf[slot], key=lambda x: x[4]["observation_id"]):
            missing = [k for k in matched if k not in handled]
            sig = (pkey, reason, tuple(missing), ref["observation_id"], ref["version"])
            if missing and sig not in seen_unconf:
                seen_unconf.add(sig)
                covered.update(missing)
                _add_unconf(place_unconf, top_unconf, pkey, day, timing, reason, missing, [ref])
        unresolved.update(covered)
        for idx, (dpk, drsn, dms, dtim, dref) in enumerate(deferred_periodless):
            hit = [k for k in dms if k not in confirmed and k not in unresolved] if dtim in (None, timing) else []
            if hit:
                if idx not in emitted_deferred:
                    emitted_deferred.add(idx)
                    _add_unconf(place_unconf, top_unconf, dpk, None, dtim, drsn, dms, [dref])
                unresolved.update(hit)
        missing_final = [k for k in norm_targets if k not in confirmed and k not in unresolved and None not in periodless[k] and timing not in periodless[k]]
        if missing_final:
            _add_unconf(place_unconf, top_unconf, None, day, timing, "partial_target_confirmation" if confirmed else "no_observation", missing_final, [])
        confirmed_slots += int(confirmed == target_set)

    places, all_copacked, total_packets = _build_places(place_cands, place_unconf, target_set)
    return {"patient_id": patient_id, "target_lines": [_line_dict(k) for k in norm_targets], "slots": [{"day": d, "timing": t} for d, t in norm_slots],
            "scheduled_dose_count": len(norm_slots), "confirmed_slot_count": confirmed_slots, "unconfirmed_slot_count": len(norm_slots) - confirmed_slots,
            "candidate_packet_count": total_packets, "complete": confirmed_slots == len(norm_slots) and not top_unconf,
            "confirmed_copacked_lines": [_line_dict(k) for k in sorted(all_copacked, key=_line_sort)], "places": places, "unconfirmed": top_unconf}


def collect(db, patient, target_lines, slots, *, allowed=None):
    """患者範囲と権限内で期間不明を含む有効な現物観察を読み取り、実包根拠を照合する。"""
    patient_id = records.record_id(patient)
    homecare_links.require_patient_scope(db, patient_id, allowed)
    records.get(db, "patient", patient_id)
    rows = home._rows(db, "o.patient_id=?", (patient_id,), include_old=False, include_packet=True)
    return evaluate(patient_id, rows, target_lines, slots)
