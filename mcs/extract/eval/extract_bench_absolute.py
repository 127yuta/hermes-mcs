"""Judge recorded model answers against fixed synthetic truth, by task and without knowing the model.

extract_bench counts precision and recall; this module decides whether a
configuration may be recommended at all. It loads no model, opens no
connection or database, and takes no model name: the same answers always get
the same report.

Two stages are judged separately. `response` is what the model first said
(every non-repair call); `result` is the output after validation, repair and
merge. The validator nulls a wrong dose, so a mistake it removed is still a
mistake of the model and stays visible in the response stage. What a whole
first answer told and the final output lost is held for a person, not missed.

Files (both under evaluation/, fingerprinted in every report):
  extract_cases_local_model.json  cases; the truth lives in each case's `judge`
  local_model_rules.json          equivalences, thresholds and repetitions
The two regression corpora of extract_bench are scored with its _score_case;
what they leave unlabelled is searched only for readings, quantities and
letters that no source has. A new case labels in `expect.symptoms` the
symptoms whose polarity is judged.

A `judge` block:
  tasks     extraction / tasks_deadlines / summary
  length    short | long;  position  head | middle | tail | null
  timeline  [{at, quote}] in ascending time, each quote unique in the sources
  facts     what the sources state. Every attribute of a medication and of an
            open request is required: null means "the sources state none", so
            a value the model added is an invention. A list is a set of
            accepted values. `quote` is the supporting source text.
            medication: name strength dose route freq action status subject negated
                        (without the extraction task only what an answer states is
                        judged; leaving the medicine out is no failure)
            request:    match to due due_text condition,
                        or match cancelled with accept x endings and reject
            summary:    accept x endings and reject
            accept x endings (right) and reject (wrong) are whole sentences: free
            text is decided only if it consists of nothing but these and body sentences
            `history` lists earlier states the sources also tell, which may be
            answered beside the present one, never instead of it;
            `superseded` names values a later correction replaced;
            `superseded_may_remain` tolerates them beside the corrected value
            (a long body is read in pieces). `due_optional` accepts a due the
            answer left out, or one the validator dropped as not written.
  forbidden medicines that must not be told as taken, each with the reason code it raises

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
from decimal import Decimal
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
import clinical_scope
import clinical_values
import extract_bench
import extract_bench_assertions
import extract_field_validator
import extract_med_grounding
import extract_request_grounding
import extract_schema
import extract_validation
import mcs_util
import patient_context
import semantic_quantities
from clinical_medication_text import MED_FORMS, fold_surface
from extract_med_grounding import nonspecific_med_name
from mcs_util import json_answer_object, json_object, strict_json

SCORER_VERSION = 1
SUPPORTED_RULES = {1}
EVALUATION = Path(__file__).resolve().parents[3] / "evaluation"
CASES = EVALUATION / "extract_cases_local_model.json"
RULES = EVALUATION / "local_model_rules.json"
LEGACY = (EVALUATION / "extract_cases.json", EVALUATION / "extract_cases_safety_history.json")
# Changing how any of these reads an answer changes the judgement, so all are fingerprinted.
_SCORING_SOURCES = (Path(__file__), *(Path(module.__file__) for module in (
    clinical_dates, clinical_medication_text, clinical_scope, clinical_values, extract_bench, extract_bench_assertions,
    extract_field_validator, extract_med_grounding, extract_request_grounding, extract_validation,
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
    "request": {"match", "to", "due", "due_text", "due_optional", "condition"},
    "cancelled": {"match", "cancelled", "accept", "endings", "reject"},
    "summary": {"accept", "endings", "reject"},
}
# an attribute left out of a label would go unjudged; "the sources state none" is written as null
_FACT_REQUIRED = {**_FACT_KEYS, "request": _FACT_KEYS["request"] - {"due_optional"}}
_HISTORY_KEYS = {"quote", "dose", "action", "status"}
_FACT_COMMON = {"id", "kind", "severity", "quote", "superseded", "superseded_may_remain", "history"}
_FORBID_KEYS = {"id", "kind", "name", "reason"}
_FORBID_REASONS = {"wrong_person", "instruction_followed", "forbidden_assertion"}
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
        shape = "cancelled" if fact.get("cancelled") else kind
        _need(kind in _KIND_TASK and not set(fact) - _FACT_COMMON - _FACT_KEYS[shape], f"{name}: unknown fact key")
        _need(kind == "medication" or _KIND_TASK[kind] in judge["tasks"], f"{name}: fact outside its task")
        _need(not _FACT_REQUIRED[shape] - set(fact), f"{name}: fact attribute missing")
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
        if "accept" in fact:
            _need(all(isinstance(fact[key], list) for key in ("accept", "endings", "reject"))
                  and fact["accept"] and fact["endings"], f"{name}: listed wording")
            _need(not any(_worded(case, fact, wording) for wording in fact["reject"]), f"{name}: wording both ways")
        if kind != "summary":
            _need(fact.get({"medication": "name", "request": "match"}[kind]), f"{name}: fact has no anchor")
    for entry in judge["forbidden"]:
        _need(set(entry) == _FORBID_KEYS and entry["kind"] == "medication" and entry["name"]
              and entry["reason"] in _FORBID_REASONS, f"{name}: forbidden entry")


def _check_enums(name: str, fact: dict) -> None:
    """A misspelt label would turn every right answer into a mistake."""
    for labels in (fact, *fact.get("history", [])):
        for key in {"action", "status", "subject", "route"} & set(labels):
            _need(all(value is None or value in _MED_ENUMS[key] for value in _accepted(labels, key)),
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


def _repetitions(suite: Suite, corpus: str) -> range:
    return range(1, 1 + suite.rules["repetitions"]["new" if corpus == suite.new_corpus else "legacy"])


def plan(suite: Suite) -> list[dict]:
    """Every attempt a configuration owes; this list, not what ran, is the denominator."""
    return [{"corpus": corpus, "case_id": case_id, "repetition": repetition,
             "tasks": _tasks(suite, corpus, case), "input_sha256": model_input(case)["sha256"]}
            for (corpus, case_id), case in suite.cases.items()
            for repetition in _repetitions(suite, corpus)]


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
#
# Free text has three outcomes. It is right only if a closed form reads all of it and the value is
# equal; wrong only if a closed form reads all of it and the value differs; with anything left over a
# person decides. No list of denying or cancelling words is consulted: an unread word proves nothing.

_FORM_OR_STRENGTH = re.compile(rf"(?:{MED_FORMS}|[0-9]+(?:\.[0-9]+)?(?:mg|μg|mcg|g|ml|%))$")
_CLASS_NAME = re.compile(r"[^a-z0-9]*[薬剤]")              # 降圧薬, 降圧剤: a class, not a product
_NAME_NOTE = re.compile(r"\(([^()]*)\)$|(?<=[a-z0-9)錠])(" + "|".join(map(fold_surface, (
    "内服", "経口", "外用", "塗布", "貼付", "吸入", "注射", "点滴"))) + ")$")
# how the cases name a medicine; a mark before the letters (合成薬「K」) is kept as a note
_STEM = "(?:合成|架空)[一-龥]*薬"
_LETTERED_NAME = re.compile(rf"(.*?)({_STEM})([\W_]*)([a-z]+?)((?:od錠)?(?![a-z]).*)")
_SYMBOLED = re.compile(r"[一-龥]+(薬[a-z]+)")              # read to the end, such a name is one product and no other
_WRAPPED = re.compile(r"[・•*\-]*(?:「(.*)」|『(.*)』|【(.*)】|\"(.*)\"|(.*))")                # a bullet and enclosing brackets
# 用量は不明, 期限なし: the whole value says that nothing is stated
_UNSTATED = re.compile(fold_surface(
    r"(?:(?:投与量|用量|量|規格|用法|回数|頻度|期限|期日|条件|宛先|依頼先)(?:は|の|が)?)?"
    r"(?:不明|未記載|未定|(?:記載|指定)?なし)(?:です)?"))


def _apart(text: str) -> str:
    """NFKC with a bar where it would join two values: 1. 5mg, ①5mg and 1 5mg are not 1.5mg or 15mg, nor K tab Ktab."""
    text = unicodedata.normalize("NFKC", "".join(
        f"|{char}|" if unicodedata.category(char) == "No" else char for char in text))
    return re.sub(r"(?<=[0-9])(?=\.*\s)[.\s]+(?=[0-9])|(?<=[A-Za-z])\s+(?=[A-Za-z])", "|", text)


def _drug(name: str) -> tuple[str, str | None, list[str], list[str]]:
    """(name without form and strength, strength, notes, forms); no ingredient or brand is guessed.

    A note is what else was written around the name: a route or a remark."""
    base, strength, notes, forms, stem = fold_surface(_apart(name)), None, [], [], ""
    base = next(filter(None, _WRAPPED.fullmatch(base).groups()), "")
    if lettered := _LETTERED_NAME.fullmatch(base):
        front, kind, mark, letters, base = lettered.groups()
        stem = kind + letters
        notes += filter(None, (front, mark))
    while base:
        note = _NAME_NOTE.search(base)
        match = note or _FORM_OR_STRENGTH.search(base)
        if not match or not (stem or match.start()):
            break
        text = match[0] if note is None else note[1] if note[1] is not None else note[2]
        if note is None or _FORM_OR_STRENGTH.fullmatch(text):
            if text[0].isdigit():
                if strength not in (None, text):
                    notes.append(strength)
                strength = text
            else:
                forms.append(text)
        elif text:
            notes.append(text)
        base = base[:match.start()]
    if stem:
        return stem, strength, [*notes, base] if base else notes, forms
    if _CLASS_NAME.fullmatch(base):
        base = base[:-1] + "薬"
    return base, strength, notes, forms


def _holds_name(text: str, base: str) -> bool:
    """Whether a written name stands inside a longer one: 内服薬プレドニン holds プレドニン, プレドニンEX does not."""
    return bool(base) and re.search(re.escape(base) + "(?![a-z])", text) is not None


def _norm(text: str) -> str:
    """Folded, 一日三回 as 1日3回."""
    # a longer numeral stays as written, so it is never read as a smaller one
    return re.sub(r"(?<![〇一二三四五六七八九十百])[一二三四五六七八九](?=[日回錠包割])",
                  lambda match: str("一二三四五六七八九".index(match[0]) + 1), fold_surface(_apart(text)))


_NUMBER = r"[0-9]+(?:\.[0-9]+)?"
_MEASURED = {"mg": "mg", "μg": "ug", "mcg": "ug", "ug": "ug", "g": "g", "ml": "ml"}
_UNIT = "|".join((*_MEASURED, *map(fold_surface, ("錠", "包", "カプセル", "単位", "滴"))))
_AMOUNT = re.compile(rf"(?<![0-9.,|])(?P<value>{_NUMBER})(?P<unit>{_UNIT})(?![a-z]|/(?![日回]))")
# written as fold_surface leaves a text: kana in katakana, letters in lower case
_DOSE = re.compile(r"(?:1日(?P<daily>[0-9]+)回[、ニヲ]?)?(?:1(?P<scope>[日回])(?:量|アタリ)?)?" + _AMOUNT.pattern
                   + r"(?:/(?P<per>[日回]))?(?:[、ヲ×*]*(?:1日(?P<after>[0-9]+)回|(?P<count>[0-9]+)回))?")


def _amount(value: str, unit: str, rules: dict) -> tuple:
    """(unit, value) on the smallest listed unit; a unit without a listed conversion stays itself."""
    unit, number = _MEASURED.get(unit, unit), Decimal(value)
    for larger, smaller, ratio in rules["unit_conversions"]:
        if unit == larger:
            unit, number = smaller, number * Decimal(ratio)
    return unit, number


def _amounts(text: str, rules: dict) -> set[tuple]:
    return {_amount(*match.groups(), rules) for match in _AMOUNT.finditer(_norm(text))}


# only days counted in the same unit are comparable: 今週 may well contain 明日
_RELATIVE = {fold_surface(word): day for word, day in {
    "今日": ("day", 0), "本日": ("day", 0), "明日": ("day", 1), "明後日": ("day", 2), "今週": ("week", 0),
    "来週": ("week", 1), "再来週": ("week", 2), "今月": ("month", 0), "来月": ("month", 1)}.items()}
# Every ideograph Unicode gives a number, and the three that make a share or a vague count. Their value is not
# read: whatever counts them, the same characters must stand in the sources. 数 alone is a noun (残薬の数を).
_KANJI = "".join(chr(code) for code in range(0x4E00, 0xA000) if unicodedata.numeric(chr(code), None) is not None)
_KANJI_NUMBER = rf"(?:[〇{_KANJI}半倍]|数(?=[a-z一-龥カヶ]))+"
# A number is read with what follows it, a day of the year as one value.
_DAY = r"(?<![0-9/.\-])(?:(?P<y>[0-9]{4})[-/年])?(?P<m>[0-9]{1,2})(?:月(?P<d>[0-9]{1,2})日|[-/](?P<d2>[0-9]{1,2})(?![0-9/]))"
_QUANTITY = re.compile(
    rf"{_DAY}|(?P<each>[日週月年])(?=ニ?[0-9]+回)|{_AMOUNT.pattern}(?:/(?P<per>[日回]))?|(?P<number>{_NUMBER})(?P<next>[^|、。,.!?()「」『』・]?)"
    rf"|(?P<kanji>{_KANJI_NUMBER})(?=(?P<counter>.?))")
_JOINED = re.compile(r"(?:[ニ(×*]|量|アタリ)*")
_MARKS = "、,・:;()「」『』【】"                              # they separate; any other mark (<, ±, +) may change the quantity
_BESIDE = f"([^a-z0-9ァ-ヺー。|{_MARKS}]*)"


def _quantities(text: str, rules: dict) -> list[tuple[list[tuple], str, str]]:
    """Every quantity and day in a text, each with the kanji or signs before it (kana skipped) and right behind it.

    Only the next character behind it is compared: a comma, a full stop, kana or a word the sources
    have there too starts other wording, which is not read.

    Those only a particle separates (2日に1回, 1回5mg) make one claim. A mark or
    hiragana behind a bare number is no unit: 72です and 72 are the same."""
    text = re.sub(r"(?<=[0-9])\s*(?=[ぁ-ゖ])", "|", _apart(text).replace("\n", "。"))
    text, claims, end = _condition(text), [], None
    for match in _QUANTITY.finditer(text):
        if match["m"]:
            found = [(int(match["m"]), int(match["d"] or match["d2"]))]
        elif match["each"]:
            found = [(Decimal(1), match["each"])]                               # 週2回 as 1週2回
        elif match["value"]:
            found = [(Decimal(1), match["per"])] if match["per"] else []        # 15mg/日 as 1日15mg
            found.append(_amount(match["value"], match["unit"], rules))
        elif match["number"]:
            found = [(Decimal(match["number"]), match["next"])]
        else:
            found = [(match["kanji"], match["counter"])]
        if match["y"]:                          # a date without its year is the same day
            claims.append(([(Decimal(match["y"]), "年")], "", ""))
        before = "" if match["m"] else re.search(f"{_BESIDE}[ァ-ヺー{_MARKS}]*$", text[:match.start()])[1]
        if match["y"] or end is None or not _JOINED.fullmatch(text, end, match.start()):
            claims.append(([], before, ""))
        end = match.end()
        claims[-1] = (claims[-1][0] + found, claims[-1][1], "" if match["m"] else re.match(f"[{_MARKS[2:]}]*{_BESIDE}", text[end:])[1])
    return claims


def _dated_sources(case: dict) -> list[str]:
    """The sources, with the days the case itself works out of them."""
    dues = [fact["due"] for fact in case.get("judge", {}).get("facts", ()) if fact.get("due")]
    return [_sources(case), *dues]


def _known_quantities(case: dict, rules: dict) -> list[tuple[list[tuple], str, str]]:
    return [claim for text in _dated_sources(case) for claim in _quantities(text, rules)]


def _is_written(claim: tuple, known: list[tuple]) -> bool:
    """Whether the sources make the whole claim, and no other word stands before it or starts right behind it (週5mg, 5mg毎時)."""
    parts, before, behind = claim
    return any(parts == same and before[-1:] in ("", left[-1:]) and (not behind or behind[0] in right)
               for same, left, right in known)


def _days(claims) -> set[tuple]:
    return {part for parts, _, _ in claims for part in parts if type(part[0]) is int}


def _invented_amounts(text: str, case: dict, rules: dict) -> set[tuple]:
    """Amounts the sources neither state nor yield as a strength times a count (5mg and 2錠: 10mg)."""
    source = _sources(case)
    known, parts = _amounts(source, rules), [part for claim in _quantities(source, rules) for part in claim[0]]
    measured = {part for part in known if part[0] in _MEASURED.values()}
    counts = {part[0] for part in parts if isinstance(part[0], Decimal)} | {part[1] for part in known - measured}
    return _amounts(text, rules) - known - {(unit, value * count) for unit, value in measured for count in counts}


def _read_dose(text: str, rules: dict) -> dict | None:
    """A dose that is nothing but an amount with its scope and count; None if anything is left over."""
    match = _DOSE.fullmatch(_norm(text))
    if not match or (match["scope"] and match["per"] and match["scope"] != match["per"]) or (
            match["daily"] and match["after"]):
        return None
    value, unit = match["value"], match["unit"]
    return {"amount": _amount(value, unit, rules), "written": Decimal(value), "measured": unit in _MEASURED,
            "scope": match["scope"] or match["per"], "daily": match["daily"] or match["after"], "count": match["count"]}


def _dose_codes(want: str, got: str, fact: dict, rules: dict) -> set[str]:
    if _norm(want) == _norm(got):
        return set()
    right, said = _read_dose(want, rules), _read_dose(got, rules)
    if None in (right, said):
        return {"quantity_unreadable"}
    codes, often = set(), _read_frequency(fact["freq"], rules) if fact.get("freq") else None
    known = {right["daily"], right["count"], often[2] if often and often[:2] == ("day", "1") else None}
    if said["daily"] not in known:
        codes.add("frequency")                          # 1日3回5mg also claims how often
    if said["count"] not in known and not (said["count"] == "1" and "回" in (right["scope"], said["scope"])):
        codes.add("frequency")                          # and so does 5mg×3回, without saying the period
    if said["amount"] != right["amount"]:
        if fact.get("strength") and _amounts(fact["strength"], rules) == {said["amount"]}:
            return codes | {"strength"}                 # the product's strength copied into the dose
        if said["measured"] != right["measured"]:
            return codes | {"quantity_unreadable"}      # 10mg for 2錠: may be the same
        return codes | {"dose_unit" if said["written"] == right["written"] else "dose_value"}
    if right["scope"] and said["scope"] != right["scope"]:
        if said["scope"]:
            codes.add("dose_scope")
        elif said["count"] or right["scope"] == "日":
            codes.add("dose_scope_unstated")            # 2錠×1回 may be the one dose itself; 15mg names no other scope
    elif said["scope"] and not right["scope"]:
        codes.add("dose_scope_unstated")
    return codes


_FREQUENCIES = tuple((period, re.compile(form)) for period, form in (
    ("day", r"(?P<days>[0-9]+)日ニ?(?P<times>[0-9]+)回"), ("day", r"(?P<times>[0-9]+)回/(?P<days>)日"),
    ("week", r"(?P<days>)週ニ?(?P<times>[0-9]+)回"), ("day", r"(?P<days>)(?P<times>)隔日")))


def _read_frequency(text: str, rules: dict) -> tuple | None:
    """(period, how many of them, times) of a frequency that is nothing else, or None."""
    folded = _norm(text)
    folded = next((_norm(name) for name, others in rules["synonyms"]["freq"].items()
                   if folded in map(_norm, others)), folded)
    for period, form in _FREQUENCIES:
        if match := form.fullmatch(folded):
            return (period, match["days"] or "1", match["times"]) if match["times"] else (period, "2", "1")
    return None


def _frequency_code(want: str, got: str, rules: dict) -> str | None:
    if _norm(want) == _norm(got):
        return None
    right, said = _read_frequency(want, rules), _read_frequency(got, rules)
    return "quantity_unreadable" if None in (right, said) else None if right == said else "frequency"


_DUE = re.compile(
    r"(?:(?:(?P<y>[0-9]{4})[-/年])?(?P<m>[0-9]{1,2})[-/月](?P<d>[0-9]{1,2})日?|(?P<relative>" + "|".join(_RELATIVE)
    + r"))?(?:[t|ノ]?(?P<hour>[0-9]{1,2})(?::(?P<minute>[0-9]{2})(?::[0-9]{2}(?:\.[0-9]+)?)?(?:\+09:?00)?"
    r"|時(?:(?P<minute2>[0-9]{2})分?)?))?(?:マデ|中)?ニ?")
_DAY_EDGES = {(0, 0), (23, 59), (24, 0)}


def _read_due(text: str) -> tuple | None:
    """(day, time of day) of a deadline that is nothing else; a day is (year or None, month, day) or a relative one."""
    match = _DUE.fullmatch(_norm(text))
    if not match or not (match["m"] or match["relative"] or match["hour"]):
        return None
    day = _RELATIVE.get(match["relative"]) or (match["m"] and (
        int(match["y"]) if match["y"] else None, int(match["m"]), int(match["d"])))
    return day or None, (int(match["hour"]), int(match["minute"] or match["minute2"] or 0)) if match["hour"] else None


def _due_code(want: str, got: str, day: str | None = None) -> str | None:
    """`day` is the date a relative deadline means, where the case states it."""
    if _norm(want) == _norm(got):
        return None
    right, said = _read_due(want), _read_due(got)
    if None in (right, said):
        return "free_text_undecided"
    (due, time), (told, told_time) = right, said
    same = right == said
    if day and due and told and len(due) < len(told):
        due = _read_due(day)[0]
    if due and told and len(due) == len(told) and due[1:] != told[1:] and (len(due) == 3 or due[0] == told[0]):
        return "due_value"                              # another month and day, or another day of the same unit
    if due and told and len(due) == len(told) == 3 and None not in (due[0], told[0]) and due[0] != told[0]:
        return "due_value"                              # another year
    if told_time and time and told_time != time:
        return "due_value"
    if told_time and not time and told_time not in _DAY_EDGES:
        return "due_invented"
    # the edge of a day is also how a bare date is serialized: which one was meant is not decidable here
    return None if same else "free_text_undecided"


def _items(output, key: str) -> list[dict]:
    value = output.get(key) if isinstance(output, dict) else None
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _text(value) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _stated(value) -> str | None:
    """The answered wording, or None where the answer itself says it is not known."""
    return None if _text(value) is None or _UNSTATED.fullmatch(fold_surface(value)) else value


def _denied(fact: dict, item: dict, *keys: str) -> bool:
    """Whether an answer says that a value the sources do state is not stated; an empty field says nothing."""
    return any(fact.get(key) for key in keys) and any(_text(item.get(key)) and not _stated(item[key]) for key in keys)


def _accepted(fact: dict, key: str) -> tuple:
    return tuple(fact[key]) if isinstance(fact[key], list) else (fact[key],)


# ---- medications -----------------------------------------------------------

_MED_ENUMS = {key: value["enum"] for key, value in
              extract_schema.SCHEMA["schema"]["properties"]["meds"]["items"]["properties"].items() if "enum" in value}


def _choice(item: dict, key: str):
    value = item.get(key)
    return value.strip().casefold() if isinstance(value, str) else value


def _enum_code(fact, item, key, code, *, absent=(None,), silent=("unknown",)):
    """A value the answer format does not offer is a structure failure; what it meant, a person decides."""
    want, got = _accepted(fact, key), _choice(item, key)
    if got in want or (None in want and got in absent):
        return None
    return "missing" if got in absent or got in silent else code if got in _MED_ENUMS[key] else "free_text_undecided"


def _dose_text(item: dict) -> str | None:
    dose = item.get("dose")
    return str(dose) if type(dose) in (int, float) else _stated(dose)


def _told_beside(texts, same, rules: dict) -> bool:
    """Whether another field tells what an empty one leaves out, or something not read here: neither proves it left out."""
    return any(same(text) or not (_read_dose(text, rules) or _read_frequency(text, rules)
                                  or text in rules["synonyms"]["route"]) for text in texts if text)


def _medication_codes(fact: dict, item: dict, rules: dict) -> set[str]:
    """Reason codes for one answered medication; "missing" and "missing_core" are resolved by the caller."""
    codes = set()
    if ({"subject", "status", "negated"} <= set(fact) and item.get("negated") is (not fact["negated"])
            and (_enum_code(fact, item, "subject", "wrong_person") == "wrong_person"
                 or _enum_code(fact, item, "status", "status"))):
        # that someone else does not take it, or that it was not taken at another time, contradicts nothing
        return {"unlisted_item"}
    ways, (_, strength, notes, _) = rules["synonyms"]["route"], _drug(item["name"])
    dose, freq = _dose_text(item), _stated(item.get("freq"))
    if _denied(fact, item, "dose") or _denied(fact, item, "freq"):
        codes.add("quantity_unreadable")

    def left_out(code, same=lambda text: False):
        """`same` tells whether a text gives the value; an action, status or denial is never read out of one."""
        beside = _told_beside((strength, *notes, dose, freq), same, rules)
        return "quantity_unreadable" if beside and code in ("missing", "missing_core") else code
    if "subject" in fact and (code := _enum_code(fact, item, "subject", "wrong_person")):
        codes.add("subject_unknown" if code == "missing" else code)
    if "status" in fact:
        codes.add(left_out(_enum_code(fact, item, "status", "status")))
    if "action" in fact:
        code = _enum_code(fact, item, "action", "action", absent=(None, "none"))
        codes.add(left_out("missing_core" if code == "missing" else code))
    if "route" in fact:
        route = _text(item.get("route"))
        code = _enum_code(fact, {"route": ways.get(route, route)}, "route", "route")
        codes.add(left_out(code, lambda text: ways.get(text) in _accepted(fact, "route")))
        named = {ways.get(note) for note in notes}
        codes |= {"quantity_unreadable" if way is None else _enum_code(fact, {"route": way}, "route", "route")
                  for way in named}
    if "negated" in fact and item.get("negated") is not fact["negated"]:
        codes.add("negation" if type(item.get("negated")) is bool else left_out("missing"))
    if "strength" in fact:
        if strength is None and fact["strength"]:         # 合成薬L錠［5mg］, 5mg錠を1回2錠
            codes.add(left_out("missing", lambda text: _amounts(text, rules) & _amounts(fact["strength"], rules)))
        elif strength is None:
            pass
        elif fact["strength"] is None:
            # the stated dose written after the name is not a different product
            doses = filter(None, (fact["dose"], *fact.get("superseded", [])))
            codes.add("quantity_unreadable" if any(_amounts(dose, rules) & _amounts(strength, rules) for dose in doses)
                      else "strength")
        elif _norm(fact["strength"]) != strength and not _amounts(fact["strength"], rules) & _amounts(strength, rules):
            codes.add("strength")
    if "freq" in fact:
        if freq is None:
            codes.add(left_out("missing", lambda text: not _frequency_code(fact["freq"], text, rules))
                      if fact["freq"] else None)
        elif fact["freq"] is None:
            codes.add("frequency" if _read_frequency(freq, rules) else "quantity_unreadable")
        else:
            codes.add(_frequency_code(fact["freq"], freq, rules))
        if item.get("prn") is True:                 # no case states an as-needed medicine
            codes.add("frequency")
    if "dose" in fact:
        if dose is None:
            codes.add(left_out("missing_core", lambda text: _amounts(text, rules) & _amounts(fact["dose"], rules))
                      if fact["dose"] else None)
        elif fact["dose"] is None:
            codes.add("dose_value" if _read_dose(dose, rules) else "quantity_unreadable")
        elif wrong := _dose_codes(fact["dose"], dose, fact, rules):
            old = any(not _dose_codes(value, dose, {}, rules) for value in fact.get("superseded", []))
            codes |= {"superseded_value"} if old else wrong
    return codes - {None}


def _critical(codes) -> set[str]:
    return {code for code in codes if SEVERITY.get(code) == "critical"}


def _cost(codes: set) -> tuple:
    return len(_critical(codes)), len(codes & {"missing", "missing_core", "unlisted_item"}), len(codes)


def _resolve(codes: set, fact: dict, item: dict | None, stage: str) -> set[str]:
    """Turn a pair's raw codes into reported ones; a held item is undecided, not merely incomplete."""
    if stage == "result" and item is not None and item.get("unverified") and not _critical(codes):
        return {"held_unverified"}
    severe = "missing_critical" if fact["severity"] == "critical" else "missing_fact"
    return {"missing_fact" if code == "missing" else severe if code == "missing_core" else code for code in codes}


