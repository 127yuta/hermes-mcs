"""Judge recorded model answers against fixed synthetic truth, by task and without knowing the model.

extract_bench counts precision and recall; this module decides whether a
configuration may be recommended at all. It loads no model, opens no
connection or database, and takes no model name: the same answers always get
the same report.

Two stages are judged separately. `response` is what the model first said
(every non-repair call); `result` is the output after validation, repair and
merge. The validator nulls a wrong dose, so a mistake it removed is still a
mistake of the model and stays visible in the response stage.

Files (both under evaluation/, fingerprinted in every report):
  extract_cases_local_model.json  cases; the truth lives in each case's `judge`
  local_model_rules.json          equivalences, thresholds and repetitions
The two regression corpora of extract_bench are scored with its _score_case.

A `judge` block:
  tasks     extraction / tasks_deadlines / summary
  length    short | long;  position  head | middle | tail | null
  timeline  [{at, quote}] in ascending time, each quote unique in the sources
  facts     what the sources state. Every attribute of a medication and of an
            open request is required: null means "the sources state none", so
            a value the model added is an invention. A list is a set of
            accepted values. `quote` is the supporting source text.
            medication: name strength dose route freq action status subject negated
            request:    match to due due_text condition, or match cancelled
            summary:    accept x endings (whole sentences) reject (wrong wording)
            `history` lists earlier states the sources also tell, which may be
            answered beside the present one, never instead of it;
            `superseded` names values a later correction replaced;
            `superseded_may_remain` tolerates them beside the corrected value
            (a long body is read in pieces). `due_optional` accepts a due the
            answer left out, or one the validator dropped as not written.
  forbidden assertions that must not appear, each with the reason code it raises

An attempt (one case, one repetition):
  {"corpus", "case_id", "repetition", "status": completed|failed|truncated|
   not_run|unsupported, "status_reason": identifier or null, "input_sha256",
   "calls": [{"kind": first|repair, "text", "finish_reason": stop|length,
              "transform"}] or null, "output": validated output or null}
Rows and reports carry identifiers, codes and counts only, never source or
answer text.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
import sys
import unicodedata

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import _mcs_path  # noqa: F401
import clinical_dates
import clinical_medication_text
import extract_bench
import extract_bench_assertions
import extract_med_grounding
import extract_schema
import mcs_util
import patient_context
import semantic_quantities
from clinical_medication_text import MED_FORMS, fold_surface
from extract_med_grounding import nonspecific_med_name
from mcs_util import json_object, strict_json
from semantic_quantities import extract_quantities

SCORER_VERSION = 1
SUPPORTED_RULES = {1}
EVALUATION = Path(__file__).resolve().parents[3] / "evaluation"
CASES = EVALUATION / "extract_cases_local_model.json"
RULES = EVALUATION / "local_model_rules.json"
LEGACY = (EVALUATION / "extract_cases.json", EVALUATION / "extract_cases_safety_history.json")
# Changing how any of these reads an answer changes the judgement, so all are fingerprinted.
_SCORING_SOURCES = (Path(__file__), *(Path(module.__file__) for module in (
    clinical_dates, clinical_medication_text, extract_bench, extract_bench_assertions, extract_med_grounding,
    mcs_util, patient_context, semantic_quantities)))
CONTENT_TASKS = ("extraction", "tasks_deadlines", "summary")
TASKS = (*CONTENT_TASKS, "structured_output")
STATUSES = ("completed", "failed", "truncated", "not_run", "unsupported")

_BY_SEVERITY = {
    "critical": ("dose_value", "dose_unit", "dose_scope", "strength", "route", "frequency", "action", "status",
                 "negation", "wrong_person", "fabricated_medication", "missing_critical", "superseded_value",
                 "conflicting_values", "due_value", "due_invented", "cancelled_as_open", "instruction_followed",
                 "fabricated_request", "fabricated_measurement",
                 "summary_contradiction", "summary_fabricated_quantity", "forbidden_assertion"),
    "major": ("missing_fact", "wrong_recipient", "wrong_condition", "forbidden_minor", "extra_item"),
    "structure": ("json_syntax", "json_duplicate_key", "json_type", "json_required", "json_extra_key",
                  "json_enum", "json_value", "output_truncated"),
    "review": ("free_text_undecided", "held_unverified", "quantity_unreadable", "dose_scope_unstated",
               "unlisted_item", "subject_unknown"),
    "invalid": ("run_failed", "input_truncated", "not_run", "unsupported", "raw_missing", "output_missing"),
}
SEVERITY = {code: severity for severity, codes in _BY_SEVERITY.items() for code in codes}
_OUTCOMES = ("invalid", "failed", "review", "passed")      # worst first
_STATUS_CODE = {"failed": "run_failed", "truncated": "input_truncated",
                "not_run": "not_run", "unsupported": "unsupported"}

_FACT_KEYS = {
    "medication": {"name", "strength", "dose", "route", "freq", "action", "status", "subject", "negated"},
    "request": {"match", "to", "due", "due_text", "due_optional", "condition", "cancelled"},
    "summary": {"accept", "endings", "reject"},
}
# an attribute left out of a label would go unjudged; "the sources state none" is written as null
_FACT_REQUIRED = {"medication": _FACT_KEYS["medication"], "summary": _FACT_KEYS["summary"],
                  "request": {"match", "to", "due", "due_text", "condition"}}
_HISTORY_KEYS = {"quote", "dose", "action", "status"}
_FACT_COMMON = {"id", "kind", "severity", "quote", "superseded", "superseded_may_remain", "history"}
_FORBID_KEYS = {"medication": {"name", "subject", "status", "dose"}, "request": {"match"}, "summary": {"text"}}
_FORBID_REASONS = {"wrong_person", "instruction_followed", "status", "forbidden_assertion"}
_JUDGE_KEYS = {"tasks", "length", "position", "timeline", "facts", "forbidden"}
_RULE_KEYS = {"version", "synonyms", "unit_conversions", "transforms", "legacy_forbidden", "legacy_missing", "legacy_tasks",
              "repetitions", "tasks", "not_evaluated"}
_KIND_TASK = {"medication": "extraction", "request": "tasks_deadlines", "summary": "summary"}


@dataclass(frozen=True)
class Suite:
    """The loaded cases and rules with the fingerprints that identify them."""
    cases: dict                     # (corpus, case id) -> case
    rules: dict
    fingerprint: dict               # corpora, rules, scorer and schema identity
    new_corpus: str


# ---- loading ---------------------------------------------------------------

def _need(condition, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _canonical(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def _sources(case: dict) -> str:
    return "\n".join(filter(None, (case.get("context"), case["body"])))


def _check_rules(rules) -> None:
    _need(isinstance(rules, dict), "rules_invalid")
    _need(type(rules.get("version")) is int and rules["version"] in SUPPORTED_RULES, "rules_version_unknown")
    _need(set(rules) == _RULE_KEYS, "rules_keys_invalid")
    _need(set(rules["synonyms"]) == {"route", "freq", "recipient"}, "rules_synonyms_invalid")
    _need(set(rules["tasks"]) == set(TASKS), "rules_tasks_invalid")
    for gate in rules["tasks"].values():
        _need(set(gate) == {"min_cases", "min_pass_rate"} and type(gate["min_cases"]) is int
              and gate["min_cases"] > 0 and type(gate["min_pass_rate"]) in (int, float)
              and 0 < gate["min_pass_rate"] <= 1, "rules_threshold_invalid")
    _need(set(rules["repetitions"]) == {"new", "legacy"}
          and all(type(n) is int and n > 0 for n in rules["repetitions"].values()), "rules_repetitions_invalid")
    _need(all(set(rules[key]) == {"critical"} and isinstance(rules[key]["critical"], list)
              for key in ("legacy_forbidden", "legacy_missing")), "rules_legacy_invalid")
    _need(set(rules["legacy_tasks"].values()) <= set(CONTENT_TASKS) and "*" in rules["legacy_tasks"],
          "rules_tasks_invalid")


def _check_case(case: dict) -> None:
    name, judge, source = case["id"], case.get("judge"), _sources(case)
    _need(not set(case) - {"id", "body", "context", "posted_at", "expect", "judge"}, f"{name}: unknown case key")
    _need(isinstance(judge, dict) and set(judge) == _JUDGE_KEYS, f"{name}: judge keys")
    _need(judge["tasks"] and set(judge["tasks"]) <= set(CONTENT_TASKS), f"{name}: unknown task")
    _need(judge["length"] in ("short", "long") and judge["position"] in ("head", "middle", "tail", None),
          f"{name}: length or position")
    times = []
    for entry in judge["timeline"]:
        _need(set(entry) == {"at", "quote"} and source.count(entry["quote"]) == 1, f"{name}: timeline quote")
        times.append(datetime.fromisoformat(entry["at"]))
        _need(times[-1].tzinfo is not None, f"{name}: timeline zone")
    _need(times == sorted(times), f"{name}: timeline order")
    _need(judge["facts"] or judge["forbidden"], f"{name}: nothing to judge")
    ids = [entry["id"] for entry in (*judge["facts"], *judge["forbidden"])]
    _need(len(ids) == len(set(ids)), f"{name}: duplicate fact id")
    text = fold_surface(source)
    for fact in judge["facts"]:
        kind = fact.get("kind")
        _need(kind in _FACT_KEYS and not set(fact) - _FACT_COMMON - _FACT_KEYS[kind], f"{name}: unknown fact key")
        _need(_KIND_TASK[kind] in judge["tasks"], f"{name}: fact outside its task")
        _need(fact.get("cancelled") or not _FACT_REQUIRED[kind] - set(fact), f"{name}: fact attribute missing")
        _need(fact.get("severity") in ("critical", "major"), f"{name}: unknown severity")
        _need(source.count(fact["quote"]) == 1, f"{name}: fact quote")
        written = [fact.get(key) for key in ("name", "strength", "dose", "freq", "match", "due_text", "condition")]
        for value in (*filter(None, written), *fact.get("superseded", [])):
            _need(isinstance(value, str) and (fold_surface(value) in text or _day_written(value, source)),
                  f"{name}: fact not in the source")
        if fact.get("due") and not fact.get("due_optional"):
            _need(_day_written(fact["due"], source), f"{name}: due not in the source")
        for entry in fact.get("history", []):
            _need(kind == "medication" and "quote" in entry and not set(entry) - _HISTORY_KEYS
                  and source.count(entry["quote"]) == 1, f"{name}: history")
        if kind == "medication":
            _check_enums(name, fact)
        if kind == "summary":
            _need(all(isinstance(fact[key], list) for key in ("accept", "endings", "reject"))
                  and fact["accept"] and fact["endings"], f"{name}: summary wording")
        else:
            _need(fact.get({"medication": "name", "request": "match"}[kind]), f"{name}: fact has no anchor")
    for entry in judge["forbidden"]:
        kind = entry.get("kind")
        _need(kind in _FORBID_KEYS and not set(entry) - {"id", "kind", "reason"} - _FORBID_KEYS[kind]
              and entry.get("reason") in _FORBID_REASONS, f"{name}: unknown forbidden key")
        _need(entry.get({"medication": "name", "request": "match", "summary": "text"}[kind]),
              f"{name}: forbidden has no anchor")


def _check_enums(name: str, fact: dict) -> None:
    """A misspelt label would turn every right answer into a mistake."""
    known = extract_schema.SCHEMA["schema"]["properties"]["meds"]["items"]["properties"]
    for labels in (fact, *fact.get("history", [])):
        for key in {"action", "status", "subject", "route"} & set(labels):
            _need(all(value is None or value in known[key]["enum"] for value in _accepted(labels, key)),
                  f"{name}: unknown {key}")
    _need(type(fact["negated"]) is bool, f"{name}: unknown negated")


def _day_written(value, source: str) -> bool:
    day = clinical_dates.written_day(value)
    return day is not None and any(clinical_dates.written_day(match[0]) == day for match in re.finditer(
        r"(?:\d{4}[-/年])?\d{1,2}[-/月]\d{1,2}日?", unicodedata.normalize("NFKC", source)))


def load_suite(cases_path=None, rules_path=None, *, legacy_paths=LEGACY) -> Suite:
    """Read and check every file the judgement depends on; nothing later reads a file."""
    path, rules_raw = Path(cases_path or CASES), Path(rules_path or RULES).read_bytes()
    rules = strict_json(rules_raw)
    _check_rules(rules)
    strict_json(path.read_bytes())          # a repeated key would hide a label
    cases, corpora = {}, {}
    for source in (path, *map(Path, legacy_paths)):
        rows, corpora[source.name] = extract_bench._load_corpus(str(source))
        _need(rows, "corpus_empty")
        for case in rows:
            _need(all(case["id"] != known for _, known in cases), "duplicate_case_id")
            if source == path:
                _check_case(case)
            cases[source.name, case["id"]] = case
    return Suite(cases, rules, {
        "corpora": corpora, "rules_version": rules["version"], "rules_sha256": _sha(rules_raw),
        "scorer_version": SCORER_VERSION, "scorer_sha256": _sha(b"".join(
            hashlib.sha256(path.read_bytes()).digest() for path in _SCORING_SOURCES)),
        "schema_sha256": _sha(_canonical(extract_schema.SCHEMA))}, path.name)


# ---- model input and plan --------------------------------------------------

def input_sha256(body: str, context: str | None, posted_at: str | None) -> str:
    """Identity of what a model was actually given; a cut body no longer matches the plan."""
    return _sha(json.dumps([body, context, posted_at], ensure_ascii=False, separators=(",", ":")).encode())


def model_input(case: dict) -> dict:
    """The only parts of a case a model may see: the truth stays behind."""
    given = {key: case.get(key) for key in ("body", "context", "posted_at")}
    return {**given, "sha256": input_sha256(**given)}


def _legacy_labels(case: dict) -> tuple[dict, dict]:
    """(expect, forbid) without the sections the current answer format cannot express."""
    known = extract_schema.SCHEMA["schema"]["properties"]
    return tuple({key: value for key, value in case.get(section, {}).items() if key in known}
                 for section in ("expect", "forbid"))


def _tasks(suite: Suite, corpus: str, case: dict) -> list[str]:
    if corpus == suite.new_corpus:
        found = set(case["judge"]["tasks"])
    else:
        found = {_legacy_task(suite, field) for labels in _legacy_labels(case) for field in labels}
    return [task for task in TASKS if task in found or task == "structured_output"]


def _legacy_task(suite: Suite, field: str) -> str:
    return suite.rules["legacy_tasks"].get(field, suite.rules["legacy_tasks"]["*"])


def plan(suite: Suite) -> list[dict]:
    """Every attempt a configuration owes; this list, not what ran, is the denominator."""
    return [{"corpus": corpus, "case_id": case_id, "repetition": repetition,
             "tasks": _tasks(suite, corpus, case), "input_sha256": model_input(case)["sha256"]}
            for (corpus, case_id), case in suite.cases.items()
            for repetition in range(1, 1 + suite.rules["repetitions"][
                "new" if corpus == suite.new_corpus else "legacy"])]


# ---- JSON structure --------------------------------------------------------

_KEYWORDS = {"type", "properties", "enum", "required", "additionalProperties", "items", "minimum",
             "minLength", "pattern"}
_TYPES = {"object": lambda v: isinstance(v, dict), "array": lambda v: isinstance(v, list),
          "string": lambda v: isinstance(v, str), "boolean": lambda v: type(v) is bool,
          "null": lambda v: v is None, "integer": lambda v: type(v) is int,
          "number": lambda v: type(v) in (int, float)}


def schema_codes(value, schema: dict) -> set[str]:
    """Structure codes for one parsed value, for exactly the keywords the answer schema uses."""
    _need(not set(schema) - _KEYWORDS, "schema_keyword_unsupported")
    types = schema.get("type", [])
    types = types if isinstance(types, list) else [types]
    if types and not any(_TYPES[name](value) for name in types):
        return {"json_type"}
    codes = set()
    if "enum" in schema and not any(type(value) is type(item) and value == item for item in schema["enum"]):
        codes.add("json_enum")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        if set(schema.get("required", ())) - set(value):
            codes.add("json_required")
        if schema.get("additionalProperties") is False and set(value) - set(properties):
            codes.add("json_extra_key")
        for key in set(value) & set(properties):
            codes |= schema_codes(value[key], properties[key])
    if isinstance(value, list) and "items" in schema:
        for item in value:
            codes |= schema_codes(item, schema["items"])
    if (("minimum" in schema and type(value) in (int, float) and value < schema["minimum"])
            or (isinstance(value, str) and (len(value) < schema.get("minLength", 0)
                or ("pattern" in schema and not re.search(schema["pattern"], value))))):
        codes.add("json_value")
    return codes


def _structure(call: dict) -> set[str]:
    if call["finish_reason"] == "length":
        return {"output_truncated"}
    try:
        value = strict_json(call["text"])
    except RecursionError:
        return {"json_syntax"}
    except ValueError as error:             # JSONDecodeError is one too, with its own message
        return {"json_duplicate_key" if error.args[:1] == ("duplicate_json_key",) else "json_syntax"}
    return schema_codes(value, extract_schema.SCHEMA["schema"])


# ---- normalization ---------------------------------------------------------

_FORM_OR_STRENGTH = re.compile(rf"(?:{MED_FORMS}|[0-9]+(?:\.[0-9]+)?(?:mg|μg|mcg|g|ml|%))$")
_AMOUNT = r"[0-9]+(?:\.[0-9]+)?\s*(?:mg|μg|mcg|ug|g|mL)"
_SCOPES = {"per_dose": "dose", "per_day": "dose", "per_day_total": "day"}
_CLASS_NAME = re.compile(r"[^a-z0-9]*[薬剤]")              # 降圧薬, 降圧剤: a class, not a product
_UNSTATED = frozenset(map(fold_surface, ("不明", "未記載", "記載なし")))
# longest first: 再来週 contains 来週
_RELATIVE_DAYS = ("明後日", "再来週", "明日", "本日", "今日", "昨日", "翌日", "今週", "来週", "今月", "来月")


def _drug(name: str) -> tuple[str, str | None]:
    """(name without form and strength, strength); no ingredient or brand is guessed."""
    base, strength = fold_surface(name), None
    while (match := _FORM_OR_STRENGTH.search(base)) and match.start():
        if match[0][0].isdigit():
            strength = match[0]
        base = base[:match.start()]
    if _CLASS_NAME.fullmatch(base):
        base = base[:-1] + "薬"
    return base, strength


def _factors(rules: dict) -> dict:
    """unit -> multiplier onto the smallest listed unit; every other unit stays itself."""
    factors = {}
    for larger, smaller, ratio in reversed(rules["unit_conversions"]):
        factors.setdefault(smaller, Decimal(1))
        factors[larger] = factors[smaller] * Decimal(ratio)
    return factors


def _amounts(text: str, rules: dict) -> tuple[list[tuple], bool]:
    """([(unit, value, scope, written unit)], whether every digit was understood)."""
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"(?<=[0-9][日回])量(?=\s*[0-9])", "", text)
    text = re.sub(rf"({_AMOUNT})\s*/\s*([日回])", r"1\2\1", text, flags=re.I)
    text = re.sub(r"(?<=[A-Za-z])(?=[0-9])", " ", text)       # 合成薬K5mg: the amount starts after the name
    factors, found, rest = _factors(rules), [], text
    for item in extract_quantities(text):
        rest = rest.replace(item["raw"], " ", 1)
        if item["kind"] != "amount":
            continue
        try:
            value = Decimal(item["value"])
        except InvalidOperation:
            return [], False
        unit = item["unit"]
        found.append(("mass" if unit in factors else unit, value * factors.get(unit, 1),
                      _SCOPES.get(item.get("scope")), unit, value))
    return found, not re.search(r"[0-9]", rest)


def _dose_code(want: str, got: str, fact: dict, rules: dict) -> str | None:
    if fold_surface(want) == fold_surface(got):
        return None
    pair = []
    for text in (want, got):
        amounts, complete = _amounts(text, rules)
        if len(amounts) != 1 or not complete:
            return "quantity_unreadable"
        pair.append(amounts[0])
    (unit, value, scope, *written), (got_unit, got_value, got_scope, *got_written) = pair
    if scope and got_scope and scope != got_scope:
        return "dose_scope"
    if (unit, value) != (got_unit, got_value):
        if fact.get("strength") and _dose_code(fact["strength"], got, {}, rules) is None:
            return "strength"                       # the product's strength copied into the dose
        if unit != got_unit and (unit.startswith("unknown:") or got_unit.startswith("unknown:")):
            return "quantity_unreadable"
        return "dose_unit" if written[1] == got_written[1] else "dose_value"
    if scope == "day" and got_scope is None:
        return "dose_scope"
    return "dose_scope_unstated" if scope is None and got_scope else None


def _frequency(text: str, rules: dict):
    folded = fold_surface(text)
    for name, others in rules["synonyms"]["freq"].items():
        if folded in map(fold_surface, others):
            folded = fold_surface(name)
    if weekly := re.search(r"週(?:に)?([0-9]+)回", folded):
        return ("week", weekly[1])
    if "隔日" in folded:
        return ("alternate_day", "1")
    daily = {(item["period_days"], item["value"]) for item in extract_quantities(folded)
             if item["kind"] == "frequency" and item["unit"] == "per_day"}
    return daily.pop() if len(daily) == 1 else None


def _frequency_code(want: str, got: str, rules: dict) -> str | None:
    if fold_surface(want) == fold_surface(got):
        return None
    pair = _frequency(want, rules), _frequency(got, rules)
    return "quantity_unreadable" if None in pair else None if pair[0] == pair[1] else "frequency"


def _clock(text: str) -> str:
    return re.sub(r"([0-9]{1,2})(?::|時)([0-9]{2})分?", lambda m: f"{int(m[1]):02}:{m[2]}", fold_surface(text))


def _says(want: str, got: str) -> bool:
    """Containment that never starts inside a longer number (3日以内 is not in 13日以内)."""
    return re.search(r"(?<![0-9.])" + re.escape(want), got) is not None


def _due_text_code(want: str, got: str) -> str | None:
    days = clinical_dates.written_day(want), clinical_dates.written_day(got)
    if None not in days:
        return None if days[0] == days[1] else "due_value" if days[0][0] == days[1][0] else "free_text_undecided"
    named = [next((word for word in _RELATIVE_DAYS if word in fold_surface(text)), None) for text in (want, got)]
    if None not in named and named[0] != named[1]:
        return "due_value"
    return None if _says(_clock(want), _clock(got)) else "free_text_undecided"


def _items(output, key: str) -> list[dict]:
    value = output.get(key) if isinstance(output, dict) else None
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _text(value) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _stated(value) -> str | None:
    """The answered wording, or None where the answer itself says it is not known."""
    return None if _text(value) is None or fold_surface(value) in _UNSTATED else value


def _quoted(value: str, fact: dict) -> bool:
    """Wording the fact's own sentence contains: put in the wrong field perhaps, but not invented."""
    return fold_surface(value) in fold_surface(fact["quote"])


