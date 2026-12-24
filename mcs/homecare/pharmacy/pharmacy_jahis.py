"""JAHIS の手帳と院外処方箋に共通する読み取り。番号と分割の規則は形式ごとに扱う。

QR の構造的連接（読み取り器が返す何枚目・全体の枚数・パリティ）でつなぐ組立ては、どちらの形式も同じ部品
（``piece``・``collect``・``assemble``）を使う。手帳の分割制御（レコード 911）は手帳の側で扱う。"""
from dataclasses import dataclass, field
import datetime
from functools import reduce
from operator import xor
import re

MAX_PART_BYTES = 8192
MAX_TEXT_BYTES = 131072
MAX_LINES = 2000
MAX_LINE_BYTES = 2048

_ERAS = {"M": ("1868-01-25", "1912-07-29"), "T": ("1912-07-30", "1926-12-24"),
         "S": ("1926-12-25", "1989-01-07"), "H": ("1989-01-08", "2019-04-30"),
         "R": ("2019-05-01", "9999-12-31")}


class JahisError(Exception):
    """読めないデータ。``reason`` は固定の符号だけで、入力の一部を含めない。

    ``rule`` は合わなかった決まりの名前（英字の固定の値）、``record`` はそのレコード番号（1〜3 桁の数字か「?」）。
    どちらも値を含めず、実物を確かめる道具（``check_pharmacy_qr.py``）だけが出す。画面・ログ・監査には出さない。"""

    def __init__(self, reason, *, rule=None, record=None):
        super().__init__(reason)
        self.reason, self.rule, self.record = reason, rule, record

    def at(self, number):
        """まだレコード番号が無ければ付ける。番号の形でない値は「?」にし、入力の文字を持たない。"""
        if self.record is None and number is not None:
            self.record = number if re.fullmatch(r"[0-9]{1,3}", str(number)) else "?"
        return self


def identify(raw):
    """復号前の先頭で形式を選ぶ。対応版かどうかは各パーサーで検査する。"""
    if isinstance(raw, (bytes, bytearray)):
        if raw.startswith(b"JAHISTC"):
            return "techo"
        if re.match(rb"JAHIS[0-9]", raw):
            return "rx"
    return None


@dataclass(frozen=True)
class Part:
    """QR の連結情報つきの 1 個。index は 0 始まり。単独のシンボルだけ parity がない。"""
    raw: bytes = field(repr=False)
    index: int = 0
    total: int = 1
    parity: int | None = None
    photo: int | None = field(default=None, compare=False)


def piece(raw, append):
    """読み取り器の 1 個を、組み立てる片にする。どちらでもなければ None（手帳の 1 個はそのまま手帳の側で読む）。

    構造的連接の片は、形式に関わらず片にする（連接の一部だけを 1 つのデータとして読まない）。1 枚目は手帳か処方箋の
    印で始まるものだけ。連接情報が不明なら、終端を必ず検査できる処方箋だけを単独で読む。"""
    if not isinstance(raw, (bytes, bytearray)):
        return None
    kind = identify(raw)
    if kind == "techo" and append == "unknown":
        raise JahisError("split", rule="append_unknown")
    linked = (isinstance(append, tuple) and len(append) == 3 and all(type(value) is int for value in append)
              and append[1] > 1)
    if linked:
        return Part(bytes(raw), *append) if append[0] > 0 or kind else None
    return Part(bytes(raw)) if kind == "rx" else None


def collect(parts):
    """撮りためた片を組ごとに分ける。{``documents``: [そろった組の片の並び], ``missing``: {組: 足りない数}}。

    1 個だけの組はそれだけでそろう。連接の組は全体の枚数とパリティで分け、1 枚目を撮るまでは足りない数に数えない
    （同じ紙のほかの QR で読み取りを止めない）。つなぎ方の検査は ``assemble`` が行う。"""
    documents, groups = [], {}
    for part in parts:
        if part.total == 1:
            if all(document != [part] for document in documents):
                documents.append([part])
            continue
        groups.setdefault((part.total, part.parity), []).append(part)
    missing = {}
    for key, members in groups.items():
        indexes = {part.index for part in members}
        if 0 not in indexes:
            continue
        if len(indexes) < key[0]:
            missing[key] = key[0] - len(indexes)
        else:
            documents.append(members)
    return {"documents": documents, "missing": missing}


