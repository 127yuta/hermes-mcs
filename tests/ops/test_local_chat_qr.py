"""写真から QR の生のバイト列を取り出す処理と、確認用の道具（#1429）。macOS の読み取りはスタブに置き換える。"""
from __future__ import annotations

import base64
from functools import reduce
import hashlib
import importlib.util
import json
from operator import xor
from pathlib import Path
import subprocess

import pytest

import local_chat_qr as qr
import pharmacy_techo as techo

_PATH = Path(__file__).resolve().parents[2] / "scripts" / "development" / "check_pharmacy_qr.py"
_spec = importlib.util.spec_from_file_location("check_pharmacy_qr", _PATH)
tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tool)

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32


@pytest.fixture
def child(monkeypatch):
    """osascript の代わり。受けた入力と引数を記録し、決めた出力を返す。"""
    calls = []
    answer = {"stdout": b"", "returncode": 0, "raise": None}

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        if answer["raise"]:
            raise answer["raise"]
        return subprocess.CompletedProcess(argv, answer["returncode"], answer["stdout"], None)

    monkeypatch.setattr(qr, "available", lambda: True)
    monkeypatch.setattr(qr.subprocess, "run", run)
    return calls, answer


def lines(*payloads, head="?"):
    return "".join((base64.b64encode(p).decode() if p is not None else "-") + f" {head}\n" for p in payloads).encode()


def words(*values):
    return base64.b64encode(bytes(values)).decode()


def test_every_code_in_one_photo_comes_back_as_raw_bytes(child):
    calls, answer = child
    raw = "JAHISTC08,1\r\n5,R061201,1\r\n".encode("cp932")
    answer["stdout"] = lines(raw, b"https://example.invalid/", None)
    assert qr.extract(PNG) == ([qr.Symbol(raw, qr.UNKNOWN), qr.Symbol(b"https://example.invalid/", qr.UNKNOWN)], 1)
    [(argv, kwargs)] = calls
    # 写真は標準入力だけで渡し、引数・環境変数に置かない。標準エラーは捨てる
    assert kwargs["input"] == PNG and PNG not in b"".join(a.encode() for a in argv)
    assert kwargs["stderr"] is subprocess.DEVNULL and "env" not in kwargs
    assert kwargs["timeout"] == qr.TIMEOUT_SECONDS


def test_no_codes_is_an_empty_answer(child):
    assert qr.extract(PNG) == ([], 0)


@pytest.mark.parametrize("image", [b"", b"GIF89a" + b"\0" * 20, "文字列"])
def test_only_jpeg_png_or_heif_is_handed_over(child, image):
    calls, _ = child
    with pytest.raises(qr.QrError, match="^qr_image$"):
        qr.extract(image)
    assert calls == []


def test_heif_is_accepted(child):
    assert qr.extract(b"\0\0\0\x18ftypheic" + b"\0" * 16) == ([], 0)


def test_an_oversized_photo_is_refused_before_the_child_runs(child):
    calls, _ = child
    with pytest.raises(qr.QrError, match="^qr_too_large$"):
        qr.extract(PNG + b"\0" * qr.MAX_IMAGE_BYTES)
    assert calls == []


@pytest.mark.parametrize("failure, reason", [
    ({"raise": subprocess.TimeoutExpired("osascript", 1)}, "qr_timeout"),
    ({"raise": OSError("合成")}, "qr_unavailable"),
    ({"returncode": 1, "stdout": b"secret"}, "qr_failed"),
    ({"stdout": b"not base64! ?\n"}, "qr_failed"),
    ({"stdout": b"QUJD\n"}, "qr_failed"),  # 連接の欄が無い
    ({"stdout": b"QUJD ?"}, "qr_failed"),  # 最後の改行が無い＝途中で切れた
    ({"stdout": b"QUJD QUJDRA==\n"}, "qr_failed"),  # 先頭の符号語が 3 バイトでない
    ({"stdout": b"QUJD ?\nQUJD v:0:H\n"}, "qr_failed"),  # 型番が壊れていれば写真ごと使わない
    ({"stdout": b"QUJD v:1\n"}, "qr_failed"),
    ({"stdout": b"QUJD v:1:X\n"}, "qr_failed"),
    ({"stdout": b"QUJD v:1:LM\n"}, "qr_failed"),
    ({"stdout": b"QUJD v:41:H\n"}, "qr_failed"),
    ({"stdout": b"QUJD v:01:H\n"}, "qr_failed"),
    ({"stdout": b"QUJD v:?:H\n"}, "qr_failed"),
    ({"stdout": b"- v:1:H\n"}, "qr_failed"),  # 符号語との一致を確認できない
    ({"stdout": b"! v:1:H\n"}, "qr_failed"),
    ({"stdout": "\u3042\n".encode()}, "qr_failed"),
    ({"stdout": b"A" * (qr.MAX_OUTPUT_BYTES + 1)}, "qr_failed"),
    ({"stdout": b"- ?\n" * (qr.MAX_CODES + 1)}, "qr_too_many"),
    ({"stdout": b"too_many\n"}, "qr_too_many"),  # 子の側で数えて止めた
    ({"stdout": b"unavailable\n"}, "qr_unavailable"),  # payloadData の無い macOS
])
def test_child_failures_carry_only_a_fixed_reason(child, failure, reason):
    _, answer = child
    answer.update(failure)
    with pytest.raises(qr.QrError) as caught:
        qr.extract(PNG)
    assert caught.value.reason == reason and str(caught.value) == reason and caught.value.__cause__ is None