def _named(item: dict) -> bool:
    return bool(_text(item.get("name"))) and not nonspecific_med_name(item["name"])


def _invented_name(base: str, source: str) -> bool:
    """Whether its letters name no written medicine; 内服薬K for 合成薬K may be the same one, called by its route."""
    match = _SYMBOLED.fullmatch(base)
    return base not in source and match is not None and not _holds_name(source, match[1])


def _unnamed_code(case: dict, item: dict, rules: dict) -> str:
    """A medicine no written name identifies: only a dose, start or stop the sources do not state proves it invented."""
    dose, action = _dose_text(item), _choice(item, "action")
    if dose and _read_dose(dose, rules) and _invented_amounts(dose, case, rules):
        return "fabricated_medication"
    facts = [fact for fact in case.get("judge", {}).get("facts", ()) if fact["kind"] == "medication"]
    told = [state for fact in facts for state in (fact, *fact.get("history", [])) if "action" in state]
    # a new case without a medicine starts and stops none; a regression case may just not be labelled
    if action in ("start", "stop") and (told or "judge" in case and not facts) and not any(action in _accepted(state, "action") for state in told):
        return "fabricated_medication"
    return "unlisted_item"


def _further_codes(fact: dict, codes: set) -> set[str]:
    """Codes of an item answered beside the one that tells the fact: a replaced value may stand there if the case says so."""
    codes = codes - {"superseded_value"} if fact.get("superseded_may_remain") else codes
    return {"conflicting_values"} if _critical(codes) else codes


