"""お薬手帳の CSV 形式（JAHIS 技術文書 24-104 Ver.2.6 の 3 章）を、DB・設定・時計なしで読む（#1429）。

二つの層に分ける。``records`` は行を番号と列に割るだけで、版の表に合わない実物でも件数を数えられる
（実機の確認用）。``read_part``・``assemble``・``parse`` は版ごとの列の数と値を表どおりに確かめ、合わない
データは推測で埋めずに拒む。住所・電話・性別などの使わない項目は ``parse`` の段階で捨てる。例外にも結果にも
読んだ本文は載せない（理由の符号と件数だけ）。
"""
from __future__ import annotations

from dataclasses import dataclass
import datetime
import hashlib
import re

# 表 3-1: 区切りは CR LF。ファイル終端の EOF（1Ah）は QR などでは省略できる。
_EOF = b"\x1a"
_PREFIX = b"JAHISTC"
# QR 1 個の最大はバイトモードで 2953 バイト、漢字モードで 1817 字（Shift-JIS で 3634 バイト）。余裕を見て倍にする。
MAX_PART_BYTES = 8192
# 1 つのデータ固有 ID の片の数。表 3-32 は 999 まで許すが、撮って集める現実の上限で止める。
MAX_PARTS = 64
MAX_TEXT_BYTES = 131072
MAX_LINES = 2000
# 最も長いのは患者情報（表 3-10: 氏名 40＋住所 800＋緊急連絡先 800 ほか、計約 1.75KB）。
MAX_LINE_BYTES = 2048

# 3.1 と改定履歴: 02=Ver.1.1、03=Ver.2.0、04〜07=Ver.2.1〜2.4、08=Ver.2.5・2.6。
# 01（Ver.1.0）は手元に表が無いので受けない。
VERSIONS = ("02", "03", "04", "05", "06", "07", "08")
# 使うレコードの列の数（レコード番号を除く）。02 は Ver.1.1 の表と付録の例を数えた値。
# 03〜07 は改定履歴から導いた: Ver.2.0 で全レコードに「レコード作成者」、患者情報に「患者氏名カナ」を追加。
# 08 は Ver.2.5 で薬品レコードに「一般名」「一般名コード種別」「一般名コード」を追加（表 3-20）。
_COLUMNS = {
    "1": (9, 10, 10),     # 表 3-10 患者情報
    "5": (1, 2, 2),       # 表 3-15 調剤等年月日
    "11": (7, 8, 8),      # 表 3-16 調剤－医療機関等
    "15": (2, 3, 3),      # 表 3-17 調剤－医師・薬剤師
    "51": (4, 5, 5),      # 表 3-18 処方－医療機関
    "55": (2, 3, 3),      # 表 3-19 処方－医師
    "201": (6, 7, 10),    # 表 3-20 薬品
    "281": (2, 3, 3),     # 表 3-21 薬品補足
    "301": (7, 8, 8),     # 表 3-23 用法
    "311": (2, 3, 3),     # 表 3-24 用法補足
    "911": (None, 3, 3),  # 表 3-32 分割制御（Ver.2.0 から）
}
# 表 3-5 にあって、ここでは使わないレコード。読み飛ばして件数だけ数える（02 に無いものは未知として数える）。
_IGNORED = {"2": "02", "291": "02", "391": "02", "401": "02", "501": "02",
            "3": "03", "4": "03", "411": "03", "601": "03", "701": "04", "421": "07", "31": "08"}
# 別表 4 の剤形コード。
FORMS = {"1": "内服", "2": "内滴", "3": "屯服", "4": "注射", "5": "外用", "6": "浸煎", "7": "湯", "9": "材料", "10": "その他"}
# 表 3-20 の薬品コード種別。
DRUG_CODE_TYPES = {"1": "none", "2": "receipt", "3": "mhlw", "4": "yj", "6": "hot"}
# 別表 1 の年号区分コード。元年の西暦。
_ERAS = {"M": 1868, "T": 1912, "S": 1926, "H": 1989, "R": 2019}

# 表 3-20 用量: 整数 6 桁＋小数 5 桁。前後の 0 の省略は書式の決まりで、値は変わらないので受ける。
_DECIMAL = re.compile(r"[0-9]{1,6}(\.[0-9]{1,5})?")
_COUNT = re.compile(r"[1-9][0-9]{0,2}")
_SPACES = " \u3000"


class TechoError(Exception):
    """読めないデータ。``reason`` は固定の符号だけで、入力の一部を含めない。"""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Part:
    """1 つのコードから読んだ 1 片。``lines`` は版と分割制御を除いたレコード行。"""
    version: str
    output_class: str
    lines: tuple
    split: tuple | None  # (データ固有 ID, 分割数, データ連番)
    digest: str


