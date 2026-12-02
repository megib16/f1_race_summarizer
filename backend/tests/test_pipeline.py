import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import pipeline
from tests.fakes import FakeSession, install_fake_fetcher
from models import Base, Race, DriverResult, LapPosition, PitStop, SprintResult, RaceMeta


def make_test_session_factory():
    engine = create_engine("sqlite://", poolclass=StaticPool)
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)


def test_run_pending_races_only_fetches_missing_rounds(monkeypatch):
    TestSessionLocal = make_test_session_factory()

    db = TestSessionLocal()
    db.add(Race(race_id=1, name="Already Fetched GP", round=1, date="2026-03-01"))
    db.flush()
    from models import IngestState
    db.add(IngestState(race_id=1, race_refreshed_at=datetime.date.today().isoformat(), race_complete=True))
    db.commit()
    db.close()

    monkeypatch.setattr(pipeline, "SessionLocal", TestSessionLocal)
    monkeypatch.setattr(
        pipeline.fetcher,
        "get_completed_races",
        lambda year, today=None: [
            {"round": 1, "name": "Already Fetched GP", "has_sprint": False},
            {"round": 2, "name": "New GP", "has_sprint": True},
        ],
    )
    monkeypatch.setattr(pipeline, "backfill_circuit_maps", lambda **kw: [])

    fetched = []
    monkeypatch.setattr(
        pipeline,
        "run_pipeline",
        lambda year, race, has_sprint=False, today=None: fetched.append((race, has_sprint)) or True,
    )

    failed = pipeline.run_pending_races(2026)

    # fetched by round number (FastF1 name matching is fuzzy), not by name
    assert fetched == [(2, True)]
    assert failed == []


def test_run_pending_races_does_not_skip_a_round_already_stored_for_another_season(monkeypatch):
    TestSessionLocal = make_test_session_factory()
    db = TestSessionLocal()
    db.add(Race(name="Old GP", round=1, date="2026-03-01"))
    db.commit()
    db.close()

    monkeypatch.setattr(pipeline, "SessionLocal", TestSessionLocal)
    monkeypatch.setattr(
        pipeline.fetcher, "get_completed_races",
        lambda year, today=None: [{"round": 1, "name": "New Season GP", "has_sprint": False}],
    )
    monkeypatch.setattr(pipeline, "backfill_circuit_maps", lambda **kw: [])
    fetched = []
    monkeypatch.setattr(pipeline, "run_pipeline", lambda year, race, has_sprint=False, today=None: fetched.append(race) or True)

    pipeline.run_pending_races(2027)

    assert fetched == [1]


def test_run_pending_races_reports_failures(monkeypatch):
    monkeypatch.setattr(pipeline, "SessionLocal", make_test_session_factory())
    monkeypatch.setattr(
        pipeline.fetcher, "get_completed_races",
        lambda year, today=None: [{"round": 1, "name": "Broken GP", "has_sprint": False}],
    )
    monkeypatch.setattr(pipeline, "backfill_circuit_maps", lambda **kw: [])
    monkeypatch.setattr(pipeline, "run_pipeline", lambda *a, **k: False)

    assert pipeline.run_pending_races(2026) == ["Broken GP"]


@pytest.fixture
def pipeline_db(monkeypatch):
    TestSessionLocal = make_test_session_factory()
    monkeypatch.setattr(pipeline, "SessionLocal", TestSessionLocal)
    return TestSessionLocal


def test_run_pipeline_stores_race_when_fastest_lap_is_missing(monkeypatch, pipeline_db):
    install_fake_fetcher(monkeypatch, fastest_lap=None)

    assert pipeline.run_pipeline(2026, 1) is True

    db = pipeline_db()
    race = db.query(Race).one()
    assert race.fastest_lap_driver is None
    assert db.query(DriverResult).count() == 2