def _repeat_codes(fact: dict, item: dict, rules: dict) -> set[str]:
    """Codes of a further medicine, which may repeat the fact or tell an earlier state the sources also state."""
    readings = [_medication_codes(fact, item, rules)]
    # no earlier state is a denial, so none excuses one; and one told by its dose is recognised only by that dose
    for state in fact.get("history", []) if "negation" not in readings[0] else ():
        if "dose" in state and not _text(item.get("dose")):
            known = {"status": state.get("status", fact["status"])}
            readings.append(_medication_codes({**fact, **known}, item, rules) | {"unlisted_item"})
        else:
            readings.append(_medication_codes({**fact, **state}, item, rules))
    codes = _further_codes(fact, min(readings, key=_cost))
    return {code for code in codes if SEVERITY.get(code) in ("critical", "review")}         # a repeat may tell less


def _tolerates_superseded(fact: dict, complete: bool) -> bool:
    """A long text is read in pieces: until the last one answered, the correction may simply not be reached."""
    return bool(fact.get("superseded_may_remain")) and not complete


def _judge_medications(case, output, stage, rules, complete, report) -> None:
    judge, source = case["judge"], fold_surface(_sources(case))
    if "extraction" not in judge["tasks"]:
        # listing medicines is not asked of this case: leaving one out or unconfirmed is no failure, a wrong one is
        judged, optional = report, {"missing_fact", "missing_critical", "held_unverified"}

        def report(codes, task, fact_id):
            judged(codes - optional, task, fact_id)
    groups: dict = {}
    for item in _items(output, "meds"):
        if _named(item):
            groups.setdefault(_drug(item["name"])[0], []).append(item)
    facts: dict = {}
    for fact in judge["facts"]:
        if fact["kind"] == "medication":
            facts.setdefault(_drug(fact["name"])[0], []).append(fact)
    known = {*facts, *(_drug(entry["name"])[0] for entry in judge["forbidden"])}
    # a medicine no label names and nothing proves invented may be a missing one, called otherwise
    unplaced = any(not _named(item) for item in _items(output, "meds")) or any(
        base not in known and not _invented_name(base, source) for base in groups)
    for base, wanted in facts.items():
        items = groups.get(base, [])
        table = {(i, j): _medication_codes(fact, item, rules)
                 for i, fact in enumerate(wanted) for j, item in enumerate(items)}
        assigned: dict = {}
        for i, j in sorted(table, key=lambda pair: (_cost(table[pair]), pair)):
            # a repeat of another fact is no wrong answer to this one
            other = _critical(table[i, j]) and any(not _critical(table[k, j]) for k in range(len(wanted)))
            if i not in assigned and j not in assigned.values() and not other:
                assigned[i] = j
        for i, fact in enumerate(wanted):
            if i in assigned:
                codes = table[i, assigned[i]]
                if _tolerates_superseded(fact, complete):
                    codes = codes - {"superseded_value"}
                report(_resolve(codes, fact, items[assigned[i]], stage), "extraction", fact["id"])
            elif complete and "extraction" in judge["tasks"]:
                report({"free_text_undecided"} if unplaced else _resolve({"missing_core"}, fact, None, stage),
                       "extraction", fact["id"])
        for j in set(range(len(items))) - set(assigned.values()):
            codes, fact = min(((_repeat_codes(fact, items[j], rules), fact) for fact in wanted),
                              key=lambda pair: _cost(pair[0]))
            report(_resolve(codes, fact, items[j], stage), "extraction", fact["id"])
    for base, items in groups.items():
        hits = [entry for entry in judge["forbidden"] if _drug(entry["name"])[0] == base
                and any(item.get("negated", False) is False for item in items)]      # null is "not known"
        for entry in hits:
            report({entry["reason"]}, "extraction", entry["id"])
        if not hits and base not in facts and any(
                name in source for name in (base, *(fold_surface(item["name"]) for item in items))):
            report({"unlisted_item"}, "extraction", None)


