"""文書種別・項目の共通契約（documents A02, #1100）: 型付き文書ID・項目・生成方式・確認条件・版の宣言と検証。

職種モジュールが文書種別を宣言し、core が種別・版・項目の正しさを同じ規則で確かめるための語彙。
登録の配線（Module 宣言と Registry への搭載）は A03 が行うので、このモジュールは DB・API・画面を持たず、
定義と読取りの検証だけを担う。標準ライブラリのみ。

版の約束: 確定した文書は種別と版を記録し、読むときはその版のスキーマで読む。項目の追加・変更は
新しい版として登録し、登録済みの版は変えない。こうして、雛形を直しても過去の確定文書の読み方は変わらない。
"""
import re
import datetime
import math
from dataclasses import dataclass

# 項目ID・種別の名前面はモジュール契約（docs/specs/homecare-module-contract.md）と同じ形。
_SYMBOL = re.compile(r"[a-z][a-z0-9_]{0,62}")
# 種別は `<module>.<name>` の名前空間つき。名前空間の検査は Registry（A03）が行うので、ここでは形だけを見る。
_KIND = re.compile(r"[a-z][a-z0-9_]{0,62}\.[a-z][a-z0-9_]{0,62}")


def is_qualified_name(name):
    """`<module>.<name>` の形の名前かどうか。種別と、候補の検査の名前がこの形を取る。"""
    return isinstance(name, str) and _KIND.fullmatch(name) is not None


# 項目の型。未知の型は定義時に拒む。
FIELD_TYPES = ("text", "multiline", "date", "integer", "number", "boolean", "choice", "lines")

# 生成方式。rule は台帳から規則で起こす、manual は人が書く、llm_candidate は推論の候補
# （#664 のとおり確定は人の操作で、候補は永続化しない）。未知の生成方式は定義時に拒む。
GENERATION_METHODS = ("rule", "manual", "llm_candidate")

# 紙面での出し方。row は表示名と値の1行、lead は本文の先頭の全幅の段、none は紙面・検索に出さない操作の項目。
PAPER_LAYOUTS = ("row", "lead", "none")

# 項目の表示名と見出しの上限（文字）。
MAX_LABEL = 100

# 文書対象の種類の語彙。将来の施設・事業所の文書を妨げないよう種類は開けておくが、
# 初期実装では単一患者の文書だけを許可する（下の validate_subject）。
SUBJECT_KINDS = ("patient", "encounter", "period", "facility", "office")


class ContractError(ValueError):
    """定義・読取りの拒否。code は固定の符号で、画面へ返す分類に使える。"""

    def __init__(self, code, detail=""):
        self.code = code
        super().__init__(f"{code}: {detail}" if detail else code)


@dataclass(frozen=True)
class Field:
    """文書の1項目。item はスキーマ内で一意のID、type は FIELD_TYPES のいずれか。

    required は確定のときに値が要るかどうか。choice では choices が許容値、
    text・multiline・lines では max_length が1要素の上限（既定は500文字）。
    generation はこの項目の生成方式で、空ならスキーマの生成方式を使う（Schema.method）。
    checks は候補を原文と突き合わせる検査の名前（homecare_document_checks）で、推論の候補の項目には1つ以上要る。
    qualification は人の項目（generation が manual）を保存するのに要る資格の符号で、空なら誰でも保存できる。
    paper は紙面での出し方で PAPER_LAYOUTS のいずれか。row は表示名と値の1行、lead は本文の先頭に見出しの行と
    全幅の本文で出し（空なら出さない）、none は操作のための項目で紙面・検索に出さない（manual または llm_candidate）。
    label は画面と紙面に出す表示名、group はその項目が入る見出しで、どちらも様式の版で固定される。"""
    item: str
    type: str
    required: bool = True
    choices: tuple = ()
    max_length: int = 500
    generation: str = ""
    checks: tuple = ()
    qualification: str = ""
    paper: str = "row"
    label: str = ""
    group: str = ""

    def __post_init__(self):
        for name in ("choices", "checks"):
            values = getattr(self, name)
            if isinstance(values, list):
                object.__setattr__(self, name, tuple(values))


@dataclass(frozen=True)
class Confirmation:
    """確定の条件。qualification は確定する人に必要な資格の符号（名前空間つき）、
    role は必要なケアチームの役割。どちらも無ければ active な職員なら確定できる。
    実際の資格・役割の照合は確定（homecare_document_lifecycle.confirm_tx）が行う。ここでは宣言の形だけを定義する。"""
    qualification: str = ""
    role: str = ""