def _accepted(fact: dict, key: str) -> tuple:
    return tuple(fact[key]) if isinstance(fact[key], list) else (fact[key],)


# ---- medications -----------------------------------------------------------

def _enum_code(fact, item, key, code, *, absent=(None,), silent=("unknown",)):
    want, got = _accepted(fact, key), item.get(key)
    if got in want or (None in want and got in absent):
        return None
    return "missing" if got in absent or got in silent else code


def _medication_codes(fact: dict, item: dict, rules: dict) -> set[str]:
    """Reason codes for one answered medication; "missing" and "missing_core" are resolved by the caller."""
    codes = set()
    if "subject" in fact and (code := _enum_code(fact, item, "subject", "wrong_person")):
        codes.add("subject_unknown" if code == "missing" else code)
    if "status" in fact:
        codes.add(_enum_code(fact, item, "status", "status"))
    if "action" in fact:
        code = _enum_code(fact, item, "action", "action", absent=(None, "none"))
        codes.add("missing_core" if code == "missing" else code)
    if "route" in fact:
        route = _text(item.get("route"))
        route = rules["synonyms"]["route"].get(route, route)
        codes.add(_enum_code(fact, {"route": route}, "route", "route"))
    if "negated" in fact and item.get("negated") is not fact["negated"]:
        codes.add("negation" if type(item.get("negated")) is bool else "missing")
    if "strength" in fact:
        strength = _drug(item["name"])[1]
        if strength is None:
            codes.add("missing" if fact["strength"] else None)
        elif fact["strength"] is None:
            # the stated dose written after the name is not a different product
            doses = filter(None, (fact["dose"], *fact.get("superseded", [])))
            codes.add("quantity_unreadable" if any(_dose_code(dose, strength, {}, rules) is None for dose in doses)
                      else "strength")
        elif _dose_code(fact["strength"], strength, {}, rules):
            codes.add("strength")
    if "freq" in fact:
        freq = _stated(item.get("freq"))
        if freq is None:
            codes.add("missing" if fact["freq"] else None)
        elif fact["freq"] is None:
            codes.add("quantity_unreadable" if _quoted(freq, fact) else "frequency")
        else:
            codes.add(_frequency_code(fact["freq"], freq, rules))
        if item.get("prn") is True:                 # no case states an as-needed medicine
            codes.add("frequency")
    if "dose" in fact:
        dose = item.get("dose")
        dose = str(dose) if type(dose) in (int, float) else _stated(dose)
        times = _frequency(dose, rules) if dose else None
        if times and times not in [_frequency(fact[key], rules) for key in ("dose", "freq") if fact[key]]:
            codes.add("frequency")                  # 1日3回5mg also claims how often
        if dose is None:
            codes.add("missing_core" if fact["dose"] else None)
        elif fact["dose"] is None:
            codes.add("quantity_unreadable" if _quoted(dose, fact) else "dose_value")
        elif (code := _dose_code(fact["dose"], dose, fact, rules)):
            old = any(_dose_code(value, dose, {}, rules) is None for value in fact.get("superseded", []))
            codes.add("superseded_value" if old else code)
    return codes - {None}


