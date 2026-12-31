"""処方の読取元を短時間だけ保持する型。照合に不要な患者欄・保険欄・自由記載の備考を受け取らない。"""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
import secrets
from types import MappingProxyType
from typing import NamedTuple


@dataclass(frozen=True, slots=True)
class Generation:
    """写真を受ける前から確定まで同じでなければならない版。未保存の設定は版 0。"""
    patient_version: int
    enabled_version: int
    code_version: int
    institution_code: str | None
    edition: str


@dataclass(frozen=True, slots=True, repr=False)
class SourceLine:
    """元の RP・明細・数量。補正した台帳の行と混同せず、書かれていない値を推定しない。"""
    position: int
    rp_no: int
    drug_name: str | None
    code_type: str
    drug_code: str | None
    generic_name: str | None
    strength: str | None
    form: str | None
    amount: str | None
    amount_basis: str
    unit: str | None
    potency: bool | None
    usage: str | None
    usage_code_type: str | None
    usage_code: str | None
    quantity: int | None
    quantity_unit: str | None
    unknown_reasons: tuple[str, ...]
    has_usage_supplement: bool = False  # 311 の有無。編集中の照合だけに使い、調剤資料には不明理由を残す。
    form_unresolved: bool = False  # R02: 剤形 9 の未解決
    has_conversion: bool = False  # R03: 原本に 211 単位変換係数あり
    conversion_unresolved: bool = False  # R03: 211 換算が未解決
    has_portions: bool = False  # R04: 原本に 221 不均等用量あり
    portions_unresolved: bool = False  # R04: 221 内訳が未解決
    original_portions: tuple[str, ...] = ()
    original_portion_codes: tuple[str, ...] = ()
    single_count: int | None = None  # 241 があるときだけ、111 または 241 に明記された回数。


class PaperRow(NamedTuple):
    """読取・登録・訂正で共通の照合値。None は未確定で、指示がないと確認できた空欄とは区別する。"""
    product: tuple[str, str] | None
    master_name: str | None  # 読取時の辞書名。原本の空欄を埋めず、取り違えの検出にだけ使う。
    form: str | None
    form_name: str | None
    route: str | None
    usage: tuple[str, str] | None
    supplements: tuple[tuple[str, str], ...] | None
    timings: tuple[str, ...] | None
    interval_days: int | None
    per_day: int | None
    days: int | None
    times: int | None
    amount: str | None
    unit: str | None
    potency: str | None
    standard_unit: str | None
    conversion: str | None
    single: str | None
    portions: tuple[str, ...] | None


@dataclass(frozen=True, slots=True, repr=False)
class Read:
    """登録時の照合条件。入力画面に返す辞書や写真と参照を共有しない。"""
    staff_id: int
    patient_id: int
    allowed: frozenset | None
    scan_id: str
    generation: Generation
    read_key: str
    source_kind: str
    source_version: str
    source_position: int
    dispensing_no: int | None
    source_issued_on: str | None
    dispensed_on: str | None
    patient_match: str
    source_institution: str | None
    source_department: str | None
    source_institution_code: str | None
    source_lines: tuple[SourceLine, ...]
    line_rps: tuple[int, ...]  # 画面の RP は処方ごとに 1 から振り直している。
    usages: tuple[str, ...]
    usage_rules: tuple[tuple[str, int | None, str | None], ...]  # 台帳の剤形・明示回数・原本の用法コード
    mapping_versions: MappingProxyType
    expires: float
    read_key_version: int | None = None
    legacy_read_key: str | None = None
    paper_origin_json: str | None = None
    pending_prep: tuple[str, ...] = ()  # 81 で対象を特定できなかった一包化・粉砕の種別だけ。
    paper_rows: tuple[PaperRow, ...] = ()  # 除外前の原行順。原文を書き換えずに読取時の判断を固定する。
    # 読取時にコードで特定した品目だけ。原コードの種別・値、レセプトコード、辞書の薬名。
    price_links: tuple[tuple[str, str, str, str], ...] = ()
    # 原本のレコード番号、元行（処方全体なら None）、調剤の種別。保存・送信しない。
    carryover_guards: tuple[tuple[str, int | None, str], ...] = ()

    @property
    def patient_version(self):
        return self.generation.patient_version

    @property
    def edition(self):
        return self.generation.edition

    @property
    def institution_code(self):
        return self.generation.institution_code

    @property
    def date_basis(self):
        return date_basis(self.source_kind)

    @property
    def own_pharmacy(self):
        # 手帳は、自局と照合された区切りだけが Read になる。
        return True if self.source_kind == "techo" else None

    def origin(self):
        """照合済みの処方を保存するサーバー内部の項目。画面や監査の項目とは分ける。"""
        return {key: getattr(self, key) for key in (
            "source_kind", "source_version", "date_basis", "source_position", "dispensing_no", "source_issued_on",
            "dispensed_on", "patient_match", "own_pharmacy", "source_institution", "source_department",
            "source_institution_code", "source_lines", "read_key_version", "legacy_read_key")}

    def paper_origin(self):
        """紙の許可済み構造化原指示の複製を返す（参照共有を防ぐ）。手帳では None。"""
        return json.loads(self.paper_origin_json) if self.paper_origin_json else None


def date_basis(kind):
    return "issued" if kind == "rx" else "dispensed"


def institution_code(parsed, rx):
    if parsed.get("format") == "rx":
        return parsed["source"]["institution_code"]
    institution = rx.get("institution") or {}
    parts = tuple(institution.get(key) for key in ("prefecture", "table", "code"))
    return "".join(parts) if all(parts) else None