def _normal_audiences(declared):
    """提供先の宣言を (関係, (項目, ...)) の並び（関係の昇順）にそろえる。そろえられない形はそのまま返す。"""
    pairs = tuple(declared.items()) if isinstance(declared, dict) else declared
    if not isinstance(pairs, (tuple, list)):
        return declared
    for pair in pairs:
        if (not isinstance(pair, (tuple, list)) or len(pair) != 2 or not isinstance(pair[0], str)
                or not isinstance(pair[1], (tuple, list))):
            return declared
    return tuple(sorted(((relation, tuple(items)) for relation, items in pairs), key=lambda pair: pair[0]))


@dataclass(frozen=True)
class Schema:
    """文書種別の1版。kind は `<module>.<name>`、version は1から増える整数。
    fields は版ごとの項目の並びで、版を上げるときは項目を増やすか型を変えた新しい版を作り、
    登録済みの版は変えない（読み方を変えない）。
    audiences は提供先の関係ごとに、渡してよい項目の組を挙げる（{"physician": ("a", "b")} の形で書ける）。
    宣言が無い種別は提供先を取らない。"""
    kind: str
    version: int
    generation: str
    fields: tuple
    confirmation: Confirmation = Confirmation()
    subjects: tuple = ("patient",)
    audiences: tuple = ()

    def __post_init__(self):
        # A frozen dataclass alone does not protect the version from later edits to a caller's list.
        for name in ("fields", "subjects"):
            values = getattr(self, name)
            if isinstance(values, list):
                object.__setattr__(self, name, tuple(values))
        object.__setattr__(self, "audiences", _normal_audiences(self.audiences))

    def method(self, item):
        """項目の生成方式。項目に指定が無ければスキーマの生成方式。"""
        for f in self.fields:
            if f.item == item:
                return f.generation or self.generation
        # 知らない項目名は要求から来た値かもしれないので、例外に含めない。
        raise ContractError("unknown_item", f"{self.kind} v{self.version}")

    def form(self, items):
        """画面が入力欄と紙面を描くための項目の定義（スキーマの順）。items に挙げた項目だけを返す。"""
        return [{"item": f.item, "label": f.label, "group": f.group, "type": f.type, "required": f.required,
                 "choices": list(f.choices), "max_length": f.max_length, "method": self.method(f.item),
                 "paper": f.paper, "qualification": f.qualification}
                for f in self.fields if f.item in items]

    def provided_items(self, relation):
        """その関係の提供先へ渡してよい項目の組。宣言に無い関係は None。"""
        return next((items for declared, items in self.audiences if declared == relation), None)


@dataclass(frozen=True)
class Subject:
    """文書の対象。kind は SUBJECT_KINDS の語彙、ident はその種類の中の識別子。
    初期は kind="patient" で1件だけ許可する（validate_subject）。"""
    kind: str
    ident: int


def validate_subject(subject):
    """初期実装の許可: 単一患者だけ。将来の種類は語彙に既にあり、ここの検査を緩めるだけで足せる。"""
    # 入力値は例外に含めない: 患者名の入った辞書や名前そのものが誤って渡されても、記録へ出さない。
    if not isinstance(subject, Subject) or not isinstance(subject.kind, str) or subject.kind not in SUBJECT_KINDS:
        raise ContractError("unknown_subject_kind")
    if subject.kind != "patient":
        raise ContractError("unsupported_subject")
    if type(subject.ident) is not int or subject.ident < 1:
        raise ContractError("invalid_subject")


