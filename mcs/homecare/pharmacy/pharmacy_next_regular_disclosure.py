"""今回限りの編集と登録確認で共有する、次回定期の読取状態（#1886）。"""
from copy import deepcopy

import pharmacy_entry_preview as preview
import pharmacy_entry_summary as entry
import pharmacy_next_regular_outlook as outlook
import pharmacy_rp as rp
from pharmacy_usage import TIMING_WORDS

_LABELS = {outlook.CANDIDATE: "次回に照合する", outlook.ENDS_THIS_TIME: "今回で終了", outlook.NEEDS_RECHECK: "次回要確認", outlook.INSUFFICIENT_BASIS: "次回要確認"}
_STATUS = {"failed": "比較または見通しの取得に失敗", "not_fetched": "比較を未取得", "loading": "比較を読込中", "no_comparison": "比較元を確認できません",
           "new_patient": "新患のため比較元なし", "temporary_only": "臨時薬のみ", "disabled": "見通しを停止中", "expired": "版が失効。再取得が必要です", "denied": "閲覧できません", "unknown": "根拠を確認できません"}
_PACK = {"one_pack": "一包化", "separate": "別包"}
_END_LABELS = {"stop": "中止", "switch": "切替前の薬"}


def _key(value, patient):
    """照合対象の型を区別し、別患者や閲覧不可の根拠を保持しない。"""
    if isinstance(value, dict):
        if ("patient_id" in value and (type(value["patient_id"]) is not int or value["patient_id"] != patient) or value.get("authorized", True) is not True):
            raise PermissionError
        return frozenset((_key(k, patient), _key(v, patient)) for k, v in value.items())
    if isinstance(value, (tuple, list)):
        return type(value), tuple(_key(v, patient) for v in value)
    if type(value) not in (str, int, bool, float, type(None)):
        raise TypeError
    return type(value), value


def _packing(groups, pos, timing, default):
    kinds = {g["kind"] for g in groups if g["kind"] in _PACK and pos in g["positions"] and (not g.get("timings") or timing in g["timings"])}
    if len(kinds) > 1:
        return "包装要確認"
    return _PACK[next(iter(kinds))] if kinds else default


def _targets(item, draft, refs):
    pos = item["position"]
    if pos is None:
        return None, item["basis"]["timings"] or [None], "previous_zero_dispense"
    line = draft["lines"][pos - 1]
    stored = line.get("position", pos)
    ref = refs.get(stored, {})
    return stored, line.get("timings") or ref.get("timings") or [None], ref.get("bucket")


def _change_view(draft):
    """切替は旧薬側だけにし、未確定・競合・時点を確定し切れない終了は保留へ読み替える。"""
    mapped = outlook._collect_changes(draft, ())
    if mapped is None:
        return {}, draft
    current, previous, *_ = mapped
    raw = draft.get("medication_changes") or ()
    if not raw:
        return {}, draft
    labels, hold = {}, set()
    for pos, rows in current.items():
        targets = [change for change in (*rows, *previous[pos])
                   if change.get("relation") == "stop"
                   or change.get("relation") == "switch" and any(change is c for c in previous[pos])]
        if not targets:
            continue
        slots = tuple(dict.fromkeys(slot for slot in draft["lines"][pos - 1].get("timings") or () if isinstance(slot, str))) or (None,)
        assigned = {slot: set() for slot in slots}
        uncertain = any(change.get("confirmation") != "confirmed" for change in targets)
        for change in targets:
            if change.get("confirmation") != "confirmed":
                continue
            selected = change.get("timings")
            covered = set(slots) if not selected else set(slots) & (
                {slot for slot in selected if isinstance(slot, str)} if isinstance(selected, (list, tuple)) else set())
            uncertain |= not covered
            for slot in covered:
                assigned[slot].add(change["relation"])
        if uncertain or any(len(relations) != 1 for relations in assigned.values()):
            labels[pos] = "変更要確認"
            hold.update(map(id, targets))
        else:
            labels[pos] = {slot: _END_LABELS[next(iter(relations))] for slot, relations in assigned.items()}
    review = [{**change, "relation": "hold"} if isinstance(change, dict) and change.get("relation") in _END_LABELS
              and (id(change) in hold or change.get("confirmation") != "confirmed") else change for change in raw]
    return labels, {**draft, "medication_changes": review}


