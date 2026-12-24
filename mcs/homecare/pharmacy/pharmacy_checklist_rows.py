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
    additional_sources: tuple[Source, ...] = ()
    # 通知の原本で確認し、所有者に提示した日付だけを収録する。
    effective_from: str = ""


_HOME = ("pharmacy.home_visit",)
_MEDICAL = ("medical",)
_CARE = ("care",)
_LEVELS = tuple(level for level in CARE_LEVELS if level.startswith("要介護"))
_PHYSICIAN = ("physician",)


_MED = "調剤報酬点数表に関する事項（保医発0305第6号 別添3）"
_CARE_NOTICE = "老企第36号（令和6年3月15日改正後）"
_ORDER = "平成11年厚生省令第37号"
_COPY = "自治体資料（居宅療養管理指導）"


def _source(title, section, quotation, origin="一次資料"):
    return Source(title, section, quotation, "2026-12-24", origin)


ROWS = (
    Row("M1", "指示を行った医師あての報告を確かめる", _MEDICAL, _HOME, _PHYSICIAN,
        source=_source(_MED, "区分15 1(1)", "当該指示を行った医師に対して訪問結果について必要な情報提供を文書で行った場合")),
    Row("M5", "緊急訪問を求めた保険医あての報告を確かめる", _MEDICAL,
        ("pharmacy.emergency_visit",), _PHYSICIAN, source=_source(_MED, "区分15の2 (1)", "当該保険医に対して訪問結果について必要な情報提供を文書で行った場合")),
    Row("M8", "在宅移行の初期の医師と介護支援専門員あての報告を確かめる",
        ("medical", "care"), ("pharmacy.transition_initial",), ("physician", "caremanager"),
        choices=(("not_applicable", "該当しない"), ("proceed", "このまま出力する")),
        source=_source(_MED, "区分15の8 (5)", "当該患者の在宅療養を担う保険医療機関の医師及び居宅介護支援事業者の介護支援専門員に対して必要な情報提供を文書で行うこと。")),
    Row("K1", "指示を行った医師または歯科医師あての報告を確かめる", _CARE, _HOME, _PHYSICIAN, _LEVELS,
        source=_source(_CARE_NOTICE, "第２の6⑷①", "薬局薬剤師にあっては当該居宅療養管理指導の指示を行った医師又は歯科医師に対し訪問結果について必要な情報提供を文書で行うこととする。"),
        additional_sources=(_source(_ORDER, "第89条第2項第9号", "それぞれの利用者について、提供した指定居宅療養管理指導の内容について、速やかに診療記録を作成するとともに、医師又は歯科医師に報告する。"),)),
    Row("K2", "ケアマネジャーへの情報提供を確かめる", _CARE, _HOME, ("caremanager",), _LEVELS,
        choices=(("meeting", "サービス担当者会議で伝えた"), ("no_plan", "ケアプランが無い"),
                 ("proceed", "このまま出力する")),
        source=_source(_CARE_NOTICE, "第２の6⑷①", "医師又は歯科医師に報告した上で、ケアマネジャーに対するケアプランの作成等に必要な情報提供を行うこととする。ケアマネジャーへの情報提供がない場合には、算定できないこととなるため留意すること。ただし、ケアマネジャーによるケアプランの作成が行われていない場合の取扱いについては、⑶③を準用する。"),
        additional_sources=(
            _source(_ORDER, "第89条第2項第6号", "指定居宅療養管理指導の提供に当たっては、療養上適切な居宅サービスが提供されるために必要があると認める場合又は居宅介護支援事業者若しくは居宅サービス事業者から求めがあった場合は、居宅介護支援事業者又は居宅サービス事業者に対し、居宅サービス計画の作成、居宅サービスの提供等に必要な情報提供又は助言を行う。"),
            _source(_ORDER, "第89条第2項第7号", "前号に規定する居宅介護支援事業者又は居宅サービス事業者に対する情報提供又は助言については、原則として、サービス担当者会議に参加することにより行わなければならない。"),
            _source(_ORDER, "第89条第2項第8号", "前号の場合において、サービス担当者会議への参加によることが困難な場合については、居宅介護支援事業者又は居宅サービス事業者に対して、原則として、情報提供又は助言の内容を記載した文書を交付して行わなければならない。"),
            _source(_COPY, "告示 注1", "介護支援専門員に対する居宅サービス計画の策定等に必要な情報提供を行った場合", "転載"),
            _source(_COPY, "平成30年度介護報酬改定 Q&A 問16", "毎回行うことが必要である。", "転載"))),
)
