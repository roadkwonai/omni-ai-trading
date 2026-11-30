"""Read the learning-summary delivery status from archived Jev requests."""
from collections import Counter
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
import sqlite3

from research_store import ROOT
from sqlite_ro import database_revision, ro_connect


QUESTIONS = ('candidate', 'holding', 'reentry', 'watchlist')


@lru_cache(maxsize=32)
def _counts(path, day, end, revision):
    with ro_connect(path, timeout=.1) as db:
        rows = db.execute('''
            SELECT question,
                   CASE WHEN json_valid(inputs)
                        THEN json_type(inputs, '$.state.selection_learning') END,
                   CASE WHEN json_valid(response)
                        THEN json_extract(response, '$.request_metrics.context_preflight.learning_summary') END
            FROM model_inputs
            WHERE time >= ? AND time < ? AND engine = 'jev'
              AND question IN ('candidate', 'holding', 'reentry', 'watchlist')
            ORDER BY time
        ''', (day, end))
        totals = {question: Counter() for question in QUESTIONS}
        for question, present, metric in rows:
            if present == 'object' and metric == 'included':
                status = 'included'
            elif present is None and metric in ('dropped', 'unavailable'):
                status = metric
            else:
                status = 'legacy'
            totals[question][status] += 1
    return tuple((question, tuple(totals[question][status] for status in
                                  ('included', 'dropped', 'unavailable', 'legacy')))
                 for question in QUESTIONS if totals[question])


def audit_day(day, db=None):
    """Count recorded delivery per Jev question without writing or calling a service."""
    try:
        target = date.fromisoformat(day)
        if target.isoformat() != day:
            raise ValueError('day must use YYYY-MM-DD')
        path = Path(db) if db is not None else ROOT / 'market-research.sqlite3'
        revision = database_revision(path)
        if revision[0] is None:
            return {'status': 'unavailable', 'requests': []}
        counts = _counts(str(path.resolve()), day, (target + timedelta(days=1)).isoformat(), revision)
    except (TypeError, ValueError, OSError, sqlite3.Error, OverflowError):
        return {'status': 'unavailable', 'requests': []}
    requests = []
    for question, values in counts:
        included, dropped, unavailable, legacy = values
        requests.append({'question': question, 'total': sum(values), 'included': included,
                         'dropped': dropped, 'unavailable': unavailable, 'legacy': legacy})
    return {'status': 'ready', 'requests': requests}
