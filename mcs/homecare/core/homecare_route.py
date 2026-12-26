"""訪問ルートの設定ファイルを読み、訪問の順序と移動時間の計算を端末内の処理へ渡す。"""
from __future__ import annotations

import os

from mcs_util import strict_json
from safe_io import read_regular_nofollow
from homecare_records import clock_time
import homecare_roads as roads

WINDOW_SECONDS = 15 * 60   # a booked visit is reached within 15 minutes either side of its time
MAX_STOPS = 40
_SETTINGS_LIMIT = 64 * 1024
_PRIVATE = "route settings must be a regular file readable only by its owner (chmod 600)"


class RouteSettings:
    """An explicitly local private file. A legacy key is never kept and can never enable routing."""

    def __init__(self, path):
        # A symlink fails to open (OSError); the checks run on the opened descriptor, not on the path.
        raw, info = read_regular_nofollow(path, _SETTINGS_LIMIT, lambda: SystemExit(_PRIVATE),
                                         check_size=False, with_stat=True)
        if info.st_mode & 0o077 or info.st_uid != os.getuid():
            raise SystemExit(_PRIVATE)
        if len(raw) > _SETTINGS_LIMIT:
            raise SystemExit("route settings file is too large")
        try:
            data = strict_json(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise SystemExit("route settings must be a JSON object") from None
        if not isinstance(data, dict):
            raise SystemExit("route settings must be a JSON object")
        self.region = self.office = None
        self.local = False
        self.state = "legacy"
        if "mode" in data:
            if data.get("mode") != "local" or set(data) - {"mode", "depart_time", "origin", "region_sha256"}:
                raise SystemExit("訪問ルートの設定には端末内計算の項目だけを指定してください。")
            depart = data.get("depart_time", "09:00")
            if not clock_time(depart):
                raise SystemExit("route settings depart_time must be HH:MM")
            self.local = True
            self.depart = _seconds(depart)
            self.state = "manual"
            if "origin" in data:
                try:
                    self.office = roads.point(data["origin"])
                except ValueError:
                    raise SystemExit("出発地の経度・緯度を確認してください。") from None
            if "region_sha256" in data:
                try:
                    self.region = roads.load(path, data["region_sha256"])
                except (OSError, ValueError, RecursionError, OverflowError):
                    self.state = "invalid_region"
                else:
                    self.state = "ready" if self.region.segments else "addresses"
            return
        key, origin = data.get("openrouteservice_key"), data.get("origin_address")
        if not isinstance(key, str) or not 10 <= len(key) <= 200 or not isinstance(origin, str) \
                or not 1 <= len(origin.strip()) <= 200:
            raise SystemExit("route settings need openrouteservice_key and origin_address")
        depart = data.get("depart_time", "09:00")
        if not clock_time(depart):
            raise SystemExit("route settings depart_time must be HH:MM")


def _seconds(clock):
    hours, minutes = clock.split(":")
    return int(hours) * 3600 + int(minutes) * 60


def _clock(seconds):
    return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}"


def plan(db, settings, visit_date, *, actor, registry, staff_id=None, patient_scope="all", allowed=None, options=None):
    """The day's route, computed on this Mac only. Settings for the former external service stop it."""
    if settings is not None and not getattr(settings, "local", False):
        raise ValueError("route_unavailable")
    import homecare_local_route
    return homecare_local_route.plan(db, registry, settings, visit_date, actor=actor, staff_id=staff_id,
                                     patient_scope=patient_scope, allowed=allowed, options=options)