@dataclass(frozen=True)
class Document:
    """組み立て終えた 1 件のデータ。``digest`` は版と区分と全レコードから作り、分け方の違いに左右されない。"""
    version: str
    output_class: str
    lines: tuple
    digest: str


def is_techo(raw) -> bool:
    """先頭が版の印で始まるか。違うコードは中身を見ずに数えるだけにする。"""
    return isinstance(raw, (bytes, bytearray)) and bytes(raw[:len(_PREFIX)]) == _PREFIX


def _text_lines(raw, limit):
    if len(raw) > limit:
        raise TechoError("too_large")
    data = bytes(raw)
    if data.endswith(_EOF):
        data = data[:-1]
    try:
        # レセプト電算の文字（JIS X 0201・0208）に、Windows の拡張（①・㈱など）を加えた範囲で読む。
        text = data.decode("cp932")
    except UnicodeDecodeError:
        raise TechoError("encoding") from None
    lines = text.split("\r\n")
    while lines and lines[-1] == "":
        lines.pop()
    if not lines or len(lines) > MAX_LINES:
        raise TechoError("too_large" if lines else "malformed")
    for line in lines:
        if not line or len(line.encode("cp932")) > MAX_LINE_BYTES:
            raise TechoError("malformed" if not line else "too_large")
        if any(ord(c) < 0x20 or ord(c) == 0x7F for c in line):
            raise TechoError("malformed")
    return lines


def records(raw) -> tuple[str, list[tuple[str, int]]]:
    """確認用の緩い層: 版の行と、各行の（レコード番号, 列の数）。中身の文字は返さない。"""
    lines = _text_lines(raw, MAX_TEXT_BYTES)
    shape = []
    for line in lines[1:]:
        number, comma, rest = line.partition(",")
        shape.append((number if number.isdigit() and len(number) <= 3 else "?", rest.count(",") + 1 if comma else 0))
    head = lines[0]
    return (head if re.fullmatch(r"JAHISTC[0-9]{2}(,[12])?", head) else "?"), shape


def summary(raw) -> dict:
    """確認用の道具が出す形だけを数える。氏名・薬の名前・コードの値・医療機関名は返さない。"""
    head, shape = records(raw)
    counts, columns, drug_types, usage_types = {}, {}, {}, {}
    split = None
    for (number, width), line in zip(shape, _text_lines(raw, MAX_TEXT_BYTES)[1:]):
        counts[number] = counts.get(number, 0) + 1
        columns.setdefault(number, set()).add(width)
        rest = line.partition(",")[2].split(",")
        # 表 3-20 の薬品コード種別は RP 番号から 5 列目、表 3-23 の用法コード種別は 6 列目。
        for record, position, tally in (("201", 4, drug_types), ("301", 5, usage_types)):
            if number == record:
                value = rest[position] if len(rest) > position and re.fullmatch(r"[0-9]", rest[position]) else "?"
                tally[value] = tally.get(value, 0) + 1
        if number == "911" and len(rest) == 3 and all(_COUNT.fullmatch(value) for value in rest[1:]):
            split = (int(rest[1]), int(rest[2]))
    return {"head": head, "bytes": len(raw), "counts": counts,
            "columns": {number: sorted(widths) for number, widths in columns.items()},
            "drug_code_types": drug_types, "usage_code_types": usage_types, "patient": "1" in counts,
            "split": split}


def _version(head):
    match = re.fullmatch(r"JAHISTC([0-9]{2})(?:,([12]))?", head)
    if not match:
        raise TechoError("malformed")
    version, output_class = match[1], match[2]
    if version not in VERSIONS:
        raise TechoError("unsupported_version")
    # 3.1・表 3-9: 出力区分は Ver.2.0 で足された。02 には無く、03 以降は必須。
    if (version == "02") != (output_class is None):
        raise TechoError("malformed")
    return version, output_class or "1"


def _split_fields(line, version):
    number, _, rest = line.partition(",")
    columns = _COLUMNS.get(number)
    if columns is None:
        return number, None
    expected = columns[0 if version == "02" else 2 if version == "08" else 1]
    fields = rest.split(",")
    if expected is None or len(fields) != expected:
        raise TechoError("malformed")
    return number, fields


