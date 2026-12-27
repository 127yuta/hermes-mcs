#!/usr/bin/env python3
"""お薬手帳と院外処方箋の QR の読み取りを、導入先の Mac で確かめる道具。

「self-test」は合成した手帳の QR 計 10 個と院外処方箋の QR 1 個を 1 枚ずつ画像にし、Mac で読み取る。
元のバイト列、手帳 6 文書と処方箋 1 文書の解析、転記する項目、患者不一致時の停止を確かめ、全件成功時だけ 0 で終わる。
撮影した写真の品質や、複数の QR を 1 枚の写真から読めるかどうかは別に確かめる。
``page`` は完全に合成の内容の QR を A4 に 1・3・6 個並べた印刷用のページと、元のバイト列の指紋を作る。
``read`` は写真 1 枚の QR を macOS の標準機能で読み、版の行・レコードの番号ごとの件数と列の数・薬と用法の
コードの種別の件数・コードの個数・バイト数・患者の情報の有無と、QR の構造的連接（何枚目・全体の枚数）だけを
出す。``documents`` は写真の受付と同じ部品で手帳・院外処方箋を組み立てて読んだ結果で、読めなければ理由の符号と、
合わなかった決まりの名前（``rule``）とレコード番号（``record``）だけを出す。氏名・薬の名前・コードの値・医療機関名は出さない。写真も読んだ中身も保存しない。実際の患者の QR は、導入先の Mac の中だけで扱う。

    python3 scripts/development/check_pharmacy_qr.py self-test
    python3 scripts/development/check_pharmacy_qr.py page --codes 6 --out <空のフォルダ>
    python3 scripts/development/check_pharmacy_qr.py read <写真> [--expect <フォルダ>/expected.json]

導入先で確かめる項目（読み取りを有効にする前）:
- 合成のページを ``--expect`` 付きで読み、全件の ``matches_expected`` が true で、``expected_not_read`` が空になる。
- この道具では QR の符号化モードを指定できない。レセコンで架空の患者の薬剤情報提供書を印刷して撮り、
  版の行が読め、レコードの件数がレセコンの画面と合い、``error`` が出ないことを確かめる。
- 分割されたデータを撮った時、``split`` がそろい、``structured_append`` が ``unknown`` でないかを書き留める。
"""
from __future__ import annotations

import argparse
import base64
from collections import defaultdict, deque
import hashlib
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
import _mcs_path  # noqa: E402,F401
import local_chat_qr  # noqa: E402
import pharmacy_jahis  # noqa: E402
import pharmacy_jahis_rx  # noqa: E402
import pharmacy_techo  # noqa: E402

# 登録用の QR（mcs/ops/setup/remote_registration.py）と同じ描き方。符号化モードは CIQRCodeGenerator が選ぶ。
_GENERATE = r"""ObjC.import("AppKit");
ObjC.import("Quartz");
const data = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile;
const qr = $.CIFilter.filterWithName("CIQRCodeGenerator");
qr.setValueForKey(data, "inputMessage");
qr.setValueForKey($("M"), "inputCorrectionLevel");
const bitmap = qr.outputImage;
const side = Math.round(bitmap.extent.size.width);
if (!(side > 20 && side <= 177)) throw Error("QR");
const scale = 8;
const size = (side + 8) * scale;
const code = $.NSImage.alloc.initWithSize($.NSMakeSize(size, size));
code.lockFocus;
$.NSColor.whiteColor.setFill;
$.NSRectFill($.NSMakeRect(0, 0, size, size));
$.NSGraphicsContext.currentContext.imageInterpolation = $.NSImageInterpolationNone;
$.NSCIImageRep.imageRepWithCIImage(bitmap).drawInRect($.NSMakeRect(scale * 4, scale * 4, scale * side, scale * side));
code.unlockFocus;
const png = $.NSBitmapImageRep.imageRepWithData(code.TIFFRepresentation).representationUsingTypeProperties(4, $({}));
$.NSFileHandle.fileHandleWithStandardOutput.writeData(png);"""

_HEAD = "JAHISTC08,1"
_PHARMACY = "11,合成薬局 本店,13,4,9000001,,,,1"