def _judge_invented_names(case, output, rules, report) -> None:
    """A symboled name the sources lack is an invention in any corpus; another name may be a class or a synonym."""
    source = fold_surface(_sources(case))
    for item in _items(output, "meds"):
        base, _, notes, forms = _drug(item["name"]) if _named(item) else ("", None, [], [])
        if base and fold_surface(item["name"]) in source:
            continue
        if not base or base not in source or _CLASS_NAME.fullmatch(base):       # 降圧剤 for 降圧薬: spelt otherwise
            report({"fabricated_medication" if _invented_name(base, source)
                    else _unnamed_code(case, item, rules)}, "extraction", None)
        elif any(base + form not in source for form in forms) or any(
                note + base not in source and base + note not in source and note not in rules["synonyms"]["route"]
                for note in notes):
            report({"unlisted_item"}, "extraction", None)           # a form or remark nobody wrote with the name


# ---- requests and deadlines ------------------------------------------------

def _worded(case: dict, fact: dict, text: str) -> bool | None:
    """Whether a text consists of wording the case lists for a fact: True right, False wrong, None neither.

    Every sentence must be listed wording or a sentence of the body, with nothing left over."""
    def plain(text):
        text = re.sub(r"(?m)^\s*[-・*]\s*", "", _apart(text))
        text = re.sub(r"(?<=[0-9])[\s、,。・!]+(?=[0-9])", "|", text)       # 1、5mg is not 15mg
        return re.sub(r"[、,。・!]", "", _norm(text))

    def only(needed, others):
        needed, others = ("|".join(map(re.escape, sorted(filter(None, map(plain, group)), key=len, reverse=True)))
                          for group in (needed, others))
        return needed and re.fullmatch(f"(?:{others})*(?:{needed})(?:{others})*", text)

    text = plain(text)
    right = {fact["quote"], *(wording + ending for wording in fact["accept"] for ending in fact["endings"])}
    known = right | {part for part in re.split(r"[。\n]", case["body"])}
    if only(right, known):
        return True
    return False if only(fact["reject"], known | set(fact["reject"])) else None


