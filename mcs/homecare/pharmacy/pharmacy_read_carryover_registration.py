"""読取りと手入力の新規定期で採用した前回調剤案を、同じ取引の根拠と照合する。何も書かない。"""
from copy import deepcopy

from homecare_records import InvalidFields
import homecare_links
from mcs_util import payload_hash, positive
from pharmacy_instructions import positions
import pharmacy_onetime_store as onetime_store
import pharmacy_read_carryover_plan as carryover_plan
import pharmacy_read_session as read_session
from pharmacy_regular_continuation import _roles
from pharmacy_regular_history import comparison_line
import pharmacy_sources as sources

# 復旧用の版でだけ有効にする。通常の処方登録、原本の確認、前回Doには影響させない。
RECOVERY = False
_ROUTES = {"manual", "paper_qr", "techo_qr"}
_ADOPTED = ("prep_groups", "pack_exclusions", "processing_candidates")
_REQUEST_KEYS = {"entry_route", "previous", "protected", "line_matches", "preview", "candidate_digest", "adopted"}


def _invalid():
    raise InvalidFields(["read_carryover"])


def _req(condition):
    if not condition:
        _invalid()


def check_recovery(body, draft):
    """旧画面の採用済み日付・調剤案を受け入れない。前回Doは別の引継ぎ経路。"""
    if not RECOVERY:
        return
    request = body.get("read_carryover")
    if isinstance(request, dict):
        adopted = request.get("adopted")
        if request.get("candidate_digest") is not None or isinstance(adopted, dict) and any(adopted.values()):
            raise InvalidFields(["read_carryover.disabled"])
    if (draft.get("copy_origin") or {}).get("kind") == "previous_do":
        return
    origins = body.get("period_origins")
    if "carryover" in body or (isinstance(origins, list)
                               and any(isinstance(row, dict) and row.get("origin") == "auto" for row in origins)):
        raise InvalidFields(["read_carryover.disabled"])


def _request(body):
    req = body.get("read_carryover")
    _req(isinstance(req, dict) and not set(req) - _REQUEST_KEYS)
    previous = req.get("previous")
    _req(isinstance(req.get("entry_route"), str) and req["entry_route"] in _ROUTES
         and isinstance(previous, dict) and set(previous) == {"prescription_id", "version"}
         and positive(previous.get("prescription_id")) and positive(previous.get("version")))
    _req(type(req.get("preview", False)) is bool)
    _req(req.get("candidate_digest") is None or isinstance(req.get("candidate_digest"), str))
    adopted = req.get("adopted")
    if adopted is not None:
        _req(isinstance(adopted, dict) and not set(adopted) - set(_ADOPTED)
             and all(isinstance(adopted.get(name, []), list) and all(isinstance(item, dict)
                     for item in adopted.get(name, [])) for name in _ADOPTED))
    return req, adopted


def _read_binding(read):
    if read is None:
        return None
    # 監査には一時セッションの番号や原文を残さない。
    return {"source_kind": read["source_kind"], "source_version": read.get("source_version"),
            "revision": payload_hash([read["id"], read["terms"]])}


def _course(rx, source):
    # 調剤群は保存位置に欠番があっても配列の通し番号で構成される。
    roles = _roles(rx)
    return {**rx, "source_key": source if positive(source) else None, "lines": [
        dict(line, position=n, role=roles.get(n, line.get("role"))) for n, line in enumerate(rx["lines"], 1)]}


def _protected(raw, draft):
    _req(raw is None or isinstance(raw, dict))
    result = {}
    for key, value in (raw or {}).items():
        # JSON のオブジェクトのキーは文字列。01 など複数の表現で同じ行を指定できないようにする。
        if isinstance(key, str) and key.isascii() and key.isdigit() and len(key) <= 6 and not key.startswith("0"):
            key = int(key)
        _req(positive(key) and key <= len(draft["lines"]) and key not in result and isinstance(value, dict))
        result[key] = deepcopy(value)
    for item in draft.get("instructions", ()):
        if item["kind"] in ("packing", "processing"):
            for pos in positions(item["targets"], draft["lines"], draft["prep_groups"]):
                fields = result.setdefault(pos, {})
                fields[item["kind"]] = "original"
                if item["kind"] == "packing":
                    fields["pack_exclusion"] = "original"
    return result


def _shape(group, lines):
    members = tuple(sorted(group["positions"]))
    timings = group["timings"]
    if not timings:
        if group["kind"] in ("one_pack", "separate"):
            # 全時点の採用。時点不明の行を除いて一致したことにしない。
            rows = [comparison_line(lines[n - 1]).get("timings") for n in members]
            timings = set().union(*rows) if all(rows) else set()
        else:
            timings = {t for n in members for t in lines[n - 1].get("timings", ())}
    return group["kind"], members, frozenset(timings)