def _rp(number, name, amount, unit, code, usage, quantity, form="1", dose_unit="日分"):
    return [f"201,{number},{name},{amount},{unit},2,{code},1,,,", f"301,{number},{usage},{quantity},{dose_unit},{form},1,,1"]


def _dispensing(date, institution, doctor, rps):
    return [f"5,{date},1", _PHARMACY, "15,合成 薬剤師,,1", f"51,{institution},13,1,9100001,1",
            f"55,{doctor},内科,1", *rps]


def _encode(lines):
    return ("\r\n".join(lines) + "\r\n").encode("cp932")


def _split(lines, cuts, data_id):
    """3.2.9 (3): レコードの境目で分け、どの片にも版と分割制御を付ける。"""
    head, body = lines[0], lines[1:]
    edges = [0, *cuts, len(body)]
    total = len(edges) - 1
    return [_encode([head, *body[a:b], f"911,{data_id},{total},{seq}"])
            for seq, (a, b) in enumerate(zip(edges, edges[1:]), 1)]


def samples(codes: int) -> list[bytes]:
    """合成 花子の、架空の医療機関・薬・コードだけのデータ。1・3・6 個のどれか。"""
    patient = "1,合成 花子,2,S300101,,,,,,,ゴウセイ ハナコ"
    small = [_HEAD, patient, *_dispensing("R061201", "合成医療法人 合成病院", "合成 医師",
                                          _rp(1, "合成薬A錠5mg", 2, "錠", "690000001", "【分２ 朝夕食後服用】", 14))]
    if codes == 1:
        return [_encode(small)]
    many = [_HEAD, patient, *_dispensing("R061201", "合成医療法人 合成病院", "合成 医師", [
        *_rp(1, "合成薬A錠5mg", 2, "錠", "690000001", "【分２ 朝夕食後服用】", 14),
        *_rp(2, "ｺﾞｳｾｲﾔｸB ｻﾝ", "1.5", "g", "690000002", "【分３ 毎食後服用】", 14),
        *_rp(3, "合成薬C軟膏", 10, "g", "690000003", "【患部に塗布】", 1, form="5", dose_unit="調剤"),
        *_rp(4, "合成薬D錠", 1, "錠", "690000004", "【疼痛時】", 10, form="3", dose_unit="回分")])]
    if codes == 3:
        return [_encode(small), *_split(many, [6], "90000000000001")]
    second = [_HEAD, *_dispensing("20241210", "合成クリニック", "合成 皮膚科医",
                                  _rp(1, "合成薬E外用液", 20, "mL", "690000005", "【１日２回 塗布】", 1,
                                      form="5", dose_unit="調剤"))]
    return [_encode(small), *_split(many, [4, 8], "90000000000001"), *_split(second, [3], "90000000000002")]


def _qr_png(payload):
    done = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", _GENERATE], input=payload,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60, check=True)
    return done.stdout


def page(codes, out):
    """A4 1 枚に並べた印刷用の HTML と、元のバイト列の指紋（expected.json）を書く。"""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise SystemExit("空のフォルダを指定してください")
    payloads = samples(codes)
    columns = 1 if codes == 1 else 2 if codes <= 4 else 3
    cells = "".join(f'<figure><img alt="合成の QR {i}" src="data:image/png;base64,'
                    f'{base64.b64encode(_qr_png(p)).decode()}"><figcaption>{i}（{len(p)} バイト）</figcaption></figure>'
                    for i, p in enumerate(payloads, 1))
    (out / "page.html").write_text(
        "<!DOCTYPE html><html lang=ja><meta charset=utf-8><title>合成の QR</title><style>"
        "@page{size:A4;margin:12mm}body{margin:0;font:10pt sans-serif}"
        f"main{{display:grid;grid-template-columns:repeat({columns},1fr);gap:8mm}}"
        "figure{margin:0;text-align:center}img{width:100%;image-rendering:pixelated}"
        f"</style><h1>合成のお薬手帳 QR（{codes} 個・実在の患者ではありません）</h1><main>{cells}</main></html>",
        encoding="utf-8")
    expected = [{"bytes": len(p), "sha256": hashlib.sha256(p).hexdigest()} for p in payloads]
    (out / "expected.json").write_text(json.dumps(expected, ensure_ascii=False, indent=1), encoding="utf-8")
    return len(payloads)