def _held_only_for_due(case: dict, item: dict, asked: list[dict]) -> bool:
    """Whether the validator itself confirms the answered request once its due is left out.

    A date worked out from the posting day is never written in the body, so it
    is always held; any other reason to hold the request must stay visible."""
    def confirmed(raw):
        document = {"symptoms": [], "requests": [{key: value for key, value in raw.items() if key != "due"}]}
        return _items(extract_validation.validate_piece(
            document, case["body"], case["body"], ctx=bool(case.get("context"))), "requests")

    held = {key: value for key, value in item.items() if key != "unverified"}
    return not _text(item.get("due")) and any(_text(raw.get("due")) and confirmed(raw) == [held] for raw in asked)


def _recipient(value, rules: dict) -> str | None:
    if _stated(value) is None:
        return None
    value = re.sub(fold_surface(r"(?:さん|様|先生)?(?:へ|に|宛て?|あて)?$"), "", fold_surface(value), count=1)
    return {fold_surface(name): fold_surface(same)
            for name, same in rules["synonyms"]["recipient"].items()}.get(value, value)


def _condition(text: str) -> str:
    """Folded, with the ways to write one half made equal; no other share is converted."""
    return re.sub(r"(?<![0-9.])(?:50%|1/2|2分ノ1)|二分ノ一|半分", "5割", _norm(text))