def _instruction(draft, pos, timing, reasons, changes):
    line = draft["lines"][pos - 1]
    groups = draft.get("prep_groups", ())
    kinds = {g["kind"] for g in groups if g["kind"] in _PACK and pos in g["positions"]}
    default = "包装指定なし"
    if line.get("one_pack"):
        if "one_pack" not in kinds:
            default = "一包化"
    elif not kinds and line.get("pack_exclusion") in rp.PACK_EXCLUSIONS:
        default = "包外"
    method = _packing(groups, pos, timing, default)
    if line.get("stopped") or "latest_stop" in reasons:
        return "中止"
    if pos in changes:
        label = changes[pos]
        return label.get(timing, label.get(None, "変更要確認")) if isinstance(label, dict) else label
    if "temporary_addition" in reasons or line.get("role") in ("temporary", "bridge") or draft.get("prescription_kind") == "temporary":
        return "臨時・" + method
    return method


def _prior_instruction(item):
    reasons = set(item["reasons"])
    for key, text in (("latest_stop", "中止"), ("stop", "中止"), ("transfer", "振替"),
                      ("replace", "置換"), ("switch", "切替"), ("ended", "期間終了")):
        if key in reasons:
            return text
    if item["classification"] == outlook.NEEDS_RECHECK:
        outcomes = item["basis"].get("outcomes")
        if outcomes == ["not_dispensed"]:
            return "前回非交付"
        if outcomes == ["removed"]:
            return "前回は残薬調整で処方から除外"
    return "前回の調整を確認"


def _project(draft, summary, result, changes, adjustments):
    refs = {r["position"]: r for k, rows in summary["references"].items() if k.startswith("dispensing_") or k == "new_only" for r in rows}
    current, basis, status = [], [], "ready"
    ready = summary["status"] == "ready"
    stopped = (any(label == "中止" for change in changes.values() for label in (change.values() if isinstance(change, dict) else (change,)))
               or any(line.get("stopped") for line in draft["lines"]) or any(row["position"] and "latest_stop" in row["reasons"] for row in result["items"]))
    for item in result["items"]:
        if "zero_dispense_failed" in item["reasons"]:
            continue
        pos, axes = item["position"], item["axes"]
        if not item["drug_name"]:
            if pos is None:
                status = "unknown"
            continue
        if not ready and pos is None:
            continue
        stored, timings, bucket = _targets(item, draft, refs)
        pkg, period = axes["packaging"], axes["period_basis"]
        reasons = list(dict.fromkeys(item["reasons"] + pkg["reasons"] + period["reasons"]))
        cls = item["classification"]
        if pos and draft["lines"][pos - 1].get("stopped"):
            reasons.append("stopped")
        if "onetime_restore_blocked" in reasons and stopped:
            reasons.append("composition_changed_by_stop")
        if pos is not None and bucket in (None, "dispensing_uncomparable"):
            reasons.append("comparison_unknown")
            if cls == outlook.CANDIDATE:
                cls = outlook.INSUFFICIENT_BASIS
        if cls == outlook.INSUFFICIENT_BASIS:
            status = "unknown"
        for timing in dict.fromkeys(timings):
            target = dict(position=stored, drug_name=item["drug_name"], timing=timing, source_ref=item["source_ref"])
            if pos is None:
                instruction = _prior_instruction(item)
                condition = "次回の追加なし" if cls == outlook.ENDS_THIS_TIME else "次回は自動追加せず確認"
            else:
                instruction = _instruction(draft, pos, timing, reasons, changes)
                condition = "次回は要確認"
                if not ready:
                    condition = "次回の見通しは未判定"
                elif cls == outlook.CANDIDATE:
                    future = _packing(pkg["prep_groups"], pos, timing, "包装未定") if pkg["action"] == "restore" else instruction
                    condition = f"次回は同じ構成なら{future}が候補"
                elif cls == outlook.ENDS_THIS_TIME:
                    condition = "次回の追加なし"
            slot = TIMING_WORDS.get(timing, timing or "時点不明")
            text = f"今回の{slot}は{instruction}" if pos is not None else (f"{slot}は" if timing else "") + instruction
            current.append({**target, "text": f"{text}。{condition}"})
            if ready:
                extra = {key: item[key] for key in ("transfer_on", "transfer_evidence") if key in item}
                extra.update({k: item["basis"][k] for k in ("adjustment_revision", "zero_dispense_ref")
                              if item["basis"].get(k)})
                adj = adjustments.get(pos)
                if isinstance(adj, dict) and adj.get("stock"):
                    extra["stock"] = deepcopy(adj["stock"])
                basis.append((target, cls, bucket, reasons, period, item["confirmation_only"], extra))
    zero = result["summary"]["zero_dispense_status"]
    if not ready:
        return current, None, summary["status"] if summary["status"] in _STATUS else "unknown", zero
    return current, basis, "failed" if zero == "failed" else status, zero


