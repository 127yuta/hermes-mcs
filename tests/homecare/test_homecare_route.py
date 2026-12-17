"""Route settings and transport checks with synthetic temp files and a stub opener only; nothing is sent."""
import hashlib
import json
import os
import urllib.parse
import urllib.request

import pytest

import homecare_api
import homecare_catalog
import homecare_records as records
import homecare_route as route
import homecare_store

SETTINGS = {"openrouteservice_key": "synthetic-key-0000", "origin_address": "合成市1-1", "depart_time": "09:00"}


def _private(tmp_path, name="route.json"):
    path = tmp_path / name
    path.write_text(json.dumps(SETTINGS))
    path.chmod(0o600)
    return path


def test_route_settings_read_a_private_regular_file(tmp_path):
    settings = route.RouteSettings(_private(tmp_path))
    assert (settings.key, settings.origin, settings.depart) == ("synthetic-key-0000", "合成市1-1", 9 * 3600)


def test_route_settings_refuse_a_symlink_to_a_private_file(tmp_path):
    link = tmp_path / "link.json"
    link.symlink_to(_private(tmp_path))
    with pytest.raises(OSError):
        route.RouteSettings(link)


def test_route_settings_missing_file_stays_an_oserror(tmp_path):
    with pytest.raises(FileNotFoundError):
        route.RouteSettings(tmp_path / "absent.json")


def test_route_settings_refuse_a_readable_or_non_regular_file(tmp_path):
    path = _private(tmp_path)
    path.chmod(0o640)
    with pytest.raises(SystemExit, match="chmod 600"):
        route.RouteSettings(path)
    fifo = tmp_path / "route.fifo"
    os.mkfifo(fifo, 0o600)
    with pytest.raises(SystemExit, match="chmod 600"):
        route.RouteSettings(fifo)


def test_route_settings_refuse_an_oversized_file(tmp_path):
    path = _private(tmp_path)
    path.write_text(json.dumps({**SETTINGS, "padding": "x" * route._SETTINGS_LIMIT}))
    with pytest.raises(SystemExit, match="too large"):
        route.RouteSettings(path)


@pytest.mark.parametrize("url", [
    "http://api.openrouteservice.org/x",
    "https://api.openrouteservice.org:8080/x",
    "https://msearch.gsi.go.jp:80/x",
    "https://api.openrouteservice.org:notaport/x",
    "https://example.invalid/x",
])
def test_route_transport_refuses_before_opening(monkeypatch, url):
    opened = []
    monkeypatch.setattr(route, "no_proxy_opener", lambda *handlers: opened.append(handlers))
    with pytest.raises(ValueError, match="route_failed"):
        route._fetch(urllib.request.Request(url))
    assert opened == []


@pytest.mark.parametrize("url", [route.OPTIMIZE_URL, f"{route.GEOCODE_URL}?q=x",
                                 "https://api.openrouteservice.org:443/optimization"])
def test_route_transport_opens_https_to_the_fixed_hosts(monkeypatch, url):
    opened = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, limit):
            return b'{"ok": true}'

    class Opener:
        def open(self, request, timeout):
            opened.append((request.full_url, timeout))
            return Response()

    monkeypatch.setattr(route, "no_proxy_opener", lambda *handlers: Opener())
    assert route._fetch(urllib.request.Request(url)) == {"ok": True}
    assert opened == [(url, route._TIMEOUT)]


# --- plan(): 巡回外の個別訪問の停車まとめと facility_id の返却（#565）。geocode/optimize は合成スタブ ---

REGISTRY = homecare_catalog.registry(["pharmacy"])
DAY = "2026-06-15"


@pytest.fixture
def db(tmp_path):
    connection = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    yield connection
    connection.close()


def _actor(db, name="合成 薬剤師", by=None):
    return records.create(db, "staff", {"name": name, "qualifications": ["pharmacy.pharmacist"]},
                          actor=by, registry=REGISTRY)["staff_id"]


def _write(db, op, body):
    return homecare_api.write(db, op, body, registry=REGISTRY, allowed=None, mcs_patients=list)


def _patient(db, actor, name, address="合成市2-2"):
    return records.create(db, "patient", {"name": name, "phone": "000-0000-0000", "address": address},
                          actor=actor, registry=REGISTRY)["patient_id"]