def _check_field(kind, version, seen, f):
    if not isinstance(f, Field):
        raise ContractError("invalid_field", f"{kind} v{version}: {type(f).__name__}")
    if not isinstance(f.item, str) or not _SYMBOL.fullmatch(f.item):
        raise ContractError("invalid_item_id", f"{kind} v{version}: {f.item!r}")
    if f.item in seen:
        raise ContractError("duplicate_item", f"{kind} v{version}: {f.item}")
    seen.add(f.item)
    if f.type not in FIELD_TYPES:
        raise ContractError("invalid_field_type", f"{kind} v{version}: {f.item} は {f.type!r}")
    if not isinstance(f.required, bool) or not isinstance(f.choices, tuple):
        raise ContractError("invalid_field", f"{kind} v{version}: {f.item}")
    # A choice must not retain a mutable value from the declaration.
    if any(value is not None and type(value) not in (str, int, float, bool) for value in f.choices):
        raise ContractError("invalid_field", f"{kind} v{version}: {f.item} の choices")
    if f.type == "choice" and not f.choices:
        raise ContractError("invalid_field", f"{kind} v{version}: {f.item} の choices が無い")
    if f.type != "choice" and f.choices:
        raise ContractError("invalid_field", f"{kind} v{version}: {f.item} は choice でないのに choices がある")
    if type(f.max_length) is not int or f.max_length < 1:
        raise ContractError("invalid_field", f"{kind} v{version}: {f.item} の max_length")
    # 表示名と見出しは紙面の1行に出すので、改行を持たない短い文字列に限る。
    for text in (f.label, f.group):
        if not isinstance(text, str) or len(text) > MAX_LABEL or text.splitlines() not in ([], [text]):
            raise ContractError("invalid_field", f"{kind} v{version}: {f.item} の表示名か見出し")
    if f.generation not in ("", *GENERATION_METHODS):
        raise ContractError("unknown_generation", f"{kind} v{version}: {f.item} は {f.generation!r}")
    if not isinstance(f.qualification, str) or f.qualification and not is_qualified_name(f.qualification):
        raise ContractError("invalid_field", f"{kind} v{version}: {f.item} の qualification")
    if f.paper not in PAPER_LAYOUTS or f.paper == "none" and f.generation not in ("manual", "llm_candidate"):
        raise ContractError("invalid_field", f"{kind} v{version}: {f.item} の paper")
    if (not isinstance(f.checks, tuple) or any(not is_qualified_name(name) for name in f.checks)
            or len(set(f.checks)) != len(f.checks)):
        raise ContractError("invalid_field", f"{kind} v{version}: {f.item} の checks")


def _check_candidate_checks(schema, f):
    """検査は候補に掛けるもの。rule の項目は持てず、推論の候補の項目は検査なしでは宣言できない。
    項目の資格は生成方式が manual の項目だけが持てる。"""
    method = schema.method(f.item)
    if f.qualification and method != "manual":
        raise ContractError("invalid_field", f"{schema.kind} v{schema.version}: {f.item} の qualification")
    if method == "rule" and f.checks:
        raise ContractError("invalid_field", f"{schema.kind} v{schema.version}: {f.item} は rule なのに checks がある")
    if method == "llm_candidate" and not f.checks:
        raise ContractError("candidate_checks_required", f"{schema.kind} v{schema.version}: {f.item}")


def _check_audiences(schema, declared):
    where = f"{schema.kind} v{schema.version}"
    if not isinstance(schema.audiences, tuple):
        raise ContractError("invalid_audience", f"{where}: 対の並びでない")
    seen = set()
    for pair in schema.audiences:
        if not isinstance(pair, tuple) or len(pair) != 2 or not isinstance(pair[1], tuple):
            raise ContractError("invalid_audience", f"{where}: 関係と項目の組の対でない")
        relation, items = pair
        if not isinstance(relation, str) or not _SYMBOL.fullmatch(relation):
            raise ContractError("invalid_audience", f"{where}: 関係の符号の形が違う")
        if relation in seen:
            raise ContractError("invalid_audience", f"{where}: {relation} が重複している")
        seen.add(relation)
        if not items:
            raise ContractError("invalid_audience", f"{where}: {relation} の項目が無い")
        if any(not isinstance(item, str) or item not in declared for item in items):
            raise ContractError("invalid_audience", f"{where}: {relation} に宣言していない項目がある")
        if len(set(items)) != len(items):
            raise ContractError("invalid_audience", f"{where}: {relation} の項目が重複している")


def _check_schema(schema):
    if not isinstance(schema, Schema):
        raise ContractError("invalid_schema", type(schema).__name__)
    if not isinstance(schema.kind, str) or not _KIND.fullmatch(schema.kind):
        raise ContractError("invalid_document_kind", repr(schema.kind))
    if type(schema.version) is not int or schema.version < 1:
        raise ContractError("invalid_version", f"{schema.kind}: {schema.version!r}")
    if schema.generation not in GENERATION_METHODS:
        raise ContractError("unknown_generation", f"{schema.kind}: {schema.generation!r}")
    if not isinstance(schema.fields, tuple) or not schema.fields:
        raise ContractError("invalid_schema", f"{schema.kind} v{schema.version}: 項目が無い")
    if not isinstance(schema.confirmation, Confirmation):
        raise ContractError("invalid_confirmation", schema.kind)
    for code in (schema.confirmation.qualification, schema.confirmation.role):
        if not isinstance(code, str) or (code and not _KIND.fullmatch(code)):
            raise ContractError("invalid_confirmation", f"{schema.kind} v{schema.version}: {code!r}")
    if not isinstance(schema.subjects, tuple) or not schema.subjects:
        raise ContractError("invalid_schema", f"{schema.kind} v{schema.version}: subjects が無い")
    unknown_subjects = [kind for kind in schema.subjects if kind not in SUBJECT_KINDS]
    if unknown_subjects:
        raise ContractError("unknown_subject_kind", f"{schema.kind}: {unknown_subjects[0]!r}")
    seen = set()
    for f in schema.fields:
        _check_field(schema.kind, schema.version, seen, f)
        _check_candidate_checks(schema, f)
    _check_audiences(schema, seen)


