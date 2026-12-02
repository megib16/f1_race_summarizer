"""Import classification and lap positions when F1's timing feed is unavailable."""
import time

import fastf1
from fastf1.ergast import Ergast

from ingest_data import normalize_race, normalize_sprint


def _read(method, year, round_number):
    response = method(season=year, round=round_number, limit=100)
    rows = []
    total = response.total_results
    if not 0 < total <= 10000:
        raise ValueError('Fallback feed has no data or exceeds the import limit')
    event = None
    while True:
        if len(response.content) != 1 or len(response.description) != 1:
            raise ValueError('Fallback feed must contain exactly one event')
        current = response.description.iloc[0]
        if int(current['season']) != year or int(current['round']) != round_number:
            raise ValueError('Fallback feed refers to a different event')
        if event is not None and current['raceDate'] != event['raceDate']:
            raise ValueError('Fallback event changed during pagination')
        event = current
        page = response.content[0].to_dict('records')
        if not page or response.total_results != total:
            raise ValueError('Fallback pagination is incomplete or changed')
        rows.extend(page)
        if len(rows) >= total:
            break
        time.sleep(0.3)
        response = response.get_next_result_page()
    if len(rows) != total:
        raise ValueError('Fallback pagination returned an unexpected row count')
    return event, rows


def _result(row, names):
    code = row['driverCode']
    return {
        'FullName': names.get(code, f"{row['givenName']} {row['familyName']}"),
        'Abbreviation': code, 'TeamName': row['constructorName'],
        'Position': row['position'], 'GridPosition': row.get('grid'),
        'Time': row.get('totalRaceTime', ''), 'FastestLapTime': row.get('fastestLapTime', ''),
        'Points': row['points'], 'Status': row['status'],
    }


def fetch_race(year, round_number, session):
    """Require complete lap pagination; never manufacture weather or tyre data."""
    client = Ergast()
    names = dict(zip(session.results['Abbreviation'], session.results['FullName']))
    with fastf1.Cache.disabled():
        event, results = _read(client.get_race_results, year, round_number)
        lap_event, laps = _read(client.get_lap_times, year, round_number)
    if event['raceDate'] != lap_event['raceDate']:
        raise ValueError('Fallback classification and laps refer to different dates')
    drivers = {r['driverId']: r['driverCode'] for r in results}
    expected = {r['driverId']: int(r['laps']) for r in results}
    actual = {driver: 0 for driver in drivers}
    seen = set()
    for row in laps:
        key = row['driverId'], int(row['number'])
        if key in seen or key[0] not in drivers or not 1 <= key[1] <= expected[key[0]]:
            raise ValueError('Fallback contains duplicate or invalid laps')
        seen.add(key)
        actual[key[0]] += 1
    if actual != expected:
        raise ValueError('Fallback laps do not match the classified lap counts')
    return normalize_race(
        info={'name': session.event['EventName'], 'location': event['locality'],
              'date': event['raceDate'].date().isoformat(), 'round': round_number,
              'total_laps': max(expected.values())},
        rows=[_result(row, names) for row in results],
        lap_data=[{'Driver': drivers[r['driverId']], 'LapNumber': r['number'],
                   'Position': r['position']} for r in laps],
        pits=[], fastest={}, weather={'air_temp': None, 'track_temp': None, 'rainfall': None},
    )


def fetch_sprint(year, round_number, session):
    with fastf1.Cache.disabled():
        _, rows = _read(Ergast().get_sprint_results, year, round_number)
    names = dict(zip(session.results['Abbreviation'], session.results['FullName']))
    return normalize_sprint([_result(row, names) for row in rows])