def _facility(db, actor, address="合成市3-3"):
    return _write(db, "facility.create", {"values": {"name": "合成施設", "address": address},
                                          "actor": actor})["record"]["facility_id"]


def _resident(db, actor, patient, facility, started_on="2026-06-01"):
    return _write(db, "residency.start", {"values": {"patient_id": patient, "facility_id": facility,
                                                     "started_on": started_on}, "actor": actor})


def _visit(db, actor, patient, start_time, staff=None, *, day=DAY):
    values = {"patient_id": patient, "kind": "pharmacy.home_visit", "visit_date": day}
    if start_time is not None:
        values["start_time"] = start_time
    if staff is not None:
        values["staff_id"] = staff
    return _write(db, "visit.create", {"values": values, "actor": actor})["record"]


def _fetch_stub(request):
    """GSI は同じ座標、ORS は jobs を並べただけの合成応答。時間窓の中に収まる到着時刻を組み立てる。"""
    url = request.full_url
    if "msearch.gsi.go.jp" in url:
        return [{"geometry": {"coordinates": [139.0, 35.0]}}]
    body = json.loads(request.data.decode())
    steps, at = [], 9 * 3600
    for job in body["jobs"]:
        start = at
        windows = job.get("time_windows")
        if windows:
            start = max(at, windows[0][0])
        steps.append({"type": "job", "id": job["id"], "arrival": start, "waiting_time": 0, "duration": 0})
        at = start + job["service"] + 60
    return {"routes": [{"steps": steps}]}


def _settings(tmp_path):
    class Settings:
        key, origin, depart = "synthetic-key-0000", "合成市1-1", 9 * 3600
    return Settings()


def _plan(db, tmp_path, actor):
    return route.plan(db, _settings(tmp_path), DAY, actor=actor, fetch=_fetch_stub)


def _setup_facility_visits(db, actor, times):
    """施設に2人の入居者を作り、それぞれ個別訪問を times の時刻で入れる。"""
    facility = _facility(db, actor)
    patients = [_patient(db, actor, "合成 一"), _patient(db, actor, "合成 二")]
    for patient in patients:
        _resident(db, actor, patient, facility)
    visits = [_visit(db, actor, patient, time, staff=actor) for patient, time in zip(patients, times)]
    return facility, patients, visits


def test_individual_visits_share_a_stop_only_at_the_same_time(db, tmp_path):
    actor = _actor(db)
    facility, patients, visits = _setup_facility_visits(db, actor, ("10:00", "10:00"))
    other = _patient(db, actor, "合成 三")
    _resident(db, actor, other, facility)
    later = _visit(db, actor, other, "11:00", staff=actor)
    planned = _plan(db, tmp_path, actor)
    assert len(planned["stops"]) == 2
    shared = next(stop for stop in planned["stops"] if stop["visits"] == 2)
    assert sorted(shared["visit_ids"]) == sorted(row["visit_id"] for row in visits)
    assert shared["facility_id"] == facility and shared["round_id"] is None
    assert shared["patient_id"] is None and shared["patient_name"] == "合成施設"
    single = next(stop for stop in planned["stops"] if stop["visits"] == 1)
    assert single["visit_ids"] == [later["visit_id"]] and single["facility_id"] == facility
    assert single["patient_id"] == other and single["patient_name"] == "合成 三"


def test_repeated_visits_to_one_resident_keep_the_patient_identity(db, tmp_path):
    actor = _actor(db)
    facility = _facility(db, actor)
    patient = _patient(db, actor, "合成 同名")
    _resident(db, actor, patient, facility)
    visits = [_visit(db, actor, patient, None, staff=actor) for _ in range(2)]
    stop, = _plan(db, tmp_path, actor)["stops"]
    assert stop["facility_id"] == facility and stop["round_id"] is None
    assert stop["visits"] == 2 and stop["visit_ids"] == [row["visit_id"] for row in visits]
    assert stop["patient_id"] == patient and stop["patient_name"] == "合成 同名"