def test_run_pipeline_tolerates_nan_grid_and_skips_nan_positions(monkeypatch, pipeline_db):
    results = [
        {"Position": 1.0, "GridPosition": float("nan"), "FullName": "A", "TeamName": "T", "Abbreviation": "A", "Time": "t"},
        {"Position": float("nan"), "GridPosition": 3.0, "FullName": "B", "TeamName": "T", "Abbreviation": "B", "Time": "t"},
    ]
    install_fake_fetcher(monkeypatch, results=results)

    assert pipeline.run_pipeline(2026, 1) is True

    db = pipeline_db()
    rows = db.query(DriverResult).all()
    assert [(r.full_name, r.position, r.grid_position) for r in rows] == [("A", 1, None)]
    assert db.query(LapPosition).count() == 1  # NaN-position lap skipped


def test_run_pipeline_returns_false_when_session_cannot_load(monkeypatch, pipeline_db):
    monkeypatch.setattr(pipeline.fetcher, "load_session", lambda y, r: None)

    assert pipeline.run_pipeline(2026, 1) is False
    assert pipeline_db().query(Race).count() == 0


def test_run_pipeline_is_idempotent_keeps_race_id_and_sprint(monkeypatch, pipeline_db):
    install_fake_fetcher(monkeypatch)
    assert pipeline.run_pipeline(2026, 1, has_sprint=True)
    first_id = pipeline_db().query(Race).one().race_id

    assert pipeline.run_pipeline(2026, 1, has_sprint=True)

    db = pipeline_db()
    assert db.query(Race).one().race_id == first_id
    assert db.query(DriverResult).count() == 2
    assert db.query(PitStop).count() == 1
    assert db.query(LapPosition).count() == 1
    assert db.query(SprintResult).count() == 2  # re-ingestion replaces rather than duplicates sprint rows


def test_race_is_stored_when_sprint_is_unavailable(monkeypatch, pipeline_db):
    install_fake_fetcher(monkeypatch, sprint="unavailable")

    assert pipeline.run_pipeline(2026, 1, has_sprint=True) is True

    db = pipeline_db()
    assert db.query(Race).count() == 1
    assert db.query(DriverResult).count() == 2
    assert db.query(SprintResult).count() == 0


def test_race_is_stored_when_sprint_loading_raises(monkeypatch, pipeline_db):
    install_fake_fetcher(monkeypatch)
    def boom(y, r):
        raise RuntimeError("network down")
    monkeypatch.setattr(pipeline.fetcher, "load_sprint_session", boom)

    assert pipeline.run_pipeline(2026, 1, has_sprint=True) is True
    assert pipeline_db().query(Race).count() == 1


def test_rerun_with_sprint_unavailable_keeps_existing_sprint_rows(monkeypatch, pipeline_db):
    install_fake_fetcher(monkeypatch)
    assert pipeline.run_pipeline(2026, 1, has_sprint=True)
    install_fake_fetcher(monkeypatch, sprint="unavailable")

    assert pipeline.run_pipeline(2026, 1, has_sprint=True)
    assert pipeline.run_pipeline(2026, 1)  # has_sprint defaults to False

    assert pipeline_db().query(SprintResult).count() == 2


import datetime

TODAY = datetime.date(2026, 5, 1)


def ingest_without_sprint(monkeypatch, pipeline_db):
    """Ingest round 1 on TODAY with the sprint unavailable (counts as attempt 1)."""
    install_fake_fetcher(monkeypatch, sprint="unavailable")
    monkeypatch.setattr(pipeline.datetime, "date", type("D", (datetime.date,), {"today": classmethod(lambda cls: TODAY)}))
    assert pipeline.run_pipeline(2026, 1, has_sprint=True)
    return [{"round": 1, "name": "Test GP", "has_sprint": True}]


def count_sprint_loads(monkeypatch, available):
    calls = []
    def load(y, r):
        calls.append(r)
        return FakeSession() if available() else None
    monkeypatch.setattr(pipeline.fetcher, "load_sprint_session", load)
    return calls


