from types import SimpleNamespace

import pandas as pd
import pytest

import classification_fallback as fallback
from classification_fallback import fetch_race


def page(rows, *, round_number=20, total=2, following=None):
    return SimpleNamespace(
        total_results=total,
        description=pd.DataFrame([{'season': 2026, 'round': round_number,
                                   'raceDate': pd.Timestamp('2026-11-08')}]),
        content=[pd.DataFrame(rows)], get_next_result_page=lambda: following,
    )


def test_reads_all_pages_and_rejects_event_changes(monkeypatch):
    monkeypatch.setattr(fallback.time, 'sleep', lambda _: None)
    second = page([{'position': 2}])
    first = page([{'position': 1}], following=second)
    _, rows = fallback._read(lambda **_: first, 2026, 20)
    assert rows == [{'position': 1}, {'position': 2}]
    second.description.loc[0, 'round'] = 19
    with pytest.raises(ValueError, match='different event'):
        fallback._read(lambda **_: first, 2026, 20)


def test_rejects_empty_page_before_total_is_reached():
    first = page([], total=10)
    with pytest.raises(ValueError, match='pagination'):
        fallback._read(lambda **_: first, 2026, 20)


def test_fallback_requires_all_classified_laps_and_preserves_names(monkeypatch):
    event = pd.Series({'raceDate': pd.Timestamp('2026-11-08'), 'locality': 'São Paulo'})
    result = {'driverId': 'antonelli', 'driverCode': 'ANT', 'givenName': 'Andrea Kimi',
              'familyName': 'Antonelli', 'constructorName': 'Mercedes', 'position': 1,
              'points': 25, 'status': 'Finished', 'grid': 1, 'laps': 2}
    laps = [{'driverId': 'antonelli', 'number': n, 'position': 1} for n in (1, 2)]
    client = SimpleNamespace(get_race_results='results', get_lap_times='laps')
    monkeypatch.setattr(fallback, 'Ergast', lambda: client)
    monkeypatch.setattr(fallback, '_read', lambda method, *args: (event, [result] if method == 'results' else laps))
    session = SimpleNamespace(event={'EventName': 'São Paulo Grand Prix'},
                              results=pd.DataFrame([{'Abbreviation': 'ANT', 'FullName': 'Kimi Antonelli'}]))
    payload = fetch_race(2026, 20, session)
    assert payload.complete
    assert len(payload.laps) == 2
    assert payload.results[0].full_name == 'Kimi Antonelli'
    assert payload.fields.air_temp is None
    laps.pop()
    with pytest.raises(ValueError, match='lap counts'):
        fetch_race(2026, 20, session)
