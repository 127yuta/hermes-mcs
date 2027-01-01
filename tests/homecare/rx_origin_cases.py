"""Q01 共通の完全合成原本。原本の生成と、入力・登録後に照合する正解は独立に記す。"""
from __future__ import annotations

from dataclasses import dataclass, replace
from functools import reduce
import hashlib
import json
from operator import xor
from pathlib import Path
from typing import NamedTuple

from techo_testkit import encode, example, oral_rp, split

ISSUED = "2026-12-17"
DISPENSED = "2026-12-18"
USAGE = "１日２回朝夕食後　服用"
PRIVATE = ("Q01ADDR", "Q01INSURE", "Q01POLICY", "Q01MEMBER", "98991237", "9876543", "8976224512346777", "Q01BOOK")
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


class Line(NamedTuple):
    drug_name: str
    drug_code: str
    amount: str
    days: int | None
    unit: str = "錠"
    rp_no: int = 1


class Counts(NamedTuple):
    """読み取れる処方数と、人が明示した操作による増分。読取・確認だけではすべて増分0。"""
    reads: int
    prescriptions: int
    dispensing_documents: int
    orders: int


@dataclass(frozen=True)
class Case:
    format: str
    version: str
    terminator: bytes
    # 物理コードを紙面順に並べる。写真の到着順は試験ごとに変える。
    symbols: tuple[tuple[bytes, tuple | None], ...]
    physical_count: int
    # 処方ごとに、各RPの薬品行数を原本の順で示す。
    shape: tuple[tuple[int, ...], ...]
    original: tuple[Line, ...]
    entered: tuple[Line, ...]
    counts: Counts
    patient: str | None = "match"
    issue: str | None = None


def repeated_lines():
    """同じ薬を別RPに含む正解。DOMと同じファイルを読み、原本の生成には使わない。"""
    expected = json.loads((FIXTURES / "rx_origin_lines.json").read_text(encoding="utf-8"))
    assert expected["synthetic"] is True
    return tuple(Line(row["drug_name"], row["drug_code"], row["dosage"]["amount"], row["days"],
                      row["dosage"]["unit"], row["rp_no"]) for row in expected["lines"])


def joined(raw):
    """2バイト文字の途中で切った構造的連接。各要素は読取器の (bytes, append)。"""
    cut = raw.index("合".encode("shift_jis")) + 1
    parity = reduce(xor, raw, 0)
    return ((raw[:cut], (0, 2, parity)), (raw[cut:], (1, 2, parity)))