def test_sprint_added_on_later_run_via_backfill(monkeypatch, pipeline_db):
    events = ingest_without_sprint(monkeypatch, pipeline_db)
    state = {"up": False}
    install_fake_fetcher(monkeypatch)
    calls = count_sprint_loads(monkeypatch, lambda: state["up"])
    later = TODAY + datetime.timedelta(days=3)

    # Due but still unavailable: reported as pending, nothing written, no exception.
    assert pipeline.backfill_sprints(2026, events, today=later) == ["Test GP"]
    assert pipeline_db().query(SprintResult).count() == 0

    state["up"] = True  # sprint now available
    much_later = later + datetime.timedelta(days=7)
    assert pipeline.backfill_sprints(2026, events, today=much_later) == []
    assert pipeline_db().query(SprintResult).count() == 2

    # Idempotent and no further loads once rows exist.
    n = len(calls)
    assert pipeline.backfill_sprints(2026, events, today=much_later) == []
    assert pipeline_db().query(SprintResult).count() == 2
    assert len(calls) == n


def test_unavailable_sprint_is_not_reloaded_every_day(monkeypatch, pipeline_db):
    events = ingest_without_sprint(monkeypatch, pipeline_db)  # attempt 1 on TODAY
    install_fake_fetcher(monkeypatch)
    calls = count_sprint_loads(monkeypatch, lambda: False)

    # Daily runs for 30 days against a permanently unavailable sprint.
    for day in range(1, 31):
        pipeline.backfill_sprints(2026, events, today=TODAY + datetime.timedelta(days=day))

    # Backoff: 2d, 4d, then weekly -> far fewer than 30 loads, but never zero.
    assert 3 <= len(calls) <= 6
    meta = pipeline_db().query(RaceMeta).one()
    assert meta.sprint_attempts == 1 + len(calls)


def test_sprint_retry_delay_schedule():
    assert [pipeline.sprint_retry_delay_days(n) for n in (0, 1, 2, 3, 4, 10)] == [0, 2, 4, 7, 7, 7]


def test_sprint_attempt_metadata_is_reset_when_race_is_reingested(monkeypatch, pipeline_db):
    ingest_without_sprint(monkeypatch, pipeline_db)
    assert pipeline_db().query(RaceMeta).count() == 1

    install_fake_fetcher(monkeypatch)  # sprint available on the re-run
    assert pipeline.run_pipeline(2026, 1, has_sprint=True, force_sprint=True)

    db = pipeline_db()
    assert db.query(SprintResult).count() == 2
    assert db.query(RaceMeta).one().sprint_attempts == 0
    assert db.query(RaceMeta).one().sprint_last_attempt is None


def test_run_pending_races_retries_missing_sprint_without_failing(monkeypatch, pipeline_db, caplog):
    events = ingest_without_sprint(monkeypatch, pipeline_db)
    monkeypatch.setattr(pipeline.fetcher, "get_completed_races", lambda year, today=None: events)
    monkeypatch.setattr(pipeline, "backfill_circuit_maps", lambda **kw: [])
    install_fake_fetcher(monkeypatch)
    state = {"up": False}
    count_sprint_loads(monkeypatch, lambda: state["up"])
    later = TODAY + datetime.timedelta(days=3)

    assert pipeline.run_pending_races(2026, today=later) == []  # not a failure
    assert "Sprint results still unavailable for: Test GP" in caplog.text

    state["up"] = True
    assert pipeline.run_pending_races(2026, today=later + datetime.timedelta(days=7)) == []
    assert pipeline_db().query(SprintResult).count() == 2


def test_backfill_ignores_non_sprint_events_and_unstored_races(monkeypatch, pipeline_db):
    install_fake_fetcher(monkeypatch)
    events = [
        {"round": 1, "name": "No Sprint", "has_sprint": False},
        {"round": 9, "name": "Not Stored Yet", "has_sprint": True},
    ]
    assert pipeline.backfill_sprints(2026, events) == []