def test_the_maximum_number_of_codes_is_accepted(child):
    _, answer = child
    answer["stdout"] = b"- ?\n" * qr.MAX_CODES
    assert qr.extract(PNG) == ([], qr.MAX_CODES)


@pytest.mark.parametrize("head, append", [
    (words(0x30, 0x2A, 0x50), (0, 3, 0xA5)),  # 0011・1 枚目・全 3 枚・パリティ A5
    (words(0x32, 0x2A, 0x50), (2, 3, 0xA5)),
    (words(0x40, 0x00, 0x00), None),  # バイトモードで始まる＝連接ではない
    (words(0x35, 0x2A, 0x50), qr.UNKNOWN),  # 6 枚目なのに全 3 枚
    ("?", qr.UNKNOWN),  # 読み取り器が符号語を返さない
])
def test_the_structured_append_header_comes_with_each_code(child, head, append):
    _, answer = child
    answer["stdout"] = lines(b"SYNTHETIC", head=head)
    assert qr.extract(PNG) == ([qr.Symbol(b"SYNTHETIC", append)], 0)


def padded(data, size):
    """終端子とバイト境界までの 0 を含む短い見本を、指定された容量まで埋める。"""
    assert len(data) <= size
    return data + (b"\xec\x11" * size)[:size - len(data)]


@pytest.mark.parametrize("versions, encoded", [
    (((1, 19), (9, 232)), "20 19 cd b0 40 50 1c 24 01 04 82 e8 08 08 00 1a 14 34 00"),
    (((10, 274), (26, 1370)), "20 06 73 6c 10 05 01 c2 40 04 12 0b a0 20 00 20 00 68 50 d0 00"),
    (((27, 1468), (40, 2956)), "20 01 9c db 04 00 50 1c 24 00 10 48 2e 80 80 00 80 01 a1 43 40"),
])
def test_corrected_words_restore_mixed_modes_in_each_version_group(child, versions, encoded):
    # 英数字 AB:（461, 44）、数字 00704（7, 4）、漢字 あ漾（288, 5952）、バイト NUL CR LF EOF。
    # 型番で変わるのは各モードの文字数のビット幅。期待値は文字の再変換をせず、元のバイト列で比べる。
    _, answer = child
    for version, capacity in versions:
        answer["stdout"] = lines(padded(bytes.fromhex(encoded), capacity), head=f"v:{version}:L")
        assert qr.extract(PNG) == ([qr.Symbol(b"AB:00704\x82\xa0\xe0\x40\x00\r\n\x1a", None)], 0)


def test_only_matching_corrected_words_are_decoded(child):
    _, answer = child
    encoded = padded(bytes.fromhex("40 14 10"), 9)  # A と終端、埋め草
    answer["stdout"] = (lines(encoded, head="v:1:H") + lines(encoded, head=words(0x40, 0x14, 0x10))
                        + lines(encoded, None))
    assert qr.extract(PNG) == ([qr.Symbol(b"A", None), qr.Symbol(encoded, None), qr.Symbol(encoded, qr.UNKNOWN)], 1)


@pytest.mark.parametrize("level, capacity, count", [("L", 19, 41), ("M", 16, 34), ("Q", 13, 27), ("H", 9, 17)])
def test_short_or_absent_terminator_when_the_last_byte_is_full(child, level, capacity, count):
    _, answer = child
    # 1 の連なり。M・Q では終端子なし、L・H では最後の 0 が 1 ビットだけ。
    digits = "1" * count
    bits = "0001" + f"{count:010b}" + "".join(
        f"{int(digits[i:i + 3]):0{(0, 4, 7, 10)[len(digits[i:i + 3])]}b}" for i in range(0, count, 3))
    assert capacity * 8 - len(bits) in (0, 1)
    code = int(bits.ljust(capacity * 8, "0"), 2).to_bytes(capacity, "big")
    answer["stdout"] = lines(code, head=f"v:1:{level}")
    assert qr.extract(PNG) == ([qr.Symbol(digits.encode(), None)], 0)