def test_a_stop_falls_back_to_a_later_patient_address_when_the_first_does_not_locate(db, tmp_path):
    """施設に住所がなく先頭の入居者の住所が特定できなくても、後続の住所が特定できれば停車はルートに残る（#1028 レビュー）。"""
    actor = _actor(db)
    facility = _write(db, "facility.create", {"values": {"name": "合成施設"}, "actor": actor})["record"]["facility_id"]
    first = _patient(db, actor, "合成 不明", address="不明地1-1")
    second = _patient(db, actor, "合成 特定", address="合成市2-2")
    for patient in (first, second):
        _resident(db, actor, patient, facility)
    visits = [_visit(db, actor, patient, "10:00", staff=actor) for patient in (first, second)]

    def fetch(request):
        url = request.full_url
        if "msearch.gsi.go.jp" in url:
            if "不明地" in urllib.parse.unquote(url):
                return []
            return [{"geometry": {"coordinates": [139.0, 35.0]}}]
        return _fetch_stub(request)

    planned = route.plan(db, _settings(tmp_path), DAY, actor=actor, fetch=fetch)
    assert planned["unlocated"] == []
    assert len(planned["stops"]) == 1
    assert sorted(planned["stops"][0]["visit_ids"]) == sorted(row["visit_id"] for row in visits)


@pytest.mark.parametrize("first_lon, second_lon, start_time", [
    (139.2, 139.8, None),
    (139.8, 139.2, "10:00"),
    (139.2, 139.2, None),
])
def test_grouped_individual_visits_need_one_destination_without_a_facility_address(
        db, tmp_path, first_lon, second_lon, start_time):
    actor = _actor(db)
    facility = _facility(db, actor, address="")
    locations = {"合成市1-2": first_lon, "合成市1-3": second_lon}
    grouped = []
    for index, address in enumerate(["合成市1-2", "合成市1-2", "合成市1-3"]):
        patient = _patient(db, actor, f"合成 入居者{index}", address=address)
        _resident(db, actor, patient, facility)
        grouped.append(_visit(db, actor, patient, start_time, staff=actor)["visit_id"])
    other = _visit(db, actor, _patient(db, actor, "合成 個人宅"), None, staff=actor)
    searched, jobs = [], []

    def fetch(request):
        if request.full_url.startswith(route.GEOCODE_URL):
            address = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query)["q"][0]
            searched.append(address)
            return [{"geometry": {"coordinates": [locations.get(address, 139.0), 35.0]}}]
        jobs.extend(json.loads(request.data)["jobs"])
        return _fetch_stub(request)

    planned = route.plan(db, _settings(tmp_path), DAY, actor=actor, fetch=fetch)
    assert sorted(searched) == sorted([SETTINGS["origin_address"], "合成市1-2", "合成市1-3", "合成市2-2"])
    assert planned["unscheduled"] == []
    assert any(stop["visit_ids"] == [other["visit_id"]] for stop in planned["stops"])
    if first_lon != second_lon:
        assert sorted(planned["unlocated"]) == sorted(grouped)
        assert [job["location"] for job in jobs] == [[139.0, 35.0]]
        assert len(planned["stops"]) == 1
    else:
        assert planned["unlocated"] == []
        assert len(planned["stops"]) == 2
        shared = next(stop for stop in planned["stops"] if stop["facility_id"] == facility)
        assert sorted(shared["visit_ids"]) == sorted(grouped)
        assert shared["patient_id"] is None and shared["patient_name"] == "合成施設"


def _visits_with_saved_points(db, actor, saved, *, facility=None, at=None):
    address = "合成市2-2"
    patients, visits = [], []
    for index, lon in enumerate(saved):
        pid = _patient(db, actor, f"合成 {index}", address=address)
        patients.append(pid)
        if facility is not None:
            _resident(db, actor, pid, facility)
        start_time = at if facility is not None else f"{10 + index}:00"
        visits.append(_visit(db, actor, pid, start_time, staff=actor)["visit_id"])
        if lon is not None:
            db.execute("INSERT INTO patient_locations VALUES(?,?,?,?,?)",
                       (pid, hashlib.sha256(address.encode()).hexdigest(), lon, 35.0, 100.0 + index))
    return address, patients, visits


