"""R09 の印刷器へ渡す符号語と、画像復号後のバイト・構造・明細を別々に検査する。"""
import base64
import json

import pytest

import local_chat_qr_payload
from test_local_chat_qr import PNG, child as child, tool


@pytest.mark.parametrize("pitch", [None, 0.25])
def test_append_pages_encode_headers_and_read_in_reverse(child, tmp_path, capsys, pitch):
    """生成器の標準入力を実際に復号する。読取側へ連接情報を別途渡さない。"""
    calls, answer = child
    answer["stdout"] = b"73\n" + PNG
    assert tool.page(1, tmp_path, profile="r09", scenario="multi_page_append", cell_mm=pitch) == 2
    html = (tmp_path / "page.html").read_text(encoding="utf-8")
    assert html.count("<article>") == html.count("印刷倍率") == 2 and "break-before:page" in html
    assert "連接 1/2" in html and "連接 2/2" in html
    manifest = tmp_path / "expected.json"
    layout = json.loads(manifest.read_text(encoding="utf-8"))["print"]
    assert layout["profile"] == ("large" if pitch is None else "stress")
    assert [(s["page"], s["document"], s["structured_append"]) for s in layout["symbols"]] == [
        (1, 1, [0, 2]), (2, 1, [1, 2])]
    assert all("dispensing_round" not in s for s in layout["symbols"])
    assert all("CIBarcodeGenerator" in argv[-1] and "CIQRCodeDescriptor" in argv[-1] for argv, _ in calls)
    words = [kw["input"] for _, kw in calls]
    decoded = [local_chat_qr_payload.decode(item, 14, "M") for item in words]
    assert decoded == tool.r09_scenario("multi_page_append")["symbols"]
    assert [a[:2] for _, a in decoded] == [(0, 2), (1, 2)]
    # 実機の画像処理だけをスタブにし、子プロセスから戻る符号語の解釈は本物を通す。
    photos = [tmp_path / f"sheet-{n}.png" for n in (1, 2)]
    for photo in photos:
        photo.write_bytes(PNG)
    responses = [base64.b64encode(item) + b" v:14:M\n" for item in reversed(words)]

    def read(args, results, status):
        pending = iter(results)
        old = tool.subprocess.run

        def detect(argv, **kwargs):
            assert argv[-1] == tool.local_chat_qr._DETECT
            answer["stdout"] = next(pending)
            return old(argv, **kwargs)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(tool.subprocess, "run", detect)
            assert tool.main(["read", str(photos[1]), "--expect", str(manifest), *args]) == status
        return json.loads(capsys.readouterr().out)

    both = read(["--next-page", str(photos[0])], responses, 0)
    assert both["structured_append"] == [[1, 2], [0, 2]] and both["codes_per_photo"] == [1, 1]
    assert all(both["checks"].values()) and both["counts"] == {"prescriptions": 1, "rps": 1, "drugs": 2}
    assert "合成" not in repr(both) and "parity" not in repr(both)
    missing = read([], responses[:1], 1)
    assert missing["needs_head"] and missing["expected_not_read"] == [1] and not missing["checks"]["pages"]
    together = read([], [b"".join(responses)], 1)
    assert together["checks"]["raw_bytes"] and together["checks"]["details"] and not together["checks"]["pages"]


def test_append_symbol_capacity_and_invalid_header_fail_before_rendering(child):
    calls, _ = child
    header = (15, 16, 255)
    for size in (1, 358, 359, 360):
        data = b"x" * size
        assert local_chat_qr_payload.decode(tool._append_words(data, header), 14, "M") == (data, header)
    for data, head in ((b"", header), (b"x" * 361, header), (b"x", (2, 2, 0)), (b"x", (0, 2, 256))):
        with pytest.raises(ValueError, match="append"):
            tool._render(data, head)
    assert not calls
    with pytest.raises(ValueError, match="modules"):
        tool._r09_manifest("multi_page_append", None, [73, 69])


def test_append_and_dispensing_numbers_are_not_interchangeable():
    joined = tool.r09_scenario("multi_page_append")["symbols"]
    raw, headers = zip(*joined, strict=True)
    first, second = headers
    for legacy in (True, False):
        manifest = tool._r09_manifest("multi_page_append", None, [73, 73], legacy=legacy)
        for damaged in ([None, None], [second, first], [first, (1, 2, second[2] ^ 1)],
                        [(0, 2, first[2] ^ 1), (1, 2, second[2] ^ 1)]):
            report = tool.describe(raw, 0, manifest, damaged)
            assert report["checks"]["raw_bytes"] and not report["checks"]["structured_append"]
            assert not report["matches_expected"]
    split = tool._r09_manifest("split_separate", 0.25, [73, 73])
    assert [(s["page"], s["document"], s["structured_append"], s["dispensing_round"])
            for s in split["print"]["symbols"]] == [(1, 1, "none", {"current": 1, "total": 3}),
                                                      (2, 2, "none", {"current": 2, "total": 3})]