def test_truncated_after_the_terminator_or_after_a_valid_pad_pair(child):
    _, answer = child
    full = padded(bytes.fromhex("40 14 10"), 19)
    answer["stdout"] = (lines(full[:3], full[:5], full[:9], full, full + b"\xec", head="v:1:L")
                        + lines(full[:9], head="v:1:H") + lines(full, head="v:2:L"))
    assert qr.extract(PNG) == ([qr.Symbol(b"A", None)] * 2, 5)


def test_maximum_byte_mode_payload_and_one_byte_too_many(child):
    _, answer = child
    data = b"A" * 2953
    # 型番 40 のバイトモード。4 ビットのモード、16 ビットの文字数、本文、4 ビットの終端子。
    codes = [bytes.fromhex(f"4{len(p):04x}{p.hex()}0") for p in (data, data + b"B")]
    answer["stdout"] = lines(*codes, head="v:40:L")
    assert qr.extract(PNG) == ([qr.Symbol(data, None)], 1)


@pytest.mark.parametrize("encoded", [
    "40 84 10",  # 8 バイトには足りない
    "40 00 00",  # 文字数 0
    "00 ec 11",  # 本文が空
    "40 14 17",  # 読める A の後に未対応の ECI
    "40 14 13",  # 途中で構造的連接の指示子
    "32 10 04 01 41",  # 全 2 枚の 3 枚目
    "30 00 04 01 41",  # 連接なのに全 1 枚
    "10 0f e8",  # 3 桁に 1000
    "20 17 e9",  # 2 文字に 45 × 45
    "20 0d a0",  # 1 文字に 45
    "80 10 1f 80",  # Shift_JIS の後半が 7F
    "80 10 5e 80",  # Shift_JIS の後半が FD
    "10 44 00 00 00 00 00 00 01",  # 17 桁の次の、1 ビットしかない終端子が 1
    "40 14 10 ec ec",  # 埋め草が交互でない
])
def test_broken_or_unsupported_code_is_counted_without_using_any_prefix(child, encoded):
    _, answer = child
    answer["stdout"] = lines(padded(bytes.fromhex(encoded), 9), padded(bytes.fromhex("40 14 10"), 9), head="v:1:H")
    assert qr.extract(PNG) == ([qr.Symbol(b"A", None)], 1)


def test_structured_append_can_split_a_shift_jis_character_and_needs_all_pieces(child):
    _, answer = child
    original, = tool.samples(1)
    parity = reduce(xor, original)
    cut = original.index("合".encode("cp932")) + 1
    pieces = [original[:cut], original[cut:]]
    # 先頭 20 ビットに連接情報、次の 4 ビットにバイトモード、次の 16 ビットに文字数。
    codes = [padded(bytes((0x30 | i, 0x10 | (parity >> 4), (parity & 15) << 4 | 4))
                    + len(p).to_bytes(2, "big") + p + b"\x00", 415) for i, p in enumerate(pieces)]
    answer["stdout"] = lines(*reversed(codes), head="v:15:M")
    symbols, missing = qr.extract(PNG)
    assert missing == 0 and symbols == [qr.Symbol(pieces[i], (i, 2, parity)) for i in (1, 0)]
    report = tool.describe([s.data for s in symbols], missing, appends=[s.append for s in symbols])
    assert report["documents"] == [{"format": "techo", "read": True}]
    answer["stdout"] = lines(codes[0], codes[1][:-4], head="v:15:M")
    symbols, missing = qr.extract(PNG)
    assert missing == 1 and symbols == [qr.Symbol(pieces[0], (0, 2, parity))]
    report = tool.describe([symbols[0].data], missing, appends=[symbols[0].append])
    assert report["documents"] == [{"format": "qr_append", "missing": 1}]


def test_a_second_read_at_the_same_time_is_refused(child):
    calls, _ = child
    assert qr._RUNNING.acquire(blocking=False)
    try:
        with pytest.raises(qr.QrError, match="^qr_busy$"):
            qr.extract(PNG)
    finally:
        qr._RUNNING.release()
    assert calls == []
    qr.extract(PNG)  # 終わった後はまた読める


def test_without_the_system_reader_nothing_runs(monkeypatch):
    monkeypatch.setattr(qr, "available", lambda: False)
    with pytest.raises(qr.QrError, match="^qr_unavailable$"):
        qr.extract(PNG)


