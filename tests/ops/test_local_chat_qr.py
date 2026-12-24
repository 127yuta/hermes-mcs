"""写真から QR の生のバイト列を取り出す処理と、確認用の道具（#1429）。macOS の読み取りはスタブに置き換える。"""
from __future__ import annotations

import base64
import hashlib
import importlib.util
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