def read_part(raw) -> Part:
    """1 つのコードのバイト列を、版と分割制御を確かめて 1 片にする。手帳の形式でなければ ``not_techo``。"""
    if not is_techo(raw):
        raise TechoError("not_techo")
    lines = _text_lines(raw, MAX_PART_BYTES)
    version, output_class = _version(lines[0])
    split = None
    body = list(lines[1:])
    for index, line in enumerate(body):
        if line.partition(",")[0] == "911":
            # 3.2.9 (3): 分割したデータのすべてに 1 つ、最後のレコードとして付く。
            if index != len(body) - 1 or version == "02":
                raise TechoError("split")
            _, fields = _split_fields(line, version)
            data_id, total, seq = (field.strip(_SPACES) for field in fields)
            if (not re.fullmatch(r"[0-9]{14}", data_id) or not _COUNT.fullmatch(total)
                    or not _COUNT.fullmatch(seq) or int(seq) > int(total)):
                raise TechoError("split")
            if int(total) > MAX_PARTS:
                raise TechoError("too_large")
            split = (data_id, int(total), int(seq))
            body.pop()
    digest = hashlib.sha256(bytes(raw)).hexdigest()
    return Part(version, output_class, tuple(body), split, digest)


def _document(version, output_class, lines):
    canonical = "\r\n".join((version, output_class, *lines)).encode("utf-8")
    if len(canonical) > MAX_TEXT_BYTES or len(lines) > MAX_LINES:
        raise TechoError("too_large")
    return Document(version, output_class, tuple(lines), hashlib.sha256(canonical).hexdigest())


def assemble(parts) -> dict:
    """片をデータ固有 ID ごとに連番順に組む（3.2.9 (3)）。

    同じ片を撮り直しても数えない。同じ連番で中身が違う・分割数や版が食い違う組は ``rejected`` に数え、
    そろっていない組は足りない数を ``missing`` に返す。分けていない片はそのまま 1 件になる。"""
    documents, groups, rejected = [], {}, set()
    for part in parts:
        if part.split is None:
            document = _document(part.version, part.output_class, part.lines)
            if all(doc.digest != document.digest for doc in documents):
                documents.append(document)
            continue
        data_id, total, seq = part.split
        group = groups.setdefault(data_id, {"head": (part.version, part.output_class, total), "parts": {}})
        held = group["parts"].get(seq)
        if group["head"] != (part.version, part.output_class, total) or (held and held.lines != part.lines):
            rejected.add(data_id)
        group["parts"].setdefault(seq, part)
    missing = {}
    for data_id, group in groups.items():
        if data_id in rejected:
            continue
        version, output_class, total = group["head"]
        if len(group["parts"]) < total:
            missing[data_id] = total - len(group["parts"])
            continue
        # 3.2.9 (3) ②: どの片も先頭に版の行を持つ。組んだ本文には 1 回だけ置く。
        lines = [line for seq in range(1, total + 1) for line in group["parts"][seq].lines]
        documents.append(_document(version, output_class, lines))
    return {"documents": documents, "missing": missing, "rejected": len(rejected)}


def _date(value):
    """表 3-15 ほか: 西暦 8 桁 YYYYMMDD か、和暦 7 桁 GYYMMDD（別表 1）。元号の終わりは確かめない。"""
    try:
        if re.fullmatch(r"[0-9]{8}", value):
            day = datetime.date(int(value[:4]), int(value[4:6]), int(value[6:]))
        elif re.fullmatch(r"[MTSHR][0-9]{6}", value) and int(value[1:3]) >= 1:
            day = datetime.date(_ERAS[value[0]] + int(value[1:3]) - 1, int(value[3:5]), int(value[5:]))
        else:
            raise TechoError("malformed")
    except ValueError:
        raise TechoError("malformed") from None
    return day.isoformat()


def _code(value):
    # X 型（英数字・ピリオド・ハイフン）の値。前後の空白は表 3-4 で出さない決まりなので落とすだけにする。
    value = value.strip(_SPACES)
    if value and not re.fullmatch(r"[0-9A-Za-z.\-]+", value):
        raise TechoError("malformed")
    return value


def _text(value):
    return value.strip(_SPACES)


def _optional(value, pattern):
    value = _code(value)
    if value and not re.fullmatch(pattern, value):
        raise TechoError("malformed")
    return value or None


def _institution(fields):
    # 表 3-16・3-18: 名称・都道府県（別表 2）・点数表（別表 3）・医療機関等コード（7 桁固定）。
    return {"name": _text(fields[0]), "prefecture": _optional(fields[1], r"[0-9]{2}"),
            "table": _optional(fields[2], r"[0-9]"), "code": _optional(fields[3], r"[0-9]{7}")}