def _failure(error):
    """理由の符号と、合わなかった決まりの名前・レコード番号。値は例外に入っていない。"""
    return {"error": error.reason, **{key: value for key, value in (("rule", error.rule), ("record", error.record))
                                      if value is not None}}


def _documents(payloads, appends):
    """受付と同じ部品で組み立てて読む。1 件ごとに読めたか、足りない片の数か、読めない理由。"""
    results, parts, pieces = [], [], []
    for payload, append in zip(payloads, appends):
        try:
            piece = pharmacy_jahis.piece(payload, append)
        except pharmacy_jahis.JahisError as error:
            results.append({"format": pharmacy_jahis.identify(payload), **_failure(error)})
            continue
        if piece is not None:
            if piece not in pieces:
                pieces.append(piece)
        elif pharmacy_techo.is_techo(payload):
            try:
                parts.append(pharmacy_techo.read_part(payload))
            except pharmacy_techo.TechoError as error:
                results.append({"format": "techo", **_failure(error)})
    collected = pharmacy_jahis.collect(pieces)
    rx_groups = []
    for members in collected["documents"]:
        if pharmacy_jahis.identify(next(part for part in members if part.index == 0).raw) != "techo":
            rx_groups.append(members)
            continue
        try:  # QR の構造的連接でつないだ手帳は、つないだ全体を 1 片として読む
            parts.append(pharmacy_techo.read_part(pharmacy_jahis.assemble(members),
                                                  limit=pharmacy_techo.MAX_TEXT_BYTES))
        except pharmacy_jahis.JahisError as error:
            results.append({"format": "techo", **_failure(error)})
    assembled = pharmacy_techo.assemble(parts)
    for read, documents, missing in ((pharmacy_techo.parse, assembled["documents"], assembled["missing"]),
                                     (pharmacy_jahis_rx.parse_rx, rx_groups, collected["missing"])):
        name = "techo" if read is pharmacy_techo.parse else "rx"
        for document in documents:
            try:
                read(document)
                results.append({"format": name, "read": True})
            except pharmacy_jahis.JahisError as error:
                results.append({"format": name, **_failure(error)})
        # QR の構造的連接の足りない片は、手帳か処方箋かを先頭の片で決めるまで区別しない。
        results.extend({"format": name if name == "techo" else "qr_append", "missing": count}
                       for count in missing.values())
    results.extend({"format": "techo", "error": "split", "rule": "split_conflict"} for _ in assembled["rejected_ids"])
    results.extend({"format": "techo", "error": "too_large", "rule": "size"} for _ in assembled["rejected_digests"])
    return results


def describe(payloads, unreadable, expected=None, appends=None):
    """読んだコードの形だけを並べる。中身の文字・コードの値は載せない。``appends`` は構造的連接（無ければ None）。"""
    report = {"codes": len(payloads) + unreadable, "without_raw_bytes": unreadable, "items": [],
              "documents": _documents(payloads, appends or [None] * len(payloads))}
    # 同じ内容が複数あれば、読み取れた 1 個につき期待する番号を 1 つだけ使う。
    remaining = defaultdict(deque)
    for index, entry in enumerate(expected or (), 1):
        remaining[entry["sha256"]].append(index)
    for payload in payloads:
        item = {"techo": False, "bytes": len(payload)}
        if pharmacy_techo.is_techo(payload):
            try:
                item = {"techo": True, **pharmacy_techo.summary(payload)}
            except pharmacy_techo.TechoError as error:
                item = {"techo": True, "bytes": len(payload), **_failure(error)}
        if expected is not None:
            indexes = remaining.get(hashlib.sha256(payload).hexdigest())
            if indexes is not None or pharmacy_jahis.identify(payload):
                item["matches_expected"] = bool(indexes)
            if indexes:
                indexes.popleft()
        report["items"].append(item)
    if expected is not None:
        report["expected_not_read"] = sorted(i for indexes in remaining.values() for i in indexes)
    return report


