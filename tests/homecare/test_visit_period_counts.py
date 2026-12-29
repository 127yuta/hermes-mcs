"""訪問予定の日・週・月が、担当・訪問種別と入居日の境界を同じ条件で数える。"""
import homecare_api
import homecare_facilities as facilities
import homecare_testkit as kit
import homecare_visits as visits
import local_chat_homecare


def _read(db, query, *, allowed=None):
    params = local_chat_homecare._read_params("days", query)
    return homecare_api.read(db, "days", params, registry=kit.REGISTRY, allowed=allowed)["days"]


def test_visit_period_month_is_counts_only_and_shares_each_days_scope(db):
    actor, pid = kit.staff_and_patient(db)
    other = kit.patient(db, actor)["patient_id"]
    target = facilities.create_facility(db, {"name": "合成 南棟"}, actor=actor)["facility_id"]
    facilities.start_residency(db, {"patient_id": pid, "facility_id": target, "started_on": "2028-02-29"}, actor=actor)
    for day, patient, staff, status, kind in (
            ("2028-02-28", pid, actor, "planned", "pharmacy.home_visit"),
            ("2028-02-29", pid, actor, "planned", "pharmacy.home_visit"),
            ("2028-02-29", pid, actor, "planned", "pharmacy.home_visit"),
            ("2028-02-29", pid, None, "cancelled", "pharmacy.home_visit"),
            ("2028-02-29", other, None, "planned", "pharmacy.task.collection"),
            ("2028-03-01", pid, actor, "planned", "pharmacy.home_visit")):
        visits.create(db, kit.REGISTRY, {"patient_id": patient, "kind": kind, "visit_date": day,
                                         "staff_id": staff, "status": status}, actor=actor)
    query = "from=2028-02-01&view=month"
    sql = []
    db.set_trace_callback(sql.append)
    try:
        month = _read(db, query)
        at_site = _read(db, query + f"&scope=facility:{target}")
    finally:
        db.set_trace_callback(None)
    assert len([q for q in sql if q.lstrip().upper().startswith("SELECT")]) == 2
    assert len(month) == 29 and all(set(row) == {"date", "planned", "done", "cancelled", "by_staff"} for row in month)
    assert month[-1] == {"date": "2028-02-29", "planned": 3, "done": 0, "cancelled": 1,
                         "by_staff": {str(actor): {"planned": 2}, "none": {"planned": 1, "cancelled": 1}}}
    assert at_site[-2]["planned"] == 0 and at_site[-1]["planned"] == 2
    assert _read(db, f"from=2028-02-28&view=staff&scope=facility:{target}")[:2] == at_site[-2:]
    home = _read(db, query + "&scope=home")
    assert home[-2]["planned"] == 1 and home[-1]["planned"] == 1
    assert _read(db, query + "&kind=pharmacy.home_visit")[-1] == at_site[-1]
    assert _read(db, query + f"&scope=person:{other}")[-1]["planned"] == 1
    assert not any(row["by_staff"] for row in _read(db, query, allowed=set()))


def test_visit_period_rejects_invalid_start_and_unknown_type(db):
    for query in ("from=2026-02-02&view=month", "from=2026-02-30&view=month",
                  "from=2026-02-01&view=month&kind=unknown"):
        try:
            _read(db, query)
        except ValueError as exc:
            assert str(exc) == "bad_request"
        else:
            raise AssertionError("invalid visit period accepted")


def test_visit_move_rechecks_progress_before_crossing_month_boundary(db):
    import homecare_store

    actor, pid = kit.staff_and_patient(db)
    other = kit.staff(db, actor, "合成 別の薬剤師", codes=("pharmacy.pharmacist",))["staff_id"]
    for phases in (("departed",), ("departed", "onsite"), ("departed", "blocked")):
        row = visits.create(db, kit.REGISTRY, {"patient_id": pid, "kind": "pharmacy.home_visit",
                            "staff_id": actor, "visit_date": "2028-02-29", "start_time": "09:00"}, actor=actor)
        vid = row["visit_id"]
        preview = homecare_api.read(db, "visit-move-preview", {"id": str(vid), "visit_date": "2028-03-01"},
                                    registry=kit.REGISTRY)
        kit.reach(db, actor, vid, *phases)
        move = {"actor": actor, "id": vid, "expected_version": row["version"],
                "expected_day_token": preview["day_token"], "expected_warning_token": preview["warning_token"],
                "values": {"visit_date": "2028-03-01"}}
        try:
            homecare_api.write(db, "visit.update", move, registry=kit.REGISTRY, allowed=None)
        except homecare_store.Conflict as exc:
            assert str(exc) == "version_conflict"
        else:
            raise AssertionError("an appointment was moved after departure")
        for change in ({"start_time": "10:00"}, {"staff_id": other},
                       {"visit_date": "2028-03-01", "status": "cancelled"},
                       {"start_time": "10:00", "status": "done"}):
            try:
                visits.update(db, kit.REGISTRY, vid, change, expected_version=row["version"], actor=actor)
            except homecare_store.Conflict as exc:
                assert str(exc) == "version_conflict"
            else:
                raise AssertionError("a scheduled time or owner was replaced after departure")
        assert visits.visit(db, vid) == row
        # The actual visiting professional can differ from the originally assigned one.
        done = visits.update(db, kit.REGISTRY, vid, {"status": "done", "staff_id": other},
                             expected_version=row["version"], actor=actor)
        assert done["staff_id"] == other
    # As in the route planner, an operator can still fill a previously missing time on the same day.
    row = visits.create(db, kit.REGISTRY, {"patient_id": pid, "kind": "pharmacy.home_visit",
                        "staff_id": actor, "visit_date": "2028-02-29"}, actor=actor)
    kit.reach(db, actor, row["visit_id"], "departed", "onsite")
    filled = visits.update(db, kit.REGISTRY, row["visit_id"], {"start_time": "12:00"},
                           expected_version=row["version"], actor=actor)
    assert filled["start_time"] == "12:00"