def parse(document: Document) -> dict:
    """組み立て済みのデータを、調剤情報（レコード 5 から）ごと、処方した医師（レコード 55）の区切りごとに分ける。

    RP 番号は 1 つの調剤情報の中だけで結ぶ。薬品補足・用法補足は直前の薬品・用法に付ける。帰属のわからない
    レコードは拒む。使わない既知のレコードは ``skipped``、版の表に無い番号は ``unknown`` に数えるだけにする。"""
    version = document.version
    patient, dispensings, skipped, unknown = None, [], 0, 0
    current = section = rp = None
    for line in document.lines:
        number, fields = _split_fields(line, version)
        if fields is None:
            since = _IGNORED.get(number)
            if since is not None and version >= since:
                skipped += 1
            else:
                unknown += 1
            continue
        if number == "1":
            # 表 3-10: 1 データに 1 件。性別・住所・電話などは読まずに捨てる。
            if patient is not None or dispensings:
                raise TechoError("malformed")
            patient = {"name": _text(fields[0]), "birth_date": _date(_code(fields[2])) if _code(fields[2]) else None,
                       "kana": _text(fields[9]) if version != "02" else ""}
        elif number == "5":
            current = {"dispensed_on": _date(_code(fields[0])), "pharmacy": None, "institution": None,
                       "sections": [], "rps": set()}
            section = {"prescriber": None, "department": None, "rps": []}
            current["sections"].append(section)
            dispensings.append(current)
            rp = None
        elif current is None or number == "911":
            raise TechoError("malformed")  # 調剤等年月日より前に来た調剤のレコード、途中の分割制御
        elif number in ("11", "51"):
            key = "pharmacy" if number == "11" else "institution"
            if current[key] is not None:
                raise TechoError("malformed")  # 表 3-8: 1 調剤情報に 1 レコード
            current[key] = _institution(fields)
        elif number == "15":
            pass  # 調剤した薬剤師の氏名・連絡先は使わない
        elif number == "55":
            if section["prescriber"] is None and section["rps"]:
                # 3.2.6 パターン 1 では全部の RP が医師の後ろに来る。医師より前の RP は帰属できない。
                raise TechoError("malformed")
            section = {"prescriber": _text(fields[0]), "department": _text(fields[1]), "rps": []}
            if current["sections"][-1]["prescriber"] is None:
                current["sections"][-1] = section
            else:
                current["sections"].append(section)
            rp = None
        else:
            number_text = _code(fields[0])
            if not _COUNT.fullmatch(number_text):
                raise TechoError("malformed")
            rp_no = int(number_text)
            if number == "201":
                if rp is None or rp["rp_no"] != rp_no:
                    if rp_no in current["rps"]:
                        raise TechoError("malformed")  # 同じ RP の薬が離れて出た
                    current["rps"].add(rp_no)
                    rp = {"rp_no": rp_no, "drugs": [], "usage": None}
                    section["rps"].append(rp)
                elif rp["usage"] is not None:
                    raise TechoError("malformed")  # 用法の後ろに同じ RP の薬
                code_type = _code(fields[4])
                if code_type not in DRUG_CODE_TYPES:
                    raise TechoError("malformed")
                code = _code(fields[5])
                rp["drugs"].append({
                    "name": _text(fields[1]), "amount": _optional(fields[2], _DECIMAL.pattern),
                    "unit": _text(fields[3]), "code_type": DRUG_CODE_TYPES[code_type],
                    # 種別「コードなし」に値が入った例が付録 1 にある。種別に従い、値は使わない。
                    "code": code if code_type != "1" and code else None, "supplements": []})
            elif rp is None or rp["rp_no"] != rp_no:
                raise TechoError("malformed")  # 対応する薬品の後ろに無い補足・用法
            elif number == "281":
                if rp["usage"] is not None:
                    raise TechoError("malformed")
                rp["drugs"][-1]["supplements"].append(_text(fields[1]))
            elif number == "301":
                if rp["usage"] is not None:
                    raise TechoError("malformed")  # 表 3-8: 1 RP に 1 レコード
                # 表 3-23: RP 番号・用法名称・調剤数量・調剤単位・剤形コード・用法コード種別・用法コード。
                form = _optional(fields[4], r"[0-9]{1,2}")
                if form is not None and form not in FORMS:
                    raise TechoError("malformed")
                quantity = _optional(fields[2], _COUNT.pattern)
                rp["usage"] = {"name": _text(fields[1]), "quantity": int(quantity) if quantity else None,
                               "unit": _text(fields[3]), "form": form, "code_type": _optional(fields[5], r"[0-9]"),
                               "code": _code(fields[6]) or None, "supplements": []}
            else:  # 311
                if rp["usage"] is None:
                    raise TechoError("malformed")
                rp["usage"]["supplements"].append(_text(fields[1]))
    prescriptions = []
    for dispensing in dispensings:
        for part in dispensing["sections"]:
            if not part["rps"]:
                continue
            prescriptions.append({"dispensed_on": dispensing["dispensed_on"], "pharmacy": dispensing["pharmacy"],
                                  "institution": dispensing["institution"], "prescriber": part["prescriber"],
                                  "department": part["department"], "rps": part["rps"]})
    return {"version": version, "output_class": document.output_class, "patient": patient,
            "prescriptions": prescriptions, "dispensing_count": len(dispensings),
            "skipped": skipped, "unknown": unknown, "digest": document.digest}
