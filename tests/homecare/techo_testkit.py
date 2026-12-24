"""完全に合成のお薬手帳データ。JAHIS 24-104 の付録 1 の例と同じ構造で、名前・コード・番号はすべて架空。"""
from __future__ import annotations

PATIENT = "1,合成 花子,2,S300101,100-0000,合成県合成市一丁目,000-0000-0000,,,,ゴウセイ ハナコ"
PHARMACY = "11,合成薬局 本店,13,4,9000001,,,,1"
INSTITUTION = "51,合成医療法人 合成病院,13,1,9100001,1"


def oral_rp(rp_no=1, *, name="合成薬A錠5mg", amount="2", unit="錠", code_type="2", code="690000001",
            usage="【分２ 朝夕食後服用】", days=14, form="1"):
    """内服の RP 1 つ（表 3-20 の 10 列・表 3-23 の 8 列）。"""
    return [f"201,{rp_no},{name},{amount},{unit},{code_type},{code},1,,,",
            f"301,{rp_no},{usage},{days},日分,{form},1,,1"]


def example(*, date="R061201", patient=PATIENT, pharmacy=PHARMACY, version="JAHISTC08,1"):
    """付録 1 例 3 の構造: 医師 1 人、RP 2 つ、薬品補足と用法補足つき。"""
    return [version, patient, f"5,{date},1", pharmacy, "15,合成 薬剤師,,1", INSTITUTION, "55,合成 医師,内科,1",
            *oral_rp(1)[:1], "281,1,朝１錠、夕１錠,1", oral_rp(1)[1], "311,1,一包化,1",
            "201,2,合成薬B散,1.5,g,2,690000002,1,,,", "201,2,合成薬C錠,3,錠,1,,1,,,",
            "301,2,【分３ 毎食後服用】,7,日分,1,1,,1"]


def encode(lines, *, eof=False):
    data = ("\r\n".join(lines) + "\r\n").encode("cp932")
    return data + b"\x1a" if eof else data


def split(lines, cut, *, data_id="12345678901234"):
    """3.2.9 (3) のとおり、レコードの境目 ``cut`` で 2 つに分け、両方に版と分割制御を付ける。"""
    head, body = lines[0], lines[1:]
    first, second = body[:cut], body[cut:]
    return [encode([head, *first, f"911,{data_id},2,1"]), encode([head, *second, f"911,{data_id},2,2"])]