def test_visit_move_rechecks_same_warning_target_day_and_supports_legacy_clients(db):
    import homecare_absences
    import homecare_store

    actor, pid = kit.staff_and_patient(db)
    start, target = "2028-01-30", "2028-02-07"
    values = {"patient_id": pid, "kind": "pharmacy.home_visit", "visit_date": start}
    original = visits.create(db, kit.REGISTRY, values, actor=actor)
    vid = original["visit_id"]

    def review():
        preview = homecare_api.read(db, "visit-move-preview", {"id": str(vid), "visit_date": target},
                                    registry=kit.REGISTRY)
        return {"actor": actor, "id": vid, "expected_version": preview["preview"]["version"],
                "expected_day_token": preview["day_token"], "expected_warning_token": preview["warning_token"],
                "values": {"visit_date": target}}

    def save(body):
        return homecare_api.write(db, "visit.update", body, registry=kit.REGISTRY, allowed=None)["record"]

    def refuse(body):
        try:
            save(body)
        except homecare_store.Conflict as exc:
            assert str(exc) == "version_conflict"
        else:
            raise AssertionError("stale schedule saved")

    proposed = review()
    homecare_absences.create(db, {"patient_id": pid, "kind": "hospital", "started_on": target}, actor=actor)
    again = review()
    assert proposed["expected_warning_token"] == again["expected_warning_token"]
    assert proposed["expected_day_token"] != again["expected_day_token"]
    refuse(proposed)
    assert visits.visit(db, vid) == original
    moved = save(again)
    refuse(again)
    assert _read(db, f"from={start}&view=staff")[0]["planned"] == 0
    assert _read(db, f"from={target}&view=staff")[0]["planned"] == 1
    assert sum(day["planned"] for day in _read(db, "from=2028-02-01&view=month")) == 1
    # Older clients omit both preview tokens. Their version must still match.
    legacy = {"actor": actor, "id": vid, "expected_version": moved["version"], "values": {"visit_date": start}}
    assert save(legacy)["visit_date"] == start
    refuse(legacy)


def test_moving_several_visits_reads_progress_once_and_rejects_the_whole_stale_batch(db):
    import homecare_store
    import homecare_visit_batches as batches

    actor, pid = kit.staff_and_patient(db)
    values = {"patient_id": pid, "kind": "pharmacy.home_visit", "visit_date": "2028-02-29", "staff_id": actor}
    ids = [visits.create(db, kit.REGISTRY, values, actor=actor)["visit_id"] for _ in range(6)]
    operations = [{"op": "update", "visit_id": vid, "expected_version": 1, "values": {"visit_date": "2028-03-07"}}
                  for vid in ids]
    kit.reach(db, actor, ids[-1], "departed")
    sql = []
    db.set_trace_callback(sql.append)
    try:
        batches.apply(db, kit.REGISTRY, "core.reassign", operations, actor=actor)
    except homecare_store.Conflict as exc:
        assert exc.batch_index == 6
    else:
        raise AssertionError("a batch moved a visit under way")
    finally:
        db.set_trace_callback(None)
    assert len([query for query in sql if "JOIN pharmacy_visit_episodes" in query]) == 1
    assert _read(db, "from=2028-02-29&view=staff")[0]["planned"] == 6
    assert _read(db, "from=2028-03-07&view=staff")[0]["planned"] == 0
    assert all(visits.visit(db, vid)["version"] == 1 for vid in ids)