def _prescription_sample():
    """手帳と同様、架空の処方箋だけを使う。院外処方箋の末尾は改行に続けて EOF。"""
    return _encode([
        "JAHIS11", "1,1,9100003,12,合成診療所", "2,,合成住所", "3,000-000-0022,,",
        "4,1,,合成科", "5,,,合成 医師", "11,,合成 空,", "12,2", "13,4100817",
        "22,99989898", "23,TESTPOLICY,TESTID,1,01", "27,99000004,9988991", "51,5081217",
        "101,1,1,,8", "111,1,1,,１日２回朝夕食後　服用,2", "201,1,1,1,2,690000001,,2,1,錠",
    ]) + b"\x1a"


def _check_prescription(data):
    patient = {"name": "合成 空", "birth_date": "1998-08-17"}
    known = {"690000001": {"name": "合成薬A錠", "unit": "錠", "form_code": "1",
                           "generic_name": "合成成分A", "generic": False}}
    parsed = pharmacy_jahis_rx.parse_rx(data)
    result = pharmacy_jahis_rx.build(parsed, patient, known, {})
    other = pharmacy_jahis_rx.build(parsed, dict(patient, birth_date="2000-01-01"), known, {})
    drafts = result["drafts"]
    record = drafts[0]["record"] if len(drafts) == 1 else {}
    lines = record.get("lines", [])
    correct = (result["patient"] == "match" and not result["blocked"] and record.get("issued_on") == "2026-12-17"
               and len(lines) == 1 and lines[0]["drug_name"] == known["690000001"]["name"]
               and lines[0]["days"] == 8 and lines[0]["dosage"]["amount"] == "2" and bool(lines[0]["usage"]))
    return {"fields": correct, "mismatch_stopped": bool(other["blocked"])}


def self_test():
    """合成した PNG を 1 枚ずつ読み、分割された文書も最後まで組み立てる。"""
    results = []
    cases = [(samples(n), "techo", count) for n, count in ((1, 1), (3, 2), (6, 3))]
    for codes, kind, count in [*cases, ([_prescription_sample()], "rx", 1)]:
        symbols = []
        exact = True
        for code in codes:
            found, unreadable = local_chat_qr.extract(_qr_png(code))
            symbols.extend(found)
            if unreadable or len(found) != 1 or found[0].data != code:
                exact = False
        documents = _documents([s.data for s in symbols], [s.append for s in symbols])
        checks = {"exact": exact,
                  "parsed": documents == [{"format": kind, "read": True}] * count}
        if kind == "rx" and all(checks.values()):
            checks.update(_check_prescription(symbols[0].data))
        results.append({"format": kind, "codes": len(codes), "documents": sum(d.get("read") is True for d in documents),
                        "checks": checks, "ok": all(checks.values())})
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("self-test", help="手帳と院外処方箋の合成画像 11 枚を作り、その場で読み取って照合する")
    making = sub.add_parser("page", help="合成の QR を並べた印刷用のページを作る")
    making.add_argument("--codes", type=int, choices=(1, 3, 6), default=6)
    making.add_argument("--out", required=True)
    reading = sub.add_parser("read", help="写真 1 枚の QR を読み、形だけを出す")
    reading.add_argument("image")
    reading.add_argument("--expect")
    args = parser.parse_args(argv)
    if args.command == "self-test":
        try:
            results = self_test()
        except local_chat_qr.QrError as error:
            print(json.dumps({"error": error.reason}))
            return 1
        except (OSError, subprocess.SubprocessError):
            print(json.dumps({"error": "qr_generation_failed"}))
            return 1
        print(json.dumps(results, indent=1))
        return 0 if all(case["ok"] for case in results) else 1
    if args.command == "page":
        print(f"{page(args.codes, args.out)} 個のコードを書きました")
        return 0
    expected = json.loads(Path(args.expect).read_text(encoding="utf-8")) if args.expect else None
    try:
        symbols, unreadable = local_chat_qr.extract(Path(args.image).read_bytes())
    except local_chat_qr.QrError as error:
        print(json.dumps({"error": error.reason}))
        return 1
    report = describe([symbol.data for symbol in symbols], unreadable, expected, [symbol.append for symbol in symbols])
    # 構造的連接: 何枚目（0 から）と全体の枚数。パリティは中身から計算される値なので出さない。
    report["structured_append"] = [list(s.append[:2]) if isinstance(s.append, tuple) else s.append or "none"
                                   for s in symbols]
    print(json.dumps(report, ensure_ascii=False, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