def _plan_with_address_results(db, tmp_path, actor, address, search, *, day=DAY):
    searched, jobs = [], []

    def fetch(request):
        if request.full_url.startswith(route.GEOCODE_URL):
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query)["q"][0]
            searched.append(query)
            if query == address:
                return [{"geometry": {"coordinates": [lon, 35.0]}} for lon in search]
        else:
            jobs.extend(job["location"] for job in json.loads(request.data)["jobs"])
        return _fetch_stub(request)

    planned = route.plan(db, _settings(tmp_path), day, actor=actor, fetch=fetch)
    return planned, searched, jobs


@pytest.mark.parametrize("saved, search, expected", [
    ((None, 139.3, None), [138.0, 139.0], (None, 139.3, None)),
    ((None, 139.3, None), [139.7], (139.7, 139.3, 139.7)),
    ((139.3, None, None), [], (139.3, None, None)),
    ((139.3, 139.4, None), [], (139.3, 139.4, None)),
    ((139.3, None, 139.4), [], (139.3, None, 139.4)),
])
def test_same_address_at_different_stops_keeps_search_results_separate_from_saved_points(
        db, tmp_path, saved, search, expected):
    actor = _actor(db)
    address, patients, visits = _visits_with_saved_points(db, actor, saved)
    planned, searched, jobs = _plan_with_address_results(db, tmp_path, actor, address, search)
    assert searched == [SETTINGS["origin_address"], address]
    assert planned["unlocated"] == [visit for visit, lon in zip(visits, expected) if lon is None]
    assert jobs == [[lon, 35.0] for lon in expected if lon is not None]
    stored = dict(db.execute("SELECT patient_id,lon FROM patient_locations"))
    assert stored == {pid: lon for pid, lon in zip(patients, expected) if lon is not None}


def test_one_stop_never_copies_a_saved_point_before_checking_all_residents(db, tmp_path):
    actor = _actor(db)
    facility = _facility(db, actor, address="")
    _, patients, visits = _visits_with_saved_points(db, actor, (139.3, None, 139.4), facility=facility)

    def fetch(request):
        assert request.full_url.startswith(route.GEOCODE_URL)
        return _fetch_stub(request) if SETTINGS["origin_address"] in urllib.parse.unquote(request.full_url) else []

    planned = route.plan(db, _settings(tmp_path), DAY, actor=actor, fetch=fetch)
    assert not planned["stops"] and planned["unlocated"] == visits
    assert dict(db.execute("SELECT patient_id,lon FROM patient_locations")) == {patients[0]: 139.3, patients[2]: 139.4}


@pytest.mark.parametrize("saved", [(139.3, None), (None, 139.3)])
def test_another_visit_to_the_located_resident_does_not_break_the_shared_stop(db, tmp_path, saved):
    actor = _actor(db)
    facility = _facility(db, actor, address="")
    address, patients, together = _visits_with_saved_points(db, actor, saved, facility=facility, at="10:00")
    owner = saved.index(139.3)
    later = _visit(db, actor, patients[owner], "14:00", staff=actor)["visit_id"]

    for _ in range(2):
        planned, searched, jobs = _plan_with_address_results(db, tmp_path, actor, address, [139.301])
        assert searched == [SETTINGS["origin_address"]]
        assert jobs == [[139.3, 35.0]] * 2
        assert planned["unlocated"] == []
        assert [stop["visit_ids"] for stop in planned["stops"]] == [together, [later]]
    stored = db.execute("SELECT patient_id,lon,located_at FROM patient_locations")
    assert {pid: (lon, when) for pid, lon, when in stored} == dict.fromkeys(patients, (139.3, 100.0 + owner))


@pytest.mark.parametrize("together_at, alone_at", [("10:00", "14:00"), ("14:00", "10:00")])
@pytest.mark.parametrize("own_lon", [None, 139.301])
def test_shared_position_does_not_leak_to_a_separate_visit_to_the_recipient(
        db, tmp_path, together_at, alone_at, own_lon):
    actor = _actor(db)
    facility = _facility(db, actor, address="")
    address, patients, together = _visits_with_saved_points(
        db, actor, (139.3, None), facility=facility, at=together_at)
    alone = _visit(db, actor, patients[1], alone_at, staff=actor)["visit_id"]
    search = [] if own_lon is None else [own_lon]
    planned, searched, jobs = _plan_with_address_results(db, tmp_path, actor, address, search)
    assert searched == [SETTINGS["origin_address"], address]
    stored = dict(db.execute("SELECT patient_id,lon FROM patient_locations"))
    if own_lon is None:
        assert planned["unlocated"] == [alone] and planned["stops"][0]["visit_ids"] == together
        assert jobs == [[139.3, 35.0]] and stored == {patients[0]: 139.3}
    else:
        assert planned["unlocated"] == together and planned["stops"][0]["visit_ids"] == [alone]
        assert jobs == [[own_lon, 35.0]] and stored == {patients[0]: 139.3, patients[1]: own_lon}