class Contract:
    """検証済みの文書スキーマの集合。重複した種別+版、不正な定義は作るときに拒む。
    同じ種別の複数の版は共存でき、確定文書は記録した版で読む。"""

    def __init__(self, schemas):
        self._schemas = {}
        self._kinds = {}
        for schema in schemas:
            _check_schema(schema)
            key = (schema.kind, schema.version)
            if key in self._schemas:
                raise ContractError("duplicate_version", f"{schema.kind} v{schema.version}")
            self._schemas[key] = schema
            self._kinds.setdefault(schema.kind, set()).add(schema.version)

    def kinds(self):
        return sorted(self._kinds)

    def _versions(self, kind):
        if not isinstance(kind, str) or kind not in self._kinds:
            raise ContractError("unknown_document_kind")
        return self._kinds[kind]

    def versions(self, kind):
        return sorted(self._versions(kind))

    def schema(self, kind, version):
        """確定文書の読み方: 記録された種別と版のスキーマ。未知の種別・版は拒む。"""
        if type(version) is not int:
            raise ContractError("invalid_version")
        if version not in self._versions(kind):
            raise ContractError("unknown_version", kind)
        return self._schemas[(kind, version)]

    def read_instance(self, kind, version, values, *, partial=False):
        """確定文書の読取り: 記録された版のスキーマで項目を確かめ、型の合わない値・未知の項目を拒む。
        必須でない項目は欠けてよい。古い版で読む限り、雛形の変更は過去の文書に届かない。
        partial は書きかけの下書きの読取りで、必須項目の欠落だけを問題にしない。"""
        schema = self.schema(kind, version)
        if not isinstance(values, dict):
            raise ContractError("invalid_instance", f"{kind} v{version}: 値が辞書でない")
        declared = {f.item: f for f in schema.fields}
        for item in values:
            if item not in declared:
                raise ContractError("unknown_item", f"{kind} v{version}")
        problems = []
        for f in schema.fields:
            if f.item not in values:
                if f.required and not partial:
                    problems.append(f"{f.item}: 必須")
                continue
            problem = _check_value(f, values[f.item])
            if problem:
                problems.append(f"{f.item}: {problem}")
        if problems:
            raise ContractError("invalid_instance", f"{kind} v{version}: {problems[0]}")
        return {f.item: list(values[f.item]) if f.type == "lines" else values[f.item]
                for f in schema.fields if f.item in values}


def _check_value(f, value):
    if f.type in ("text", "multiline"):
        if not isinstance(value, str):
            return "文字列でない"
        if len(value) > f.max_length:
            return "上限を超える"
        if f.type == "text" and value and value.splitlines() != [value]:
            return "改行を含む"
        return ""
    if f.type == "lines":
        if not isinstance(value, (list, tuple)) or any(not isinstance(line, str) or len(line) > f.max_length
                                                       for line in value):
            return "文字列の並びでないか上限を超える"
        return ""
    if f.type == "date":
        if not isinstance(value, str):
            return "日付の文字列でない"
        try:
            if datetime.date.fromisoformat(value).isoformat() != value:
                return "日付として読めない"
        except ValueError:
            return "日付として読めない"
        return ""
    if f.type == "integer":
        return "" if isinstance(value, int) and not isinstance(value, bool) else "整数でない"
    if f.type == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return "数値でない"
        # 整数は常に有限。float への変換は巨大な整数で OverflowError になるため、有限の検査は浮動小数だけに行う。
        if isinstance(value, int):
            return ""
        return "" if math.isfinite(value) else "有限でない"
    if f.type == "boolean":
        return "" if isinstance(value, bool) else "真偽でない"
    if f.type == "choice":
        return "" if any(type(value) is type(choice) and value == choice for choice in f.choices) else "許容値でない"
    return "未知の型"
