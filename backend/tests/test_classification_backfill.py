import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backfill_classifications as backfill
from models import Base, Race, DriverResult, SprintResult


@pytest.fixture
def stored(monkeypatch):
    engine = create_engine('sqlite://', poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    with Session.begin() as db:
        db.add(Race(race_id=1, name='GP', date='2026-03-15', round=2, summary='unchanged'))
    with Session.begin() as db:
        db.add_all([
            DriverResult(race_id=1, full_name='Kimi Antonelli', abbreviation='ANT', position=2, team='Team'),
            DriverResult(race_id=1, full_name='George Russell', abbreviation='RUS', position=1, team='Team'),
            SprintResult(race_id=1, full_name='Kimi Antonelli', position=2, team='Team'),
            SprintResult(race_id=1, full_name='George Russell', position=1, team='Team'),
        ])
    monkeypatch.setattr(backfill, 'SessionLocal', Session)
    try:
        yield Session
    finally:
        engine.dispose()


def classification(sprint=False):
    return {'date': '2026-03-15', 'results': [
        {'full_name': 'George Russell', 'abbreviation': 'RUS', 'position': 1, 'points': 8 if sprint else 25, 'status': 'Finished'},
        {'full_name': 'Andrea Kimi Antonelli', 'abbreviation': 'ANT', 'position': 2, 'points': 7 if sprint else 18, 'status': 'Finished'},
    ]}


def test_backfill_matches_codes_preserves_names_and_is_retry_safe(monkeypatch, stored):
    calls = []
    def fetch(year, rnd, *, sprint=False):
        calls.append((year, rnd, sprint))
        return classification(sprint)
    monkeypatch.setattr(backfill.fetcher, 'fetch_classification', fetch)
    assert backfill.backfill_classifications(2026, request_delay=0) == (['GP'], [])
    with stored() as db:
        assert db.query(DriverResult).filter_by(abbreviation='ANT').one().points == 18
        assert db.query(SprintResult).filter_by(full_name='Kimi Antonelli').one().points == 7
        assert db.query(Race).one().summary == 'unchanged'
        assert db.query(DriverResult).count() == 2
    assert backfill.backfill_classifications(2026, request_delay=0) == ([], [])
    assert len(calls) == 2


def test_sprint_identity_mismatch_keeps_all_existing_classifications(monkeypatch, stored):
    def fetch(year, rnd, *, sprint=False):
        data = classification(sprint)
        if sprint:
            data['results'][0]['abbreviation'] = 'OTHER'
        return data
    monkeypatch.setattr(backfill.fetcher, 'fetch_classification', fetch)
    assert backfill.backfill_classifications(2026, request_delay=0) == ([], ['GP'])
    with stored() as db:
        assert all(row.points is None for row in db.query(DriverResult))
        assert all(row.points is None for row in db.query(SprintResult))


def test_wrong_event_date_is_not_applied(monkeypatch, stored):
    monkeypatch.setattr(backfill.fetcher, 'fetch_classification', lambda *a, **k: {'date': '2026-03-16', 'results': []})
    assert backfill.backfill_classifications(2026, request_delay=0) == ([], ['GP'])
    with stored() as db:
        assert all(row.points is None for row in db.query(DriverResult))
