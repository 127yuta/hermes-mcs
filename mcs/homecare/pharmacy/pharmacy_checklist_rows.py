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


_HOME = ("pharmacy.home_visit",)
_MEDICAL = ("medical",)
_CARE = ("care",)
_LEVELS = tuple(level for level in CARE_LEVELS if level.startswith("要介護"))
_PHYSICIAN = ("physician",)


def _history(code, item, insurance, levels=()):
    return Row(code, item, insurance, _HOME, (), levels, method="human", rule="", stage="transcribed", choices=())


ROWS = (
    Row("M1", "処方医あての報告を確かめる", _MEDICAL, _HOME, _PHYSICIAN),
    _history("M2", "処方医に提供した情報の要点を薬歴に残したか確かめる", _MEDICAL),
    _history("M3", "報告の写しを残したか確かめる", _MEDICAL),
    Row("M5", "緊急訪問を求めた医師あての報告を確かめる", _MEDICAL,
        ("pharmacy.emergency_visit",), _PHYSICIAN),
    Row("M8", "報告の対象と宛先は未確認", _MEDICAL, (), ()),
    Row("K1", "医師または歯科医師あての報告を確かめる", _CARE, _HOME, _PHYSICIAN, _LEVELS),
    Row("K2", "ケアマネジャーへの情報提供を確かめる", _CARE, _HOME, ("caremanager",), _LEVELS,
        choices=(("meeting", "サービス担当者会議で伝えた"), ("no_plan", "ケアプランが作られていない"),
                 ("proceed", "このまま出力する"))),
    _history("K4", "提供した情報の要点を薬歴に残したか確かめる", _CARE, _LEVELS),
    _history("K5", "報告の写しを残したか確かめる", _CARE, _LEVELS),
)
