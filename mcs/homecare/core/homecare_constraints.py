"""予定の制約の評価: 1件の訪問を1人の職員の1日に置くときの必須違反・希望との違い・判定不能を、固定コードで返す。

台帳・地図・画面・職種に依存しない。入力は呼出元が読んだ事実だけで、結果をどう扱うか（置かない・警告だけにする）は
呼出元が決める。時刻は業務日の 00:00 からの秒、時間帯は始まりを含み終わりを含まない。
"""
from collections.abc import Collection
from dataclasses import dataclass
from typing import NamedTuple

REQUIRED, WISH, UNKNOWN = "required", "wish", "unknown"
DAY_SECONDS = 86400


class Reason(NamedTuple):
    """``label`` is the text of a proposal, ``route`` the published code of a day route for the same fact."""
    severity: str
    label: str | None = None
    route: str | None = None


# The order of the entries is the order of the findings. Published codes and texts stay as they are.
REASONS = {
    "started": Reason(REQUIRED, route="started"),
    "round_time": Reason(UNKNOWN, route="round_time"),
    "companion_time": Reason(UNKNOWN, route="companion_time"),
    "invalid_round": Reason(REQUIRED, route="invalid_round"),
    "progress_untimed": Reason(UNKNOWN, route="progress_untimed"),
    "patient_inactive": Reason(REQUIRED, "患者が利用中ではありません", "inactive"),
    "place_inactive": Reason(REQUIRED, route="inactive"),
    "patient_absent": Reason(REQUIRED, "入院などで不在です", "absent"),
    "already_planned": Reason(REQUIRED, "その日に予定がもうあります"),
    # A route names what is missing about the place (the finding's evidence) instead of one code.
    "no_location": Reason(UNKNOWN, "位置がまだありません"),
    "preference_day": Reason(WISH, "患者の希望の曜日ではありません"),
    "staff_unavailable": Reason(REQUIRED, "職員の稼働の日ではありません", "outside_work"),
    "unknown_kind": Reason(UNKNOWN, route="unqualified"),
    "staff_unqualified": Reason(REQUIRED, "職員に必要な資格がありません", "unqualified"),
    "time_insufficient": Reason(REQUIRED, "時間が足りません"),
}
LABELS = {code: reason.label for code, reason in REASONS.items() if reason.label}
# A route shows one reason per visit: the first of these. A wish is not among them, it only narrows the time.
_ROUTE_ORDER = ("started", "round_time", "companion_time", "invalid_round", "progress_untimed", "patient_absent",
                "patient_inactive", "place_inactive", "unknown_kind", "staff_unqualified", "staff_unavailable", "no_location")


class Wish(NamedTuple):
    """A patient's registered wish. No weekday and no time means no wish, never a refusal."""
    weekdays: Collection[int] = ()
    start: int | None = None
    end: int | None = None


@dataclass(frozen=True)
class Placement:
    """The facts about one visit, one staff member and one day.

    ``workdays`` is None when the caller does not restrict the weekday; an empty collection is no working day.
    ``no_place`` says why there is no usable place, None when there is one.
    """
    weekday: int
    patient_status: str
    absent: bool
    needed: Collection[str]
    qualified: Collection[str]
    workdays: Collection[int] | None
    no_place: str | None = None
    wish: Wish = Wish()
    already_planned: bool = False
    place_active: bool = True
    known_kind: bool = True
    started: bool = False
    round_undecided: bool = False
    companions_undecided: bool = False
    round_mismatch: bool = False
    progress_untimed: bool = False


class Finding(NamedTuple):
    code: str
    severity: str
    evidence: object = None


def evaluate(placement):
    """Every finding about the placement in the order of ``REASONS``. Empty when nothing speaks against it."""
    p = placement
    wrong_day = bool(p.wish.weekdays) and p.weekday not in p.wish.weekdays
    found = {
        "started": p.started,
        "round_time": p.round_undecided,
        "companion_time": p.companions_undecided,
        "invalid_round": p.round_mismatch,
        "progress_untimed": p.progress_untimed,
        "patient_inactive": p.patient_status != "active" and (p.patient_status or True),
        "place_inactive": not p.place_active,
        "patient_absent": p.absent,
        "already_planned": p.already_planned,
        "no_location": p.no_place,
        "preference_day": wrong_day and tuple(sorted(p.wish.weekdays)),
        "staff_unavailable": p.workdays is not None and p.weekday not in p.workdays and (tuple(sorted(p.workdays)) or True),
        "unknown_kind": not p.known_kind,
        # Any one of the listed qualifications is enough.
        "staff_unqualified": bool(p.needed) and not set(p.needed).intersection(p.qualified) and tuple(sorted(p.needed)),
    }
    return tuple(Finding(code, reason.severity, None if found[code] is True else found[code])
                 for code, reason in REASONS.items() if found.get(code))


def route_reason(findings):
    """The published code of the one reason a day route shows, or None when the visit can be a stop."""
    by_code = {finding.code: finding for finding in findings}
    first = next((by_code[code] for code in _ROUTE_ORDER if code in by_code), None)
    return first and (REASONS[first.code].route or first.evidence)


def start_range(members, weekday=None):
    """The earliest and latest start that suits everyone at one stop, visited one after another.

    ``members`` are (wish, seconds of the visit) in visiting order. An unwanted ``weekday`` leaves no start at all
    (the latest is before the day); None when the day is already settled.
    """
    lower, upper, elapsed = 0, DAY_SECONDS, 0
    for wish, seconds in members:
        if weekday is not None and wish.weekdays and weekday not in wish.weekdays:
            upper = -1
        if wish.start is not None:
            lower = max(lower, wish.start - elapsed)
        elapsed += seconds
        if wish.end is not None:
            upper = min(upper, wish.end - elapsed)
    return lower, upper


def first_start(windows, lower, upper, seconds):
    """(index of the window, start) of the first open window that holds ``seconds``, or None."""
    for index, (start, end) in enumerate(windows):
        begin = max(start, lower)
        if begin <= upper and begin + seconds <= end:
            return index, begin
    return None