def _in_draft(draft, adopted, previous):
    # 包外は照合値の算出前に照合済み。加工は全員を同じ群、同じ時点で採用する。
    actual = {_shape(g, draft["lines"]) for g in draft["prep_groups"]}
    selected = {}
    for group in adopted.get("prep_groups", ()):
        key = (group["kind"], tuple(sorted(group["positions"])))
        selected.setdefault(key, set()).update(group["timings"])
    for (kind, rows), slots in selected.items():
        found = [ts for k, ps, ts in actual if (k, ps) == (kind, rows) and ts & slots]
        _req(set().union(*found) == slots)
    processing = {}
    for item in adopted.get("processing_candidates", ()):
        processing.setdefault(item["previous_group_no"], {})[item["previous_position"]] = item["position"]
    for group in previous["prep_groups"]:
        mapping = processing.get(group["group_no"])
        if mapping:
            _req(set(mapping) == set(group["positions"]))
            _req(_shape(dict(group, positions=list(mapping.values())), draft["lines"]) in actual)


def _previous(db, prior, current_source):
    if prior.get("onetime") is not None:
        try:
            onetime_store.packaging.source_binding(prior)
            # 印の版は作成時のまま。登録が照合する現在版は別に保持する。
            prior = {**prior, **onetime_store._saved_inputs(db, onetime_store._read(db, prior["prescription_id"]))}
        except (ValueError, KeyError, TypeError, AttributeError, IndexError):
            prior = dict(prior, content_changed=True)
    # 保存済みの処方は統合前の番号を持つことがある。今回の統合先と異なるときだけ解決する。
    source = current_source if prior.get("source_id") == current_source else sources.key_of(db, prior)
    return _course(prior, source)


def _period_targets(body, draft, req):
    """先に期間照合を通過した開始日と終了日だけを、調剤案を照会した空欄に戻して比べる。"""
    if "carryover" not in body:
        return {}
    carried = body["carryover"]
    _req(req.get("candidate_digest") and not req.get("preview")
         and all(carried.get(k) == v for k, v in req["previous"].items()))
    origins = body.get("period_origins")
    _req(isinstance(origins, list) and len(origins) == len(draft["lines"]))
    selected = {}
    for item in carried["targets"]:
        n = item["target"]["number"]
        _req(1 <= n <= len(origins) and isinstance(origins[n - 1], dict)
             and origins[n - 1].get("origin") == "auto"
             and set(item["fields"]) == {"started_on", "ended_on"} and not item.get("manual"))
        line = draft["lines"][n - 1]
        _req((line.get("started_on"), line.get("ended_on")) == (item["on"], item["through"]))
        selected[n] = item["source"]["number"]
    return selected


