"""今回限りの編集と登録確認で共有する、次回定期の読取状態（#1886）。"""
from copy import deepcopy

import pharmacy_entry_summary as entry
import pharmacy_next_regular_outlook as outlook
from pharmacy_usage import TIMING_WORDS

_LABELS = {outlook.CANDIDATE: "次回に照合する", outlook.ENDS_THIS_TIME: "今回で終了",
           outlook.NEEDS_RECHECK: "次回要確認", outlook.INSUFFICIENT_BASIS: "次回要確認"}
_STATUS = {"failed": "比較または見通しの取得に失敗", "not_fetched": "比較を未取得", "loading": "比較を読込中",
           "no_comparison": "比較元を確認できません", "new_patient": "新患のため比較元なし",
           "temporary_only": "臨時薬のみ", "disabled": "見通しを停止中", "expired": "版が失効。再取得が必要です",
           "denied": "閲覧できません", "unknown": "根拠を確認できません"}
_PACK = {"one_pack": "一包化", "separate": "別包"}


def _key(value, patient):
    """照合対象の型を区別し、別患者や閲覧不可の根拠を保持しない。"""
    if isinstance(value, dict):
        if ("patient_id" in value and (type(value["patient_id"]) is not int or value["patient_id"] != patient)
                or value.get("authorized", True) is not True):
            raise PermissionError
        return frozenset((_key(k, patient), _key(v, patient)) for k, v in value.items())
    if isinstance(value, (tuple, list)):
        return type(value), tuple(_key(v, patient) for v in value)
    if type(value) not in (str, int, bool, float, type(None)):
        raise TypeError
    return type(value), value


def _packing(groups, pos, timing, default):
    kinds = {g["kind"] for g in groups if g["kind"] in _PACK and pos in g["positions"]
             and (not g.get("timings") or timing in g["timings"])}
    if len(kinds) > 1:
        return "包装要確認"
    return _PACK[next(iter(kinds))] if kinds else default


def _targets(item, draft, refs, evidence):
    pos = item["position"]
    if pos is None:
        source = item["source_ref"] or {}
        for rx in evidence.get("zero_dispense_inputs", {}).get("prescriptions", evidence.get("history", ())):
            if (rx["prescription_id"], rx["version"]) == (source.get("source_prescription_id"), source.get("source_prescription_version")):
                line = rx["lines"][source["source_position"] - 1]
                return None, line.get("timings") or [None], "previous_zero_dispense"
        return None, [None], "previous_zero_dispense"
    line = draft["lines"][pos - 1]
    stored = line.get("position", pos)
    ref = refs.get(stored, {})
    return stored, line.get("timings") or ref.get("timings") or [None], ref.get("bucket")


def _changes(draft):
    """#1870 と同じ行対応で、切替は旧薬だけを対象にする。"""
    mapped = outlook._collect_changes(draft, ())
    if mapped is None:
        return {}
    current, previous, *_ = mapped
    labels = {}
    for pos, rows in current.items():
        kinds = set()
        for change in (*rows, *previous[pos]):
            relation = change.get("relation")
            if relation not in ("stop", "transfer") and not (relation == "switch" and change in previous[pos]):
                continue
            kinds.add(relation if change.get("confirmation") == "confirmed" else "unknown")
        if kinds:
            kind = next(iter(kinds)) if len(kinds) == 1 else "unknown"
            labels[pos] = {"stop": "中止", "transfer": "転院", "switch": "切替前の薬"}.get(kind, "変更要確認")
    return labels


def _instruction(draft, pos, timing, reasons, changes):
    line = draft["lines"][pos - 1]
    default = "一包化" if line.get("one_pack") else "包装指定なし"
    method = _packing(draft.get("prep_groups", ()), pos, timing, default)
    if line.get("stopped") or "latest_stop" in reasons:
        return "中止"
    if "latest_transfer" in reasons:
        return "転院"
    if pos in changes:
        return changes[pos]
    if "temporary_addition" in reasons or line.get("role") in ("temporary", "bridge") or draft.get("prescription_kind") == "temporary":
        return "臨時・" + method
    return method


def _current_only(draft, result):
    rows = []
    changes = _changes(draft)
    for item in result["items"]:
        pos = item["position"]
        if pos is None:
            continue
        line = draft["lines"][pos - 1]
        if not line.get("drug_name"):
            continue
        for timing in dict.fromkeys(line.get("timings") or [None]):
            slot = TIMING_WORDS.get(timing, timing or "時点不明")
            instruction = _instruction(draft, pos, timing, item["reasons"], changes)
            rows.append(dict(position=line.get("position", pos), drug_name=line["drug_name"], timing=timing,
                             source_ref=None, text=f"今回の{slot}は{instruction}。次回の見通しは未判定"))
    return rows