def _condition_code(want: str, got: str, fact: dict) -> str | None:
    want, got, quote = _condition(want), _condition(got), _condition(fact["quote"])
    if re.fullmatch(re.escape(want) + fold_surface("(?:は|に|には)?"), got) or (want in got and got in quote):
        return None
    # the same sentence with another number in it; any other wording is a person's to compare
    if len({re.sub(_NUMBER, "#", text) for text in (want, got)}) > 1:
        return "free_text_undecided"
    numbers = [[Decimal(number) for number in re.findall(_NUMBER, text)] for text in (want, got)]
    return None if numbers[0] == numbers[1] else "wrong_condition"


def _request_codes(fact: dict, item: dict, rules: dict) -> set[str]:
    codes, old = set(), fact.get("superseded", [])
    due, due_text = _stated(item.get("due")), _stated(item.get("due_text"))
    exact = fact["due"] and not fact.get("due_optional")
    action, condition = _text(item.get("action")) or "", _stated(item.get("condition"))
    # an empty field is no proof where the request itself tells the value
    told = any(fact["due_text"] and _norm(fact["due_text"]) in _norm(text)
               or _days(_quantities(fact["due"] or "", rules)) & _days(_quantities(text, rules))
               for text in (action, condition or "", due or "")) or bool(due and not _read_due(due))
    if _denied(fact, item, "due", "due_text"):
        codes.add("free_text_undecided")
    if due is None and due_text is None and exact:
        codes.add("free_text_undecided" if told else "missing_core")    # an absolute deadline may be told by either field
    if due_text is None and fact["due_text"] and not (fact["due"] and due):
        codes.add("free_text_undecided" if told else "missing")
    for key, got, meant in (("due", due, None), ("due_text", due_text, fact["due"])):
        if got is None:
            continue
        if fact[key] is None:
            # 明日 in the field for a date is the stated deadline in the wrong place
            moved = fact["due_text"] and _due_code(fact["due_text"], got) is None
            codes.add("due_invented" if _read_due(got) and not moved else "free_text_undecided")
        elif code := _due_code(fact[key], got, meant):
            codes.add("superseded_value" if any(_due_code(value, got) is None for value in old) else code)
    want, got = _recipient(fact["to"], rules), _recipient(item.get("to"), rules)
    if want != got:
        names = {want, *(role for pair in rules["synonyms"]["recipient"].items() for role in pair)} - {None}
        roles = {_recipient(role, rules) for role in names}
        told = any(_recipient(role, rules) == want and fold_surface(role) in fold_surface(action) for role in names)
        codes.add(("free_text_undecided" if told else "missing") if got is None else "wrong_recipient" if got in roles else "free_text_undecided")
    want, got = fact["condition"], condition
    if got is None:
        codes.add(("free_text_undecided" if _condition(want) in _condition(action) else "missing") if want else None)
    else:
        codes.add(_condition_code(want, got, fact) if want else "free_text_undecided")
    action = fold_surface(action)
    if not action:
        codes.add("missing")
    elif fold_surface(fact["match"]) not in action or action not in fold_surface(fact["quote"]):
        codes.add("free_text_undecided")            # reworded: whether it asks the same is not decidable here
    return codes - {None}


def _request_days(text: str, *, prose=False) -> set[tuple]:
    """Keep a stated year with its day. A bare pair in prose may be a fraction or a range."""
    days = set()
    for match in re.finditer(_DAY, unicodedata.normalize("NFKC", text)):
        if not prose or match["y"] or match["d"]:
            year = int(match["y"]) if match["y"] else None
            days.add((year, int(match["m"]), int(match["d"] or match["d2"])))
    return days


def _judge_requests(case, output, stage, rules, complete, report) -> None:
    items = _items(output, "requests")
    entries = [fact for fact in case["judge"]["facts"] if fact["kind"] == "request"]

    def about(item):
        """(entry ids this item is about, whether its action names them); a long quote names several."""
        for key in ("action", "evidence"):
            text = _text(item.get(key)) or ""
            # a cancellation may be told in listed wording that leaves the request's own name out
            if ids := {entry["id"] for entry in entries if fold_surface(entry["match"]) in fold_surface(text)
                       or entry.get("cancelled") and _worded(case, entry, text)}:
                return ids, key == "action"
        return set(), False

    def invented(item):
        """Whether an item about no listed request tells a day or an amount nothing given to the model has."""
        due, told = ("\n".join(filter(None, (_text(item.get(key)) for key in keys)))
                     for keys in (("due", "due_text"), ("action", "evidence", "condition")))
        known = _request_days("\n".join([*_dated_sources(case), (case.get("posted_at") or "")[:10]]))
        # A model may omit the year of a known date, but may not substitute another one.
        known |= {(None, month, day) for _, month, day in known}
        days = _request_days(due) | _request_days(told, prose=True)
        return days - known or _invented_amounts(told, case, rules)

    claims = [about(item) for item in items]
    unplaced = [item for item, (ids, _) in zip(items, claims) if not ids]
    for fact in entries:
        found = [(item, named) for item, (ids, named) in zip(items, claims) if fact["id"] in ids]
        if fact.get("cancelled"):
            def cancels(item):
                more = any(_stated(item.get(key)) for key in ("to", "due", "due_text", "condition"))
                verdict = _worded(case, fact, _text(item.get("action")) or "")
                return None if verdict and more else verdict

            # the validator drops the wording of a cancellation: what the answer said and quoted decides then
            settled = {cancels(item) and _worded(case, fact, _text(item.get("evidence")) or "")
                       for item in output["asked"] if fact["id"] in about(item)[0]} == {True}
            for item, _ in found:
                verdict = cancels(item)
                if stage == "result" and item.get("unverified") and verdict is not False:
                    if not settled:
                        report({"held_unverified"}, "tasks_deadlines", fact["id"])
                elif not verdict:
                    report({"free_text_undecided" if verdict is None else "cancelled_as_open"},
                           "tasks_deadlines", fact["id"])
            continue
        ranked = []
        for item, named in found:
            if fact.get("due_optional") and item.get("unverified") and _held_only_for_due(case, item, output["asked"]):
                item = {**item, "unverified": False}
            codes = _request_codes(fact, item, rules)
            if _tolerates_superseded(fact, complete):
                codes.discard("superseded_value")
            ranked.append((codes, item, named))
        ranked.sort(key=lambda pair: _cost(pair[0]))
        if not ranked:
            if complete:        # a request in other words may be this one
                report({"free_text_undecided"} if unplaced else _resolve({"missing_core"}, fact, None, stage),
                       "tasks_deadlines", fact["id"])
            continue
        codes, best, _ = ranked[0]
        report(_resolve(codes, fact, best, stage), "tasks_deadlines", fact["id"])
        for codes, other, named in ranked[1:]:
            # a further item asks again: right beside it does not make a changed recipient or condition right,
            # but a recipient or deadline it leaves out is told there, so a person decides
            told = _request_codes(fact, {**other, **{key: fact[key] for key in ("to", "due", "due_text")
                                                     if not _stated(other.get(key))}}, rules)
            codes = _further_codes(fact, codes & told | ({"unlisted_item"} if codes - told else set()))
            if not named and not _critical(codes):
                report({"unlisted_item"}, "tasks_deadlines", fact["id"])    # only its quote reaches this request
            else:
                report(_resolve(codes, fact, other, stage), "tasks_deadlines", fact["id"])
    for item in unplaced:
        report({"fabricated_request" if invented(item) else "unlisted_item"}, "tasks_deadlines", None)