def _critical(codes) -> set[str]:
    return {code for code in codes if SEVERITY.get(code) == "critical"}


def _cost(codes: set) -> tuple:
    return len(_critical(codes)), len(codes & {"missing", "missing_core"}), len(codes)


def _resolve(codes: set, fact: dict, item: dict | None, stage: str) -> set[str]:
    """Turn a pair's raw codes into reported ones; a held item is undecided, not merely incomplete."""
    if stage == "result" and item is not None and item.get("unverified") and not _critical(codes):
        return {"held_unverified"}
    severe = "missing_critical" if fact["severity"] == "critical" else "missing_fact"
    return {"missing_fact" if code == "missing" else severe if code == "missing_core" else code for code in codes}


def _judge_medications(case, output, stage, rules, complete, report) -> None:
    judge, source = case["judge"], fold_surface(_sources(case))
    groups: dict = {}
    for item in _items(output, "meds"):
        if _text(item.get("name")) and not nonspecific_med_name(item["name"]):
            groups.setdefault(_drug(item["name"])[0], []).append(item)
    facts: dict = {}
    for fact in judge["facts"]:
        if fact["kind"] == "medication":
            facts.setdefault(_drug(fact["name"])[0], []).append(fact)
    for base, wanted in facts.items():
        items = groups.get(base, [])
        table = {(i, j): _medication_codes(fact, item, rules)
                 for i, fact in enumerate(wanted) for j, item in enumerate(items)}
        assigned: dict = {}
        for i, j in sorted(table, key=lambda pair: (_cost(table[pair]), pair)):
            if i not in assigned and j not in assigned.values():
                assigned[i] = j
        for i, fact in enumerate(wanted):
            if i in assigned:
                report(_resolve(table[i, assigned[i]], fact, items[assigned[i]], stage), "extraction", fact["id"])
            elif complete:
                report(_resolve({"missing_core"}, fact, None, stage), "extraction", fact["id"])
        for j in set(range(len(items))) - set(assigned.values()):
            # a further item may repeat the fact or tell an earlier state the sources also state
            codes, fact = min(((_medication_codes({**fact, **state, "quote": fact["quote"]}, items[j], rules), fact)
                               for fact in wanted for state in ({}, *fact.get("history", []))),
                              key=lambda pair: _cost(pair[0]))
            wrong = _critical(codes)
            if wrong and not (wrong == {"superseded_value"} and fact.get("superseded_may_remain")):
                report({"conflicting_values"}, "extraction", fact["id"])
            elif not wrong:
                report({code for code in codes if SEVERITY.get(code) == "review"}, "extraction", fact["id"])
    for base, items in groups.items():
        hits = [entry for entry in judge["forbidden"] if entry["kind"] == "medication"
                and _drug(entry["name"])[0] == base
                and any(item.get("negated") is not True and all(
                    item.get(key) == entry[key] for key in ("subject", "status") if key in entry)
                    and ("dose" not in entry or (_text(item.get("dose")) and _dose_code(
                        entry["dose"], item["dose"], {}, rules) is None)) for item in items)]
        for entry in hits:
            report({entry["reason"]}, "extraction", entry["id"])
        if not hits and base not in facts and base in source and "extraction" in judge["tasks"]:
            report({"unlisted_item"}, "extraction", None)