def test_same_name_in_a_different_season_is_a_separate_race(monkeypatch, pipeline_db):
    install_fake_fetcher(monkeypatch, name="Test GP", date="2026-03-01", rnd=1)
    assert pipeline.run_pipeline(2026, 1)
    install_fake_fetcher(monkeypatch, name="Test GP", date="2027-03-01", rnd=1)
    assert pipeline.run_pipeline(2027, 1)

    dates = sorted(r.date for r in pipeline_db().query(Race).all())
    assert dates == ["2026-03-01", "2027-03-01"]


# --- circuit maps ---------------------------------------------------------

import json
from models import CircuitMap, IngestState
from tests.fakes import raw_payload


def stub_circuit_source(monkeypatch, payload=..., key=15, error=None):
    calls = []

    def fetch(year, circuit_key):
        calls.append((year, circuit_key))
        if error:
            raise error
        return raw_payload() if payload is ... else payload

    monkeypatch.setattr(pipeline.fetcher, "get_circuit_key", lambda s: key)
    monkeypatch.setattr(pipeline.fetcher, "fetch_circuit_payload", fetch)
    return calls


def test_ingest_stores_circuit_map_for_the_races_own_year(monkeypatch, pipeline_db):
    install_fake_fetcher(monkeypatch)
    calls = stub_circuit_source(monkeypatch)

    assert pipeline.run_pipeline(2026, 1)

    row = pipeline_db().query(CircuitMap).one()
    assert calls == [(2026, 15)]  # layouts change by year: always ask for this race's season
    assert row.status == "available" and row.circuit_key == 15
    assert json.loads(row.data)["circuit_name"] == "Test Circuit"


def test_source_without_data_is_recorded_as_unavailable(monkeypatch, pipeline_db):
    install_fake_fetcher(monkeypatch)
    stub_circuit_source(monkeypatch, payload=None, key=153)

    assert pipeline.run_pipeline(2026, 1)

    row = pipeline_db().query(CircuitMap).one()
    assert (row.status, row.reason, row.data) == ("unavailable", "no_data", None)


def test_circuit_lookup_error_never_blocks_the_race_and_is_not_recorded(monkeypatch, pipeline_db):
    install_fake_fetcher(monkeypatch)
    stub_circuit_source(monkeypatch, error=ConnectionError("offline"))

    assert pipeline.run_pipeline(2026, 1) is True

    db = pipeline_db()
    assert db.query(Race).count() == 1
    assert db.query(CircuitMap).count() == 0  # retried next run


def test_reingest_keeps_previous_map_if_lookup_fails_then_replaces_it(monkeypatch, pipeline_db):
    install_fake_fetcher(monkeypatch)
    stub_circuit_source(monkeypatch)
    assert pipeline.run_pipeline(2026, 1)
    before = pipeline_db().query(CircuitMap).one().data

    stub_circuit_source(monkeypatch, error=ConnectionError("offline"))
    assert pipeline.run_pipeline(2026, 1)
    assert pipeline_db().query(CircuitMap).one().data == before

    stub_circuit_source(monkeypatch, payload=raw_payload(rotation=90))
    assert pipeline.run_pipeline(2026, 1)
    rows = pipeline_db().query(CircuitMap).all()
    assert len(rows) == 1 and json.loads(rows[0].data)["rotation"] == 90


def seed_races(pipeline_db):
    db = pipeline_db()
    db.add_all([
        Race(race_id=1, name="Barcelona GP", date="2026-06-14", round=7),
        Race(race_id=2, name="Madrid GP", date="2026-09-13", round=14),
        Race(race_id=3, name="Undated", date=None, round=None),
    ])
    db.commit()


def stub_backfill_sources(monkeypatch, keys, payloads, errors=()):
    asked = []
    monkeypatch.setattr(pipeline.fetcher, "load_session_info", lambda year, rnd: (year, rnd))
    monkeypatch.setattr(pipeline.fetcher, "get_circuit_key", lambda s: keys[s])

    def fetch(year, key):
        asked.append((year, key))
        if key in errors:
            raise ConnectionError("offline")
        return payloads.get(key)

    monkeypatch.setattr(pipeline.fetcher, "fetch_circuit_payload", fetch)
    return asked


