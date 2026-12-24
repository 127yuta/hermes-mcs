"""報告の点検表の案。根拠を確認できない欄は引用を補わず未確認とする（#1417）。"""
from dataclasses import dataclass

from pharmacy_coverages import CARE_LEVELS


@dataclass(frozen=True)
class Source:
    title: str = "未確認"
    section: str = "未確認"
    quotation: str = "未確認"
    checked_on: str = ""
    origin: str = "未確認"


@dataclass(frozen=True)
class Row:
    code: str
    item: str
    insurances: tuple[str, ...]
    visit_kinds: tuple[str, ...]
    relations: tuple[str, ...]
    care_levels: tuple[str, ...] = ()
    method: str = "rule"
    rule: str = "confirmed_recipient"
    stage: str = "output"
    choices: tuple[tuple[str, str], ...] = (("proceed", "このまま出力する"),)
    edition: int = 1
    source: Source = Source()
    # 通知の原本で確認し、所有者に提示した日付だけを収録する。
    effective_from: str = ""


_HOME = ("pharmacy.home_visit",)
_MEDICAL = ("medical",)
_CARE = ("care",)
_LEVELS = tuple(level for level in CARE_LEVELS if level.startswith("要介護"))
_PHYSICIAN = ("physician",)


ROWS = (
    Row("M1", "処方医あての報告を確かめる", _MEDICAL, _HOME, _PHYSICIAN),
    Row("M5", "緊急訪問を求めた医師あての報告を確かめる", _MEDICAL,
        ("pharmacy.emergency_visit",), _PHYSICIAN),
    Row("M8", "報告の対象と宛先は未確認", _MEDICAL, (), ()),
    Row("K1", "医師または歯科医師あての報告を確かめる", _CARE, _HOME, _PHYSICIAN, _LEVELS),
    Row("K2", "ケアマネジャーへの情報提供を確かめる", _CARE, _HOME, ("caremanager",), _LEVELS,
        choices=(("meeting", "サービス担当者会議で伝えた"), ("no_plan", "ケアプランが無い"),
                 ("proceed", "このまま出力する"))),
)