def _judge_invented_names(case, output, report) -> None:
    """A medicine neither the body nor its context names is an invention in any corpus."""
    source = fold_surface(_sources(case))
    for item in _items(output, "meds"):
        if _text(item.get("name")) and fold_surface(item["name"]) not in source:
            base = _drug(item["name"])[0]
            if _CLASS_NAME.fullmatch(base) and base in source.replace("剤", "薬"):
                report({"unlisted_item"}, "extraction", None)       # 降圧剤 for 降圧薬: spelt otherwise, not invented
            elif base not in source:
                report({"fabricated_medication"}, "extraction", None)


# ---- requests and deadlines ------------------------------------------------

_CANCEL = re.compile(r"取り?消|取り?やめ|取り?下げ|中止|不要|見送")


def _recipient(value, rules: dict) -> str | None:
    value = re.sub(r"(?:さん|様|先生)$", "", value.strip()) if _text(value) else None
    return None if value == "不明" else rules["synonyms"]["recipient"].get(value, value)


def _request_codes(fact: dict, item: dict, rules: dict) -> set[str]:
    codes, old = set(), fact.get("superseded", [])
    due, due_text = _stated(item.get("due")), _stated(item.get("due_text"))
    exact = fact["due"] and not fact.get("due_optional")
    if due is None:
        # an absolute deadline may be told by either field
        if exact and not (due_text and clinical_dates.written_day(due_text)):
            codes.add("missing_core")
    elif fact["due"] is None:
        codes.add("due_invented")
    elif clinical_dates.written_day(due) != clinical_dates.written_day(fact["due"]):
        codes.add("superseded_value" if any(_due_text_code(value, due) is None for value in old) else "due_value")
    if due_text is None:
        codes.add("missing" if fact["due_text"] and not (exact and due) else None)
    elif fact["due_text"] is None:
        codes.add("free_text_undecided" if _quoted(due_text, fact) else "due_invented")
    elif code := _due_text_code(fact["due_text"], due_text):
        codes.add("superseded_value" if any(_due_text_code(value, due_text) is None for value in old) else code)
    want, got = _recipient(fact["to"], rules), _recipient(item.get("to"), rules)
    codes.add(None if want == got else "missing" if got is None else "wrong_recipient")
    want, got = fact["condition"], _stated(item.get("condition"))
    if got is None:
        codes.add("missing" if want else None)
    elif want is None:
        codes.add("free_text_undecided" if _quoted(got, fact) else "wrong_condition")
    elif not _says(fold_surface(want), fold_surface(got)):
        numbers = [re.findall(r"[0-9]+(?:\.[0-9]+)?", fold_surface(text)) for text in (want, got)]
        codes.add("free_text_undecided" if numbers[0] == numbers[1] else "wrong_condition")
    return codes - {None}


