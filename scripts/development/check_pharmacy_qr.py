#!/usr/bin/env python3
"""お薬手帳と院外処方箋の合成 QR を印刷し、Mac で読み取った結果を照合する道具。

「self-test」は合成した手帳の QR 計 10 個と院外処方箋の QR 1 個を 1 枚ずつ画像にし、Mac で読み取る。
元のバイト列、手帳 6 文書と処方箋 1 文書の解析、転記する項目、患者不一致時の停止を確かめ、全件成功時だけ 0 で終わる。
撮影した写真の品質や、複数の QR を 1 枚の写真から読めるかどうかは別に確かめる。
``page`` は手帳の QR を A4 に 1・3・6 個、または院外処方箋の QR を 1 個並べた合成見本を作る。
指定なしなら大きな見本。--cell-mm 0.25 は読み取りにくい小さな印字の試験用。手帳の実寸は導入先で測る。
``read`` は写真 1 枚の QR を macOS の標準機能で読み、版の行・レコードの番号ごとの件数と列の数・薬と用法の
コードの種別の件数・コードの個数・バイト数・患者の情報の有無と、QR の構造的連接（何枚目・全体の枚数）だけを
出す。``documents`` は写真の受付と同じ部品で手帳・院外処方箋を組み立てて読んだ結果で、読めなければ理由の符号と、
合わなかった決まりの名前（``rule``）とレコード番号（``record``）だけを出す。氏名・薬名・コードの値・
医療機関名や指紋は出さない。写真も読んだ中身も保存しない。試験には架空の患者だけを使う。

    python3 scripts/development/check_pharmacy_qr.py self-test
    python3 scripts/development/check_pharmacy_qr.py page --codes 6 --out <空のフォルダ>
    python3 scripts/development/check_pharmacy_qr.py page --format rx --codes 1 --cell-mm 0.25 --out <空のフォルダ>
    python3 scripts/development/check_pharmacy_qr.py read <写真> [--expect <フォルダ>/expected.json]

導入先で確かめる項目（読み取りを有効にする前）
- 用紙の100 mmの線と、白い余白を除いた各QR本体を紙面の番号順に測る。上の1個の例なら read に
  --scale-percent 100 --ruler-mm 99.5 --widths-mm 18.25 --quiet-zone intact を追加。余白が欠けたら cropped。
  実測欄の空白は未測定。倍率や寸法のずれは読取成否と分けて記録し、寸法を自動補正しない。
- --expect を付けると、個数とバイト列、分割、解析、件数、明細を checks で個別に示す。不一致は終了値1。
  旧版の期待ファイルにバイト数の指定もあれば照合する。未検出で確認できない項目や、独立した正解を
  特定できない項目は null とし、明細の合格には使わない。
- この道具では QR の符号化モードを指定できない。レセコンで架空の患者の薬剤情報提供書を印刷して撮り、
  版の行が読め、レコードの件数がレセコンの画面と合い、``error`` が出ないことを確かめる。
- 分割されたデータを撮った時、``split`` がそろい、``structured_append`` が ``unknown`` でないかを書き留める。
"""
from __future__ import annotations