def _basis(usage):
    form, unit, quantity = usage.get("form"), usage.get("unit"), usage.get("quantity")
    if form == "1" and unit == "日分":
        return "daily"
    if form == "3" and unit == "回分":
        return "single"
    if form in ("2", "4", "5", "9", "10") and unit == "調剤" and quantity == 1:
        return "total"
    return "unknown"


def source_lines(parsed, rx, draft):
    """書かれた値を薬の選択前の位置で保持する。1処方内の位置と元の RP 番号は別々に数える。"""
    blocks = parsed.get("source", {}).get("rps")
    is_rx = parsed.get("format") == "rx"
    lines = []
    for number, block in enumerate(rx["rps"], 1):
        usage = block["usage"] or {}
        supplemented = block.get("has_usage_supplement", False)
        original = blocks[number - 1] if blocks else usage
        src_drugs = original.get("drugs") or () if is_rx else ()
        form_unresolved = is_rx and original.get("form") == "9"
        basis = _basis({**usage, "quantity": original.get("quantity")})
        for drug_index, drug in enumerate(block["drugs"]):
            position = len(lines) + 1
            src_drug = src_drugs[drug_index] if drug_index < len(src_drugs) else {}
            line_checks = [check for check in draft["checks"]
                           if check.get("line") == position or check.get("rp") == number]
            problems = [check["kind"] for check in line_checks
                        if check["kind"] != "instruction" and not (check["kind"] == "usage" and check.get("source"))]
            if supplemented:
                # 311 は紙の 181 と異なり種別がない。先頭行のコメントだけでは RP の用法を比較できない。
                problems.append("usage")
            if form_unresolved:
                problems.append("form")
            has_conversion = is_rx and src_drug.get("conversion") is not None
            conversion_unresolved = is_rx and any(check["kind"] == "conversion" for check in line_checks)
            if conversion_unresolved:
                problems.append("conversion")
            raw_portions = src_drug.get("portions") if is_rx else None
            has_portions = raw_portions is not None
            portions_unresolved = is_rx and any(
                check["kind"] == "portions" and check.get("reason") for check in line_checks)
            if portions_unresolved:
                problems.append("portions")
            if basis == "unknown":
                problems.append("amount_basis")
            amount = drug.get("amount")
            if not amount or not re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,5})?", amount):
                amount = None
                problems.append("amount")
            lines.append(SourceLine(
                position=position, rp_no=block.get("rp_no", number), drug_name=drug["name"] or None,
                code_type=drug["code_type"], drug_code=drug["code"] or None, generic_name=drug.get("generic_name"),
                strength=None, form=original.get("form"), amount=amount, amount_basis=basis,
                unit=drug["unit"] or None, potency=drug.get("potency"), usage=usage.get("name") or None,
                usage_code_type=original.get("code_type"), usage_code=original.get("code"),
                quantity=original.get("quantity"), quantity_unit=usage.get("unit") or None,
                unknown_reasons=tuple(dict.fromkeys(problems)), has_usage_supplement=supplemented,
                form_unresolved=form_unresolved, has_conversion=has_conversion,
                conversion_unresolved=conversion_unresolved, has_portions=has_portions,
                portions_unresolved=portions_unresolved,
                original_portions=tuple(raw_portions or ()),
                original_portion_codes=tuple(src_drug.get("portion_codes") or ()),
                single_count=src_drug.get("single_count")))
    return tuple(lines)


@dataclass(frozen=True, slots=True, repr=False)
class Draft:
    """入力開始まで再表示できる初期値。毎回別の応答を作り、読取 ID や重複判定を使い回さない。"""
    key: str
    read: Read | None
    shown: str
    source_ref: str
    had_prescriber: bool

    @classmethod
    def prepare(cls, key, read, draft, kind, version, match, rx):
        # サーバーが作った初期値のうち画面に出す項目だけ。解析結果や患者レコードは丸ごと持たない。
        record = draft["record"]
        shown = {"record": {**record, "prescriber": ""} if record is not None else None,
                 "checks": draft.get("checks", []), "blocked": draft["blocked"],
                 **({"free_instructions": draft["free_instructions"]} if "free_instructions" in draft else {}),
                 "dispensed_on": draft.get("dispensed_on"), "source_kind": kind, "source_version": version,
                 "date_basis": date_basis(kind), "patient": match, "rp_count": len(rx["rps"]),
                 "line_count": sum(len(block["drugs"]) for block in rx["rps"])}
        return cls(key, read, json.dumps(shown, ensure_ascii=False, separators=(",", ":")),
                   secrets.token_urlsafe(24), bool(record and record["prescriber"]))

    def display(self, prescribers):
        # 医師の氏名もサーバーには残さない。再表示は同じ撮影内の同じ区切りだけを画面で参照できる。
        draft = json.loads(self.shown)
        draft.update(source_ref=self.source_ref, restore_prescriber=self.had_prescriber and self.key not in prescribers)
        if draft["record"] is not None:
            draft["record"]["prescriber"] = prescribers.get(self.key, "")
        return draft


@dataclass(frozen=True, slots=True, repr=False)
class Document:
    """追加撮影で同じ資料を二度採用しないための識別子と照合済みの区切り。"""
    digest: str
    patient: str
    blocked: str | None
    drafts: tuple[Draft, ...]
    information_only_421: int = 0