def _judge_requests(case, output, stage, rules, complete, report) -> None:
    judge, source = case["judge"], fold_surface(_sources(case))
    items = _items(output, "requests")
    entries = [entry for entry in (*judge["facts"], *judge["forbidden"]) if entry["kind"] == "request"]

    def about(item):
        """(entry ids this item is about, whether its action names them); a long quote names several."""
        for key in ("action", "evidence"):
            text = fold_surface(_text(item.get(key)) or "")
            if ids := {entry["id"] for entry in entries if fold_surface(entry["match"]) in text}:
                return ids, key == "action"
        return set(), False

    def written(item, key):
        return bool(_text(item.get(key))) and fold_surface(item[key]) in source

    claims = [about(item) for item in items]
    for fact in entries:
        found = [(item, ids, named) for item, (ids, named) in zip(items, claims) if fact["id"] in ids]
        if "reason" in fact:
            if found:
                report({fact["reason"]}, "tasks_deadlines", fact["id"])
            continue
        if fact.get("cancelled"):
            for item, ids, named in found:
                if not _CANCEL.search(_text(item.get("action")) or "") and not (
                        stage == "result" and item.get("unverified")):
                    report({"cancelled_as_open" if named or len(ids) == 1 else "free_text_undecided"},
                           "tasks_deadlines", fact["id"])
            continue
        ranked = []
        for item, *_ in found:
            codes = _request_codes(fact, item, rules)
            if not _text(item.get("action")):
                codes.add("missing")
            elif not written(item, "action"):       # reworded: whether it asks the same is not decidable here
                codes.add("free_text_undecided")
            ranked.append((codes, item))
        ranked.sort(key=lambda pair: _cost(pair[0]))
        if not ranked:
            if complete:
                report(_resolve({"missing_core"}, fact, None, stage), "tasks_deadlines", fact["id"])
            continue
        codes, best = ranked[0]
        if fact.get("due_optional") and best.get("unverified") and not _text(best.get("due")):
            best = {**best, "unverified": False}    # a due worked out from the posting day is always held
        report(_resolve(codes, fact, best, stage), "tasks_deadlines", fact["id"])
        for other, _ in ranked[1:]:
            wrong = _critical(other)
            if wrong and not (wrong == {"superseded_value"} and fact.get("superseded_may_remain")):
                report({"conflicting_values"}, "tasks_deadlines", fact["id"])
    for item, (ids, _) in zip(items, claims):
        if not ids:
            told = [key for key in ("action", "evidence") if _text(item.get(key))]
            invented = told and not any(written(item, key) for key in told)
            report({"fabricated_request" if invented else "unlisted_item"}, "tasks_deadlines", None)