@pytest.mark.parametrize("together_at, alone_at", [("10:00", "14:00"), ("14:00", "10:00")])
def test_rejected_stop_never_saves_a_neighbors_position_for_a_later_day(db, tmp_path, together_at, alone_at):
    actor = _actor(db)
    facility = _facility(db, actor, address="")
    address, (first, second, third), together = _visits_with_saved_points(
        db, actor, (139.3, None, None), facility=facility, at=together_at)
    alone = _visit(db, actor, third, alone_at, staff=actor)["visit_id"]
    tomorrow = "2026-06-16"
    later = _visit(db, actor, second, "10:00", staff=actor, day=tomorrow)["visit_id"]

    planned, searched, jobs = _plan_with_address_results(db, tmp_path, actor, address, [139.4])
    assert planned["unlocated"] == together and planned["stops"][0]["visit_ids"] == [alone]
    assert searched == [SETTINGS["origin_address"], address] and jobs == [[139.4, 35.0]]
    assert dict(db.execute("SELECT patient_id,lon FROM patient_locations")) == {first: 139.3, third: 139.4}

    planned, searched, jobs = _plan_with_address_results(db, tmp_path, actor, address, [139.5], day=tomorrow)
    assert planned["stops"][0]["visit_ids"] == [later]
    assert searched == [SETTINGS["origin_address"], address] and jobs == [[139.5, 35.0]]


@pytest.mark.parametrize("other_lon, search, expected, kept", [
    (139.4, [139.3], 139.3, "morning"),
    (139.4, [139.4], 139.4, "afternoon"),
    (139.4, [139.5], 139.5, "neither"),
    (139.4, [], None, "neither"),
    (139.4, [139.3, 139.4], None, "neither"),
    (139.3, [], None, "both"),
])
def test_one_resident_cannot_be_routed_to_two_different_shared_destinations(
        db, tmp_path, other_lon, search, expected, kept):
    actor = _actor(db)
    facility = _facility(db, actor, address="")
    address, (first, second), morning = _visits_with_saved_points(
        db, actor, (139.3, None), facility=facility, at="10:00")
    _, (third,), afternoon = _visits_with_saved_points(db, actor, (other_lon,), facility=facility, at="14:00")
    afternoon.append(_visit(db, actor, second, "14:00", staff=actor)["visit_id"])
    planned, searched, jobs = _plan_with_address_results(db, tmp_path, actor, address, search)

    assert searched == [SETTINGS["origin_address"]] + ([] if kept == "both" else [address])
    routed, excluded, locations = {
        "morning": ([morning], afternoon, [[139.3, 35.0]]),
        "afternoon": ([afternoon], morning, [[139.4, 35.0]]),
        "neither": ([], morning + afternoon, []),
        "both": ([morning, afternoon], [], [[139.3, 35.0]] * 2),
    }[kept]
    assert [stop["visit_ids"] for stop in planned["stops"]] == routed
    assert planned["unlocated"] == excluded and jobs == locations
    saved = {first: 139.3, third: other_lon}
    if expected is not None:
        saved[second] = expected
    assert dict(db.execute("SELECT patient_id,lon FROM patient_locations")) == saved


@pytest.mark.parametrize("search", [[], [139.4], [139.3, 139.4]])
def test_an_independent_search_can_rule_out_copying_without_removing_a_stop(db, tmp_path, search):
    actor = _actor(db)
    facility = _facility(db, actor, address="")
    address, (first, second), together = _visits_with_saved_points(
        db, actor, (139.3, None), facility=facility, at="10:00")
    third = _patient(db, actor, "合成 別宅", address=address)
    _visit(db, actor, third, "14:00", staff=actor)
    planned, searched, jobs = _plan_with_address_results(db, tmp_path, actor, address, search)
    assert searched == [SETTINGS["origin_address"], address]
    assert planned["stops"][0]["visit_ids"] == together and jobs[0] == [139.3, 35.0]
    saved = dict(db.execute("SELECT patient_id,lon FROM patient_locations"))
    assert second not in saved and saved[first] == 139.3
    assert saved.get(third) == (139.4 if len(search) == 1 else None)


