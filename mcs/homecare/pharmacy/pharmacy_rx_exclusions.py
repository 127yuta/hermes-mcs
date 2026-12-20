"""電子処方箋の薬品レコードに使用できない長期収載品の患者希望用コードを同梱一覧から読む。"""
from __future__ import annotations

from functools import cache
import hashlib
import json
from pathlib import Path

_PATH = Path(__file__).resolve().parents[3] / "resources/rx-products/exclusions.json"
_SHA256 = "eb40ff25701a032d61a18a996835add430995dec424ea3486fa45bdb4af40f7f"


@cache
def unavailable_codes() -> frozenset[str]:
    """承認済み辞書の有無によらず照合する。欠落や破損を除外なしとして扱わない。"""
    try:
        data = _PATH.read_bytes()
    except OSError as exc:
        raise ValueError("患者希望用コードの除外一覧を読み込めません") from exc
    if hashlib.sha256(data).hexdigest() != _SHA256:
        raise ValueError("患者希望用コードの除外一覧が一致しません")
    return frozenset(json.loads(data)["codes"])
