"""お薬手帳の CSV 形式（JAHIS 技術文書 24-104 Ver.2.6 の 3 章）を、DB・設定・時計なしで読む（#1429）。

二つの層に分ける。``records`` は行を番号と列に割るだけで、版の表に合わない実物でも件数を数えられる
（実機の確認用）。``read_part``・``assemble``・``parse`` は版ごとの列の数と値を表どおりに確かめ、合わない
データは推測で埋めずに拒む。住所・電話・性別などの使わない項目は ``parse`` の段階で捨てる。例外にも結果にも
読んだ本文は載せない（理由の符号と件数だけ）。
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import hashlib
import re

import pharmacy_jahis as jahis

_PREFIX = b"JAHISTC"
# QR 1 個の最大はバイトモードで 2953 バイト、漢字モードで 1817 字（Shift-JIS で 3634 バイト）。余裕を見て倍にする。
MAX_PART_BYTES = jahis.MAX_PART_BYTES
# 1 つのデータ固有 ID の片の数。表 3-32 は 999 まで許すが、撮って集める現実の上限で止める。
MAX_PARTS = 64
MAX_TEXT_BYTES = jahis.MAX_TEXT_BYTES
MAX_LINES = jahis.MAX_LINES
# 最も長いのは患者情報（表 3-10: 氏名 40＋住所 800＋緊急連絡先 800 ほか、計約 1.75KB）。
MAX_LINE_BYTES = jahis.MAX_LINE_BYTES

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
    "291": (2, 3, 3),     # 表 3-22 薬品注意
    "301": (7, 8, 8),     # 表 3-23 用法
    "311": (2, 3, 3),     # 表 3-24 用法補足
    "391": (2, 3, 3),     # 表 3-25 用法注意
    "401": (1, 2, 2),     # 表 3-26 服用注意
    "411": (None, 3, 3),  # 表 3-27 医療機関等提供情報
    "421": (None, 2, 2),  # 表 3-28 残薬確認（07 から）
    "501": (1, 2, 2),     # 表 3-29 備考
    "601": (None, 2, 2),  # 表 3-30 患者等記入
    "911": (None, 3, 3),  # 表 3-32 分割制御（Ver.2.0 から）
}
# 表 3-5 にあって、件数だけ通知するレコードと追加された版。版の表に無いものは未知として数える。
_IGNORED = {"2": "02", "291": "02", "391": "02", "401": "02", "501": "02",
            "3": "03", "4": "03", "411": "03", "601": "03", "701": "04", "421": "07", "31": "08"}
# 別表 4 の剤形コード。
FORMS = {"1": "内服", "2": "内滴", "3": "屯服", "4": "注射", "5": "外用", "6": "浸煎", "7": "湯", "9": "材料", "10": "その他"}
# 表 3-20 の薬品コード種別。
DRUG_CODE_TYPES = {"1": "none", "2": "receipt", "3": "mhlw", "4": "yj", "6": "hot"}
# 別表 2 の都道府県コード。
PREFECTURES = frozenset(f"{n:02d}" for n in range(1, 48))
# Ver.2.0 から「レコード作成者」があるものは末尾を確認する。薬品だけは一般名の前にある。
_CREATOR_AT = {"201": 6}
# 表 3-6・3-7 の順。最初の調剤情報より前のレコードと、調剤情報の中のレコード。同じ段は続けてよく、戻れない。
_HEAD_STAGE = {"1": 1, "2": 2, "3": 3, "31": 3, "4": 4}
_RP_STAGE = 4
_GROUP_STAGE = {"5": 0, "11": 1, "15": 2, "51": 3, "55": 4, "201": 4, "281": 4, "291": 4, "301": 4, "311": 4,
                "391": 4, "401": 5, "411": 6, "421": 7, "501": 8, "601": 9}
# 表 3-8 で 1 調剤情報に 1 レコードのもの。
_ONCE = frozenset({"5", "11", "15", "51"})
# 3.2.9 (2): 医薬品等を提供しない情報提供では記録できないレコード。
_DISPENSED_ONLY = frozenset({"51", "55", "201", "281", "291", "301", "311", "391", "401"})

# 表 3-20 用量: 整数 6 桁＋小数 5 桁。前後の 0 の省略は書式の決まりで、値は変わらないので受ける。
_DECIMAL = re.compile(r"[0-9]{1,6}(\.[0-9]{1,5})?")
_COUNT = re.compile(r"[1-9][0-9]{0,2}")
_SPACES = " \u3000"


class TechoError(jahis.JahisError):
    """読めない手帳のデータ。``reason``・``rule``・``record`` は ``JahisError`` と同じ（値を含めない）。"""


@dataclass(frozen=True)
class Part:
    """1 つのコードから読んだ 1 片。``lines`` は版と分割制御を除いたレコード行。"""
    version: str
    output_class: str
    lines: tuple
    split: tuple | None  # (データ固有 ID, 分割数, データ連番)
    digest: str
    photos: frozenset = field(default=frozenset(), compare=False)


@dataclass(frozen=True)
class Document:
    """組み立て終えた 1 件のデータ。``digest`` は版と区分と全レコードから作り、分け方の違いに左右されない。"""
    version: str
    output_class: str
    lines: tuple
    digest: str
    photos: frozenset = field(default=frozenset(), compare=False)


def is_techo(raw) -> bool:
    """先頭が版の印で始まるか。違うコードは中身を見ずに数えるだけにする。"""
    return isinstance(raw, (bytes, bytearray)) and bytes(raw[:len(_PREFIX)]) == _PREFIX


def _text_lines(raw, limit):
    """表 3-1・3-4 の行と文字。処方箋と同じ共通の読取りで、終端の EOF は QR などでは省略できる。"""
    try:
        return jahis.text_lines(raw, limit, eof_required=False)
    except jahis.JahisError as error:
        raise TechoError(error.reason, rule=error.rule, record=error.record) from None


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
        raise TechoError("malformed", rule="version_head")
    version, output_class = match[1], match[2]
    if version not in VERSIONS:
        raise TechoError("unsupported_version", rule="version")
    # 3.1・表 3-9: 出力区分は Ver.2.0 で足された。02 には無く、03 以降は必須。
    if (version == "02") != (output_class is None):
        raise TechoError("malformed", rule="output_class")
    return version, output_class or "1"


def _split_fields(line, version):
    number, _, rest = line.partition(",")
    columns = _COLUMNS.get(number)
    if columns is None or version < _IGNORED.get(number, "02"):
        return number, None
    expected = columns[0 if version == "02" else 2 if version == "08" else 1]
    fields = rest.split(",")
    if expected is None or len(fields) != expected:
        raise TechoError("malformed", rule="column_count")
    return number, fields


def read_part(raw, *, limit=MAX_PART_BYTES) -> Part:
    """1 つのコードのバイト列を、版と分割制御を確かめて 1 片にする。手帳の形式でなければ ``not_techo``。

    QR の構造的連接でつないだバイト列（``pharmacy_jahis.assemble``）は、``limit`` に全体の上限を渡して読む。

    戻り値は ``Part``。理由の符号は ``not_techo``・``encoding``・``malformed``・``split``・``too_large``・
    ``unsupported_version``。"""
    if not is_techo(raw):
        raise TechoError("not_techo", rule="prefix")
    lines = _text_lines(raw, limit)
    version, output_class = _version(lines[0])
    split = None
    body = list(lines[1:])
    for index, line in enumerate(body):
        if line.partition(",")[0] == "911":
            # 3.2.9 (3): 分割したデータのすべてに 1 つ、最後のレコードとして付く。
            if index != len(body) - 1 or version == "02":
                raise TechoError("split", rule="split_position", record="911")
            _, fields = _split_fields(line, version)
            data_id, total, seq = (field.strip(_SPACES) for field in fields)
            if (not re.fullmatch(r"[0-9]{14}", data_id) or not _COUNT.fullmatch(total)
                    or not _COUNT.fullmatch(seq) or int(total) < 2 or int(seq) > int(total)):
                raise TechoError("split", rule="split_values", record="911")
            if int(total) > MAX_PARTS:
                raise TechoError("too_large", rule="split_count", record="911")
            # 版と制御行だけでは、欠落した続きがそろったと判定できない。
            if not index:
                raise TechoError("split", rule="split_empty", record="911")
            split = (data_id, int(total), int(seq))
            body.pop()
    digest = hashlib.sha256(bytes(raw)).hexdigest()
    return Part(version, output_class, tuple(body), split, digest)


def _too_large(version, output_class, lines):
    # 911 を外し、版の行を一度だけ含めて QR と同じ符号化で数える。
    head = f"JAHISTC{version}" + (f",{output_class}" if version != "02" else "")
    return (len(lines) + 1 > MAX_LINES
            or len(head) + 2 + sum(len(line.encode("cp932")) + 2 for line in lines) > MAX_TEXT_BYTES)


def _document(version, output_class, lines, photos):
    # 旧キーの計算は分け方によらず従来どおり UTF-8 で行う。
    canonical = "\r\n".join((version, output_class, *lines)).encode("utf-8")
    return Document(version, output_class, tuple(lines), hashlib.sha256(canonical).hexdigest(), frozenset(photos))


def assemble(parts) -> dict:
    """片をデータ固有 ID ごとに連番順に組む（3.2.9 (3)）。

    同じ片を撮り直しても数えない。同じ連番で中身が違う・分割数や版が食い違う組は ``rejected`` に数え、
    そろっていない組は足りない数を ``missing`` に返す。分けていない片はそのまま 1 件になる。
    ``rejected_ids`` は食い違った組のデータ固有 ID。上限超過は 911 の組数を rejected_too_large、
    分けていない片を rejected_digests に返す。"""
    documents, groups, rejected, too_large = {}, {}, set(), []
    for part in parts:
        if part.split is None:
            if _too_large(part.version, part.output_class, part.lines):
                too_large.append(part.digest)
                continue
            document = _document(part.version, part.output_class, part.lines, part.photos)
            documents.setdefault(document.digest, document)
            continue
        data_id, total, seq = part.split
        group = groups.setdefault(data_id, {"head": (part.version, part.output_class, total), "parts": {}, "photos": set()})
        group["photos"].update(part.photos)
        # 同じ片の撮り直しは数えず、同じ連番で中身が違う・分割数や版が食い違う組は使わない（処方箋と同じ判定）。
        if not jahis.add_part(group, (part.version, part.output_class, total), seq, part.lines):
            rejected.add(data_id)
    missing, oversized = {}, 0
    for data_id, group in groups.items():
        if data_id in rejected:
            continue
        version, output_class, total = group["head"]
        # 3.2.9 (3) ②: どの片も先頭に版の行を持つ。続き待ちでも、既に上限を超えた組は拒む。
        lines = [line for seq in sorted(group["parts"]) for line in group["parts"][seq]]
        if _too_large(version, output_class, lines):
            oversized += 1
        elif len(group["parts"]) < total:
            missing[data_id] = total - len(group["parts"])
        else:
            document = _document(version, output_class, lines, group["photos"])
            documents.setdefault(document.digest, document)
    return {"documents": list(documents.values()), "missing": missing, "rejected": len(rejected) + len(too_large) + oversized,
            "rejected_ids": sorted(rejected), "rejected_digests": too_large, "rejected_too_large": oversized}


def _date(value):
    """表 3-15 ほか: 西暦 8 桁 YYYYMMDD か、和暦 7 桁 GYYMMDD（別表 1）。処方箋と同じ共通の暦の検査で、
    その元号の始まりから終わりまでの日だけを受ける（令和元年 1 月 1 日のように、その元号に無い日は拒む）。"""
    try:
        return jahis.date(value)
    except jahis.JahisError as error:
        raise TechoError(error.reason, rule=error.rule) from None


def _code(value):
    # X 型（英数字・ピリオド・ハイフン）の値。前後の空白は表 3-4 で出さない決まりなので落とすだけにする。
    value = value.strip(_SPACES)
    if value and not re.fullmatch(r"[0-9A-Za-z.\-]+", value):
        raise TechoError("malformed", rule="code_chars")
    return value


def _value(value, pattern, *, required, size=None):
    """X 型・9 型の 1 項目。表の桁を超える・形が違う・必須なのに空なら拒む。空なら None。"""
    value = _code(value)
    if not value:
        if required:
            raise TechoError("malformed", rule="required")
        return None
    if (size is not None and len(value) > size) or not re.fullmatch(pattern, value):
        raise TechoError("malformed", rule="value_format")
    return value


def _text(value, size, *, required):
    """N 型の 1 項目。表のバイト数（Shift-JIS）を超える・必須なのに空なら拒む。"""
    value = value.strip(_SPACES)
    if (required and not value) or len(value.encode("cp932")) > size:
        raise TechoError("malformed", rule="text")
    return value


def _institution(fields, tables, *, required):
    # 表 3-16・3-18: 名称・都道府県（別表 2）・点数表（別表 3）・医療機関等コード（7 桁固定。遡及指定申請中は省略可）。
    prefecture = _value(fields[1], r"[0-9]{2}", required=required)
    table = _value(fields[2], r"[0-9]", required=required)
    if (prefecture is not None and prefecture not in PREFECTURES) or (table is not None and table not in tables):
        raise TechoError("malformed", rule="institution_code")
    return {"name": _text(fields[0], 120, required=True), "prefecture": prefecture, "table": table,
            "code": _value(fields[3], r"[0-9]{7}", required=False)}


def _patient(fields, version):
    # 表 3-10 と改定履歴: 氏名は必須、性別・生年月日は Ver.2.0（03）から必須。住所・電話・性別などは捨てる。
    _value(fields[1], r"[12]", required=version != "02")
    birth = _code(fields[2])
    if not birth and version != "02":
        raise TechoError("malformed", rule="required")
    return {"name": _text(fields[0], 40, required=True), "birth_date": _date(birth) if birth else None,
            "kana": _text(fields[9], 40, required=False) if version != "02" else ""}


def _drug(fields, version, *, required):
    # 表 3-20: RP 番号・薬品名称・用量・単位名・薬品コード種別・薬品コード（・作成者・一般名・種別・コード）。
    code_type = _value(fields[4], r"[0-9]", required=required) or "1"
    if code_type not in DRUG_CODE_TYPES:
        raise TechoError("malformed", rule="drug_code_type")
    code = _value(fields[5], r"[0-9A-Za-z.\-]+", required=required and code_type != "1", size=13)
    if version == "08":
        generic_name = _text(fields[7], 120, required=False)
        generic_code_type = _value(fields[8], r"[12]", required=False)
        generic_code = _value(fields[9], r"[0-9A-Za-z.\-]+", required=False, size=12)
        if ((generic_code_type == "1" or generic_code_type is None) and generic_code
                or generic_code_type == "2" and not generic_code):
            raise TechoError("malformed", rule="generic_code")
    return {"name": _text(fields[1], 120, required=True),
            **({"generic_name": generic_name} if version == "08" and generic_name else {}),
            "amount": _value(fields[2], _DECIMAL.pattern, required=required, size=12),
            "unit": _text(fields[3], 12, required=required), "code_type": DRUG_CODE_TYPES[code_type],
            # 種別「コードなし」に値が入った例が付録 1 にある。種別に従い、値は使わない。
            "code": code if code_type != "1" else None, "supplements": []}


def _usage(fields, *, output_class, named):
    # 表 3-23: RP 番号・用法名称・調剤数量・調剤単位・剤形コード・用法コード種別・用法コード。
    required = output_class == "1"
    form = _value(fields[4], r"[0-9]{1,2}", required=required)
    if form is not None and form not in FORMS:
        raise TechoError("malformed", rule="usage_form")
    quantity = _value(fields[2], _COUNT.pattern, required=required)
    # 種別1はコードを省略する。種別2（JAMI）は医療機関等からの出力で必須。3以降は将来用。
    code_type = _value(fields[5], r"[12]", required=required)
    code = _value(fields[6], r"[0-9A-Za-z.\-]+", required=required and code_type == "2", size=16)
    if code_type == "1" and code:
        raise TechoError("malformed", rule="usage_code")
    name_required = output_class == "2" or (named and form not in ("9", "10"))
    return {"name": _text(fields[1], 100, required=name_required),
            "quantity": int(quantity) if quantity else None, "unit": _text(fields[3], 100, required=required),
            "form": form, "code_type": code_type, "code": code, "supplements": []}


def _rp_number(text):
    number = _code(text)
    if not _COUNT.fullmatch(number):
        raise TechoError("malformed", rule="rp_number")
    return int(number)


def _section(prescriber=None, department=None):
    """医師の区切り。医師の記載がない形式では調剤情報の分を一つにまとめる。"""
    return {"prescriber": prescriber, "department": department, "rps": [],
            "professional": True, "omitted": Counter()}


def _supplement(target, fields, creator, section, number):
    """転記するのは医療関係者が記載した補足だけ。作成者欄のない旧版も件数だけを残す。"""
    supplement = number in ("281", "311")
    text = _text(fields[1], 100 if supplement else 400, required=True)
    if supplement and creator == "1":
        target["supplements"].append(text)
    else:
        section["omitted"][number] += 1


def _notice(number, fields):
    """調剤情報の注意・提供情報・患者等記入は構造だけ確かめる（表 3-26〜30）。"""
    _text(fields[0], 400, required=True)
    if number == "411":
        _value(fields[1], r"30|31|99", required=True)
    elif number == "601":
        entered = _code(fields[1])
        if entered:
            _date(entered)


def _close(group, output_class):
    """調剤情報 1 つの終わりで、表 3-8 の必須と 3.2.9 (2) の情報提供だけの例外を確かめる。"""
    if group is None:
        return
    seen, provided = group["seen"], group["last_rp"] > 0
    section = group["sections"][-1]
    if output_class == "1" and "11" not in seen:
        raise TechoError("malformed", rule="pharmacy_required")
    if not provided:
        # 医薬品等を提供しない情報提供では、処方－医療機関から服用注意までは記録できない。
        if seen & _DISPENSED_ONLY:
            raise TechoError("malformed", rule="provision_only")
        if output_class == "1" and not seen & {"411", "421"}:
            raise TechoError("malformed", rule="information_content_required")
        return
    if section["prescriber"] is not None and not section["rps"]:
        raise TechoError("malformed", rule="prescriber_without_rp")  # 薬の無い医師の区切り
    if output_class == "1":
        if group["open"] is not None:
            raise TechoError("malformed", rule="usage_missing")  # 用法の無い RP
        # 表 3-8 ※1: 薬局で調剤したデータには処方－医療機関が要る。
        if (group["pharmacy"] or {}).get("table") == "4" and "51" not in seen:
            raise TechoError("malformed", rule="prescribing_institution_required")


def parse(document: Document) -> dict:
    """組み立て済みのデータを、調剤情報（レコード 5 から）ごと、処方した医師（レコード 55）の区切りごとに分ける。

    レコードの順（表 3-6・3-7）、1 調剤情報に 1 つのレコード（表 3-8）、RP 番号は 1 調剤情報の中で 1 から順に
    付く（3.2.9 (1)）こと、各項目の型・桁・必須（表 3-10・3-15〜3-30、別表 1〜4）を確かめ、合わなければ拒む。
    必須は出力区分ごとの欄に従う。使わない既知のレコードは ``skipped``、版の表に無い
    番号は ``unknown`` に数える。採用する行の作成者を処方ごとに ``creator_verified`` にまとめる。
    取り込まない補足・注意は ``omitted`` に種類と件数だけを残す。処方のない調剤の残薬確認は
    ``information_only`` に分け、件数と出所の照合に必要な項目だけを残す。
    読めなければ、合わなかったレコードの番号を例外の ``record`` に付ける（値は付けない）。"""
    where = {"record": None}
    try:
        return _parse(document, where)
    except jahis.JahisError as error:
        raise error.at(where["record"]) from None


def _parse(document, where):
    """``parse`` の本体。``where`` に読んでいるレコードの番号を置く。"""
    version, output_class = document.version, document.output_class
    required = output_class == "1"
    creators = version != "02"
    patient, dispensings, omitted, unknown = None, [], Counter(), 0
    head_stage, group, finished = 0, None, False
    for line in document.lines:
        where["record"] = line.partition(",")[0]
        number, fields = _split_fields(line, version)
        if not re.fullmatch(r"[1-9][0-9]{0,2}", number) or number == "911":
            raise TechoError("malformed", rule="record_number")  # 壊れたレコード番号、本文の途中の分割制御
        since = _IGNORED.get(number)
        if fields is None and (since is None or version < since):
            unknown += 1  # この版の表に無い番号。場所を問わず数えるだけにする
            continue
        creator = None
        if fields is not None and creators and number not in ("1", "601"):
            creator = _value(fields[_CREATOR_AT.get(number, -1)], r"[1289]", required=True)
        if number in _HEAD_STAGE:
            # 患者基本情報・一般用医薬品・手帳メモは、最初の調剤情報より前に、この順で来る。
            stage = _HEAD_STAGE[number]
            if group is not None or finished or stage < head_stage or (number == "1" and patient is not None):
                raise TechoError("malformed", rule="head_order")
            head_stage = stage
            if number == "1":
                patient = _patient(fields, version)
            else:
                omitted[number] += 1
            continue
        if number == "701":
            # かかりつけ薬剤師は、すべての調剤情報の後に来る。
            _close(group, output_class)
            group, finished = None, True
            omitted[number] += 1
            continue
        if finished:
            raise TechoError("malformed", rule="after_last_dispensing")
        if number == "5":
            _close(group, output_class)
            group = {"dispensed_on": _date(_value(fields[0], r"[0-9A-Z]+", required=True)), "pharmacy": None,
                     "institution": None, "sections": [_section()], "professional": creator == "1", "omitted": Counter(),
                     "seen": {"5"}, "stage": 0, "last_rp": 0, "open": None, "rp": None, "has_doctor": False,
                     "drug_note": 0, "usage_note": 0}
            dispensings.append(group)
            continue
        if group is None:
            raise TechoError("malformed", rule="before_dispensing_date")  # 調剤等年月日より前に来た調剤のレコード
        stage = _GROUP_STAGE[number]
        if stage < group["stage"] or (number in _ONCE and number in group["seen"]):
            raise TechoError("malformed", rule="record_order")  # 表 3-6・3-7 の順、表 3-8 の 1 調剤情報に 1 レコード
        if stage > _RP_STAGE and group["open"] is not None and required:
            raise TechoError("malformed", rule="usage_missing")  # 用法の無いまま RP が終わった
        group["stage"] = stage
        group["seen"].add(number)
        # 5・11・51 は同じ調剤情報の全処方に共通。15 は調剤した担当者で、処方医には使わない。
        if number in ("11", "51") and creator != "1":
            group["professional"] = False
        if number in ("51", "55") and (group["pharmacy"] or {}).get("table") in ("1", "3"):
            raise TechoError("malformed", rule="prescribing_record_prohibited")
        if number == "11":
            group["pharmacy"] = _institution(fields, ("1", "3", "4"), required=required)
        elif number == "51":
            group["institution"] = _institution(fields, ("1", "3"), required=required)
        elif number == "15":
            _text(fields[0], 40, required=True)  # 調剤した薬剤師の氏名・連絡先は使わない
        elif number == "55":
            group["has_doctor"] = True
            section = group["sections"][-1]
            if group["open"] is not None and required:
                raise TechoError("malformed", rule="usage_missing")
            if section["prescriber"] is None and section["rps"]:
                # 3.2.6 パターン 1 では全部の RP が医師の後ろに来る。医師より前の RP は帰属できない。
                raise TechoError("malformed", rule="rp_before_prescriber")
            if section["prescriber"] is not None and not section["rps"]:
                raise TechoError("malformed", rule="prescriber_without_rp")
            entry = _section(_text(fields[0], 40, required=True), _text(fields[1], 80, required=False))
            entry["professional"] = creator == "1"
            if section["prescriber"] is None:
                group["sections"][-1] = entry
            else:
                group["sections"].append(entry)
            group["rp"] = None
        elif stage == _RP_STAGE:
            rp_no = _rp_number(fields[0])
            rp = group["rp"]
            section = group["sections"][-1]
            # この処方の途中で一つでも出所が変われば、当該処方全体を採用しない。
            if number in ("201", "301") and creator != "1":
                section["professional"] = False
            if number == "201":
                if rp is None or rp["rp_no"] != rp_no:
                    if (group["open"] is not None and required) or rp_no != group["last_rp"] + 1:
                        raise TechoError("malformed", rule="rp_sequence")  # 前の RP に用法が無い、RP 番号が 1 から順でない
                    rp = {"rp_no": rp_no, "drugs": [], "usage": None}
                    group["rp"] = group["open"] = rp
                    group["last_rp"] = rp_no
                    section["rps"].append(rp)
                elif rp["usage"] is not None:
                    raise TechoError("malformed", rule="drug_after_usage")  # 用法の後ろに同じ RP の薬
                rp["drugs"].append(_drug(fields, version, required=required))
                group["drug_note"] = 0
            elif rp is None or rp["rp_no"] != rp_no:
                raise TechoError("malformed", rule="rp_reference")  # 対応する薬品の後ろに無い補足・注意・用法
            elif number in ("281", "291"):
                if rp["usage"] is not None:
                    raise TechoError("malformed", rule="supplement_after_usage")
                if number == "281":
                    if group["drug_note"] == 2:
                        raise TechoError("malformed", rule="record_order")
                    group["drug_note"] = 1
                else:
                    group["drug_note"] = 2
                _supplement(rp["drugs"][-1], fields, creator, section, number)
            elif number == "301":
                if rp["usage"] is not None:
                    raise TechoError("malformed", rule="usage_once")  # 表 3-8: 1 RP に 1 レコード
                named = required and (group["pharmacy"] or {}).get("table") == "4"
                rp["usage"] = _usage(fields, output_class=output_class, named=named)
                group["open"] = None
                group["usage_note"] = 0
            else:  # 311・391
                if rp["usage"] is None:
                    raise TechoError("malformed", rule="usage_supplement_before_usage")
                if number == "311":
                    if group["usage_note"] == 2:
                        raise TechoError("malformed", rule="record_order")
                    group["usage_note"] = 1
                else:
                    group["usage_note"] = 2
                _supplement(rp["usage"], fields, creator, section, number)
                if number == "311":
                    # 転記できない作成者の文も、この RP に用法補足があった事実だけは区別する。
                    rp["has_usage_supplement"] = True
        else:
            _notice(number, fields)
            group["omitted"][number] += 1  # 服用注意・医療機関等提供情報・残薬確認・備考・患者等記入
    where["record"] = None  # ここからは最後の調剤情報と全体の決まり
    _close(group, output_class)
    if output_class == "1" and not dispensings:
        raise TechoError("malformed", rule="dispensing_required")
    if output_class == "2" and patient is None:
        raise TechoError("malformed", rule="patient_required")  # 表 3-8: 患者等から渡すデータでは患者情報が必須
    prescriptions, information_only, skipped = [], [], omitted.total()
    for dispensing_no, dispensing in enumerate(dispensings, 1):
        skipped += dispensing["omitted"].total()
        if not dispensing["last_rp"] and (count := dispensing["omitted"]["421"]):
            pharmacy = dispensing["pharmacy"]
            information_only.append({"dispensing_no": dispensing_no, "omitted": {"421": count},
                                     "creator_verified": dispensing["professional"],
                                     "pharmacy": {k: pharmacy[k] for k in ("prefecture", "table", "code")} if pharmacy else None})
        for part in dispensing["sections"]:
            skipped += part["omitted"].total()
            if not part["rps"]:
                continue
            if dispensing["has_doctor"] and part["prescriber"] is None:
                raise TechoError("malformed", rule="prescriber_required")  # 表 3-8 ※3: パターン 1 では全部の処方に医師が要る
            professional = dispensing["professional"] and part["professional"]
            prescriptions.append({"dispensing_no": dispensing_no, "creator_verified": professional if creators else None,
                                  "omitted": dict(omitted + dispensing["omitted"] + part["omitted"]),
                                  "dispensed_on": dispensing["dispensed_on"], "pharmacy": dispensing["pharmacy"],
                                  "institution": dispensing["institution"], "prescriber": part["prescriber"],
                                  "department": part["department"], "rps": part["rps"]})
    return {"version": version, "output_class": output_class, "patient": patient,
            **({"information_only": information_only} if information_only else {}),
            "prescriptions": prescriptions, "dispensing_count": len(dispensings),
            "skipped": skipped, "unknown": unknown, "digest": document.digest}