def cases(raw):
    """紙は test_pharmacy_jahis_rx.raw、手帳は techo_testkit で生成。毎回独立した資料を返す。"""
    header = ["JAHIS11", "1,1,9100001,13,合成医療法人 合成病院", "2,,Q01ADDR", "4,1,,内科",
              "5,,,合成 医師", "11,,合成 花子,", "12,2", "13,3300101", "22,Q01INSURE",
              "23,Q01POLICY,Q01MEMBER,1,01", "27,98991237,9876543", "51,5081217"]
    redemption = ["82,1,8976224512346777"]
    oral = ["101,1,1,,14", "111,1,1,,１日２回朝夕食後　服用,2"]
    brand = ["201,1,1,1,2,690000011,合成先発錠５ｍｇ,2,1,錠"]
    head = example(date="R081218")[:7]
    head[1] = head[1].replace("合成県合成市一丁目", "Q01BOOK")
    generic = oral_rp(name="合成後発錠５ｍｇ", code="690000012", usage="１日２回朝夕食後　服用", days=10)
    paper_data = raw(header + redemption + oral + brand)
    book_rows = head + generic

    # 処方と調剤は別の資料。交付日は手帳の調剤日から決めない。
    first = (Line("合成先発錠５ｍｇ", "690000011", "2", 14),)
    second = (Line("合成後発錠５ｍｇ", "690000012", "2", 10),)
    one = Counts(1, 1, 0, 1)
    inspect = Counts(1, 0, 0, 0)
    stopped = Counts(0, 0, 0, 0)
    paper = Case("rx", "11", b"\r\n\x1a", ((paper_data, None),), 1, ((1,),), first, first, one)
    book = Case("techo", "08", b"\r\n", ((encode(book_rows), None),), 1, ((1,),), second, second, one)
    result = {"paper": paper, "book": book, "paper_joined": replace(paper, symbols=joined(paper_data), physical_count=2)}
    for key, cut, data_id in (("book_split", 3, "11000000000001"), ("book_resplit", 6, "11000000000002")):
        parts = split(book_rows, cut, data_id=data_id)
        result[key] = replace(book, symbols=tuple((part, None) for part in parts), physical_count=2)

    def rx(rows, **overrides):
        return replace(paper, symbols=((raw(rows), None),), **overrides)

    def tc(rows, **overrides):
        return replace(book, symbols=((encode(rows), None),), **overrides)

    # 52・64は旧投影に有無だけが残る。62の区分と201の小数文字列は旧投影にも残る。
    for key, expiry, residual, refill in (("legacy", "5081220", "1", "2"), ("expiry", "5081221", "1", "2"),
                                          ("refill", "5081220", "1", "3"), ("residual", "5081220", "2", "2")):
        result[key] = rx(header + [f"52,{expiry}", f"62,{residual}", f"64,{refill}"] + redemption + oral + brand,
                         counts=inspect)
    decimal_original = (Line("合成先発錠５ｍｇ", "690000011", "2.00", 14),)
    decimal_entered = (Line("合成先発錠５ｍｇ", "690000011", "2", 14),)
    result["decimal"] = rx(header + redemption + oral + ["201,1,1,1,2,690000011,合成先発錠５ｍｇ,2.00,1,錠"],
                           original=decimal_original, entered=decimal_entered, counts=inspect)

    # 同じ医療機関で別医師、同日でも受付が別の2件。医師の区切りと調剤情報の区切りを混同しない。
    two = Counts(2, 2, 0, 2)
    result["doctors"] = tc(book_rows + ["55,合成 第二医師,外科,1"] +
                           oral_rp(2, name="合成後発錠５ｍｇ", code="690000012", usage=USAGE, days=10),
                           shape=((1,), (1,)), original=second + (second[0]._replace(rp_no=2),),
                           entered=second * 2, counts=two)
    result["encounters"] = tc(book_rows + head[2:] + generic, shape=((1,), (1,)), original=second * 2,
                              entered=second * 2, counts=two)
    repeated = repeated_lines()
    result["repeated_paper"] = rx(header + oral + [
        "201,1,1,1,2,690000001,合成薬A錠５ｍｇ,2,1,錠", "201,1,2,1,2,690000002,合成薬B錠５ｍｇ,2,1,錠",
        "101,2,1,,7", "111,2,1,,１日１回朝食後　服用,1", "201,2,1,1,2,690000001,合成薬A錠５ｍｇ,1,1,錠"],
        shape=((2, 1),), original=repeated, entered=repeated)
    result["repeated_book"] = tc(head + [
        "201,1,合成薬A錠５ｍｇ,2,錠,2,690000001,1,,,", "201,1,合成薬B錠５ｍｇ,2,錠,2,690000002,1,,,",
        "301,1,１日２回朝夕食後　服用,14,日分,1,1,,1"] +
        oral_rp(2, name="合成薬A錠５ｍｇ", amount="1", usage="１日１回朝食後　服用", days=7),
        shape=((2, 1),), original=repeated, entered=repeated)

    # 221の内訳の構造化はR04。外用は1単位×3、分割は全14日分のうち今回7日分。
    unequal = (Line("合成先発錠５ｍｇ", "690000011", "3", 14),)
    result["unequal"] = rx(header + oral + ["201,1,1,1,2,690000011,合成先発錠５ｍｇ,3,1,錠", "221,1,1,1,2,,,,,,,,"],
                           original=unequal, entered=unequal, counts=inspect)
    result["topical"] = rx(header + ["101,1,3,,3", "111,1,1,,合成外用,", "201,1,1,1,2,690000013,合成軟膏,10,1,g"],
                           original=(Line("合成軟膏", "690000013", "10", None, "g"),),
                           entered=(Line("合成軟膏", "690000013", "30", None, "g"),), counts=inspect)
    result["divided"] = rx(header + ["63,2,1", oral[0], "102,1,7,14", oral[1]] + brand,
                           entered=(Line("合成先発錠５ｍｇ", "690000011", "2", 7),), counts=inspect)
    result["generic"] = rx(header + oral + ["201,1,1,1,7,,【般】合成成分錠,2,1,錠"],
                           original=(Line("【般】合成成分錠", "", "2", 14),),
                           entered=(Line("", "", "2", 14),), counts=inspect)
    strengths = (Line("合成後発錠５ｍｇ", "690000012", "1", 10), Line("合成後発錠１０ｍｇ", "690000014", "1", 10))
    result["strengths"] = tc(head + ["201,1,合成後発錠５ｍｇ,1,錠,2,690000012,1,,,",
                                     "201,1,合成後発錠１０ｍｇ,1,錠,2,690000014,1,,,", generic[1]],
                             shape=((2,),), original=strengths, entered=strengths, counts=inspect)
    result["no_patient"] = tc([head[0], *book_rows[2:]], patient="unknown", counts=inspect)
    result["no_information"] = tc(head[:2], patient=None, issue="5", shape=(), original=(), entered=(), counts=stopped)
    result["paper_missing"] = rx(header[:-1] + oral + brand, patient=None, issue="51", shape=(),
                                 original=(), entered=(), counts=stopped)
    result["book_missing"] = tc(book_rows[:-1], patient=None, issue="301", shape=(),
                                original=(), entered=(), counts=stopped)
    result["paper_mismatch"] = rx([r.replace("3300101", "3300102") for r in header] + oral + brand,
                                  patient="mismatch", entered=(), counts=stopped)
    result["book_mismatch"] = tc([r.replace("S300101", "S300102") for r in book_rows],
                                 patient="mismatch", entered=(), counts=stopped)
    return result