def _project(draft, summary, result, evidence):
    refs = {r["position"]: r for k, rows in summary["references"].items()
            if k.startswith("dispensing_") or k == "new_only" for r in rows}
    current, basis, status = [], [], "ready"
    changes = _changes(draft)
    stopped = ("中止" in changes.values() or any(line.get("stopped") for line in draft["lines"])
               or any(row["position"] and "latest_stop" in row["reasons"] for row in result["items"]))
    for item in result["items"]:
        if "zero_dispense_failed" in item["reasons"]:
            continue
        pos, axes = item["position"], item["axes"]
        stored, timings, bucket = _targets(item, draft, refs, evidence)
        pkg, period = axes["packaging"], axes["period_basis"]
        reasons = list(dict.fromkeys(item["reasons"] + pkg["reasons"] + period["reasons"]))
        cls = item["classification"]
        if pos and draft["lines"][pos - 1].get("stopped"):
            reasons.append("stopped")
        if "onetime_restore_blocked" in reasons and stopped:
            reasons.append("composition_changed_by_stop")
        if pos is None:
            reasons.append("previous_zero_dispense")
        elif bucket in (None, "dispensing_uncomparable"):
            reasons.append("comparison_unknown")
            if cls == outlook.CANDIDATE:
                cls = outlook.INSUFFICIENT_BASIS
        if cls == outlook.INSUFFICIENT_BASIS:
            status = "unknown"
        for timing in dict.fromkeys(timings):
            target = dict(position=stored, drug_name=item["drug_name"], timing=timing, source_ref=item["source_ref"])
            if pos is None:
                instruction, condition = "前回非交付", "次回は自動追加せず確認"
            else:
                instruction = _instruction(draft, pos, timing, reasons, changes)
                condition = "次回は要確認"
                if cls == outlook.CANDIDATE:
                    future = _packing(pkg["prep_groups"], pos, timing, "包装未定") if pkg["action"] == "restore" else instruction
                    condition = f"次回は同じ構成なら{future}が候補"
                elif cls == outlook.ENDS_THIS_TIME:
                    condition = "次回の追加なし"
            slot = TIMING_WORDS.get(timing, timing or "時点不明")
            text = f"今回の{slot}は{instruction}" if pos is not None else f"{slot}は前回非交付"
            current.append({**target, "text": f"{text}。{condition}"})
            basis.append((target, cls, bucket, reasons, period, item["confirmation_only"]))
    zero = result["summary"]["zero_dispense_status"]
    return current, basis, "failed" if zero == "failed" else status, zero


def _details(basis):
    return [{**target, "label": _LABELS[cls], "classification": cls, "reference": bucket,
             "reasons": reasons, "period_confirmed": period["confirmed"], "period_status": period["status"],
             "recheck_required": True, "confirmation_only": confirmation_only}
            for target, cls, bucket, reasons, period, confirmation_only in basis]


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

    def read(self, site, draft, *, request, patient_id, authorized, valid, inquiry_revision, tab_revision,
             comparison=None, expanded=None, **evidence):
        """毎回最新の根拠を渡す。expanded の省略は移動、真偽値は開閉を表す。"""
        if request is None or request is not self._request:
            return None
        self._request = None

        def unavailable(status, current=None):
            self.clear()
            return dict(status=status, zero_dispense_status=None, reason=_STATUS[status], expanded=False, owner=None, current=current or [], details=None)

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
                result = outlook.evaluate(draft, **evidence)
                if result["reason"] == "draft_voided" or outlook._is_voided(draft):
                    return unavailable("expired")
                if result["status"] != "ok":
                    return unavailable(result["status"])
                summary = entry.summarize_entry(draft, comparison=comparison)
                status = summary["status"]
                if status != "ready":
                    return unavailable(status if status in _STATUS else "unknown", _current_only(draft, result))
                if not result["items"]:
                    return unavailable("unknown")
                self._cache = _project(draft, summary, result, evidence)
                self._key = key
            elif expanded is not None:
                self._expanded = expanded
        except PermissionError:
            return unavailable("denied")
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            return unavailable("failed")
        current, basis, status, zero = self._cache
        if self._expanded and self._details is None:
            self._details = _details(basis)
        reason = "前回非交付の取得に失敗" if zero == "failed" else _STATUS.get(status)
        return dict(status=status, zero_dispense_status=zero, reason=reason, expanded=self._expanded, owner=site if self._expanded else None,
                    current=deepcopy(current), details=deepcopy(self._details) if self._expanded else None)