def _plan_and_signature(db, req, draft, read, adopted, periods):
    # 登録と同じ取引で選んだ比較元だけを使う。要求された任意の処方番号を読まない。
    selection = draft["selection"]
    prior = selection["previous"]
    # prescriptions.draft が同じ取引で解決した統合先。未登録の表記（-1）は _course が None にする。
    current = _course(draft, draft.get("source_id"))
    if RECOVERY or (not prior and not any(adopted.values()) and not req.get("candidate_digest")):
        plan = carryover_plan.plan_read_carryover(current, None, entry_route=req["entry_route"], read=read, disabled=RECOVERY)
        return plan, None, None
    _req(selection["state"] == "ok" and prior and prior.get("prescription_kind") == "regular"
         and not prior.get("voided_at") and prior["patient_id"] == draft["patient_id"]
         and all(prior[name] == value for name, value in req["previous"].items()))
    previous = _previous(db, prior, current["source_key"])
    # 採用後は既に包外が記入されている。実際の入力と照合してから候補算出用の複製だけ元に戻す。
    for item in adopted.get("pack_exclusions", []):
        pos = item.get("position")
        _req(positive(pos) and pos <= len(current["lines"]))
        line = current["lines"][pos - 1]
        _req(line.get("pack_exclusion") and line["pack_exclusion"] == item.get("pack_exclusion")
             and (line.get("pack_exclusion_note") or "") == (item.get("pack_exclusion_note") or ""))
        line.update(pack_exclusion="", pack_exclusion_note="")
    matches = req.get("line_matches")
    # 画面から任意の組合せを指定して重複・不明を解消させない。
    if matches is not None:
        _req(isinstance(matches, list))
        for n, match in carryover_plan._parse_matches(matches).items():
            _req(not set(match) - {"position", "previous_position", "status"}
                 and n <= len(current["lines"]) and match.get("status", "unique") == "unique"
                 and selection.get("line_pairs", {}).get(match.get("previous_position")) == n)
    planned = carryover_plan.plan_read_carryover(
        current, previous, entry_route=req["entry_route"], protected=_protected(req.get("protected"), draft), read=read)
    groups = {g["group_no"]: g for g in prior["prep_groups"]}
    for item in planned["proposals"]["processing_candidates"]:
        item["timings"] = groups[item["previous_group_no"]]["timings"]
    if periods:
        possible = {row["position"]: row["previous_position"] for row in planned["continuation"] if row["eligible"]}
        _req(all(pos in possible and possible[pos] == old for pos, old in periods.items()))
        for pos in periods:
            current["lines"][pos - 1].update(started_on=None, ended_on=None)
    binding = {
        "patient_id": draft.get("patient_id"), "institution": draft.get("institution"), "department": draft.get("department"),
        "prescriber": draft.get("prescriber"), "previous": [prior["prescription_id"], prior["version"]],
        "previous_source": sources.group_key(previous["source_key"], previous.get("institution"), previous.get("department")),
        "previous_signature": [previous.get("prep_groups"), previous.get("instructions"), previous.get("paper_origin")],
        "issued_on": draft["issued_on"], "line_matches": matches, "instructions": draft.get("instructions"),
        "continuation": planned["continuation"], "source": current["source_key"],
        "lines": [{k: v for k, v in line.items() if k != "one_pack"} for line in current["lines"]],
        "mixes": draft.get("mixes"),
        "protected": req.get("protected"), "original": draft.get("paper_origin"), "read": _read_binding(read),
        "proposals": planned["proposals"]}
    return planned, payload_hash(binding), prior


def review(db, body, draft, read, ctx, *, base):
    """preview では候補と照合値を返し、実採用では同じ候補・下書き・読取条件を再照合する。"""
    req, adopted = _request(body)
    saving = "request_key" in body or "expected_digest" in body
    _req(not saving or adopted is not None)
    if adopted is None:
        adopted = {name: [] for name in _ADOPTED}
    taking = any(adopted.get(name) for name in _ADOPTED)
    _req(not taking or (req.get("candidate_digest") and not req.get("preview")))
    _req(not taking or "period_origins" in body)
    _req(body.get("id") in (None, "") and not draft.get("copied_from") and not draft.get("copy_origin")
         and draft.get("prescription_kind") == "regular")
    route = req["entry_route"]
    _req((route == "manual") == (read is None))
    _req(route != "manual" or not draft.get("paper_origin"))
    if read is not None:
        _req((route, read.get("source_kind")) in (("paper_qr", "rx"), ("techo_qr", "techo")))
    homecare_links.require_patient_scope(db, draft["patient_id"], ctx.allowed)
    periods = _period_targets(body, draft, req)
    planned, signature, previous = _plan_and_signature(db, req, draft, read, adopted, periods)
    if req.get("candidate_digest") is not None:
        _req(req["candidate_digest"] == signature)
    offered = {name: {payload_hash(item) for item in planned["proposals"][name]} for name in _ADOPTED}
    seen = set()
    for name in _ADOPTED:
        for item in adopted.get(name, []):
            marker = payload_hash([name, item])
            _req(marker not in seen and payload_hash(item) in offered[name])
            seen.add(marker)
    if taking:
        _in_draft(draft, adopted, previous)
        singles = adopted.get("pack_exclusions", []) + adopted.get("processing_candidates", [])
        read_session.verify_carryover(read, adopted.get("prep_groups", []), exclusions=singles)
    shown = {"read_carryover": {"candidate_digest": signature, **{name: planned[name] for name in
             ("proposals", "comparisons", "conflicts", "holds", "unresolved_checks", "day_reconciliations", "continuation")}}}
    if planned["disabled"]:
        shown["read_carryover"]["disabled"] = True
    evidence = None
    if taking:
        used = {p for g in adopted.get("prep_groups", ()) for p in g["positions"]} | {i["position"] for i in singles}
        mapped = [{"position": row["position"], "previous_position": row["previous_position"]}
                  for row in planned["continuation"] if row["position"] in used and row.get("eligible")]
        _req(len(mapped) == len(used))
        evidence = {"prescription_id": previous["prescription_id"], "version": previous["version"],
                    "entry_route": route, "candidate_digest": signature, "adopted": adopted,
                    "read": _read_binding(read), "line_matches": mapped}
    return payload_hash([base, signature, adopted]), evidence, shown
