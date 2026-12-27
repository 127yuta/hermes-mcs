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
import rx_origin_cases as origin
from test_pharmacy_jahis_rx import raw as paper_raw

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
    monkeypatch.setattr(tool, "_documents", lambda *_: ({"documents": []}, []))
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
    assert report["items"][-1] == {"techo": False, "bytes": len(b"https://example.invalid/"), "matches_expected": False}
    assert report["other_codes"] == 1 and report["unexpected"] == [6, 7]
    assert report["matches_expected"] is False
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


def _expect(payloads):
    """従来の expected.json と同じ形式。入力を変更する前に別に作る。"""
    return [{"bytes": len(p), "sha256": hashlib.sha256(p).hexdigest()} for p in payloads]


@pytest.mark.parametrize("kind,codes,pitch,counts,groups", [
    ("techo", 1, None, (1, 1, 1), []),
    ("techo", 3, 0.25, (2, 5, 5), [[[2, 1], [2, 2]]]),
    ("techo", 6, 0.25, (3, 6, 6), [[[2, 1], [2, 2]], [[3, 1], [3, 2], [3, 3]]]),
    ("rx", 1, 0.4, (1, 1, 1), []),
])
def test_page_and_read_keep_print_measurements_separate_from_accuracy(
        child, tmp_path, capsys, kind, codes, pitch, counts, groups):
    calls, answer = child
    answer["stdout"] = b"73\n" + PNG  # 生成側のスタブ。画像の画素数と本体セル数は別。
    page = tmp_path / "page"
    args = ["page", "--codes", str(codes), "--out", str(page)]
    if kind == "rx":
        args.extend(["--format", "rx"])
    if pitch:
        args.extend(["--cell-mm", str(pitch)])
    assert tool.main(args) == 0
    assert capsys.readouterr().out == f"{codes} 個のコードを書きました\n"
    payloads = tool.samples(codes) if kind == "techo" else [paper_raw()]
    assert [kwargs["input"] for _, kwargs in calls] == payloads
    assert all(argv[-1] == tool._GENERATE and kw["stderr"] == subprocess.DEVNULL for argv, kw in calls)
    html = (page / "page.html").read_text(encoding="utf-8")
    expected = page / "expected.json"
    manifest = json.loads(expected.read_text(encoding="utf-8"))
    spec = manifest["print"]
    assert spec["paper"] == "A4" and spec["ruler_mm"] == 100 and spec["quiet_cells"] == 4
    assert "width:100mm" in html and "width:100%" not in html
    assert html.count("<figure>") == manifest["codes"] == codes
    if pitch:
        assert spec["profile"] == ("stress" if pitch == 0.25 else "custom")
        assert spec["symbols"] == [{"modules": 73, "cell_mm": pitch, "body_mm": round(73 * pitch, 6),
                                    "quiet_mm": 4 * pitch, "image_mm": round(81 * pitch, 6)}] * codes
        assert html.count(f'width:{round(81 * pitch, 6)}mm') == codes
    else:
        assert spec["profile"] == "large" and "width:186.0mm" in html
    # 復号側は別にスタブ化。写真に写った順にかかわらず、幅は用紙に印刷した番号の順。
    answer["stdout"] = lines(*reversed(payloads), head=words(0x40, 0, 0))
    image = tmp_path / "stub.png"
    image.write_bytes(PNG)
    read = ["read", str(image), "--expect", str(expected)]
    widths = [18.25 + i for i in range(codes)]
    assert tool.main(read + ["--scale-percent", "98", "--ruler-mm", "98.5", "--quiet-zone", "cropped",
                             "--widths-mm", *map(str, widths)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert calls[-1][0][-1] == qr._DETECT
    assert report["matches_expected"] and all(report["checks"].values())
    assert report["counts"] == report["expected_counts"] == manifest["counts"] == {
        "prescriptions": counts[0], "rps": counts[1], "drugs": counts[2]}
    assert report["split_911"] == groups and report["structured_append"] == ["none"] * codes
    measured = report["print"]
    assert measured["ruler_delta_mm"] == -1.5 and measured["measured_scale_percent"] == 98
    assert measured["quiet_zone"] == "cropped" and measured["symbols"][0]["measured_cell_mm"] == 0.25
    assert [s["measured_body_mm"] for s in measured["symbols"]] == widths
    assert set(page.iterdir()) == {expected, page / "page.html"}
    assert not any(mark in repr((report, manifest)) for mark in
                   ("合成", "690000001", "90000000000001", "TESTPOLICY", "sha256",
                    *(entry["sha256"] for entry in _expect(payloads))))


@pytest.mark.parametrize("order,missing,extra,duplicates", [
    ("AB", [2], [], 0), ("ABB", [2], [3], 1), ("AABC", [], [4], 1), ("BAA", [], [], 1),
])
def test_cli_counts_all_physical_copies_and_logical_orders(child, tmp_path, capsys, order, missing, extra, duplicates):
    _, answer = child
    a, = tool.samples(1)
    b = paper_raw()
    payloads = {"A": a, "B": b, "C": b"https://example.invalid/"}
    expected = tmp_path / "expected.json"
    expected.write_text(json.dumps(_expect([a, a, b])), encoding="utf-8")
    image = tmp_path / "stub.png"
    image.write_bytes(PNG)
    answer["stdout"] = lines(*(payloads[k] for k in order), head=words(0x40, 0, 0))
    assert tool.main(["read", str(image), "--expect", str(expected)]) == (0 if order == "BAA" else 1)
    report = json.loads(capsys.readouterr().out)
    assert report["matches_expected"] == report["checks"]["raw_bytes"] == (order == "BAA")
    assert report["expected_not_read"] == missing and report["unexpected"] == extra
    assert report["codes"] == len(order) and report["expected_codes"] == 3
    assert report["duplicate_codes"] == duplicates and report["other_codes"] == order.count("C")
    assert report["counts"] == {"prescriptions": 2, "rps": 2, "drugs": 2}
    assert report["checks"]["details"] is None  # 旧形式の任意の組合せには明細の正解がない。


def test_cli_checks_declared_byte_count_and_potency_independently(child, tmp_path, capsys, monkeypatch):
    _, answer = child
    paper = paper_raw()
    answer["stdout"] = lines(paper, head=words(0x40, 0, 0))
    image = tmp_path / "stub.png"
    image.write_bytes(PNG)
    expected = tmp_path / "expected.json"

    def read(value, status):
        expected.write_text(json.dumps(value), encoding="utf-8")
        assert tool.main(["read", str(image), "--expect", str(expected)]) == status
        return json.loads(capsys.readouterr().out)

    legacy, = _expect([paper])
    assert read([legacy], 0)["matches_expected"]
    assert read([{"sha256": legacy["sha256"]}], 0)["matches_expected"]
    result = read([{**legacy, "bytes": len(paper) + 100}], 1)
    assert not result["checks"]["raw_bytes"] and not result["items"][0]["matches_expected"]
    assert result["checks"]["details"] and result["expected_not_read"] == [1]
    assert result["unexpected"] == [1] and legacy["sha256"] not in repr(result)
    for invalid in (False, 0, None, str(len(paper))):
        assert read([{**legacy, "bytes": invalid}], 1) == {"error": "invalid_expectation"}
    original = tool.pharmacy_jahis_rx.parse_lines

    def wrong_potency(doc):
        parsed = original(doc)
        drug = parsed["prescriptions"][0]["rps"][0]["drugs"][0]
        drug["potency"] = not drug["potency"]
        return parsed

    monkeypatch.setattr(tool.pharmacy_jahis_rx, "parse_lines", wrong_potency)
    for value in ([legacy], tool._manifest("rx", 1, 0.25, [73])):
        result = read(value, 1)
        assert result["checks"]["raw_bytes"] and result["checks"]["counts"]
        assert not result["checks"]["details"] and not result["matches_expected"]
        assert "potency" not in repr(result)


@pytest.mark.parametrize("unreadable", [0, 1])
def test_cli_distinguishes_no_detection_from_missing_raw_bytes(child, tmp_path, capsys, unreadable):
    _, answer = child
    answer["stdout"] = b"- ?\n" * unreadable
    expected = tmp_path / "expected.json"
    expected.write_text(json.dumps(tool._manifest("techo", 1, 0.25, [73])), encoding="utf-8")
    image = tmp_path / "stub.png"
    image.write_bytes(PNG)
    assert tool.main(["read", str(image), "--expect", str(expected)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["codes"] == report["without_raw_bytes"] == unreadable
    assert report["no_codes"] is (unreadable == 0)
    assert report["expected_not_read"] == [1] and not report["matches_expected"]
    assert report["checks"] == {"raw_bytes": False, "parsed": None, "structured_append": None,
                                "split_911": None, "counts": None, "details": None}
    assert report["print"]["symbols"][0]["measured_body_mm"] is None
    assert report["print"]["measured_scale_percent"] is report["print"]["ruler_delta_mm"] is None


def test_reader_timeout_keeps_the_print_measurement_without_claiming_zero_detections(child, tmp_path, capsys):
    _, answer = child
    answer["raise"] = subprocess.TimeoutExpired("osascript", 1)
    expected = tmp_path / "expected.json"
    expected.write_text(json.dumps(tool._manifest("rx", 1, 0.25, [73])), encoding="utf-8")
    image = tmp_path / "stub.png"
    image.write_bytes(PNG)
    assert tool.main(["read", str(image), "--expect", str(expected), "--ruler-mm", "101"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["error"] == "qr_timeout" and report["codes"] is None and not report["matches_expected"]
    assert report["print"]["head"] == "JAHIS11" and report["print"]["ruler_delta_mm"] == 1
    assert str(image) not in repr(report)


def test_print_refuses_invalid_dimensions_and_incomplete_measurements(child, tmp_path, capsys):
    calls, answer = child
    page = tmp_path / "page"
    for value in ("0", "-1", "nan", "inf", "1"):  # 81 mm は6個の配置に収まらない。自動縮小しない。
        answer["stdout"] = b"73\n" + PNG
        assert tool.main(["page", "--out", str(page), "--cell-mm", value]) == 1
        assert json.loads(capsys.readouterr().out) == {"error": "invalid_print_layout"}
    for response in (b"22\n" + PNG, b"73\nbad", PNG):
        answer["stdout"] = response
        assert tool.main(["page", "--out", str(page)]) == 1
        assert json.loads(capsys.readouterr().out) == {"error": "qr_generation_failed"}
    assert not list(page.iterdir())
    calls.clear()
    expect = tmp_path / "expected.json"
    manifest = tool._manifest("techo", 3, 0.25, [65, 69, 73])
    expect.write_text(json.dumps(manifest), encoding="utf-8")
    read = ["read", "stub", "--expect", str(expect)]
    for options in (["--widths-mm", "18"], ["--ruler-mm", "nan"], ["--scale-percent", "0"]):
        assert tool.main(read + options) == 1
        assert json.loads(capsys.readouterr().out) == {"error": "invalid_print_measurement"}
    wrong_count = tool._manifest("techo", 1, None, [73])
    wrong_count["counts"]["drugs"] = True  # JSONの真偽値を数値の1とみなさない。
    manifest["codes"] = 1
    for invalid in (manifest, wrong_count, [], [{"sha256": "INVALID"}]):
        expect.write_text(json.dumps(invalid), encoding="utf-8")
        assert tool.main(read) == 1
        assert json.loads(capsys.readouterr().out) == {"error": "invalid_expectation"}
    assert not calls


@pytest.mark.parametrize("kind,change", [
    ("techo", "name"), ("techo", "row"), ("techo", "amount"), ("rx", "unit"), ("rx", "quantity"),
])
def test_correct_bytes_do_not_mask_a_parser_mistake(monkeypatch, kind, change):
    data = tool.samples(1) if kind == "techo" else [paper_raw()]
    module, name = (techo, "parse") if kind == "techo" else (tool.pharmacy_jahis_rx, "parse_lines")
    parse = getattr(module, name)

    def altered(document):
        result = parse(document)
        rp = result["prescriptions"][0]["rps"][0]
        if change == "row":
            rp["drugs"].append(rp["drugs"][0].copy())
        elif change == "quantity":
            rp["usage"]["quantity"] += 1
        else:
            rp["drugs"][0][change] = {"name": "合成薬Z", "amount": "2.1", "unit": "g"}[change]
        return result

    monkeypatch.setattr(module, name, altered)
    report = tool.describe(data, 0, tool._manifest(kind, 1, 0.25, [73]))
    checks = report["checks"]
    assert checks["raw_bytes"] and checks["parsed"] and checks["counts"] == (change != "row")
    assert not checks["details"] and not report["matches_expected"]
    assert "合成" not in repr(report) and "690000001" not in repr(report)


@pytest.mark.parametrize("kind,edit", [
    pytest.param("rx", lambda block: block["drugs"][0].pop("potency"), id="no-potency"),
    pytest.param("rx", lambda block: block["drugs"][0].update(potency=0), id="integer-instead-of-false"),
    pytest.param("rx", lambda block: block["prep"].append("crush"), id="extra-prep"),
    pytest.param("rx", lambda block: block["drugs"][0]["instructions"].append("合成指示"), id="extra-instruction"),
    pytest.param("techo", lambda block: block.pop("rp_no"), id="no-rp-number"),
    pytest.param("techo", lambda block: block["usage"].pop("code"), id="absent-instead-of-null"),
    pytest.param("techo", lambda block: block["usage"].pop("code_type"), id="no-code-type"),
    pytest.param("techo", lambda block: block["usage"]["supplements"].append("合成補足"), id="extra-supplement"),
])
def test_omissions_types_and_unexpected_instructions_are_not_normalized(monkeypatch, kind, edit):
    module, name = (techo, "parse") if kind == "techo" else (tool.pharmacy_jahis_rx, "parse_lines")
    parse = getattr(module, name)

    def altered(document):
        result = parse(document)
        edit(result["prescriptions"][0]["rps"][0])
        return result

    monkeypatch.setattr(module, name, altered)
    report = tool.describe(tool._sample_codes(kind, 1), 0, tool._manifest(kind, 1, None, [73]))
    assert report["checks"]["raw_bytes"] and report["checks"]["counts"]
    assert not report["checks"]["details"] and not report["matches_expected"]
    assert "合成" not in repr(report)


def test_only_document_and_dictionary_order_are_irrelevant(monkeypatch):
    payloads = tool.samples(6)
    manifest = tool._manifest("techo", 6, 0.25, [73] * 6)
    before = json.dumps(manifest)
    initial = tool.describe(payloads, 0, manifest)
    parse = techo.parse

    def reordered(document):
        # 辞書のすべての階層でキー順だけを逆にする。
        return json.loads(json.dumps(parse(document)), object_pairs_hook=lambda pairs: dict(reversed(pairs)))

    monkeypatch.setattr(techo, "parse", reordered)
    assert tool.describe(payloads, 0, manifest) == initial
    assert tool.describe(payloads[::-1], 0, manifest)["matches_expected"]
    assert tool.describe(payloads, 0, manifest) == initial
    assert json.dumps(manifest) == before

    def reversed_rps(document):
        result = parse(document)
        result["prescriptions"][0]["rps"].reverse()
        return result

    monkeypatch.setattr(techo, "parse", reversed_rps)
    changed = tool.describe(payloads, 0, manifest)
    assert changed["checks"]["counts"] and not changed["checks"]["details"]
    assert not changed["matches_expected"]


def test_missing_drug_list_is_not_an_observed_zero(monkeypatch):
    parse = techo.parse

    def missing(document):
        result = parse(document)
        result["prescriptions"][0]["rps"][0].pop("drugs")
        return result

    monkeypatch.setattr(techo, "parse", missing)
    report = tool.describe(tool.samples(1), 0, tool._manifest("techo", 1, None, [73]))
    assert report["counts"] is report["checks"]["counts"] is None
    assert report["checks"]["details"] is False and not report["matches_expected"]


@pytest.mark.parametrize("name", [
    "paper_joined", "book_split", "book_resplit", "doctors", "encounters", "repeated_paper", "repeated_book",
])
def test_shared_originals_keep_every_prescription_rp_and_drug(name):
    case = origin.cases(paper_raw)[name]
    payloads, appends = zip(*reversed(case.symbols), strict=True)
    report = tool.describe(payloads, 0, appends=appends)
    assert report["codes"] == case.physical_count
    assert report["counts"] == {"prescriptions": len(case.shape), "rps": sum(map(len, case.shape)),
                                "drugs": len(case.original)}
    assert not any(mark in repr(report) for mark in origin.PRIVATE)


def test_append_position_total_and_missing_head_are_checked_even_beside_a_complete_book():
    paper = origin.cases(paper_raw)["paper_joined"]
    book, = tool.samples(1)
    original = [*paper.symbols, (book, None)]
    expected = _expect([p for p, _ in original])
    for item, position in zip(expected, ([0, 2], [1, 2], "none"), strict=True):
        item["structured_append"] = position

    def check(symbols):
        payloads, appends = zip(*symbols, strict=True)
        return tool.describe(payloads, 0, expected, appends)

    complete = check(reversed(original))
    assert complete["matches_expected"] and complete["checks"]["structured_append"]
    assert complete["structured_append"] == ["none", [1, 2], [0, 2]]
    headless = check(original[1:])
    assert headless["needs_head"] and headless["expected_not_read"] == [1]
    assert not headless["matches_expected"] and not headless["checks"]["parsed"]
    assert {"format": "qr_append", "needs_head": True} in headless["documents"]
    partial = check([original[0], original[-1]])
    assert not partial["needs_head"] and {"format": "qr_append", "missing": 1} in partial["documents"]
    assert not partial["matches_expected"]
    for position in ([1, 2], [0, 3]):
        expected[0]["structured_append"] = position
        wrong = check(original)
        assert wrong["checks"]["raw_bytes"] and wrong["checks"]["parsed"]
        assert not wrong["matches_expected"] and not wrong["checks"]["structured_append"]


def test_911_is_checked_after_joining_bytes_and_kept_separate_from_physical_count():
    book, first, second = tool.samples(3)
    joined = origin.joined(first)
    data, appends = zip(*[(second, None), *reversed(joined), (book, None)], strict=True)
    report = tool.describe(data, 0, appends=appends)
    assert report["codes"] == 4 and report["split_911"] == [[[2, 1], [2, 2]]]
    assert report["counts"] == {"prescriptions": 2, "rps": 5, "drugs": 5}
    partial = tool.describe([second, book], 0, _expect([book, first, second]))
    assert partial["split_911"] == [[[2, 2]]] and not partial["checks"]["split_911"]
    assert partial["expected_not_read"] == [2] and not partial["matches_expected"]
    assert {"format": "techo", "missing": 1} in partial["documents"]
    conflict = first.replace(b",S300101,", b",S300102,")
    mixed = tool.describe([book, first, conflict, second], 0, _expect([book, first, second]))
    assert {"format": "techo", "error": "split", "rule": "split_conflict"} in mixed["documents"]
    assert not mixed["matches_expected"] and "90000000000001" not in repr(mixed)


def test_x16_complex_profile_pages_and_reads_six_families_and_combined(child, tmp_path, capsys):
    calls, answer = child
    answer["stdout"] = b"73\n" + PNG
    out_dir = tmp_path / "complex"
    assert tool.main(["page", "--profile", "complex", "--out", str(out_dir)]) == 0
    assert capsys.readouterr().out == f"{len(tool.COMPLEX_CASE_NAMES)} 個のコードを書きました\n"
    html = (out_dir / "page.html").read_text(encoding="utf-8")
    assert "実機検証票" in html and html.count("<figure>") == len(tool.COMPLEX_CASE_NAMES)
    expected_path = out_dir / "expected.json"
    manifest = json.loads(expected_path.read_text(encoding="utf-8"))
    assert manifest["schema"] == "synthetic-qr-complex-1"
    assert manifest["cases"] == list(tool.COMPLEX_CASE_NAMES)

    payloads = [c["payload"] for c in tool.complex_cases()]
    answer["stdout"] = lines(*reversed(payloads), head=words(0x40, 0, 0))
    image = tmp_path / "complex.png"
    image.write_bytes(PNG)
    assert tool.main(["read", str(image), "--expect", str(expected_path)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["matches_expected"] is True
    assert report["checks"]["complex_instructions"] is True
    assert report["checks"]["raw_bytes"] is True and report["checks"]["parsed"] is True
    assert "合成" not in repr((report, manifest))


@pytest.mark.parametrize("scenario", tool.R09_SCENARIOS)
def test_r09_scenarios_generate_pages_and_verify_expected(child, tmp_path, capsys, scenario):
    _calls, answer = child
    answer["stdout"] = b"73\n" + PNG
    out_dir = tmp_path / f"r09-{scenario}"
    spec = tool.r09_scenario(scenario)
    assert tool.main(["page", "--profile", "r09", "--scenario", scenario, "--out", str(out_dir)]) == 0
    assert capsys.readouterr().out == f"{len(spec['symbols'])} 個のコードを書きました\n"
    expected_path = out_dir / "expected.json"
    manifest = json.loads(expected_path.read_text(encoding="utf-8"))
    assert manifest["schema"] == "synthetic-qr-r09-1" and manifest["scenario"] == scenario

    payloads, appends = zip(*spec["symbols"], strict=True)
    report = tool.describe(payloads, 0, manifest, appends=appends)
    assert report["matches_expected"] is True
    assert report["checks"]["raw_bytes"] is True and report["checks"]["parsed"] is True
    if scenario == "mixed_paper_book":
        assert report["checks"]["paper_book_comparison"] is True
    if scenario == "multi_page_append":
        assert report["checks"]["structured_append"] is True
    if scenario == "unsupported_10_82":
        assert report["counts"] == {"prescriptions": 0, "rps": 0, "drugs": 0}
        assert any(d.get("error") == "unsupported_version" for d in report["documents"])
        assert any(d.get("error") == "malformed" for d in report["documents"])
    assert "合成" not in repr((report, manifest))