# 0047の正解はパーサーを通さずに算出。紙は旧許可項目のJSON（sort_keys、既定の空白とASCIIエスケープ）、
# 手帳は版、出力区分、911を除いた各行をCRLFで結んだUTF-8。キーを原本や共用JSONに入れない。
LEGACY_DIGESTS = {
    "paper": "07361289b36554719b17738259c3b5ba8fe1cc8ba63ac3ef0a1237e83fb8ad47",
    "decimal": "d2159561daef243707a37522d4bf017370c6472e64e409ce0b913e3033b8157d",
    "legacy": "a568a88bf531e70bd8882a53a7ed38643a41e9342b491f04e94bcedf82053845",
    "residual": "13433c2dacc879de55154ff847e7407e15b26684a01c8926b514dddd86b646cd",
    "book": "a722a00f236243f779039c30b99c4ce327ec512ef7acf26c950838411be1ff23",
    "doctors": "f41fe77f30853c07dc76216e69312946b0fd6491a95b08b785b71297e9c78bd9",
    "encounters": "0fa620f0e7cf50d5cd7a4e512e63c08cb2f765ebc5fbb08509d8d5247118fbc7",
}


def legacy_key(name, index=0):
    """位置は文書内で0始まり。現在の登録処理を使わず、既存行のままのキーを返す。"""
    return hashlib.sha256(f"{LEGACY_DIGESTS[name]}:{index}".encode("ascii")).hexdigest()


def seed_0047(db):
    """0047までの空の合成台帳に、紙の有効行・手帳の取消行・手入力行を明細・工程ごと作る。"""
    from homecare_store import transaction
    from homecare_testkit import first_staff, old_row, patient
    from pharmacy_sources import link_or_create_tx
    from rx_testkit import line

    actor = first_staff(db)["staff_id"]
    pid = patient(db, actor, birth_date="1955-01-01")["patient_id"]
    ids = {"actor": actor, "patient": pid}
    with transaction(db):
        source = link_or_create_tx(db, "合成医療法人 合成病院", "内科")
        for name, key, date, code, product, days in (
            ("active", legacy_key("legacy"), None, "690000011", "合成先発錠５ｍｇ", 14),
            ("voided", legacy_key("book"), DISPENSED, "690000012", "合成後発錠５ｍｇ", 10),
            ("manual", None, None, "690000001", "合成薬A錠５ｍｇ", 7),
        ):
            void = name == "voided"
            rx_id = old_row(db, "pharmacy_prescriptions", patient_id=pid, institution="合成医療法人 合成病院",
                            department="内科", prescriber="合成 医師", issued_on=ISSUED, source_id=source,
                            entry_method="read" if key else "manual", read_key=key, dispensed_on=date,
                            version=2 if void else 1, voided_at=1 if void else None, voided_by=actor if void else None,
                            void_kind="entry_error" if void else None)
            item = line(product, amount="2", usage=USAGE, code="1012040400000000", drug_code=code, days=days)
            db.execute("INSERT INTO pharmacy_prescription_lines(prescription_id,position,rp_no,line_kind,drug_name,"
                       "code_system,drug_code,usage,days,direction,dosage) VALUES(?,1,1,'regular',?,?,?,?,?,?,?)",
                       (rx_id, product, item["code_system"], code, USAGE, days,
                        json.dumps(item["direction"]), json.dumps(item["dosage"])))
            old_row(db, "pharmacy_dispensing_orders", patient_id=pid, prescription_id=rx_id, kind="regular",
                    priority="normal", step="packaging", status="cancelled" if void else "open", created_by=actor)
            ids[name] = rx_id
    return ids


def lookup(codes):
    """読取から登録・再表示まで使う合成マスター。原本の薬名から正解を組み立てない。"""
    names = {"690000001": "合成薬A錠５ｍｇ", "690000002": "合成薬B錠５ｍｇ", "690000011": "合成先発錠５ｍｇ",
             "690000012": "合成後発錠５ｍｇ", "690000013": "合成軟膏", "690000014": "合成後発錠１０ｍｇ"}
    return {code: {"name": names[code], "unit": "g" if code == "690000013" else "錠",
                   "form_code": "6" if code == "690000013" else "1",
                   "generic_name": "合成成分A", "generic": code in ("690000012", "690000014")}
            for code in codes if code in names}
