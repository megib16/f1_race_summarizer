"""Restore source-awarded points for stored races without downloading their laps.

    python backend/backfill_classifications.py --year 2026

Each race and its stored sprint are updated atomically. Names, lap data, pits,
weather and maps are preserved. Unknown/mismatched participants cause a rollback.
"""
import argparse
import logging
import time
import unicodedata

from sqlalchemy import or_

from database import SessionLocal
import fetcher
from models import Race, DriverResult, SprintResult

logger = logging.getLogger(__name__)


def _name_key(name):
    return ''.join(c for c in unicodedata.normalize('NFKD', name).casefold() if c.isalnum())


def _match(stored, source, codes):
    if len(stored) != len(source):
        raise ValueError('Stored and source participant counts differ; re-ingest this race')
    used = set()
    matches = []
    for row in stored:
        code = codes.get(row.full_name)
        candidates = [i for i, result in enumerate(source)
                      if (code and result['abbreviation'] == code)
                      or (not code and _name_key(result['full_name']) == _name_key(row.full_name))]
        if len(candidates) != 1 or candidates[0] in used:
            raise ValueError(f'Cannot uniquely match classification for {row.full_name}')
        index = candidates[0]
        used.add(index)
        matches.append((row, source[index]))
    return matches


def backfill_classifications(year=None, request_delay=0.3):
    """Return (updated race names, failed race names). Retry only missing awards."""
    with SessionLocal() as db:
        races = db.query(Race.race_id, Race.name, Race.date, Race.round).filter(Race.date.isnot(None))
        if year is not None:
            races = races.filter(Race.date.like(f'{year}-%'))
        races = races.order_by(Race.date, Race.round).all()
        ids = [r.race_id for r in races]
        missing_race = {row[0] for row in db.query(DriverResult.race_id).filter(
            DriverResult.race_id.in_(ids), or_(DriverResult.points.is_(None), DriverResult.status.is_(None))).distinct()}
        missing_sprint = {row[0] for row in db.query(SprintResult.race_id).filter(
            SprintResult.race_id.in_(ids), or_(SprintResult.points.is_(None), SprintResult.status.is_(None))).distinct()}
        sprint_ids = {row[0] for row in db.query(SprintResult.race_id).filter(SprintResult.race_id.in_(ids)).distinct()}
    updated, failed = [], []
    for race_id, name, date, rnd in races:
        if race_id not in missing_race | missing_sprint:
            continue
        try:
            # Respect the source's request budget; no DB connection is held here.
            time.sleep(request_delay)
            race = fetcher.fetch_classification(int(date[:4]), rnd)
            sprint = None
            if race_id in sprint_ids:
                time.sleep(request_delay)
                sprint = fetcher.fetch_classification(int(date[:4]), rnd, sprint=True)
            if race['date'] != date or (sprint is not None and sprint['date'] != date):
                raise ValueError('Source event date differs from the stored race')
            with SessionLocal.begin() as db:
                current = db.query(Race).filter_by(race_id=race_id).with_for_update().one()
                if current.date != date or current.round != rnd:
                    raise ValueError("Stored race changed during the source lookup; retry")
                results = db.query(DriverResult).filter_by(race_id=race_id).all()
                codes = {row.full_name: row.abbreviation for row in results}
                matches = _match(results, race['results'], codes)
                if sprint is not None:
                    sprints = db.query(SprintResult).filter_by(race_id=race_id).all()
                    matches += _match(sprints, sprint['results'], codes)
                for row, award in matches:
                    row.points = award['points']
                    row.status = award['status']
                    row.position = award['position']
            updated.append(name)
            logger.info('Restored classifications for %s', name)
        except Exception:
            logger.exception('Classification backfill failed for %s', name)
            failed.append(name)
    return updated, failed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--year', type=int)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
    updated, failed = backfill_classifications(args.year)
    print(f'Updated {len(updated)} races; failed {len(failed)}')
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