@pytest.mark.parametrize("scenario", ["duplicate_paper", "mixed_versions"])
@pytest.mark.parametrize("pitch", [None, 0.25])
def test_physical_copies_and_rejected_versions_have_separate_counts(scenario, pitch):
    manifest = tool._r09_manifest(scenario, pitch, [73, 73])
    first, second = [p for p, _ in tool.r09_scenario(scenario)["symbols"]]
    exact = tool.describe([second, first], 0, manifest)
    assert exact["matches_expected"] and exact["counts"] == {"prescriptions": 1, "rps": 1, "drugs": 1}
    assert exact["duplicate_codes"] == int(scenario == "duplicate_paper")
    for data, missing, extra in (([first], [2], []), ([first, second, first], [], [3])):
        report = tool.describe(data, 0, manifest)
        assert not report["matches_expected"] and not report["checks"]["raw_bytes"]
        assert report["checks"]["details"] and report["checks"]["counts"]
        assert report["expected_not_read"] == missing and report["unexpected"] == extra
    if scenario == "mixed_versions":
        assert not tool.describe([first, first], 0, manifest)["checks"]["parsed"]


def test_print_answers_never_parse_their_own_inputs(monkeypatch):
    def unexpected(*args):
        pytest.fail("正解の作成中に解析を呼び出した")

    monkeypatch.setattr(tool, "_documents", unexpected)
    monkeypatch.setattr(tool.pharmacy_jahis_rx, "parse_rx", unexpected)
    monkeypatch.setattr(tool.pharmacy_jahis_rx, "parse_lines", unexpected)
    monkeypatch.setattr(tool.pharmacy_techo, "parse", unexpected)
    for name in tool.R09_SCENARIOS:
        count = len(tool.r09_scenario(name)["symbols"])
        manifest = tool._r09_manifest(name, None, [73] * count)
        assert tool._counts(tool._expected(manifest).documents) == manifest["counts"]
    names = tool.COMPLEX_CASE_NAMES
    manifest = tool._complex_manifest(names, None, [73] * len(names))
    assert tool._counts(tool._expected(manifest).documents) == {"prescriptions": 7, "rps": 8, "drugs": 10}


@pytest.mark.parametrize("name,field", [
    ("split_separate", "round"), ("multi_independent", "amount"), ("mixed_paper_book", "restriction"),
    ("correction_and_book", "patient"), ("correction_and_book", "book"), ("combined", "portions"),
    ("one_pack", "supplement"), ("injection", "unit"), ("topical_mix", "site"),
    ("crush", "amount"), ("powder_mix", "portions"), ("narcotic_pca", "rate"),
])
def test_same_bytes_and_counts_cannot_hide_an_incorrect_value(monkeypatch, name, field):
    if name in tool.R09_SCENARIOS:
        data = [p for p, _ in tool.r09_scenario(name)["symbols"]]
        manifest = tool._r09_manifest(name, 0.25, [73] * len(data))
    else:
        data = [tool.complex_cases([name])[0]["payload"]]
        manifest = tool._complex_manifest([name], 0.25, [73])
    module, attr = (tool.pharmacy_techo, "parse") if field == "book" else (tool.pharmacy_jahis_rx, "parse_lines")
    parse = getattr(module, attr)

    def wrong(document):
        parsed = parse(document)
        order = parsed["prescriptions"][0]
        drug = order["rps"][0]["drugs"][0]
        if field == "book":
            order["dispensed_on"] = "2026-12-17"
        elif field == "patient":
            parsed["patient"]["birth_date"] = "1955-01-02"
        elif field == "round":
            parsed["source"]["split"]["current"] = 1
        elif field == "restriction":
            parsed["source"]["rps"][0]["drugs"][0]["change_restrictions"] = []
        elif field == "portions":
            parsed["source"]["rps"][0]["drugs"][0]["portions"].reverse()
        elif field == "supplement":
            parsed["source"]["rps"][0]["drugs"][1]["supplements"].clear()
        elif field == "site":
            parsed["source"]["rps"][0]["usage_supplements"][0]["text"] = "右前腕"
        elif field == "rate":
            note = parsed["source"]["rps"][0]["usage_supplements"][0]
            note["text"] = note["text"].replace("0.5mL/h", "5mL/h")
        else:
            drug[field] = "20" if field == "amount" else "mL"
        return parsed

    monkeypatch.setattr(module, attr, wrong)
    report = tool.describe(data, 0, manifest)
    assert report["checks"]["raw_bytes"] and report["checks"]["counts"] and report["checks"]["parsed"]
    assert not report["checks"]["details"] and not report["matches_expected"] and "合成" not in repr(report)
