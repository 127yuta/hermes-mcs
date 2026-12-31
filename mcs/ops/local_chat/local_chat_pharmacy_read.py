"""お薬手帳と院外処方箋のコードの写真を受ける経路（#1429・#1424）: 常駐モードの認証済み職員だけ。通常起動では経路そのものがない。

写真は本文の生のバイト列で 1 枚ずつ受け、患者の番号と続きの番号は見出しで受ける（URL に値を載せない）。写真は
読み取り器へ渡したら手放し、ファイル・DB・ログに置かない。写真を処理する前に職員・患者・範囲・設定を確かめ、
処理の間は DB を開かない。処理の後は通常の書込みと同じ経路（権限の段階・範囲・モジュールの拒否の符号）で
もう一度確かめてから片を足す。
"""
from contextlib import closing
import sqlite3

import homecare_api
from homecare_document_contract import ContractError
import homecare_store
import local_chat_homecare
import local_chat_qr
import pharmacy_evidence
import pharmacy_evidence_resume
import pharmacy_read_session as read_session

MODULE = "pharmacy"
EVIDENCE = pharmacy_evidence
OP = f"{MODULE}/prescription.scan"
ROUTE = f"api/hc/{OP}"
# 読み取り器の理由 → 画面へ返す符号。ほかは写真が使えなかったことにする。
_QR_CODES = {"qr_unavailable": "scan_unavailable", "qr_busy": "scan_limit", "qr_too_many": "scan_too_many",
             "qr_timeout": "scan_timeout", "qr_too_large": "scan_too_large"}


def _patient(handler):
    values = handler.headers.get_all("X-MCS-Patient") or ()
    raw = values[0] if len(values) == 1 else ""
    if not raw.isascii() or not raw.isdigit() or len(raw) > 18 or raw.startswith("0"):
        return None
    return int(raw)


def _scan_id(handler):
    """（続きの番号, 形が正しいか）。番号の形は読み取りの側で確かめる（形が違えば期限切れと同じ）。"""
    values = handler.headers.get_all("X-MCS-Scan") or ()
    if len(values) > 1:
        return None, False
    return (values[0] if values else None), True


def _refuse(handler, registry, exc):
    code = exc.code if isinstance(exc, ContractError) else str(exc)
    if code in registry.errors:
        exc.module_error = True
    handler._json(409 if isinstance(exc, homecare_store.Conflict) else 400, homecare_api.error_body(exc))


def _before(server, staff_id, patient_id, requested):
    """写真を読む前の検査。読むだけの接続で、すぐ閉じる。"""
    with closing(homecare_store.connect_readonly(server.homecare)) as db:
        with homecare_store.read_snapshot(db):
            _, generation = read_session.gate(db, server.homecare_registry, actor=staff_id, patient_id=patient_id,
                                              allowed=server.allowed, scan_id=requested)
            return generation


def scan(handler):
    """POST api/hc/pharmacy/prescription.scan: 写真 1 枚。応答は ``prescription.scan`` の形（no-store）。"""
    server = handler.server
    if not server.tailnet_host or server.homecare is None:
        handler._send(404)
        return
    # application/octet-stream は CORS の安全な型ではないので、ほかのサイトのページは事前確認なしに送れない。
    if handler.user is None or not handler._csrf_ok("application/octet-stream"):
        handler._send(403)
        return
    patient_id = _patient(handler)
    requested, single = _scan_id(handler)
    if patient_id is None or not single:
        handler._error(400, "bad_request")
        return
    length = local_chat_homecare.body_length(handler, local_chat_qr.MAX_IMAGE_BYTES)
    if length is None:
        return
    if length == 0:
        handler._error(400, "bad_request")
        return
    staff_id = handler.user["staff_id"]
    try:
        generation = _before(server, staff_id, patient_id, requested)
    except ValueError as exc:
        _refuse(handler, server.homecare_registry, exc)
        return
    except (OSError, sqlite3.Error):
        handler._error(503, "storage_unavailable")
        return
    try:
        with read_session.STORE.reserve(requested, staff_id=staff_id, patient_id=patient_id,
                                        allowed=server.allowed, generation=generation) as (scan_id, reservation):
            _receive(handler, length, patient_id, staff_id, scan_id, reservation)
    except (ContractError, homecare_store.Conflict) as exc:
        _refuse(handler, server.homecare_registry, exc)


def _receive(handler, length, patient_id, staff_id, scan_id, reservation):
    image = handler.rfile.read(length)
    if len(image) != length:
        handler._error(400, "bad_request")
        return
    try:
        symbols, unreadable = local_chat_qr.extract(image)
    except local_chat_qr.QrError as exc:
        handler._error(400, _QR_CODES.get(exc.reason, "scan_image_invalid"))
        return
    finally:
        image = None  # 写真はここで手放す
    body = {"patient_id": patient_id, "scan_id": scan_id, "_reservation": reservation,
            "unreadable": unreadable, "actor": staff_id,
            "symbols": [(symbol.data, symbol.append) for symbol in symbols]}
    symbols = None
    reservation.submitted = True
    local_chat_homecare.handle(handler, "POST", OP, body=body)


def signed_out(staff_id):
    """ログアウトした職員の読取結果と再照合の根拠を破棄する。"""
    if type(staff_id) is int:
        read_session.STORE.discard_staff(staff_id)
        pharmacy_evidence_resume.STORE.discard_staff(staff_id)