def test_backfill_fills_missing_maps_and_reports_races_without_one(monkeypatch, pipeline_db):
    seed_races(pipeline_db)
    stub_backfill_sources(monkeypatch, {(2026, 7): 15, (2026, 14): 153}, {15: raw_payload()})

    missing = pipeline.backfill_circuit_maps()

    rows = {r.race_id: r.status for r in pipeline_db().query(CircuitMap)}
    assert rows == {1: "available", 2: "unavailable"}  # undated race skipped
    assert missing == ["Madrid GP"]


def test_backfill_does_not_refetch_existing_or_unavailable_unless_asked(monkeypatch, pipeline_db):
    seed_races(pipeline_db)
    keys = {(2026, 7): 15, (2026, 14): 153}
    asked = stub_backfill_sources(monkeypatch, keys, {15: raw_payload()})
    pipeline.backfill_circuit_maps()
    asked.clear()

    pipeline.backfill_circuit_maps()
    assert asked == []  # nothing re-requested on a normal run

    stub_backfill_sources(monkeypatch, keys, {15: raw_payload(), 153: raw_payload()})
    assert pipeline.backfill_circuit_maps(retry_unavailable=True) == []
    statuses = {r.race_id: r.status for r in pipeline_db().query(CircuitMap)}
    assert statuses == {1: "available", 2: "available"}


def test_backfill_network_error_records_nothing_so_it_is_retried(monkeypatch, pipeline_db):
    seed_races(pipeline_db)
    stub_backfill_sources(monkeypatch, {(2026, 7): 15, (2026, 14): 153}, {}, errors=(15, 153))

    missing = pipeline.backfill_circuit_maps()

    assert sorted(missing) == ["Barcelona GP", "Madrid GP"]
    assert pipeline_db().query(CircuitMap).count() == 0


def test_malformed_optional_map_never_blocks_ingestion(monkeypatch, pipeline_db):
    install_fake_fetcher(monkeypatch)
    stub_circuit_source(monkeypatch)
    monkeypatch.setattr(pipeline.circuit, "build_circuit_map", lambda raw: (_ for _ in ()).throw(ValueError("bad payload")))
    assert pipeline.run_pipeline(2026, 1)
    assert pipeline_db().query(Race).count() == 1
    assert pipeline_db().query(CircuitMap).count() == 0


def test_empty_and_smaller_classifications_preserve_existing_data(monkeypatch, pipeline_db):
    install_fake_fetcher(monkeypatch)
    assert pipeline.run_pipeline(2026, 1)
    install_fake_fetcher(monkeypatch, results=[])
    assert not pipeline.run_pipeline(2026, 1)
    install_fake_fetcher(monkeypatch, results=[{"Position": 1, "FullName": "A Driver"}])
    assert not pipeline.run_pipeline(2026, 1)
    assert pipeline_db().query(DriverResult).count() == 2


def test_refresh_policy_checks_recent_partial_and_legacy_races():
    today = datetime.date(2026, 11, 9)
    assert pipeline.refresh_due("2026-03-01", None, False, today)
    assert pipeline.refresh_due("2026-11-08", "2026-11-08", True, today)
    assert pipeline.refresh_due("2026-03-01", "2026-11-08", False, today)
    assert not pipeline.refresh_due("2026-03-01", "2026-11-08", True, today)
    assert pipeline.refresh_due("2026-03-01", "2026-11-02", True, today)