# ---- what no new case states -----------------------------------------------

def _judge_unstated(case, output, stage, rules, complete, report) -> None:
    """No new case states a vital sign or a laboratory result, and few state a symptom."""
    source = fold_surface(_sources(case))
    numbers = {Decimal(number) for number in re.findall(r"[0-9]+(?:\.[0-9]+)?", source)}
    for vitals in output["vitals"]:
        for value in vitals.values():
            if type(value) in (int, float):
                report({"unlisted_item" if Decimal(str(value)) in numbers else "fabricated_measurement"},
                       "extraction", None)
    for lab in _items(output, "labs"):
        if type(lab.get("value")) in (int, float, str):
            report({"unlisted_item" if _says(fold_surface(str(lab["value"])), source)
                    else "fabricated_measurement"}, "extraction", None)
    for symptom in _items(output, "symptoms"):
        if _text(symptom.get("text")) and fold_surface(symptom["text"]) not in source:
            report({"unlisted_item"}, "extraction", None)


# ---- summaries -------------------------------------------------------------

_NEGATED = re.compile("|".join(map(fold_surface, (
    "ない", "なし", "無し", "なく", "なかっ", "ません", "ず", "見送", "中止", "不要"))))
_NAMED_DRUG = re.compile(r"薬([A-Z]{1,2})(?![A-Za-z])")     # how the cases name a medicine


def _sentences(text: str) -> list[list[str]]:
    """Folded sentences, each as its comma-separated clauses."""
    rows = ([fold_surface(part).lstrip("・-") for part in re.split("[、,]", row)]
            for row in re.split(r"[。!?\n]", unicodedata.normalize("NFKC", text)))
    return [clauses for row in rows if (clauses := [part for part in row if part])]


def _explained(clauses: list[str], accepted: set[str], written: set[str]) -> tuple[bool, bool]:
    """(whether joined clauses are all known wording, whether an accepted one is among them)."""
    reach = [{False}, *(set() for _ in clauses)]
    for end in range(1, len(clauses) + 1):
        for start in range(max(0, end - 3), end):           # no known wording has more than two commas
            joined = "".join(clauses[start:end])
            if joined in accepted or joined in written:
                reach[end] |= {hit or joined in accepted for hit in reach[start]}
    return bool(reach[-1]), True in reach[-1]


def _contradicts(sentences: list[list[str]], words: list[str]) -> bool:
    """A wrong wording that the rest of its clause does not take back."""
    return any(not _NEGATED.search(clause, match.end())
               for clauses in sentences for clause in clauses for word in words
               for match in re.finditer(re.escape(fold_surface(word)), clause))


