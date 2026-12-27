"""連絡の用件と、相手に伝える文面の書式（#655）。文面は決まった書式に入れるだけで、推論は使わない。

書式に入れてよい項目は、相手の区分ごとにこの表で決める。職種モジュールは用件と書式を宣言できるが、項目は足せない。
連絡の記録のメモは、どの書式にも渡さない。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import re

from homecare_records import InvalidFields, calendar_date, clock_time, text_field, unknown_fields

# 相手の区分。医療機関として登録した関係機関の担当者だけが medical で、本人・家族・施設・ほかの機関は general。
MEDICAL, GENERAL = "medical", "general"
GROUPS = (MEDICAL, GENERAL)
# 台帳から入れる項目。どの相手にも使える。
REGISTER_FIELDS = ("addressee", "patient", "office", "phone")


@dataclass(frozen=True)
class TextField:
    """One thing staff fill in. ``groups`` are the recipients it may reach; a general recipient gets dates and times
    only, so no name of a drug or a disease can be typed into that text."""
    label: str
    kind: str
    groups: tuple[str, ...]
    required: bool = True
    limit: int = 0


FIELDS = {
    "old_date": TextField("変更前の日", "date", GROUPS),
    "new_date": TextField("変更後の日", "date", GROUPS),
    "new_time": TextField("変更後の時刻", "time", GROUPS, required=False),
    "expected_on": TextField("次の処方の見込み日", "date", (MEDICAL,)),
    "needed_by": TextField("必要な日", "date", (MEDICAL,)),
    "drug": TextField("薬の名前", "text", (MEDICAL,), limit=100),
    "proposal": TextField("提案の内容", "text", (MEDICAL,), limit=1000),
}
_PLACEHOLDER = re.compile(r"\{([^{}]*)\}")


@dataclass(frozen=True)
class ContactPurpose:
    """What a contact is about, and the text for it when it has one.

    ``template`` holds ``{name}`` placeholders of ``REGISTER_FIELDS`` and ``FIELDS``. A line whose optional value is
    empty is left out as a whole."""
    label: str
    template: str = ""

    def __post_init__(self):
        if not isinstance(self.label, str) or not self.label or not isinstance(self.template, str):
            raise ValueError("malformed contact purpose")
        names = set(_PLACEHOLDER.findall(self.template))
        if names - {*REGISTER_FIELDS, *FIELDS} or set("{}") & set(_PLACEHOLDER.sub("", self.template)):
            raise ValueError("a contact text uses an unknown field")

    @property
    def fields(self):
        """The fields staff fill in, in the order the text uses them."""
        return tuple(dict.fromkeys(name for name in _PLACEHOLDER.findall(self.template) if name in FIELDS))

    @property
    def groups(self):
        """The recipients this text may be made for: those every one of its fields may reach."""
        if not self.template:
            return ()
        return tuple(group for group in GROUPS if all(group in FIELDS[name].groups for name in self.fields))


CORE_PURPOSES = {
    "core.previsit": ContactPurpose("訪問前の連絡"),
    "core.schedule_change": ContactPurpose("予定の変更", (
        "{addressee}\n\n{office}です。\n{patient}様の訪問の予定を変更します。\n\n"
        "変更前　{old_date}\n変更後　{new_date}\n時刻　{new_time}ごろ\n\n"
        "ご都合が悪いときはご連絡ください。\n電話　{phone}")),
    "core.other": ContactPurpose("その他の連絡"),
}


def described(purposes):
    """The purposes for the browser: their names, and for a text its fields and the recipients it may reach."""
    return {code: {"label": purpose.label, "groups": list(purpose.groups),
                   "fields": [{"name": name, "label": FIELDS[name].label, "kind": FIELDS[name].kind,
                               "required": FIELDS[name].required, "limit": FIELDS[name].limit}
                              for name in purpose.fields]}
            for code, purpose in purposes.items()}


def _shown(field, value):
    if field.kind != "date" or not value:
        return value
    day = date.fromisoformat(value)
    return f"{day.month}月{day.day}日（{'月火水木金土日'[day.weekday()]}）"


def _clean(purpose, values):
    """The filled-in fields as the text shows them; a field the text does not use is refused, never dropped."""
    if not isinstance(values, dict):
        raise InvalidFields(["fields"])
    bad, shown = unknown_fields(values, purpose.fields), {}
    for name in purpose.fields:
        field = FIELDS[name]
        value = text_field(values, bad, name, field.limit or 16, required=field.required)
        if value and (field.kind == "date" and not calendar_date(value) or field.kind == "time" and not clock_time(value)):
            bad.append(name)
            value = ""
        shown[name] = _shown(field, value)
    if bad:
        raise InvalidFields(sorted(set(bad)))
    return shown


def compose(purpose, group, register, values):
    """The text of ``purpose`` for a recipient of ``group``. ``register`` holds the values taken from the ledger."""
    if group not in purpose.groups:
        raise InvalidFields(["purpose"])
    filled = {**{name: register.get(name) or "" for name in REGISTER_FIELDS}, **_clean(purpose, values)}
    lines = [_PLACEHOLDER.sub(lambda found: filled[found[1]], line) for line in purpose.template.split("\n")
             if all(filled[name] for name in _PLACEHOLDER.findall(line))]
    return "\n".join(lines)