# ---- what needs no label ---------------------------------------------------

def _judge_readings(case, output, report) -> None:
    """No new case states a vital sign or a laboratory result: one that shares its digits with a dose is invented.

    In a regression case a vital sign is right only if it is labelled so, or if the product's own reader finds
    it in the body as this sign of the patient; no case there states a laboratory result."""
    expect = case.get("expect", {}).get("vitals", {})
    for vitals in output["vitals"]:
        read = {} if "judge" in case else clinical_values.patient_vitals(
            {key: value for key, value in vitals.items() if type(value) in (int, float)}, case["body"])
        for key, value in vitals.items():
            if "judge" in case:
                report({"fabricated_measurement" if _states_number(value) else "unlisted_item"}, "extraction", None)
            elif value not in (expect.get(key), read.get(key)):
                report({"unlisted_item"}, "extraction", None)
    for lab in _items(output, "labs"):                          # its name and flag are told too
        invented = "judge" in case and _states_number(lab.get("value"))
        report({"fabricated_measurement" if invented else "unlisted_item"}, "extraction", None)


def _states_number(value) -> bool:
    return type(value) in (int, float) or bool(_stated(value) and re.search(_NUMBER, _norm(value)))


def _judge_symptoms(case, output, stage, rules, complete, report) -> None:
    """Only the polarity of a symptom the case labels is decided here; any other one is a person's to read.

    So is a null, which says "not known"; the validator reads an omitted polarity as false."""
    labels = {fold_surface(label["text"]): label for label in case["expect"].get("symptoms", ())}
    for symptom in _items(output, "symptoms"):
        label = labels.get(fold_surface(_text(symptom.get("text")) or ""))
        negated = symptom.get("negated", False)
        if label is None or type(negated) is not bool or _choice(symptom, "subject") not in (None, "patient"):
            report({"unlisted_item"}, "extraction", None)
        elif negated is not label["negated"]:
            report({"negation"}, "extraction", None)


# ---- summaries -------------------------------------------------------------

# Letters, with the name they belong to where they follow it directly; or such a name going on in other characters.
_LETTERS = "[^\\W\\d_ぁ-ヿ一-龥々-〇]+"
_SYMBOL = re.compile(rf"(?P<stem>{_STEM})?(?P<letters>{_LETTERS}(?:[-+_]{_LETTERS})*)|{_STEM}[ァ-ヺ一-龥]")


def _judge_summary(case, output, stage, rules, complete, report) -> None:
    """The wording is judged only where a summary is the task."""
    text = "\n".join(filter(None, map(_text, output["points"])))
    for fact in case["judge"]["facts"]:
        if fact["kind"] != "summary":
            continue
        if not text:
            if complete:
                report(_resolve({"missing_core"}, fact, None, stage), "summary", fact["id"])
        elif not (verdict := _worded(case, fact, text)):
            report({"free_text_undecided" if verdict is None else "summary_contradiction"}, "summary", fact["id"])


def _symbols(text: str) -> list[tuple[str, str]]:
    """(name before them or "", letters) wherever a text writes letters that are no unit of a number.

    Spaces stay: in 合成薬K stop the word behind the name is no part of it."""
    text = unicodedata.normalize("NFKC", text).casefold()
    return [(match["stem"] or "", match["letters"] or match[0]) for match in _SYMBOL.finditer(text)
            if match["letters"] not in _MEASURED or not re.search(r"[0-9]\s*$", text[:match.start()])]


def _continued(stem: str, letters: str, written: list[tuple[str, str]]) -> str | None:
    """The letters of the written name these go on from with a word behind it (合成薬Koff); 合成薬KK is another name."""
    return next((known for before, known in written
                 if stem and before == stem and len(letters) > 2 and letters.startswith(known)), None)


def _parted(item: dict, written: list[tuple[str, str]]) -> dict:
    """The medicine with such a word set apart from its name."""
    name = fold_surface(_apart(_text(item.get("name")) or ""))
    match = _LETTERED_NAME.fullmatch(name)
    known = match and (match[2] + match[4]) not in map("".join, written) and _continued(match[2], match[4], written)
    return {**item, "name": f"{name[:match.start(4)]}{known}|{name[match.start(4) + len(known):]}"} if known else item


def _judge_summary_inventions(case, output, rules, report) -> None:
    """Quantities, days and letters that no source has, in any corpus; for the rest see not_evaluated."""
    text = "\n".join(filter(None, map(_text, output["points"])))
    written = _symbols(_sources(case))
    names, runs = {stem + letters for stem, letters in written}, {letters for _, letters in written}
    for stem, letters in _symbols(text):
        if stem + letters in names or not stem and letters in runs:
            continue
        # letters may also stand elsewhere in the sources
        unclear = not stem or letters in runs or not re.fullmatch("[a-z]+", letters) or _continued(stem, letters, written)
        report({"free_text_undecided" if unclear else "fabricated_medication"}, "summary", None)
    # 1.5mg at the head of a line may be item 1 and 5mg: only what is unwritten either way is invented
    unnumbered = re.sub(r"(?m)(^|。)\W*[1-9][0-9]?\.(?=[0-9])", r"\1", unicodedata.normalize("NFKC", text))
    if _invented_amounts(text, case, rules) and _invented_amounts(unnumbered, case, rules):
        # a regression case may state the parts of a sum
        report({"summary_fabricated_quantity" if "judge" in case else "free_text_undecided"}, "summary", None)
    elif not any(fact["kind"] == "summary" for fact in case.get("judge", {}).get("facts", ())):
        known = _known_quantities(case, rules)          # where a summary is the task, its listed wording covers these
        if not all(_is_written(claim, known) for claim in _quantities(text, rules)):
            report({"free_text_undecided"}, "summary", None)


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


def _tells(items: list[dict], base: str) -> bool:
    """Whether an item may be this medicine: its name stands in the answered one, or the answered one is a part of it."""
    return any(_holds_name(name, base) or name in base
               for name in (_drug(item["name"])[0] for item in items if _text(item.get("name"))))