def _details(basis):
    return [{**target, "label": _LABELS[cls], "classification": cls, "reference": bucket, "reasons": reasons, "period_confirmed": period["confirmed"],
             "period_status": period["status"], "recheck_required": True, "confirmation_only": confirmation_only, **extra} for target, cls, bucket, reasons, period, confirmation_only, extra in basis]


class Disclosure:
    """一つの編集セッションで、直近の読取結果だけを置き換えて使う。"""

    def __init__(self):
        self.clear()

    def clear(self):
        """患者切替・権限喪失・版失効時に根拠と表示を破棄する。"""
        self._request = None
        self._key = self._cache = self._details = None
        self._expanded = False

    def begin(self):
        """要求開始時に直前の要求を無効にする。"""
        self._request = object()
        return self._request

    def read(self, site, draft, *, request, patient_id, authorized, valid, inquiry_revision, tab_revision, comparison=None, expanded=None, **evidence):
        """毎回最新の根拠を渡す。expanded の省略は移動、真偽値は開閉を表す。"""
        if request is None or request is not self._request:
            return None
        self._request = None

        def unavailable(status):
            self.clear()
            return dict(status=status, zero_dispense_status=None, reason=_STATUS[status], expanded=False, owner=None, current=[], details=None)

        if (authorized is not True or type(patient_id) is not int or patient_id <= 0
                or not isinstance(draft, dict) or draft.get("patient_id") != patient_id):
            return unavailable("denied")
        if valid is not True:
            return unavailable("expired")
        if site not in ("edit", "registration") or (expanded is not None and type(expanded) is not bool):
            return unavailable("unknown")
        try:
            key = _key((draft, inquiry_revision, tab_revision, comparison, evidence), patient_id)
            if key != self._key:
                self.clear()
                changes, review = _change_view(draft)
                if review is not draft and evidence.get("zero_dispense_review") is not None:
                    # 表示用の保留への読み替えより先に、元の入力案と結果の対応を検証する。
                    zero = preview.checked_zero_dispense(draft, evidence["zero_dispense_review"])
                    if zero["status"] == "ok":
                        zero = dict(zero, draft_revision=preview._draft_revision(review, zero))
                    evidence["zero_dispense_review"] = zero
                result = outlook.evaluate(review, **evidence)
                if result["reason"] == "draft_voided" or outlook._is_voided(draft):
                    return unavailable("expired")
                if result["status"] != "ok":
                    return unavailable(result["status"])
                summary = entry.summarize_entry(draft, comparison=comparison)
                if not result["items"] and summary["status"] == "ready":
                    return unavailable("unknown")
                self._cache = _project(draft, summary, result, changes, evidence.get("line_adjustments") or {})
                self._key = key
            elif expanded is not None and self._cache[1] is not None:
                self._expanded = expanded
        except PermissionError:
            return unavailable("denied")
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            return unavailable("failed")
        current, basis, status, zero = self._cache
        if self._expanded and self._details is None:
            self._details = _details(basis)
        reason = _STATUS.get(status)
        if zero == "failed":
            reason = (f"{reason}。" if basis is None else "") + "前回非交付の取得に失敗"
        return dict(status=status, zero_dispense_status=zero, reason=reason, expanded=self._expanded, owner=site if self._expanded else None, current=deepcopy(current), details=deepcopy(self._details) if self._expanded else None)