def test_partial_sprint_is_retried_and_fuller_data_is_preserved(monkeypatch, pipeline_db):
    from models import IngestState
    install_fake_fetcher(monkeypatch)
    monkeypatch.setattr(pipeline.fetcher, "get_sprint_results", lambda s: [
        {"Position": 1, "FullName": "A", "TeamName": "T"},
        {"Position": float("nan"), "FullName": "B", "TeamName": "T"},
    ])
    assert pipeline.run_pipeline(2026, 1, has_sprint=True)
    assert not pipeline_db().query(IngestState).one().sprint_complete
    monkeypatch.setattr(pipeline.fetcher, "get_sprint_results", lambda s: [
        {"Position": 1, "FullName": "A", "TeamName": "T"},
        {"Position": 2, "FullName": "B", "TeamName": "T"},
    ])
    events = [{"round": 1, "name": "Test GP", "has_sprint": True}]
    later = datetime.date.today() + datetime.timedelta(days=2)
    assert pipeline.backfill_sprints(2026, events, today=later) == []
    assert pipeline_db().query(SprintResult).count() == 2
    monkeypatch.setattr(pipeline.fetcher, "get_sprint_results", lambda s: [{"Position": 1, "FullName": "A", "TeamName": "T"}])
    assert pipeline.backfill_sprints(2026, events, today=later + datetime.timedelta(days=7)) == ["Test GP"]
    assert pipeline_db().query(SprintResult).count() == 2


def test_weather_failure_is_optional_and_awarded_points_are_stored(monkeypatch, pipeline_db):
    install_fake_fetcher(monkeypatch, results=[{
        "Position": 1, "FullName": "A", "Abbreviation": "A", "TeamName": "T", "Time": "t",
        "Points": 12.5, "Status": "Finished",
    }])
    monkeypatch.setattr(pipeline.fetcher, "get_weather_data", lambda s: (_ for _ in ()).throw(ValueError("weather missing")))
    assert pipeline.run_pipeline(2026, 1)
    db = pipeline_db()
    assert db.query(Race).one().air_temp is None
    assert db.query(Race).one().rainfall is None
    assert db.query(DriverResult).one().points == 12.5


def test_reingestion_with_sqlite_foreign_keys_enabled(monkeypatch, tmp_path):
    from database import make_engine
    from migrate import upgrade
    engine = make_engine(f"sqlite:///{tmp_path / 'ingest.db'}")
    upgrade(engine)
    Session = sessionmaker(bind=engine)
    monkeypatch.setattr(pipeline, "SessionLocal", Session)
    install_fake_fetcher(monkeypatch)
    assert pipeline.run_pipeline(2026, 1, has_sprint=True)
    assert pipeline.run_pipeline(2026, 1, has_sprint=True)
    with Session() as db:
        assert db.query(Race).count() == 1
        assert db.query(DriverResult).count() == 2
    engine.dispose()


def test_race_refresh_does_not_bypass_sprint_backoff(monkeypatch, pipeline_db):
    ingest_without_sprint(monkeypatch, pipeline_db)
    before = pipeline_db().query(RaceMeta).one()
    previous = (before.sprint_attempts, before.sprint_last_attempt)
    install_fake_fetcher(monkeypatch, sprint="unavailable")
    calls = count_sprint_loads(monkeypatch, lambda: False)
    assert pipeline.run_pipeline(2026, 1, has_sprint=True)
    assert calls == []
    after = pipeline_db().query(RaceMeta).one()
    assert (after.sprint_attempts, after.sprint_last_attempt) == previous
    assert pipeline.run_pipeline(2026, 1, has_sprint=True, force_sprint=True)
    assert len(calls) == 1


def test_late_database_failure_rolls_back_parent_and_all_children(monkeypatch, pipeline_db):
    install_fake_fetcher(monkeypatch, name="Original")
    assert pipeline.run_pipeline(2026, 1)
    with pipeline_db() as db:
        race_id = db.query(Race).one().race_id
        original_names = sorted(r.full_name for r in db.query(DriverResult))
    install_fake_fetcher(monkeypatch, name="Replacement", results=[
        {"Position": p, "GridPosition": p, "FullName": "Duplicate", "Abbreviation": "D", "TeamName": "T", "Time": "t"}
        for p in (1, 2)
    ])
    assert not pipeline.run_pipeline(2026, 1)
    with pipeline_db() as db:
        assert db.query(Race).one().name == "Original"
        assert db.query(Race).one().race_id == race_id
        assert sorted(r.full_name for r in db.query(DriverResult)) == original_names
        assert db.query(LapPosition).count() == 1
        assert db.query(PitStop).count() == 1


