"""写真から QR コードの生のバイト列を取り出す（#1429）。macOS の標準機能だけを別のプロセスで呼ぶ。

写真は標準入力でだけ渡し、ファイル・引数・環境変数・ログに置かない。子の標準エラーは捨て、例外には
固定の符号だけを載せる。読み取った中身の解釈は呼び出す側（お薬手帳の解析器）が行う。
"""
from __future__ import annotations

import base64
import binascii
import os
import subprocess
import sys
import threading

MAX_IMAGE_BYTES = 12 * 1024 * 1024
MAX_PIXELS = 50_000_000
MAX_CODES = 24
# 1 コード最大約 3.6KB を base64 にした長さに、改行と余白を足した上限。
MAX_OUTPUT_BYTES = MAX_CODES * 5200
TIMEOUT_SECONDS = 20
_IMAGE_MAGIC = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")
_HEIF_BRANDS = (b"heic", b"heix", b"mif1", b"msf1", b"hevc")
# 同時に走らせるのは 1 つだけ。待たずに断り、撮り直してもらう。
_RUNNING = threading.BoundedSemaphore(1)

# 生のバイト列（payloadData、macOS 14 以降）だけを使う。文字列（payloadStringValue）は読み手の文字コードの
# 解釈を経るので使わない。生のバイト列を返さないコードは「-」として数だけ返す。
_DETECT = r"""ObjC.import("Foundation");
ObjC.import("Quartz");
ObjC.import("Vision");
const input = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile;
const image = $.CIImage.imageWithData(input);
if (!image || image.isNil()) throw Error("image");
const size = image.extent.size;
if (!(size.width > 0 && size.height > 0 && size.width * size.height <= %(pixels)d)) throw Error("image");
const request = $.VNDetectBarcodesRequest.alloc.init;
const handler = $.VNImageRequestHandler.alloc.initWithCIImageOptions(image, $({}));
if (!handler.performRequestsError($([request]), null)) throw Error("vision");
const results = request.results;
const lines = [];
for (let i = 0; i < results.count; i++) {
  const found = results.objectAtIndex(i);
  if (found.symbology.js !== "VNBarcodeSymbologyQR") continue;
  const data = found.payloadData;
  lines.push(data === undefined || !data || data.isNil() ? "-" : data.base64EncodedStringWithOptions(0).js);
}
const out = $(lines.join("\n") + "\n").dataUsingEncoding($.NSUTF8StringEncoding);
$.NSFileHandle.fileHandleWithStandardOutput.writeData(out);""" % {"pixels": MAX_PIXELS}


class QrError(Exception):
    """読み取れなかった理由。``reason`` は固定の符号で、写真や中身を含めない。"""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def available() -> bool:
    """macOS の標準機能だけを使う。ほかの環境では読み取りを出さない。"""
    return sys.platform == "darwin" and os.access("/usr/bin/osascript", os.X_OK)


def _image_kind(image):
    return image.startswith(_IMAGE_MAGIC) or (image[4:8] == b"ftyp" and image[8:12] in _HEIF_BRANDS)


def _run(image):
    try:
        done = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", _DETECT], input=image,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=TIMEOUT_SECONDS,
                              check=False)
    except subprocess.TimeoutExpired:
        raise QrError("qr_timeout") from None
    except OSError:
        raise QrError("qr_unavailable") from None
    if done.returncode != 0:
        raise QrError("qr_failed")
    return done.stdout


def _decode(output):
    """子の出力は 1 行 1 コード（base64 か「-」）。形が崩れていれば全部を使わない。"""
    if len(output) > MAX_OUTPUT_BYTES:
        raise QrError("qr_failed")
    try:
        lines = output.decode("ascii").split("\n")
    except UnicodeDecodeError:
        raise QrError("qr_failed") from None
    if lines[-1] != "":
        raise QrError("qr_failed")
    lines = [line for line in lines[:-1] if line]
    if len(lines) > MAX_CODES:
        raise QrError("qr_too_many")
    payloads, unreadable = [], 0
    for line in lines:
        if line == "-":
            unreadable += 1
            continue
        try:
            payloads.append(base64.b64decode(line, validate=True))
        except binascii.Error:
            raise QrError("qr_failed") from None
    return payloads, unreadable


def extract(image: bytes) -> tuple[list[bytes], int]:
    """写真 1 枚にある QR コードの生のバイト列と、生のバイト列が取れなかったコードの数を返す。"""
    if not isinstance(image, (bytes, bytearray)) or not image:
        raise QrError("qr_image")
    if len(image) > MAX_IMAGE_BYTES:
        raise QrError("qr_too_large")
    if not _image_kind(bytes(image[:16])):
        raise QrError("qr_image")
    if not available():
        raise QrError("qr_unavailable")
    if not _RUNNING.acquire(blocking=False):
        raise QrError("qr_busy")
    try:
        return _decode(_run(bytes(image)))
    finally:
        _RUNNING.release()
