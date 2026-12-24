"""JAHIS の手帳と院外処方箋に共通する読み取り。番号と分割の規則は形式ごとに扱う。"""
import datetime
import re

MAX_PART_BYTES = 8192
MAX_TEXT_BYTES = 131072
MAX_LINES = 2000
MAX_LINE_BYTES = 2048

_ERAS = {"M": ("1868-01-25", "1912-07-29"), "T": ("1912-07-30", "1926-12-24"),
         "S": ("1926-12-25", "1989-01-07"), "H": ("1989-01-08", "2019-04-30"),
         "R": ("2019-05-01", "9999-12-31")}


class JahisError(Exception):
    """読めないデータ。``reason`` は固定の符号だけで、入力の一部を含めない。"""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def identify(raw):
    """復号前の先頭で形式を選ぶ。対応版かどうかは各パーサーで検査する。"""
    if isinstance(raw, (bytes, bytearray)):
        if raw.startswith(b"JAHISTC"):
            return "techo"
        if re.match(rb"JAHIS[0-9]", raw):
            return "rx"
    return None


def fields(rest, expected):
    values = rest.split(",")
    if len(values) != expected:
        raise JahisError("malformed")
    return values


def add_part(group, head, seq, payload):
    """同じ片の再読取りは許し、異なる組や同一番号の異なる内容は拒む。"""
    return group["head"] == head and group["parts"].setdefault(seq, payload) == payload


def text_lines(raw, limit, *, eof_required=True):
    if len(raw) > limit:
        raise JahisError("too_large")
    data = bytes(raw)
    if eof_required and not data.endswith(b"\r\n\x1a"):
        raise JahisError("malformed")
    if data.endswith(b"\x1a"):
        data = data[:-1]
    try:
        text = data.decode("shift_jis")
    except UnicodeDecodeError:
        raise JahisError("encoding") from None
    lines = text.split("\r\n")
    if lines[-1] == "":
        lines.pop()
    if not lines or len(lines) > MAX_LINES:
        raise JahisError("too_large" if lines else "malformed")
    for line in lines:
        if not line or len(line.encode("shift_jis")) > MAX_LINE_BYTES:
            raise JahisError("malformed" if not line else "too_large")
        if any(ord(c) < 0x20 or ord(c) == 0x7F for c in line):
            raise JahisError("malformed")
    return lines


def date(value, *, partial=False):
    """西暦・和暦の年月日を検査し、年または年月しかないときは日付を補わない。"""
    era = _ERAS.get(value[:1])
    digits = value[1:] if era else value
    width = 2 if era else 4
    if not digits.isascii() or not digits.isdecimal() or len(digits) - width not in ((0, 2, 4) if partial else (4,)):
        raise JahisError("malformed")
    year = int(digits[:width])
    if not year:
        raise JahisError("malformed")
    if era:
        year += int(era[0][:4]) - 1
    suffix = digits[width:]
    try:
        day = datetime.date(year, int(suffix[:2] or 1), int(suffix[2:] or 1)).isoformat()
    except ValueError:
        raise JahisError("malformed") from None
    end = 4 + len(suffix) // 2 * 3
    if era and not era[0][:end] <= day[:end] <= era[1][:end]:
        raise JahisError("malformed")
    return day if len(suffix) == 4 else None