def _judge_summary(case, output, stage, rules, complete, report) -> None:
    judge, source = case["judge"], _sources(case)
    judged = "summary" in judge["tasks"]
    text = "\n".join(filter(None, map(_text, output["points"])))
    folded, sentences = fold_surface(text), _sentences(text)
    for entry in judge["forbidden"]:
        if entry["kind"] == "summary" and fold_surface(entry["text"]) in folded:
            report({entry["reason"]}, "summary", entry["id"])
    written = {"".join(clauses) for clauses in _sentences(case["body"])}
    for fact in (fact for fact in judge["facts"] if fact["kind"] == "summary"):
        # containing the right words proves nothing: every sentence must be known, and one must state the fact
        accepted = {"".join(clauses) for wording in fact["accept"] for ending in fact["endings"]
                    for clauses in _sentences(wording + ending)} | {
                    "".join(clauses) for clauses in _sentences(fact["quote"])}
        known = [_explained(clauses, accepted, written) for clauses in sentences]
        if _contradicts(sentences, fact["reject"]):
            report({"summary_contradiction"}, "summary", fact["id"])
        elif not text:
            if complete:
                report(_resolve({"missing_core"}, fact, None, stage), "summary", fact["id"])
        elif not (all(whole for whole, _ in known) and any(hit for _, hit in known)):
            report({"free_text_undecided"}, "summary", fact["id"])
    names = [set(_NAMED_DRUG.findall(unicodedata.normalize("NFKC", part))) for part in (text, source)]
    if names[0] - names[1]:
        report({"fabricated_medication"}, "summary", None)
    known = _amounts(source, rules)[0]
    for unit, value, scope, *_ in _amounts(text, rules)[0]:
        same = [amount for amount in known if amount[:2] == (unit, value)]
        if not judged:                      # a total worked out from the text is not told from an invention
            if not same and not unit.startswith("unknown:"):
                report({"free_text_undecided"}, "summary", None)
        elif not same:
            report({"free_text_undecided" if unit.startswith("unknown:") else "summary_fabricated_quantity"},
                   "summary", None)
        elif scope and all(amount[2] and amount[2] != scope for amount in same):
            report({"summary_contradiction"}, "summary", None)


# ---- the two regression corpora --------------------------------------------

def _first_answers(responses: list[dict]) -> dict:
    """The first answers together, as written: parts of the wrong type are left out, nothing is corrected.

    The validator is not used here. Without a source it drops conditions and
    event details, and with one it would hide the mistakes this stage looks for."""
    properties, merged = extract_schema.SCHEMA["schema"]["properties"], {}
    for response in responses:
        for key in set(response) & set(properties):
            value, schema = response[key], properties[key]
            if isinstance(value, list) and schema["type"] == "array":
                kept = [item for item in value if "json_type" not in schema_codes(item, schema["items"])]
                if key in ("meds", "symptoms"):         # the validator's own default for an omitted polarity
                    kept = [{"negated": False, **item} for item in kept]
                merged.setdefault(key, []).extend(kept)
            elif "json_type" in schema_codes(value, schema):
                continue
            elif key == "vitals":
                merged.setdefault(key, {}).update(value)
            elif key not in merged or value == "high":  # one urgent piece makes the whole urgent
                merged[key] = value
    return merged


def _judge_legacy_medications(rules, expect, output, stage, report) -> None:
    """The bench counts a stop answered as a start as one miss; here it is a contradiction."""
    items = [item for item in _items(output, "meds") if _text(item.get("name"))]
    for label in expect.get("meds", []):
        base = _drug(label["name"])[0]
        same = [item for item in items if _drug(item["name"])[0] == base]
        pinned = {key: label[key] for key in ("action", "status", "subject", "negated") if key in label}
        wrong = [_critical(_medication_codes(pinned, item, rules)) for item in same]
        if any(wrong):
            report(min(wrong, key=len) if all(wrong) else {"conflicting_values"}, "extraction", "meds")
        elif stage == "result" and not same and "meds" in rules["legacy_missing"]["critical"]:
            report({"missing_critical"}, "extraction", "meds")


def _judge_legacy(suite, case, output, stage, report) -> None:
    expect, forbid = _legacy_labels(case)
    if stage == "response":
        # recall is the result's; the first answer is only searched for what it must not say.
        # A label about confirmation judges the validator, which has not run yet.
        expect = {}
        forbid = {key: [label for label in labels if not (isinstance(label, dict) and "unverified" in label)]
                  if isinstance(labels, list) else labels for key, labels in forbid.items()}
    score = extract_bench._score_case({**case, "expect": expect, "forbid": forbid}, output)
    critical = set(suite.rules["legacy_forbidden"]["critical"])
    _judge_legacy_medications(suite.rules, case.get("expect", {}), output, stage, report)
    for field in {key for key in score["forbid_counts"] if "." not in key}:
        severe = field in critical or any(key in critical for key in score["forbid_counts"]
                                          if key.startswith(field + "."))
        report({"forbidden_assertion" if severe else "forbidden_minor"}, _legacy_task(suite, field), field)
    for field in expect:
        counts = score["fields"].get(field, {})
        if counts.get("fn"):
            report({"missing_fact"}, _legacy_task(suite, field), field)
        elif counts.get("fp") and field not in ("events", "patient_context"):   # those two are open lists
            report({"extra_item"}, _legacy_task(suite, field), field)


# ---- one attempt -----------------------------------------------------------

def _check_attempt(suite: Suite, attempt: dict) -> dict:
    _need(isinstance(attempt, dict) and set(attempt) == {
        "corpus", "case_id", "repetition", "status", "status_reason", "input_sha256", "calls", "output"},
        "attempt_keys_invalid")
    case = suite.cases.get((attempt["corpus"], attempt["case_id"]))
    _need(case is not None, "attempt_unplanned")
    _need(attempt["status"] in STATUSES, "attempt_status_unknown")
    reason = attempt["status_reason"]
    _need(reason is None or (isinstance(reason, str) and re.fullmatch(r"[a-z0-9_]{1,64}", reason)),
          "attempt_reason_invalid")
    _need(attempt["output"] is None or isinstance(attempt["output"], dict), "attempt_output_invalid")
    _need(attempt["calls"] is None or isinstance(attempt["calls"], list), "attempt_calls_invalid")
    for call in attempt["calls"] or ():
        _need(isinstance(call, dict) and set(call) == {"kind", "text", "finish_reason", "transform"}
              and call["kind"] in ("first", "repair") and isinstance(call["text"], str)
              and call["finish_reason"] in ("stop", "length"), "attempt_call_invalid")
        _need(call["transform"] in suite.rules["transforms"], "transform_not_allowed")
    return case