@pytest.mark.parametrize("codes", [1, 3, 6])
def test_the_printable_samples_are_valid_complete_data(codes):
    payloads = tool.samples(codes)
    assert len(payloads) == codes and all(len(p) <= techo.MAX_PART_BYTES for p in payloads)
    result = techo.assemble([techo.read_part(p) for p in payloads])
    assert result["missing"] == {} and result["rejected"] == 0
    parsed = [techo.parse(document) for document in result["documents"]]
    assert all(rx["pharmacy"]["code"] == "9000001" for item in parsed for rx in item["prescriptions"])


def test_synthetic_round_trip_checks_both_bytes_and_documents(monkeypatch, capsys):
    made = []

    def png(data):
        made.append(data)
        return PNG

    monkeypatch.setattr(tool, "_qr_png", png)
    monkeypatch.setattr(qr, "extract", lambda _: ([qr.Symbol(made[-1], None)], 0))
    assert tool.main(["self-test"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert len(made) == 11
    assert [(r["format"], r["codes"], r["documents"]) for r in report] == [
        ("techo", 1, 1), ("techo", 3, 2), ("techo", 6, 3), ("rx", 1, 1)]
    assert report[-1]["checks"] == {"exact": True, "parsed": True, "fields": True, "mismatch_stopped": True}
    assert "合成" not in repr(report)
    monkeypatch.setattr(tool, "_documents", lambda *_: [])
    assert tool.main(["self-test"]) == 1
    assert all(r["checks"] == {"exact": True, "parsed": False} for r in json.loads(capsys.readouterr().out))


def test_synthetic_round_trip_rejects_a_different_valid_prescription(monkeypatch, capsys):
    monkeypatch.setattr(tool, "_qr_png", lambda data: data)
    monkeypatch.setattr(qr, "extract", lambda data: ([qr.Symbol(data.replace(b"51,5081217", b"51,5081218"), None)], 0))
    assert tool.main(["self-test"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert all(r["ok"] for r in report[:-1])
    assert report[-1]["checks"] == {"exact": False, "parsed": True}


def test_the_report_shows_shape_only():
    payloads = tool.samples(6)
    report = tool.describe([*payloads, b"https://example.invalid/"], 1,
                           expected=[{"sha256": hashlib.sha256(p).hexdigest()} for p in payloads[:5]]
                           + [{"sha256": "0" * 64}])
    text = repr(report)
    for secret in ("合成 花子", "ゴウセイ", "合成薬", "690000001", "合成病院", "9000001", "90000000000001"):
        assert secret not in text
    assert report["codes"] == 8 and report["without_raw_bytes"] == 1
    first = report["items"][0]
    assert first["head"] == "JAHISTC08,1" and first["patient"] is True and first["counts"]["201"] == 1
    assert first["drug_code_types"] == {"2": 1} and first["usage_code_types"] == {"1": 1}
    assert first["columns"]["201"] == [10]
    assert report["items"][1]["split"] == (3, 1)
    assert report["items"][-1] == {"techo": False, "bytes": len(b"https://example.invalid/")}
    assert [item.get("matches_expected") for item in report["items"][:6]] == [True] * 5 + [False]
    assert report["expected_not_read"] == [6]


def test_expected_matches_consume_one_copy_at_a_time_including_prescriptions():
    book, = tool.samples(1)
    rx = b"JAHIS11\r\n\x1a"  # バイト列が一致しても、処方箋として読めるかは別に確かめる
    expected = [{"sha256": hashlib.sha256(p).hexdigest()} for p in (book, rx, book)]
    report = tool.describe([rx, book, rx], 0, expected)
    assert [item["matches_expected"] for item in report["items"]] == [True, True, False]
    assert report["expected_not_read"] == [3]
    assert any(item["format"] == "rx" and "error" in item for item in report["documents"])
    assert not any(entry["sha256"] in repr(report) for entry in expected)


def test_a_broken_payload_is_reported_by_reason():
    report = tool.describe([b"JAHISTC08,1\r\n\x81\r\n"], 0)
    assert report["items"] == [{"techo": True, "bytes": 16, "error": "encoding", "rule": "decode"}]
    assert report["documents"] == [{"format": "techo", "error": "encoding", "rule": "decode"}]


def test_the_strict_reading_names_the_broken_rule_and_record_only():
    lines = tool.samples(1)[0].decode("cp932").split("\r\n")
    rp = next(index for index, line in enumerate(lines) if line.startswith("201,"))
    lines.insert(rp, "201,9" + lines[rp][5:])  # RP 番号が 1 から順でない
    report = tool.describe(["\r\n".join(lines).encode("cp932"), tool.samples(3)[1]], 0)
    assert report["documents"][0] == {"format": "techo", "error": "malformed", "rule": "rp_sequence", "record": "201"}
    assert {"format": "techo", "missing": 1} in report["documents"]
    for secret in ("合成", "690000001"):
        assert secret not in repr(report["documents"])
