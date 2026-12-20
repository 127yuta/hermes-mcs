"""Transform one patient-context scan with caller-owned answers and discovery time."""
import json

import patient_context_plan as context_plan

# Dropped-item counts kept on a scan: refused items, and sentences whose answer stopped.
_dropped_kinds = ("unsupported", "invalid", "truncated")


def facts_signature(facts):
    """Bind meaning and relations apart from discovery bookkeeping."""
    return context_plan.source_digest([{k: v for k, v in fact.items()
        if k not in ("found_at", "found_night_id", "found_workday_id", "discovery")} for fact in facts])


def _summary_groups(body, summaries, *, repair=False):
    """Pack supplemental text, preserving source offsets when a repair needs smaller pages."""
    if not summaries:
        return [[]]
    if repair and len(json.dumps({**body, "derived_summaries": summaries},
                                 ensure_ascii=False)) <= context_plan.MAX_PROMPT_CHARS:
        return [summaries]
    room = context_plan.MAX_PROMPT_CHARS - len(json.dumps(body, ensure_ascii=False)) - 512
    if room < 6:
        raise ValueError("patient_context_prompt_capacity")
    width = min(context_plan.SCAN_CHUNK, room // 6)
    groups, group = [], []
    for summary in summaries:
        start = summary["span"][0] if repair else 0
        for text in context_plan.plan_chunks(summary["text"], width):
            page = {"kind": summary["kind"], "text": text, "span": [start, start + len(text)],
                    "length": summary["length"] if repair else len(summary["text"])}
            start += len(text)
            if group and len(json.dumps({**body, "derived_summaries": group + [page]},
                                        ensure_ascii=False)) > context_plan.MAX_PROMPT_CHARS:
                groups.append(group)
                group = []
            group.append(page)
    return groups + [group] if group else [[]]


def scan_source(source, saved, workday_id, *, answer_for, clock, metrics=None, source_repair=None,
                skip_model=False, skip_guard=None):
    """Validate one answer through the shared scan and protected-fact rules."""
    chunks, cursor, saved, items = context_plan.scan_plan(source, saved)
    chunk = chunks[cursor]
    units = context_plan.scan_units(chunk)
    offset = sum(map(len, chunks[:cursor]))
    summaries = source.get("derived_summaries", []) if cursor == 0 and source_repair is None else []
    split = saved.get("split", 0)
    # passed bounded repairs on this source: a health/status count, never content
    repairs = saved.get("repairs", 0) if type(saved.get("repairs")) is int else 0
    prior_repairs = repairs
    raw_rejected = saved.get("rejected")
    rejected = ({str(reason): count for reason, count in raw_rejected.items()
                 if type(count) is int and count > 0}
                if isinstance(raw_rejected, dict) else {})
    raw_dropped = saved.get("dropped")
    dropped_total = ({key: count for key, count in raw_dropped.items()
                      if key in _dropped_kinds and type(count) is int and count > 0}
                     if isinstance(raw_dropped, dict) else {})
    if dropped_total:
        dropped_total = {"unsupported": 0, "invalid": 0, **dropped_total}
    # returned known pairs and repeats: a health/status count, never content
    echo_total = saved.get("echo", 0) if type(saved.get("echo")) is int else 0
    # detail values left out because they reached the length limit: a count, never content
    cut_total = saved.get("detail_cut", 0) if type(saved.get("detail_cut")) is int else 0

    def add_dropped(counts):
        for key, count in (counts or {}).items():
            if key in _dropped_kinds and type(count) is int and count > 0:
                dropped_total.setdefault("unsupported", 0)
                dropped_total.setdefault("invalid", 0)
                dropped_total[key] = dropped_total.get(key, 0) + count

    def add_rejected(answer):
        for reason, count in context_plan.rejected_counts(answer, chunk).items():
            rejected[reason] = rejected.get(reason, 0) + count

    def with_scan_marks(state):
        if repairs:
            state["repairs"] = repairs
        if rejected:
            state["rejected"] = rejected
        if dropped_total:
            state["dropped"] = dropped_total
        if echo_total:
            state["echo"] = echo_total
        if cut_total:
            state["detail_cut"] = cut_total
        return state
    original = (context_plan.source_facts(source, source["items"], workday_id=workday_id, discovery="new_report", found_at=clock())
                if source_repair is None else source_repair["protected"])
    if source_repair is not None:
        items = []  # No unverified seed from the rejected original candidate.
    known_pairs = context_plan.known_units(items, units)
    # The fixed part (instruction, categories, detail keys) leads and never varies by chunk.
    payload = {"instruction": context_plan.SCAN_INSTRUCTION, **context_plan.scan_schema(),
               "known": known_pairs, "units": [[index, text] for index, text in enumerate(units)]}
    # Repairs replay the original-only wire protocol and keep its paid receipts.
    if source_repair is None:
        payload["source_identity"] = {"key": context_plan.source_key(source),
            "signature": context_plan.source_signature(source), "span": [offset, offset + len(chunk)],
            "content_hash": source.get("content_hash")}
    if skip_model and source_repair is None and not summaries and not items:
        # A caller-proven no-signal source has no missing fact for the model
        # to find. The guard sees the exact prompt a model call would send, so
        # a paid request for this unit matches; the checkpoint keeps the shape
        # of an empty model answer for audit and reuse rules.
        if skip_guard is not None:
            skip_guard(context_plan.scan_wire(payload)[2])
        return {"chunk_span": [offset, offset + len(chunk)], "cursor": cursor + 1,
                "chunks": len(chunks), "complete": cursor + 1 == len(chunks),
                "facts": [], "audited": False, **({"split": split} if split else {})}
    if source_repair is not None:
        payload["source_quality_findings"] = source_repair["codes"]
    stops = []  # whether the answer used here stopped at a limit, set by ``asked``
    initial = []  # Each supplemental group has its own answer indices.

    def restored(answer):
        """The quoted-item form of one sentence-reference answer; counts its echoes."""
        nonlocal echo_total, cut_total
        quoted, capped, echo, cut, origin = context_plan.scan_answer(answer, units, items)
        echo_total += echo
        cut_total += cut
        stops.append(capped or cut > 0)
        return quoted, origin

    def finer_or_gap():
        """The finer re-plan of a stopped chunk; None when it is one sentence (a gap)."""
        finer = context_plan.split_scan(source, saved, cursor)
        if not finer:
            return None
        # nothing was accepted from this chunk: resume on the finer plan, keeping facts
        return with_scan_marks({**finer, "complete": False, "facts": saved.get("facts", []), "audited": False})

    def asked(*, repair=False):
        """The answer, or the finer re-plan when it stopped at the answer budget or a limit."""
        stops.clear()
        try:
            answers = []
            if not repair:
                for group in _summary_groups(payload, summaries):
                    answer, origin = restored(answer_for({**payload, **({"derived_summaries": group} if group else {})}))
                    initial.append((group, answer, origin))
                    answers.append(answer)
            else:
                for group, original_answer, origin in initial:
                    refused = [{**row, "index": origin[row["index"]]}
                               for row in context_plan.rejected_items(original_answer, chunk)]
                    if not refused:
                        answers.append(original_answer)
                        continue
                    body = {**payload, "rejected": refused}
                    for pages in _summary_groups(body, group, repair=True):
                        answer, _ = restored(answer_for({**body, **({"derived_summaries": pages} if pages else {})}))
                        answers.append(answer)
            if len(answers) == 1:
                answer = answers[0]
            else:
                merged = []
                for answer in answers:
                    if set(answer) != {"patient_context"}:
                        break
                    for item in answer["patient_context"]:
                        if item not in merged:
                            merged.append(item)
                else:
                    answer = {"patient_context": merged}
        except ValueError as exc:
            stopped = str(exc) == "patient_context_length_stop"
            if not stopped and str(exc) not in ("patient_context_invalid_response", "patient_context_prompt_capacity"):
                raise
            replan = finer_or_gap()
            if replan is not None:
                return None, replan
            if not stopped or source_repair is not None:
                raise
            # one sentence still stopped: no answer to keep, the sentence is a recorded gap
            stops[:] = [True]
            return {"patient_context": []}, None
        if any(stops):
            replan = finer_or_gap()
            if replan is not None:
                return None, replan
        return answer, None
    answer, replan = asked()
    if replan:
        return replan
    dropped = None
    try:
        checked = context_plan.scan_items(answer, chunk)
    except ValueError as exc:
        if str(exc) == "patient_context_scan_capacity":
            finer = context_plan.split_scan(source, saved, cursor)
            if finer:
                return with_scan_marks({**finer, "complete": False, "facts": [], "audited": False})
            raise ValueError("patient_context_unsplittable_assertion") from exc
        if str(exc) == "patient_context_invalid_items" and source_repair is None:
            # a malformed answer on an over-dense chunk gets the same finer
            # re-plan as a length stop; at the finest plan only the malformed
            # items are dropped, never the grounded part of the answer
            finer = context_plan.split_scan(source, saved, cursor)
            if finer:
                return with_scan_marks({**finer, "complete": False, "facts": saved.get("facts", []),
                                        "audited": False})
            if set(answer) != {"patient_context"} or not isinstance(answer.get("patient_context"), list):
                raise
            checked, dropped = context_plan.partial_scan_items(answer, chunk)
        elif str(exc) != "patient_context_unsupported_items" or source_repair is not None:
            raise
        else:
            # one bounded repair: name the refused items by index and fixed reason only
            kept = context_plan.grounded_items(answer, chunk)
            first_answer = answer
            first_stopped = any(stops)
            add_rejected(answer)
            if metrics is not None:
                metrics["rejected"] = len(context_plan.rejected_items(answer, chunk))
            answer, replan = asked(repair=True)
            stops.append(first_stopped)
            if replan:
                return replan
            try:
                checked = context_plan.scan_items(answer, chunk)
                if any(item not in checked for item in kept):
                    raise ValueError("patient_context_unsupported_items")
            except ValueError:
                # the bounded repair could not ground this chunk either: resume on
                # the finer plan instead of failing the whole source at this size;
                # only at the finest plan accept the items that pass every check
                finer = context_plan.split_scan(source, saved, cursor)
                if finer:
                    return with_scan_marks({**finer, "complete": False, "facts": saved.get("facts", []),
                                            "audited": False})
                checked, dropped = context_plan.partial_repair_items(first_answer, answer, chunk)
            repairs += 1
    add_dropped(dropped)
    if any(stops):
        # a single sentence whose answer stopped: its grounded items stay, the rest is a gap
        add_dropped({"truncated": 1})
    items += checked
    if metrics is not None:
        metrics.setdefault("rejected", 0)
        metrics["repairs"] = repairs - prior_repairs
        metrics["echo"] = echo_total
        metrics["detail_cut"] = cut_total
    facts = {f["id"]: f for f in original if offset <= f["evidence_span"][0] < offset + len(chunk)}
    known = {f["id"] for f in original}
    for fact in context_plan.source_facts(source, items, workday_id=workday_id, discovery="backfill_found", offset=offset, chunk=chunk, found_at=clock()):
        if source_repair is not None and fact["id"] in source_repair.get("historical_by_id", {}):
            # A Karte moving into history changes display placement, not the
            # meaning of an existing support question or its original answer.
            fact.pop("historical", None)
            fact.update(source_repair["historical_by_id"][fact["id"]])
        if fact["id"] in known:
            fact["discovery"] = "new_report"
        if source_repair is not None and fact["id"] in facts:
            if facts_signature([facts[fact["id"]]]) != facts_signature([fact]):
                raise ValueError("patient_context_source_repair_protected")
            continue  # Retain the original supported fact, including its bookkeeping.
        facts[fact["id"]] = fact
    return with_scan_marks({"chunk_span": [offset, offset + len(chunk)], "cursor": cursor + 1,
            "chunks": len(chunks), "complete": cursor + 1 == len(chunks),
            "facts": list(facts.values()), "audited": False, **({"split": split} if split else {})})