def assemble(parts):
    """1 組分のバイト列。構造的連接の順につなぎ、パリティを確かめる。連結情報の無い複数の断片は推測でつながない。"""
    group = None
    for part in parts:
        if isinstance(part, (bytes, bytearray)):
            part = Part(part)
        if not isinstance(part, Part) or not isinstance(part.raw, (bytes, bytearray)) or not part.raw:
            raise JahisError("split", rule="piece")
        if len(part.raw) > MAX_PART_BYTES:
            raise JahisError("too_large", rule="piece_size")
        total, index, parity = part.total, part.index, part.parity
        if (type(total) is not int or type(index) is not int or not 0 <= index < total <= 16
                or (total == 1 and parity is not None)
                or (total > 1 and (type(parity) is not int or not 0 <= parity <= 255))):
            raise JahisError("split", rule="append_values")
        if index and identify(part.raw):
            raise JahisError("split", rule="append_head")
        head = total, parity
        if group is None:
            group = {"head": head, "parts": {}}
        if not add_part(group, head, index, bytes(part.raw)):
            raise JahisError("split", rule="append_conflict")
    if group is None or len(group["parts"]) != total:
        raise JahisError("incomplete", rule="append_missing")
    raw = b"".join(group["parts"][i] for i in range(total))
    if total > 1 and reduce(xor, raw, 0) != parity:
        raise JahisError("split", rule="parity")
    return raw


def fields(rest, expected):
    values = rest.split(",")
    if len(values) != expected:
        raise JahisError("malformed", rule="column_count")
    return values


def add_part(group, head, seq, payload):
    """同じ片の再読取りは許し、異なる組や同一番号の異なる内容は拒む。"""
    return group["head"] == head and group["parts"].setdefault(seq, payload) == payload


def text_lines(raw, limit, *, eof_required=True):
    """CR LF で区切った行。手帳（24-104 表 3-1）は終端の EOF（1Ah）を省略でき、後ろの空行も許す。処方箋は
    CR LF と EOF で終わる決まりなので、``eof_required`` では空行を 1 つだけ落とす。"""
    if len(raw) > limit:
        raise JahisError("too_large", rule="size")
    data = bytes(raw)
    if eof_required and not data.endswith(b"\r\n\x1a"):
        raise JahisError("malformed", rule="eof")
    if data.endswith(b"\x1a"):
        data = data[:-1]
    try:
        # どちらの形式も文字は JIS X 0201 と JIS X 0208 の範囲。全角の記号を Windows と同じ字に読むため cp932 で
        # 読み、0208 に無い拡張（13 区の①・㈱、IBM 拡張、外字の領域）と割り当ての無いバイトは拒む。
        text = data.decode("cp932")
    except UnicodeDecodeError:
        raise JahisError("encoding", rule="decode") from None
    for char in set(text):
        if ord(char) < 0x80:
            continue
        encoded = char.encode("cp932")
        if len(encoded) == 1 and not 0xA1 <= encoded[0] <= 0xDF or len(encoded) == 2 and (
                encoded[0] == 0x87 or encoded[0] >= 0xED):
            raise JahisError("encoding", rule="jis_x_0208")
    lines = text.split("\r\n")
    if eof_required:
        lines.pop()
    else:
        while lines and lines[-1] == "":
            lines.pop()
    if not lines or len(lines) > MAX_LINES:
        raise JahisError("too_large" if lines else "malformed", rule="line_count")
    for line in lines:
        if not line or len(line.encode("cp932")) > MAX_LINE_BYTES:
            raise JahisError("malformed" if not line else "too_large", rule="empty_line" if not line else "line_size")
        if any(ord(c) < 0x20 or ord(c) == 0x7F for c in line):
            raise JahisError("malformed", rule="control_char")
    return lines


def date(value, *, partial=False):
    """西暦・和暦の年月日を検査し、年または年月しかないときは日付を補わない。"""
    era = _ERAS.get(value[:1])
    digits = value[1:] if era else value
    width = 2 if era else 4
    if not digits.isascii() or not digits.isdecimal() or len(digits) - width not in ((0, 2, 4) if partial else (4,)):
        raise JahisError("malformed", rule="date")
    year = int(digits[:width])
    if not year:
        raise JahisError("malformed", rule="date")
    if era:
        year += int(era[0][:4]) - 1
    suffix = digits[width:]
    try:
        day = datetime.date(year, int(suffix[:2] or 1), int(suffix[2:] or 1)).isoformat()
    except ValueError:
        raise JahisError("malformed", rule="date") from None
    end = 4 + len(suffix) // 2 * 3
    if era and not era[0][:end] <= day[:end] <= era[1][:end]:
        raise JahisError("malformed", rule="era")
    return day[:end]