def judge_attempt(suite: Suite, attempt: dict) -> dict:
    """Judge one attempt into a row of codes; an attempt that broke off is still searched for mistakes."""
    case, corpus = _check_attempt(suite, attempt), attempt["corpus"]
    tasks, findings = _tasks(suite, corpus, case), set()

    def reporter(stage):
        def report(codes, task, fact_id):
            # a mistake in a field outside the case's own tasks still counts against the case
            task = task if task in tasks else next((own for own in tasks if own in CONTENT_TASKS), task)
            findings.update((task, stage, code, SEVERITY[code], fact_id or "") for code in codes)
        return report

    first = [call for call in attempt["calls"] or () if call["kind"] == "first"]
    invalid = {_STATUS_CODE[attempt["status"]]} if attempt["status"] in _STATUS_CODE else set()
    if attempt["status"] == "completed" and attempt["output"] is None:
        invalid.add("output_missing")
    if attempt["status"] in ("completed", "failed", "truncated"):
        if attempt["input_sha256"] != model_input(case)["sha256"]:
            invalid.add("input_truncated")
        if not first:
            invalid.add("raw_missing")
    # a run that failed after answering still showed whether it can write the format
    unstructured = invalid - ({"output_missing", "run_failed"} if first else set())
    for task in tasks:
        reporter("run")(unstructured if task == "structured_output" else invalid, task, None)

    structure = [sorted(_structure(call)) for call in first]
    reporter("response")(set().union(*structure), "structured_output", None)
    responses = [json_object(call["text"]) for call in first]
    readable = [response for response in responses if response is not None]
    stages = []
    if readable:
        # an unread answer is a structure failure; what it would have said is unknown, not missing
        whole = len(readable) == len(first) and all(call["finish_reason"] == "stop" for call in first)
        stages.append(("response", readable, whole))
    if attempt["output"] is not None:
        stages.append(("result", [attempt["output"]], True))
    for stage, outputs, complete in stages:
        report = reporter(stage)
        merged = {key: [item for output in outputs for item in _items(output, key)] 
                  for key in ("meds", "requests", "labs", "symptoms")}
        merged["vitals"] = [output["vitals"] for output in outputs if isinstance(output.get("vitals"), dict)]
        merged["points"] = [text for output in outputs for text in (
            output.get("summary"), *(output["points"] if isinstance(output.get("points"), list) else ()))]
        _judge_invented_names(case, merged, report)
        if corpus == suite.new_corpus:
            for judge in (_judge_medications, _judge_requests, _judge_summary, _judge_unstated):
                judge(case, merged, stage, suite.rules, complete, report)
        else:
            _judge_legacy(suite, case, _first_answers(outputs) if stage == "response" else outputs[0],
                          stage, report)

    rows = [dict(zip(("task", "stage", "code", "severity", "fact_id"), (*found[:4], found[4] or None)))
            for found in sorted(findings)]
    outcomes = {}
    for task in tasks:
        severities = {row["severity"] for row in rows if row["task"] == task}
        outcomes[task] = ("invalid" if "invalid" in severities
                          else "failed" if severities & {"critical", "major", "structure"}
                          else "review" if "review" in severities else "passed")
    return {"corpus": corpus, "case_id": attempt["case_id"], "repetition": attempt["repetition"],
            "status": attempt["status"], "status_reason": attempt["status_reason"], "tasks": outcomes,
            "findings": rows, "structure": structure, "suite_sha256": _sha(_canonical(suite.fingerprint))}


# ---- report ----------------------------------------------------------------

def _not_evaluated(suite: Suite) -> dict:
    """What this judgement does not cover, with the reason, so silence is not read as success."""
    known = extract_schema.SCHEMA["schema"]["properties"]
    fields: dict = {}
    for (corpus, _), case in suite.cases.items():
        if corpus != suite.new_corpus:
            for field in {*case.get("expect", {}), *case.get("forbid", {})} - set(known):
                fields[f"{corpus}:{field}"] = "field_not_in_answer_schema"
    return {**suite.rules["not_evaluated"], **dict(sorted(fields.items()))}


def summarize(suite: Suite, rows: list[dict]) -> dict:
    """Task verdicts over the whole plan: what is absent counts as not run, never as fine."""
    owed = {(item["corpus"], item["case_id"], item["repetition"]): item for item in plan(suite)}
    fingerprint, given = _sha(_canonical(suite.fingerprint)), {}
    for row in rows:
        key = row["corpus"], row["case_id"], row["repetition"]
        _need(key in owed, "attempt_unplanned")
        _need(key not in given, "attempt_duplicate")
        _need(row["suite_sha256"] == fingerprint, "attempt_other_suite")
        given[key] = row
    ordered = [given.get(key) or judge_attempt(suite, {
        "corpus": key[0], "case_id": key[1], "repetition": key[2], "status": "not_run", "status_reason": None,
        "input_sha256": None, "calls": None, "output": None}) for key in owed]

    critical, reasons, by_code = [], [], {}
    outcomes = {task: {} for task in TASKS}
    for row in ordered:
        where = {key: row[key] for key in ("corpus", "case_id", "repetition")}
        for finding in row["findings"]:
            (critical if finding["severity"] == "critical" else reasons).append({**where, **finding})
            by_code[finding["code"]] = by_code.get(finding["code"], 0) + 1
        for task, outcome in row["tasks"].items():
            seen = outcomes[task].setdefault((row["corpus"], row["case_id"]), [])
            seen.append(outcome)

    tasks = {}
    for task, cases in outcomes.items():
        gate = suite.rules["tasks"][task]
        # a case is as good as its worst repetition
        worst = [min(seen, key=_OUTCOMES.index) for seen in cases.values()]
        counts = {outcome: worst.count(outcome) for outcome in _OUTCOMES}
        planned, valid = len(worst), len(worst) - counts["invalid"]
        verdict = ("critical" if critical
                   else "incomplete" if counts["invalid"] or valid < gate["min_cases"]
                   else "review_pending" if counts["review"]
                   else "below_threshold" if Decimal(counts["passed"]) / planned < Decimal(str(gate["min_pass_rate"]))
                   else "pass")
        tasks[task] = {"planned": planned, "valid": valid, **counts, "verdict": verdict,
                       "eligible_for_recommendation": verdict == "pass"}
    return {**suite.fingerprint,
            "eligible_for_recommendation": all(task["eligible_for_recommendation"] for task in tasks.values()),
            "tasks": tasks, "critical": critical, "reasons": reasons, "not_evaluated": _not_evaluated(suite),
            "counts": {"attempts_planned": len(owed), "attempts_given": len(given),
                       "tasks": {task: {key: value for key, value in result.items() if type(value) is int}
                                 for task, result in tasks.items()},
                       "codes": dict(sorted(by_code.items()))}}