def test_network_downloads_do_not_hold_database_connections(monkeypatch, pipeline_db):
    from sqlalchemy import event
    engine = pipeline_db.kw["bind"]
    active = [0]
    violations = []
    def checkout(*args):
        active[0] += 1
    def checkin(*args):
        active[0] -= 1
    event.listen(engine, "checkout", checkout)
    event.listen(engine, "checkin", checkin)
    install_fake_fetcher(monkeypatch)
    stub_circuit_source(monkeypatch)
    monkeypatch.setattr(pipeline.fetcher, "load_session_info", lambda *args: FakeSession())
    for name in ("load_session", "load_sprint_session", "load_session_info", "fetch_circuit_payload"):
        original = getattr(pipeline.fetcher, name)
        def guard(*args, _name=name, _original=original, **kwargs):
            if active[0]:
                violations.append(_name)
            return _original(*args, **kwargs)
        monkeypatch.setattr(pipeline.fetcher, name, guard)
    try:
        today = datetime.date(2026, 11, 10)
        assert pipeline.run_pipeline(2026, 1, has_sprint=True, today=today)
        with pipeline_db.begin() as db:
            db.query(CircuitMap).delete()
        assert pipeline.backfill_circuit_maps(today=today) == []
        events = [{"round": 1, "name": "Test GP", "has_sprint": True}]
        assert pipeline.backfill_sprints(2026, events, today=today + datetime.timedelta(days=7)) == []
        assert violations == []
        assert active[0] == 0
    finally:
        event.remove(engine, "checkout", checkout)
        event.remove(engine, "checkin", checkin)


def test_invalid_source_identity_is_rejected_before_writing(monkeypatch, pipeline_db):
    install_fake_fetcher(monkeypatch, results=[{
        "Position": 1, "GridPosition": 1, "FullName": None, "Abbreviation": "A",
        "TeamName": "Team", "Time": "t",
    }])
    assert not pipeline.run_pipeline(2026, 1)
    with pipeline_db() as db:
        assert db.query(Race).count() == 0
        assert db.query(DriverResult).count() == 0


def test_timing_fallback_keeps_existing_pits(monkeypatch, pipeline_db):
    from fastf1.core import DataNotLoadedError
    from ingest_data import normalize_race
    install_fake_fetcher(monkeypatch)
    assert pipeline.run_pipeline(2026, 1)
    session = pipeline.fetcher.load_session(2026, 1)
    payload = normalize_race(
        info=pipeline.fetcher.get_race_info(session), rows=pipeline.fetcher.get_race_results(session),
        lap_data=pipeline.fetcher.get_lap_data(session), pits=[], fastest={},
        weather={'air_temp': None, 'track_temp': None, 'rainfall': None},
    )
    def unavailable(_):
        raise DataNotLoadedError('timing unavailable')
    monkeypatch.setattr(pipeline.fetcher, 'get_race_info', unavailable)
    monkeypatch.setattr(pipeline.classification_fallback, 'fetch_race', lambda *args: payload)
    assert pipeline.run_pipeline(2026, 1)
    with pipeline_db() as db:
        assert db.query(Race).count() == 1
        assert db.query(PitStop).count() == 1
        assert db.query(LapPosition).count() == len(payload.laps)


def test_reingest_uses_driver_codes_to_keep_championship_names_consistent(monkeypatch, pipeline_db):
    install_fake_fetcher(monkeypatch)
    assert pipeline.run_pipeline(2026, 1)
    original = pipeline.fetcher.get_race_results
    def renamed(session):
        rows = original(session)
        return [{**row, 'FullName': 'New feed alias'} if index == 0 else row
                for index, row in enumerate(rows)]
    with pipeline_db() as db:
        expected = db.query(DriverResult).order_by(DriverResult.position).first().full_name
    monkeypatch.setattr(pipeline.fetcher, 'get_race_results', renamed)
    assert pipeline.run_pipeline(2026, 1)
    with pipeline_db() as db:
        assert db.query(DriverResult).order_by(DriverResult.position).first().full_name == expected