import argparse
import base64
from collections import Counter, defaultdict, deque
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import sys
from typing import NamedTuple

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
// CI が加えた白枠を本体に数えない。対角線の最初の黒が隅の切り出しシンボル。
const pixels = $.NSBitmapImageRep.alloc.initWithCIImage(bitmap);
let inset = 0;
while (inset <= 4) {
  const color = pixels.colorAtXY(inset, inset).colorUsingColorSpace($.NSColorSpace.genericGrayColorSpace);
  if (color.alphaComponent > 0.5 && color.whiteComponent < 0.5) break;
  inset++;
}
const modules = side - inset * 2;
if (inset > 4 || modules < 21 || modules > 177 || (modules - 21) % 4) throw Error("QR");
const scale = 8;
const size = (modules + 8) * scale;
const offset = (4 - inset) * scale;
const code = $.NSImage.alloc.initWithSize($.NSMakeSize(size, size));
code.lockFocus;
$.NSColor.whiteColor.setFill;
$.NSRectFill($.NSMakeRect(0, 0, size, size));
$.NSGraphicsContext.currentContext.imageInterpolation = $.NSImageInterpolationNone;
$.NSCIImageRep.imageRepWithCIImage(bitmap).drawInRect($.NSMakeRect(offset, offset, scale * side, scale * side));
code.unlockFocus;
const png = $.NSBitmapImageRep.imageRepWithData(code.TIFFRepresentation).representationUsingTypeProperties(4, $({}));
const out = $.NSFileHandle.fileHandleWithStandardOutput;
out.writeData($(String(modules) + "\n").dataUsingEncoding($.NSUTF8StringEncoding));
out.writeData(png);"""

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


def _answer(kind, codes):
    """合成原本とは独立した解析直後の正解。未記載の指示を補った場合も検出する。"""
    if kind == "rx":
        drug = {"name": "", "code_type": "receipt", "code": "690000001", "amount": "2", "unit": "錠",
                "potency": False, "supplements": [], "instructions": [], "prep": []}
        usage = {"name": "１日２回朝夕食後　服用", "quantity": 8, "unit": "日分", "form": "1", "frequency": "2"}
        block = {"drugs": [drug], "usage": usage, "instructions": [], "prep": []}
        order = {"institution": {"name": "合成診療所"}, "prescriber": "合成 医師", "department": "合成科",
                 "issued_on": "2026-12-17", "rps": [block], "instructions": [], "prep": []}
        return [{"format": "rx", "version": "11", "prescriptions": [order],
                 "source": {"institution_code": "1219100003", "expires_on": None, "refill_count": None,
                            "split": None, "residual_instruction": None, "note_divided": False, "note_prep": [],
                            "rps": [{"rp_no": 1, "form": "1", "form_name": None, "quantity": 8,
                                     "code_type": "1", "code": None, "split_total": None, "split_current": None,
                                     "usage_supplements": [],
                                     "drugs": [{"seq": 1, "portions": None, "portion_codes": None,
                                                "portions_conflict": None, "single": None, "single_count": None,
                                                "conversion": None, "supplements": [],
                                                "change_restrictions": [], "brand_preference": False}]}]},
                 "patient": {"name": "合成 空", "birth_date": "1998-08-17", "kana": ""}}]

    def book(date, hospital, doctor, rps, *, patient=True):
        order = {"dispensed_on": date, "dispensing_no": 1, "department": "内科", "prescriber": doctor, "rps": rps,
                 "creator_verified": True, "omitted": {},
                 "pharmacy": {"name": "合成薬局 本店", "prefecture": "13", "table": "4", "code": "9000001"},
                 "institution": {"name": hospital, "prefecture": "13", "table": "1", "code": "9100001"}}
        person = {"name": "合成 花子", "birth_date": "1955-01-01", "kana": "ゴウセイ ハナコ"}
        return {"version": "08", "output_class": "1", "patient": person if patient else None,
                "prescriptions": [order], "dispensing_count": 1, "skipped": 0, "unknown": 0}

    def rp(number, name, code, amount, unit, usage, count, dose_unit, form):
        return {"rp_no": number,
                "drugs": [{"name": name, "code_type": "receipt", "code": code, "amount": amount, "unit": unit,
                           "supplements": []}],
                "usage": {"name": usage, "quantity": count, "unit": dose_unit, "form": form,
                          "code_type": "1", "code": None, "supplements": []}}

    def first():
        return rp(1, "合成薬A錠5mg", "690000001", "2", "錠", "【分２ 朝夕食後服用】", 14, "日分", "1")

    small = book("2024-12-01", "合成医療法人 合成病院", "合成 医師", [first()])
    many = book("2024-12-01", "合成医療法人 合成病院", "合成 医師", [
        first(),
        rp(2, "ｺﾞｳｾｲﾔｸB ｻﾝ", "690000002", "1.5", "g", "【分３ 毎食後服用】", 14, "日分", "1"),
        rp(3, "合成薬C軟膏", "690000003", "10", "g", "【患部に塗布】", 1, "調剤", "5"),
        rp(4, "合成薬D錠", "690000004", "1", "錠", "【疼痛時】", 10, "回分", "3")])
    second = book("2024-12-10", "合成クリニック", "合成 皮膚科医", [
        rp(1, "合成薬E外用液", "690000005", "20", "mL", "【１日２回 塗布】", 1, "調剤", "5")], patient=False)
    return {1: [small], 3: [small, many], 6: [small, many, second]}[codes]


def _counts(documents):
    """明細の配列自体が欠けている場合、観測した0件に変えない。"""
    counts = {}
    rows = documents
    for key in ("prescriptions", "rps", "drugs"):
        if any(not isinstance(row, dict) or not isinstance(row.get(key), list) for row in rows):
            return None
        rows = [child for row in rows for child in row[key]]
        counts[key] = len(rows)
    return counts


def _canonical(value):
    """辞書のキー順だけを揃える。真偽値と数値、欠落と空欄、明細の並びを区別する。"""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _sample_codes(kind, codes):
    if kind == "techo" and type(codes) is int and codes in (1, 3, 6):
        return samples(codes)
    if kind == "rx" and type(codes) is int and codes == 1:
        return [_prescription_sample()]
    raise ValueError("sample")


def _render(payload):
    """画面の画素密度に影響されないセル数と、白枠を四方に4セルずつ付けたPNG。"""
    done = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", _GENERATE], input=payload,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60, check=True)
    count, _, image = done.stdout.partition(b"\n")
    if (not count.isdigit() or len(count) > 3 or int(count) not in range(21, 178, 4)
            or not image.startswith(b"\x89PNG\r\n\x1a\n")):
        raise local_chat_qr.QrError("qr_generation_failed")
    return int(count), image


def _qr_png(payload):
    return _render(payload)[1]


_COLUMNS = {1: 1, 3: 2, 6: 3}
_RULER_MM = 100


def _positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _manifest(kind, codes, cell_mm, modules):
    """紙面の番号順。見本の指定と寸法だけで、照合用のバイト列や明細はその場で再現する。"""
    if len(modules) != codes or (cell_mm is not None and not _positive(cell_mm)):
        raise ValueError("layout")
    columns = _COLUMNS[codes]
    room = (210 - 2 * 12 - (columns - 1) * 8) / columns
    symbols = []
    for count in modules:
        if type(count) is not int or count not in range(21, 178, 4):
            raise ValueError("modules")
        pitch = cell_mm if cell_mm is not None else room / (count + 8)
        if pitch > room / (count + 8) or round(pitch, 6) == 0:
            raise ValueError("layout")
        symbols.append({"modules": count, "cell_mm": round(pitch, 6), "body_mm": round(count * pitch, 6),
                        "quiet_mm": round(4 * pitch, 6), "image_mm": round((count + 8) * pitch, 6)})
    profile = "large" if cell_mm is None else "stress" if cell_mm == 0.25 else "custom"
    return {"schema": "synthetic-qr-1", "format": kind, "codes": codes, "counts": _counts(_answer(kind, codes)),
            "print": {"paper": "A4", "head": _HEAD if kind == "techo" else "JAHIS11",
                      "profile": profile, "cell_mm": cell_mm, "quiet_cells": 4,
                      "scale_percent": 100, "ruler_mm": _RULER_MM, "symbols": symbols}}


def page(codes, out, *, kind="techo", cell_mm=None):
    """A4の印刷見本と、正解を再現するための指定（expected.json）を書く。"""
    payloads = _sample_codes(kind, codes)
    if cell_mm is not None and not _positive(cell_mm):
        raise ValueError("layout")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise SystemExit("空のフォルダを指定してください")
    modules, images = zip(*(_render(p) for p in payloads), strict=True)
    expected = _manifest(kind, codes, cell_mm, modules)
    layout = expected["print"]
    label = "お薬手帳" if kind == "techo" else "院外処方箋"
    profile = {"large": "大きな見本", "stress": "負荷例", "custom": "指定寸法"}[layout["profile"]]
    cells = []
    for i, (p, image, spec) in enumerate(zip(payloads, images, layout["symbols"], strict=True), 1):
        cells.append(
            f'<figure><img alt="合成の QR {i}" style="width:{spec["image_mm"]}mm" src="data:image/png;base64,'
            f'{base64.b64encode(image).decode()}"><figcaption>{i}（{len(p)} バイト）{spec["modules"]} セル<br>'
            f'本体 {spec["body_mm"]:g} mm・{spec["cell_mm"]:g} mm/セル<br>実測 ______ mm</figcaption></figure>')
    (out / "page.html").write_text(
        "<!DOCTYPE html><html lang=ja><meta charset=utf-8><title>合成の QR</title><style>"
        "@page{size:A4;margin:12mm}body{margin:0;font:10pt/1.4 sans-serif}h1{margin:0;font-size:14pt}"
        f"hr{{margin:3mm 0;width:{_RULER_MM}mm;border:0;border-top:1pt solid}}"
        f"main{{display:grid;grid-template-columns:repeat({_COLUMNS[codes]},1fr);gap:8mm}}"
        "figure{margin:0;text-align:center;break-inside:avoid}img{display:block;margin:auto;image-rendering:pixelated}"
        f"</style><h1>合成の{label} QR（{codes} 個・{profile}）実在の患者ではありません</h1>"
        "<p>A4・倍率100%で印刷。ヘッダーとフッターを外し、周囲4セルの白い余白を除いて本体幅を測ります。</p>"
        f"<hr><p>上の線 {_RULER_MM} mm　実測 ______ mm　印刷倍率 ______ %　余白欠け　あり・なし</p>"
        f"<main>{''.join(cells)}</main></html>",
        encoding="utf-8")
    (out / "expected.json").write_text(json.dumps(expected, ensure_ascii=False, indent=1), encoding="utf-8")
    return len(payloads)


def _failure(error):
    """理由の符号と、合わなかった決まりの名前・レコード番号。値は例外に入っていない。"""
    return {"error": error.reason, **{key: value for key, value in (("rule", error.rule), ("record", error.record))
                                      if value is not None}}


def _documents(payloads, appends):
    """受付と同じ部品で読む。外に出せる集計と、比較にだけ使う明細を分けて返す。"""
    results, parts, pieces, details = [], [], [], []
    unrelated = 0
    for payload, append in zip(payloads, appends, strict=True):
        try:
            piece = pharmacy_jahis.piece(payload, append)
        except pharmacy_jahis.JahisError as error:
            results.append({"format": pharmacy_jahis.identify(payload), **_failure(error)})
            continue
        if piece is None and pharmacy_techo.is_techo(payload):
            piece = pharmacy_jahis.Part(payload)
        if piece is None:
            unrelated += 1
        else:
            pieces.append(piece)
    collected = pharmacy_jahis.collect(pieces)
    rx_groups = []
    for members in collected["documents"]:
        kind = "qr_append"
        try:
            # 版の行や2バイト文字の途中でも分かれる。連接を復元してから形式と911を調べる。
            data = pharmacy_jahis.assemble(members)
            kind = pharmacy_jahis.identify(data)
            if kind == "techo":
                parts.append(pharmacy_techo.read_part(data, limit=pharmacy_techo.MAX_TEXT_BYTES))
            elif kind == "rx":
                rx_groups.append(pharmacy_jahis_rx.read_lines(data))
            else:
                unrelated += len(members)
        except pharmacy_jahis.JahisError as error:
            results.append({"format": kind, **_failure(error)})
    assembled = pharmacy_techo.assemble(parts)
    groups = defaultdict(list)
    for part in parts:
        if part.split:
            data_id, total, seq = part.split
            groups[data_id].append([total, seq])
    for name, read, documents in (("techo", pharmacy_techo.parse, assembled["documents"]),
                                  ("rx", pharmacy_jahis_rx.parse_lines, rx_groups)):
        seen = set()
        for document in documents:
            try:
                parsed = read(document)
                digest = parsed.get("digest")
                if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
                    raise pharmacy_jahis.JahisError("malformed", rule="document_digest")
                if digest in seen:
                    continue
                seen.add(digest)
                # 識別値は重複の判定にだけ使う。解析結果を下書きへ変換する前の全欄を比較する。
                details.append({key: value for key, value in parsed.items() if key != "digest"})
                results.append({"format": name, "read": True})
            except pharmacy_jahis.JahisError as error:
                results.append({"format": name, **_failure(error)})
    for name, source in (("techo", assembled), ("qr_append", collected)):
        results.extend({"format": name, "missing": count} for count in source["missing"].values())
    if collected["needs_head"]:
        results.append({"format": "qr_append", "needs_head": True})
    results.extend({"format": "qr_append", "error": "split", "rule": "append_conflict"}
                   for _ in range(collected["rejected"]))
    results.extend({"format": "techo", "error": "split", "rule": "split_conflict"} for _ in assembled["rejected_ids"])
    large = len(assembled["rejected_digests"]) + assembled["rejected_too_large"]
    results.extend({"format": "techo", "error": "too_large", "rule": "size"} for _ in range(large))
    return {"documents": results, "counts": _counts(details), "needs_head": collected["needs_head"],
            "other_codes": unrelated, "split_911": sorted(sorted(group) for group in groups.values())}, details


def _hashes(payloads):
    return [hashlib.sha256(p).hexdigest() for p in payloads]


class _Expected(NamedTuple):
    hashes: list
    lengths: list
    appends: list | None
    groups: list | None
    documents: list | None
    layout: dict | None


def _valid_position(position):
    return (isinstance(position, list) and len(position) == 2 and all(type(v) is int for v in position)
            and 2 <= position[1] <= 16 and 0 <= position[0] < position[1])


def _expected(value):
    """新しい用紙は合成例の指定だけを読む。旧版は指紋の順と個数を維持する。"""
    layout = positions = None
    if isinstance(value, list):
        if not 1 <= len(value) <= local_chat_qr.MAX_CODES:
            raise ValueError("count")
        hashes = [item["sha256"] for item in value]
        if not all(re.fullmatch("[0-9a-f]{64}", digest) for digest in hashes):
            raise ValueError("digest")
        lengths = [item.get("bytes") for item in value]
        if any("bytes" in item and (type(n) is not int or n <= 0) for item, n in zip(value, lengths, strict=True)):
            raise ValueError("bytes")
        # CIQRCodeGenerator で作れない連接は、合成片の位置と総数を独立に指定できる。
        if any("structured_append" in item for item in value):
            positions = [item["structured_append"] for item in value]
            if not all(p == "none" or _valid_position(p) for p in positions):
                raise ValueError("append")
        codes = len(value)
        if codes in _COLUMNS and Counter(hashes) == Counter(_hashes(samples(codes))):
            kind = "techo"
        elif hashes == _hashes([_prescription_sample()]):
            kind = "rx"
        else:
            # 旧版にない明細・分割の正解を読取結果から補わない。
            return _Expected(hashes, lengths, positions, None, None, None)
    else:
        kind, codes = value["format"], value["codes"]
        payloads = _sample_codes(kind, codes)
        hashes, lengths = _hashes(payloads), [len(p) for p in payloads]
        spec = value["print"]
        manifest = _manifest(kind, codes, spec["cell_mm"], [s["modules"] for s in spec["symbols"]])
        if _canonical(value) != _canonical(manifest):
            raise ValueError("manifest")
        layout = manifest["print"]
    totals = {1: (), 3: (2,), 6: (2, 3)}[codes]
    groups = [[[n, i] for i in range(1, n + 1)] for n in totals]
    return _Expected(hashes, lengths, positions or ["none"] * codes, groups, _answer(kind, codes), layout)


def _append_position(append):
    """パリティは中身から計算した値なので出さない。"""
    if append is None:
        return "none"
    if isinstance(append, tuple) and len(append) == 3 and _valid_position(list(append[:2])):
        return list(append[:2])
    return "unknown"


def _compare(report, details, hashes, expected):
    remaining = defaultdict(deque)
    for index, key in enumerate(zip(expected.hashes, expected.lengths, strict=True), 1):
        remaining[key].append(index)
    unexpected = []
    for index, (item, key) in enumerate(zip(report["items"], hashes, strict=True), 1):
        # 旧版のバイト数なしの行は、同じ内容で長さも指定された行の後に使う。
        matches = remaining.get((key, item["bytes"])) or remaining.get((key, None))
        item["matches_expected"] = bool(matches)
        if matches:
            matches.popleft()
        else:
            unexpected.append(index)
    missing = sorted(i for indexes in remaining.values() for i in indexes)
    report.update(expected_codes=len(expected.hashes), expected_not_read=missing, unexpected=unexpected)
    docs = report["documents"]
    checks = {"raw_bytes": not (missing or unexpected or report["without_raw_bytes"]),
              "parsed": all(d.get("read") is True for d in docs) if docs else None,
              "structured_append": None, "split_911": None, "counts": None, "details": None}
    all_observed = len(hashes) == len(expected.hashes) and not report["without_raw_bytes"]
    if expected.appends is not None and hashes and "unknown" not in report["structured_append"]:
        # 同じ個数でも片を別の位置へ付け替えたら不一致。単独QRの過不足は raw_bytes の判定。
        def linked(keys, positions):
            return Counter((k, tuple(pos)) for k, pos in zip(keys, positions, strict=True) if pos != "none")

        actual = linked(hashes, report["structured_append"])
        if actual or all_observed:
            checks["structured_append"] = actual == linked(expected.hashes, expected.appends)
    if expected.groups is not None and (report["split_911"] or (all_observed and checks["parsed"])):
        checks["split_911"] = report["split_911"] == expected.groups
    if expected.documents is not None:
        report["expected_counts"] = _counts(expected.documents)
        if details:
            if report["counts"] is not None:
                checks["counts"] = report["counts"] == report["expected_counts"]
            checks["details"] = Counter(map(_canonical, details)) == Counter(map(_canonical, expected.documents))
    report["checks"] = checks
    report["matches_expected"] = (checks["parsed"] is True and all(result is not False for result in checks.values())
                                  and not report["other_codes"] and "unknown" not in report["structured_append"])


def describe(payloads, unreadable, expected=None, appends=None):
    """読んだコードの形だけを並べる。中身の文字・コードの値は載せない。``appends`` は構造的連接（無ければ None）。"""
    appends = [None] * len(payloads) if appends is None else appends
    report, details = _documents(payloads, appends)
    hashes = _hashes(payloads)
    report.update(codes=len(payloads) + unreadable, no_codes=not payloads and not unreadable,
                  without_raw_bytes=unreadable, items=[],
                  duplicate_codes=len(hashes) - len(set(hashes)),
                  structured_append=[_append_position(a) for a in appends])
    for payload, append in zip(payloads, appends, strict=True):
        item = {"techo": pharmacy_techo.is_techo(payload), "bytes": len(payload)}
        if pharmacy_jahis.identify(payload) == "rx":
            item["rx"] = True
        elif item["techo"] and not isinstance(append, tuple):
            try:
                item = {"techo": True, **pharmacy_techo.summary(payload)}
            except pharmacy_techo.TechoError as error:
                item = {"techo": True, "bytes": len(payload), **_failure(error)}
        report["items"].append(item)
    if expected is not None:
        _compare(report, details, hashes, expected if isinstance(expected, _Expected) else _expected(expected))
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
        report, _ = _documents([s.data for s in symbols], [s.append for s in symbols])
        documents = report["documents"]
        checks = {"exact": exact,
                  "parsed": documents == [{"format": kind, "read": True}] * count}
        if kind == "rx" and all(checks.values()):
            checks.update(_check_prescription(symbols[0].data))
        results.append({"format": kind, "codes": len(codes), "documents": sum(d.get("read") is True for d in documents),
                        "checks": checks, "ok": all(checks.values())})
    return results


def _measurements(args, expected):
    """読取順が入れ替わったり、未検出があったりしても、測定値は印刷した番号に対応させる。"""
    layout = expected.layout if expected else None
    if not layout:
        if any(v is not None for v in (args.scale_percent, args.ruler_mm, args.widths_mm, args.quiet_zone)):
            raise ValueError("layout")
        return None
    symbols = layout["symbols"]
    widths = args.widths_mm or [None] * len(symbols)
    if any(v is not None and not _positive(v) for v in (args.scale_percent, args.ruler_mm, *widths)):
        raise ValueError("measurement")
    return {**layout, "measured_scale_percent": args.scale_percent, "measured_ruler_mm": args.ruler_mm,
            "ruler_delta_mm": round(args.ruler_mm - _RULER_MM, 6) if args.ruler_mm else None,
            "quiet_zone": args.quiet_zone,
            "symbols": [{**spec, "measured_body_mm": width,
                         "measured_cell_mm": round(width / spec["modules"], 6) if width else None,
                         "body_delta_mm": round(width - spec["body_mm"], 6) if width else None}
                        for spec, width in zip(symbols, widths, strict=True)]}


def _error(reason):
    print(json.dumps({"error": reason}))
    return 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("self-test", help="手帳と院外処方箋の合成画像 11 枚を作り、その場で読み取って照合する")
    making = sub.add_parser("page", help="合成の QR を並べた印刷用のページを作る")
    making.add_argument("--codes", type=int, choices=(1, 3, 6), help="手帳は1・3・6個（既定6）、処方箋は1個")
    making.add_argument("--format", choices=("techo", "rx"), default="techo", help="techo は手帳、rx は院外処方箋")
    making.add_argument("--cell-mm", type=float, help="1セルの幅。省略すると大きな見本、0.25 は負荷例")
    making.add_argument("--out", required=True)
    reading = sub.add_parser("read", help="写真 1 枚の QR を読み、形だけを出す")
    reading.add_argument("image")
    reading.add_argument("--expect")
    reading.add_argument("--scale-percent", type=float, help="印刷時に設定した倍率（%%）")
    reading.add_argument("--ruler-mm", type=float, help="100 mmの線の実測値（mm）")
    reading.add_argument("--widths-mm", type=float, nargs="+", help="紙面の番号順で全QRの本体実測幅（余白を除くmm）")
    reading.add_argument("--quiet-zone", choices=("intact", "cropped"), help="全ての余白あり／一部欠け")
    args = parser.parse_args(argv)
    if args.command == "self-test":
        try:
            results = self_test()
        except local_chat_qr.QrError as error:
            return _error(error.reason)
        except (OSError, subprocess.SubprocessError):
            return _error("qr_generation_failed")
        print(json.dumps(results, indent=1))
        return 0 if all(case["ok"] for case in results) else 1
    if args.command == "page":
        codes = args.codes or (6 if args.format == "techo" else 1)
        try:
            page(codes, args.out, kind=args.format, cell_mm=args.cell_mm)
        except (OSError, subprocess.SubprocessError, local_chat_qr.QrError):
            return _error("qr_generation_failed")
        except ValueError:
            return _error("invalid_print_layout")
        print(f"{codes} 個のコードを書きました")
        return 0
    try:
        expected = _expected(json.loads(Path(args.expect).read_text(encoding="utf-8"))) if args.expect is not None else None
    except (OSError, KeyError, TypeError, ValueError, OverflowError, RecursionError):
        return _error("invalid_expectation")
    try:
        layout = _measurements(args, expected)
    except ValueError:
        return _error("invalid_print_measurement")
    try:
        symbols, unreadable = local_chat_qr.extract(Path(args.image).read_bytes())
    except (local_chat_qr.QrError, OSError) as error:
        # 復号器の失敗は検出0個と区別し、印刷条件を残す。パスや例外本文は出さない。
        report = {"error": error.reason if isinstance(error, local_chat_qr.QrError) else "qr_image"}
        if expected is not None:
            report.update(codes=None, expected_codes=len(expected.hashes), matches_expected=False)
    else:
        report = describe([s.data for s in symbols], unreadable, expected, [s.append for s in symbols])
    if layout:
        report["print"] = layout
    print(json.dumps(report, ensure_ascii=False, indent=1, sort_keys=True))
    return int("error" in report or report.get("matches_expected") is False)


if __name__ == "__main__":
    sys.exit(main())