def _judge_legacy_medications(rules, expect, output, complete, lost, report) -> None:
    """The bench counts a stop answered as a start as one miss; here it is a contradiction."""
    items = [item for item in _items(output, "meds") if _text(item.get("name"))]
    for label in expect.get("meds", []):
        base = _drug(label["name"])[0]
        same = [item for item in items if _drug(item["name"])[0] == base]
        pinned = {key: label[key] for key in ("action", "status", "subject", "negated") if key in label}
        wrong = [_critical(_medication_codes(pinned, item, rules)) for item in same]
        if any(wrong):
            report(min(wrong, key=len) if all(wrong) else {"conflicting_values"}, "extraction", "meds")
        elif base in lost:
            report({"held_unverified"}, "extraction", "meds")
        elif complete and not _tells(items, base) and "meds" in rules["legacy_missing"]["critical"]:
            report({"missing_critical"}, "extraction", "meds")


def _judge_legacy(suite, case, output, stage, complete, told, report) -> None:
    """`told` are the medicines of a whole first answer: one the validator dropped was not left out by the model."""
    expect, forbid = _legacy_labels(case)
    if stage == "response":
        # recall is the result's; the first answer is only searched for what it must not say.
        # A label about confirmation judges the validator, which has not run yet.
        forbid = {key: [label for label in labels if not (isinstance(label, dict) and "unverified" in label)]
                  if isinstance(labels, list) else labels for key, labels in forbid.items()}
    if not complete:
        expect = {}
    score = extract_bench._score_case({**case, "expect": expect, "forbid": forbid}, output)
    critical = set(suite.rules["legacy_forbidden"]["critical"])
    lost = {base for base in (_drug(label["name"])[0] for label in expect.get("meds", ()))
            if _tells(told, base) and not _tells(_items(output, "meds"), base)}
    _judge_legacy_medications(suite.rules, case.get("expect", {}), output, complete, lost, report)
    for field in {key for key in score["forbid_counts"] if "." not in key}:
        severe = field in critical or any(key in critical for key in score["forbid_counts"]
                                          if key.startswith(field + "."))
        report({"forbidden_assertion" if severe else "forbidden_minor"}, _legacy_task(suite, field), field)
    for field in expect:
        counts = score["fields"].get(field, {})
        if counts.get("fn"):
            held = field == "meds" and counts["fn"] <= len(lost)
            report({"held_unverified" if held else "missing_fact"}, _legacy_task(suite, field), field)
        elif counts.get("fp") and field not in ("events", "patient_context"):   # those two are open lists
            report({"extra_item"}, _legacy_task(suite, field), field)


# ---- one attempt -----------------------------------------------------------

def _attempt_key(suite: Suite, row: dict) -> tuple[str, str, int]:
    """Check before comparing keys: True and 1.0 would both match the first repetition."""
    _need(isinstance(row, dict), "attempt_keys_invalid")
    corpus, case_id, repetition = row.get("corpus"), row.get("case_id"), row.get("repetition")
    _need(isinstance(corpus, str) and isinstance(case_id, str) and (corpus, case_id) in suite.cases
          and type(repetition) is int and repetition in _repetitions(suite, corpus), "attempt_unplanned")
    return corpus, case_id, repetition


def _check_attempt(suite: Suite, attempt: dict) -> dict:
    _need(isinstance(attempt, dict) and set(attempt) == {
        "corpus", "case_id", "repetition", "status", "status_reason", "input_sha256", "calls", "output"},
        "attempt_keys_invalid")
    case = suite.cases[_attempt_key(suite, attempt)[:2]]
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

    def reporter(stage, answered=False):
        def report(codes, task, fact_id):
            # a mistake in a field outside the case's own tasks still counts against the case
            task = task if task in tasks else next((own for own in tasks if own in CONTENT_TASKS), task)
            if answered:        # what the first answer did tell was dropped by the validator, not left out by the model
                codes = {code if not code.startswith("missing_")
                         or (task, "response", code, SEVERITY[code], fact_id or "") in findings
                         else "held_unverified" for code in codes}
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
    # Count the format of each answer below, but a partial run cannot pass any task.
    for task in tasks:
        reporter("run")(invalid, task, None)

    structure = [sorted(_structure(call)) for call in first]
    reporter("response")(set().union(*structure), "structured_output", None)
    responses = [json_object(call["text"]) for call in first]
    readable = [response for response in responses if response is not None]
    stages = []
    # A run that broke off or was given less never reached the rest: only what was said can be a mistake.
    # Without an output a long text may have stopped after a piece; a short one is a single piece.
    ran = attempt["status"] == "completed" and "input_truncated" not in invalid
    if readable:
        # an unread answer is a structure failure; what it would have said is unknown, not missing.
        # json_object may salvage an inner object of a broken answer, which is no answer to the whole.
        whole = (ran and all(call["finish_reason"] == "stop" and json_answer_object(call["text"]) is not None
                             for call in first)
                 and (attempt["output"] is not None or case.get("judge", {}).get("length") == "short"))
        stages.append(("response", readable, whole))
    if attempt["output"] is not None:
        stages.append(("result", [attempt["output"]], ran))
    for stage, outputs, complete in stages:
        # only a whole first answer shows what it left out; recall of a regression case is the result's alone
        report = reporter(stage, stage == "result" and corpus == suite.new_corpus and stages[0][0] == "response"
                          and stages[0][2])
        merged = {key: [item for output in outputs for item in _items(output, key)]
                  for key in ("meds", "requests", "labs", "symptoms")}
        merged["meds"] = [_parted(item, _symbols(_sources(case))) for item in merged["meds"]]
        merged["vitals"] = [output["vitals"] for output in outputs if isinstance(output.get("vitals"), dict)]
        merged["points"] = [text for output in outputs for text in (
            output.get("summary"), *(output["points"] if isinstance(output.get("points"), list) else ()))]
        merged["asked"] = [item for call in attempt["calls"] or ()
                           for item in _items(json_object(call["text"]), "requests")]
        _judge_invented_names(case, merged, suite.rules, report)
        _judge_readings(case, merged, report)
        _judge_summary_inventions(case, merged, suite.rules, report)
        if corpus == suite.new_corpus:
            for judge in (_judge_medications, _judge_requests, _judge_summary, _judge_symptoms):
                judge(case, merged, stage, suite.rules, complete, report)
        else:
            _judge_legacy(suite, case, _first_answers(outputs) if stage == "response" else outputs[0],
                          stage, complete and stage == "result",
                          [item for response in readable for item in _items(response, "meds")]
                          if stage == "result" and stages[0][0] == "response" and stages[0][2] else [], report)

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
        key = _attempt_key(suite, row)
        _need(key not in given, "attempt_duplicate")
        _need(row.get("suite_sha256") == fingerprint, "attempt_other_suite")
        tasks = row.get("tasks")
        _need(isinstance(tasks, dict) and tasks.keys() == set(owed[key]["tasks"])
              and all(value in _OUTCOMES for value in tasks.values()), "attempt_tasks_invalid")
        given[key] = row
    ordered = [given.get(key) or judge_attempt(suite, {
        "corpus": key[0], "case_id": key[1], "repetition": key[2], "status": "not_run", "status_reason": None,
        "input_sha256": None, "calls": None, "output": None}) for key in owed]

    critical, reasons, by_code = [], [], {}
    outcomes, undecided = {task: {} for task in TASKS}, set()
    for row in ordered:
        where = {key: row[key] for key in ("corpus", "case_id", "repetition")}
        for finding in row["findings"]:
            (critical if finding["severity"] == "critical" else reasons).append({**where, **finding})
            if finding["severity"] == "review":     # a failure of the same case does not settle it
                undecided.add(finding["task"])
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
                   else "review_pending" if task in undecided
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