def test_correcting_a_conflicting_address_restores_each_patient_without_a_second_lookup(db, tmp_path):
    actor = _actor(db)
    facility = _facility(db, actor, address="")
    first, second = [_patient(db, actor, f"合成 {i}", address=f"合成市{i}-2") for i in (1, 2)]
    for patient in (first, second):
        _resident(db, actor, patient, facility)
        _visit(db, actor, patient, None, staff=actor)
    searched = []

    def fetch(request):
        if request.full_url.startswith(route.GEOCODE_URL):
            address = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query)["q"][0]
            searched.append(address)
            if address == "合成市2-2":
                return [{"geometry": {"coordinates": [139.2, 35.0]}}]
        return _fetch_stub(request)

    def missing():
        return homecare_api.read(db, "stats", {"day": DAY}, registry=REGISTRY, mcs_patients=list)["patients"]["no_location"]

    assert len(route.plan(db, _settings(tmp_path), DAY, actor=actor, fetch=fetch)["unlocated"]) == 2
    assert missing() == 0
    records.update(db, "patient", second, {"address": " 合成市1-2 "}, actor=actor, registry=REGISTRY,
                   expected_version=records.get(db, "patient", second)["version"])
    assert missing() == 1
    searched.clear()
    stop, = route.plan(db, _settings(tmp_path), DAY, actor=actor, fetch=fetch)["stops"]
    assert stop["visits"] == 2 and searched == [SETTINGS["origin_address"]]
    assert missing() == 0
    params = {"day": "2026-06-16", "patients": f"{first},{second}", "staff": str(actor), "kind": "pharmacy.home_visit"}
    proposal = homecare_api.read(db, "visit-proposal", params, registry=REGISTRY, mcs_patients=list)["proposal"]
    assert [item["patient_id"] for item in proposal["items"]] == [first, second]


def test_timeless_visits_share_a_stop_but_a_timed_and_a_timeless_do_not(db, tmp_path):
    actor = _actor(db)
    facility, patients, visits = _setup_facility_visits(db, actor, (None, None))
    planned = _plan(db, tmp_path, actor)
    assert len(planned["stops"]) == 1 and planned["stops"][0]["visits"] == 2
    other = _patient(db, actor, "合成 三")
    _resident(db, actor, other, facility)
    _visit(db, actor, other, "10:00", staff=actor)
    planned = _plan(db, tmp_path, actor)
    assert len(planned["stops"]) == 2


def test_different_staff_or_no_staff_do_not_share_a_stop(db, tmp_path):
    actor = _actor(db)
    second_staff = _actor(db, name="合成 薬剤師2", by=actor)
    facility, patients, visits = _setup_facility_visits(db, actor, ("10:00", "10:00"))
    # 片方を別の担当にするとまとまらない
    db.execute("UPDATE visits SET staff_id=? WHERE visit_id=?", (second_staff, visits[1]["visit_id"]))
    assert len(_plan(db, tmp_path, actor)["stops"]) == 2
    # 担当なし同士もまとまらない
    db.execute("UPDATE visits SET staff_id=NULL")
    assert len(_plan(db, tmp_path, actor)["stops"]) == 2


def test_a_home_patient_is_never_merged_and_round_stops_keep_their_shape(db, tmp_path):
    actor = _actor(db)
    facility, patients, visits = _setup_facility_visits(db, actor, ("10:00", "10:00"))
    home_patient = _patient(db, actor, "合成 個人宅")
    _visit(db, actor, home_patient, None, staff=actor)
    planned = _plan(db, tmp_path, actor)
    assert len(planned["stops"]) == 2
    home_stop = next(stop for stop in planned["stops"] if stop["patient_name"] == "合成 個人宅")
    assert home_stop["facility_id"] is None and home_stop["patient_id"] == home_patient
