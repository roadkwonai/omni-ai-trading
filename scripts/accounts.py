"""Per-account automation settings (accounts.json): main engine, auto ON/OFF and budget.

Account numbers are never stored here, only a SHA-256 hash and a masked label. A live account orders only through the
guarded paths (nh_live_follow for Jev accounts, longterm_live for long-term ones) and only with its automation and
live-order switches on; its budget may only lower the approved live limits. A missing or invalid file falls back to
safe defaults (live auto OFF).
"""
from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from src.config.paths import get_runtime_root

FILE = get_runtime_root() / 'nhplug/accounts.json'
# How an account trades (user 2026-11-17): Jev trading (the shared paper runner; live accounts mirror its fills) or the
# long-term engine (vibe_longterm; live accounts only, executed by scripts/longterm_live.py). The paper account is Jev.
ENGINES = ('jev', 'longterm')
ENGINE_LABELS = {'jev': 'Jev 트레이딩', 'longterm': '장기투자'}
# User decision 2026-11-12: each live account sets its own 1-share price cap, at most 2,000,000 KRW (was a fixed 10,000).
# The account's capital still bounds what one share can cost.
LIVE_PRICE_HARD_CAP = 2_000_000
# User decision 2026-11-17: live capital is set per account in the dashboard within the money in that account; this is only
# a typo ceiling and equals nhplug_live_guard.CAPITAL_MAX (test_accounts checks it).
LIVE_CAPITAL_MAX = 1_000_000_000
BUDGET_LIMITS = {
    # first buy <= the per-order limit and per symbol <= the held-amount limit (checked below); the outer bounds follow
    # PAPER_LIMITS (raised 2026-11-13 so they never stop a value the order limits allow)
    'paper': {'first_buy_krw': (100_000, 100_000_000), 'per_symbol_krw': (100_000, 5_000_000_000)},
    # Approved live caps (AGENTS.md): capital within the account's money (typo ceiling LIVE_CAPITAL_MAX), the account's
    # 1-share price cap up to 2,000,000 KRW, a daily loss per account up to 30,000 KRW (user 2026-11-25; the default is 20,000).
    'live': {'capital_krw': (10_000, LIVE_CAPITAL_MAX), 'order_price_max_krw': (1_000, LIVE_PRICE_HARD_CAP), 'daily_loss_krw': (1_000, 30_000)},
}
# Exit rules for a live account's virtual run (user decision 2026-11-12); defaults mirror the paper runner's fixed values.
# The stop may only tighten the approved 2%.
LIVE_RULE_LIMITS = {'take_profit_pct': (0.5, 10.0), 'stop_loss_pct': (0.5, 2.0), 'sell_confidence': (0.5, 0.95),
                    # live mirror sizing and entry (user decision 2026-11-12): share = one share per paper tranche,
                    # amount = tranche_krw of shares per paper tranche; buy orders may carry up to max_order_qty shares
                    'tranche_krw': (10_000, LIVE_CAPITAL_MAX), 'max_order_qty': (1, 1_000), 'chase_pct': (0.1, 5.0),
                    # adds after the first buy the live account follows per position (user 2026-11-17); 100 = all the engine's
                    'max_adds': (0, 100)}
LIVE_SIZING = ('share', 'amount')
DEFAULT_LIVE_RULES = {'take_profit_pct': 2.0, 'stop_loss_pct': 2.0, 'sell_confidence': 0.7, 'flatten': True, 'regime_exits': True,
                      'overnight': True, 'follow_paper': True,
                      'sizing': 'share', 'tranche_krw': 100_000, 'max_order_qty': 100, 'chase_pct': 1.0, 'evidence_chase': True,
                      'max_adds': 100, 'follow_pct': None}
# 금액 기준 모의 대비 비율 (user 2026-11-20): None = 자동 (운용금 ÷ 모의 하루 계획), else 1~100% of the paper fill's KRW
FOLLOW_PCT = (1.0, 100.0)
# Order-guard limits of the shared paper account, set from the dashboard (user request 2026-11-13). The order guard
# (agent/src/tools/nhplug_order_guard.py PAPER_LIMITS) and the loss stop read the same keys with the same bounds and fall
# back to these defaults on any invalid value. held_max_krw caps the cost of open positions (user decision 2026-11-13).
# Upper bounds raised 2026-11-13 at the user's request (the paper account holds about 5 billion KRW of virtual cash).
PAPER_LIMITS = {'order_max_krw': (100_000, 100_000_000), 'daily_buy_krw': (1_000_000, 1_000_000_000),
                'held_max_krw': (1_000_000, 5_000_000_000), 'daily_new_symbols': (1, 50), 'daily_loss_krw': (10_000, 100_000_000)}
DEFAULT_PAPER_LIMITS = {'order_max_krw': 3_000_000, 'daily_buy_krw': 6_000_000, 'held_max_krw': 21_000_000,
                        'daily_new_symbols': 5, 'daily_loss_krw': 300_000}
# Per-account live order limits (user request 2026-11-13). They can only tighten the approved live caps (one order is
# never more than the capital, at most 5 new symbols a day); LiveOrderGuard and the live mirror read them.
LIVE_LIMITS = {'order_max_krw': (10_000, LIVE_CAPITAL_MAX), 'daily_new_symbols': (1, 5)}
DEFAULT_LIVE_LIMITS = {'order_max_krw': 1_000_000, 'daily_new_symbols': 5}
DEFAULT_BUDGET = {'paper': {'first_buy_krw': 1_000_000, 'per_symbol_krw': 3_000_000},
                  'live': {'capital_krw': 1_000_000, 'order_price_max_krw': 10_000, 'daily_loss_krw': 20_000}}
DEFAULTS = {
    'version': 1,
    'accounts': {
        'paper-shared': {'label': '모의계좌 (공유)', 'kind': 'paper', 'engine': 'jev', 'auto': True,
                         'budget': DEFAULT_BUDGET['paper']},
    },
}


def problems(record):
    issues = []
    if record.get('kind') not in BUDGET_LIMITS:
        return ['계좌 종류가 올바르지 않습니다.']
    if record.get('engine') not in ENGINES or (record.get('kind') == 'paper' and record.get('engine') != 'jev'):
        issues.append('운용 방식은 Jev 트레이딩 또는 장기투자입니다(공유 모의계좌는 Jev 트레이딩 고정).')
    if type(record.get('auto')) is not bool:
        issues.append('자동매매 ON/OFF 값이 올바르지 않습니다.')
    budget = record.get('budget') if isinstance(record.get('budget'), dict) else {}
    for key, (low, high) in BUDGET_LIMITS[record['kind']].items():
        value = budget.get(key)
        if type(value) is not int or not low <= value <= high:  # whole KRW: quantities are derived from it
            issues.append(f'{key}는 {low:,}~{high:,} 사이여야 합니다.')
    if record['kind'] == 'paper' and not issues and budget['first_buy_krw'] > budget['per_symbol_krw']:
        issues.append('1차 매수 금액은 종목당 한도보다 클 수 없습니다.')
    if record['kind'] == 'paper':
        limits = record.get('limits') if isinstance(record.get('limits'), dict) else {}
        merged = {**DEFAULT_PAPER_LIMITS, **limits}
        for key, (low, high) in PAPER_LIMITS.items():
            if type(merged.get(key)) is not int or not low <= merged[key] <= high:
                issues.append(f'{key}는 {low:,}~{high:,} 사이여야 합니다.')
        if not issues:
            if merged['order_max_krw'] > merged['daily_buy_krw']:
                issues.append('회당 매수 한도는 하루 매수 한도보다 클 수 없습니다.')
            if budget.get('first_buy_krw', 0) > merged['order_max_krw']:
                issues.append('1차 매수 금액은 회당 매수 한도보다 클 수 없습니다.')
            if budget.get('per_symbol_krw', 0) > merged['held_max_krw']:
                issues.append('종목당 최대는 보유 금액 한도보다 클 수 없습니다.')
    if record['kind'] == 'live' and type(record.get('live_orders', False)) is not bool:
        issues.append('실주문 스위치 값이 올바르지 않습니다.')
    if record['kind'] == 'live' and 'limits' in record:
        merged = {**DEFAULT_LIVE_LIMITS, **(record['limits'] if isinstance(record['limits'], dict) else {})}
        for key, (low, high) in LIVE_LIMITS.items():
            if type(merged.get(key)) is not int or not low <= merged[key] <= high:
                issues.append(f'{key}는 {low:,}~{high:,} 사이여야 합니다.')
        capital = (record.get('budget') or {}).get('capital_krw')
        if type(merged.get('order_max_krw')) is int and type(capital) is int and merged['order_max_krw'] > capital \
                and isinstance(record.get('limits'), dict) and 'order_max_krw' in record['limits']:
            issues.append('회당 매수 한도는 운용금보다 클 수 없습니다.')
    if record['kind'] == 'live' and 'rules' in record:
        rules = {**DEFAULT_LIVE_RULES, **(record['rules'] if isinstance(record['rules'], dict) else {})}  # older records lack the newer keys
        for key, (low, high) in LIVE_RULE_LIMITS.items():
            value = rules.get(key)
            if key in ('tranche_krw', 'max_order_qty', 'max_adds') and type(value) is not int:
                value = None  # whole KRW and whole shares
            if type(value) not in (int, float) or not low <= value <= high:
                issues.append(f'{key}는 {low:g}~{high:g} 사이여야 합니다.')
        if type(rules.get('flatten')) is not bool:
            issues.append('장 마감 정리 값이 올바르지 않습니다.')
        for switch in ('regime_exits', 'overnight', 'follow_paper', 'evidence_chase'):  # rules saved before a switch existed default to ON
            if type(rules.get(switch, True)) is not bool:
                issues.append(f'{switch} 값이 올바르지 않습니다.')
        follow = rules.get('follow_pct')
        if follow is not None and (type(follow) not in (int, float) or not FOLLOW_PCT[0] <= follow <= FOLLOW_PCT[1]):
            issues.append(f'모의 대비 비율은 {FOLLOW_PCT[0]:g}~{FOLLOW_PCT[1]:g}% 또는 자동이어야 합니다.')
        if rules.get('sizing') not in LIVE_SIZING:
            issues.append('매수 크기 기준은 share 또는 amount여야 합니다.')
        if type(rules.get('tranche_krw')) is int and record.get('budget', {}).get('capital_krw') and rules['tranche_krw'] > record['budget']['capital_krw']:
            issues.append('분할 1회 금액은 운용금보다 클 수 없습니다.')
    return issues


def live_rules(record):
    """A live account's exit rules; a record saved before rules existed gets the defaults."""
    return {**DEFAULT_LIVE_RULES, **(record.get('rules') or {})}


def live_record(number, path=FILE):
    """The valid live account record of this account number, or None."""
    for record in load(path).values():
        if record.get('kind') == 'live' and not record.get('invalid') and record.get('hash') == digest(number):
            return record
    return None


def live_limits(number=None, path=FILE, record=None):
    """Per-account live order limits within LIVE_LIMITS (defaults for an unconfigured or invalid account)."""
    record = record if record is not None else (live_record(number, path) if number else None)
    saved = (record or {}).get('limits') if isinstance((record or {}).get('limits'), dict) else {}
    out = dict(DEFAULT_LIVE_LIMITS)
    for key, (low, high) in LIVE_LIMITS.items():
        if type(saved.get(key)) is int and low <= saved[key] <= high:
            out[key] = saved[key]
    return out


def live_loss_realized_only(number=None, path=FILE, record=None):
    """A long-term account's daily loss latch counts only today's realized loss and fees, not the holdings' paper loss
    (user 2026-11-17: a long-term book must keep buying in a drawdown). Unknown accounts keep the stricter basis."""
    record = record if record is not None else (live_record(number, path) if number else None)
    return bool(record) and record.get('engine') == 'longterm'


def live_price_cap(number, path=FILE):
    """The 1-share price cap the live order path enforces for this account number; an account not configured here
    (or with an invalid record) keeps the old 10,000 KRW cap."""
    for record in load(path).values():
        if record.get('kind') == 'live' and not record.get('invalid') and record.get('hash') == digest(number):
            return min(record['budget']['order_price_max_krw'], LIVE_PRICE_HARD_CAP)
    return DEFAULT_BUDGET['live']['order_price_max_krw']


def load(path=FILE, *, include_archived=False):
    """All accounts with validated settings; an invalid record falls back to its kind's safe defaults (auto OFF), and so
    does the paper account of a file that is there but cannot be read (2026-11-24: it used to read as a new install, ON)."""
    stored, readable = _file(path)
    accounts = deepcopy(DEFAULTS['accounts'])
    if not readable:
        accounts['paper-shared'].update(auto=False, invalid=True)
    for key, record in (stored if isinstance(stored, dict) else {}).items():
        if not isinstance(record, dict) or (record.get('archived_at') and not include_archived):
            continue
        if problems(record):
            kind = 'paper' if key == 'paper-shared' else record.get('kind') if record.get('kind') in BUDGET_LIMITS else 'live'
            record = {**record, 'kind': kind, 'engine': 'jev', 'auto': False, 'budget': DEFAULT_BUDGET[kind],
                      'invalid': True}
        accounts[key] = record
    return accounts


def _file(path):
    """(the records as written or None, whether the file is missing or well formed)."""
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None, True
    except (OSError, ValueError):
        return None, False
    found = data.get('accounts') if isinstance(data, dict) else None
    return (found, True) if isinstance(found, dict) else (None, False)


def longterm_accounts(records):
    """{key: record} of the valid live accounts run by the long-term engine (scripts/longterm_live.py)."""
    return {k: r for k, r in records.items() if r.get('kind') == 'live' and r.get('engine') == 'longterm' and not r.get('invalid')}


def stored(path=FILE):
    """The accounts exactly as written on disk (no defaults, no invalid fallback); {} when unreadable."""
    return {k: v for k, v in (_file(path)[0] or {}).items() if isinstance(v, dict)}


@contextmanager
def _settings_lock(path):
    from src import file_lock

    location = Path(path).resolve()
    location.parent.mkdir(parents=True, exist_ok=True)
    with location.with_name(location.name + '.lock').open('a', encoding='utf-8') as lock:
        file_lock.lock(lock)
        _recover_live_change(location)
        yield


def save_one(key, changes, path=FILE, required=False, who='dashboard'):
    """Change one account only: read the file as it is now, apply `changes` to that record, validate that record and
    write. Other accounts stay byte-for-byte what is on disk (an invalid one is not replaced by defaults), and keys the
    caller did not pass (live_orders, hash, ...) keep their current value, so a stale screen cannot undo a newer change."""
    with _settings_lock(path):
        return _save_one(key, changes, path, required, who)


def _save_one(key, changes, path, required, who):
    accounts = stored(path)
    base = accounts.get(key) or (load(path).get(key) or {})
    if {'connected_at', 'archived_at', 'connection_periods'} & changes.keys():
        raise ValueError('계좌 연결 상태는 계좌 관리에서만 바꿀 수 있습니다.')
    if base.get('archived_at') or (base.get('hash') and changes.get('hash', base['hash']) != base['hash']):
        raise ValueError('연결 해제된 실계좌의 설정 또는 계좌 식별자는 변경할 수 없습니다.')
    record = {**{k: v for k, v in base.items() if k not in ('invalid', 'mode')}, **changes}
    match = record.get('match_live') if isinstance(record.get('match_live'), dict) else None
    if key == 'paper-shared' and match and 'match_live' not in changes:
        if 'budget' in changes and changes['budget'] != base.get('budget'):
            raise ValueError('운용금 맞춤 중에는 대상 실계좌의 맞춤 설정에서 매수 금액을 변경하세요.')
        if 'limits' in changes:
            limits = paper_limits(base)
            incoming = changes['limits']
            if not isinstance(incoming, dict) or any(
                    field != 'daily_buy_krw' and value != limits.get(field) for field, value in incoming.items()):
                raise ValueError('운용금 맞춤 중에는 대상 실계좌에서 공유 보호 한도를 변경하세요.')
            record['limits'] = {**limits, **incoming}
    issues = problems(record)
    if issues:
        raise ValueError(f'{record.get("label", key)}: ' + ' '.join(issues))
    accounts[key] = record
    paper = accounts.get('paper-shared') or {}
    link = paper.get('match_live')
    if key != 'paper-shared' and isinstance(link, dict) and link.get('account') == key:
        if record.get('kind') != 'live' or record.get('engine') != 'jev':
            raise ValueError('맞춤을 끈 뒤 대상 계좌의 운용 방식을 변경하세요.')
        matched = {**paper, **matched_values(paper, record, link['positions'], link.get('manual'))}
        if issues := problems(matched):
            raise ValueError('공유 모의계좌 맞춤 설정: ' + ' '.join(issues))
        accounts['paper-shared'] = matched
    _write(accounts, path, required, who)
    return record


# 모의 운용금을 실계좌에 맞춤 (user 2026-11-20 '분할 금액까지 맞추기'): paper-shared `match_live` =
# {'account': live key, 'positions': 동시 보유 종목 수, 'before': {'budget', 'limits'} saved when switched on}. While on, the
# paper's budget and order-guard limits are written from that live account, so the runner, the order guard and the loss
# stop (which read accounts.json as before) trade the paper at the live account's scale.
MATCH_POSITIONS = (1, 5)
MATCH_SPLITS = 3  # nh_paper_isolated.SPLIT_TRANCHES (first buy + two adds)


def match_values(paper, live, positions):
    """{'budget', 'limits'} of the paper account sized to `live`: 분할 1회 = 운용금 ÷ (3 × 동시 보유 종목), 종목당 =
    운용금 ÷ 동시 보유 종목, 보유 금액 한도 = 운용금, 회당 매수·하루 새 종목·하루 손실 = the live account's (each within the
    paper bounds)."""
    capital = int((live.get('budget') or {})['capital_krw'])
    live_limits_ = live_limits(record=live)
    clamp = lambda v, bounds: max(bounds[0], min(bounds[1], int(v)))  # noqa: E731
    first = clamp(capital // (MATCH_SPLITS * positions), BUDGET_LIMITS['paper']['first_buy_krw'])
    limits = {**paper_limits(paper),
              'order_max_krw': clamp(min(live_limits_['order_max_krw'], capital), PAPER_LIMITS['order_max_krw']),
              'held_max_krw': clamp(capital, PAPER_LIMITS['held_max_krw']),
              'daily_new_symbols': clamp(live_limits_['daily_new_symbols'], PAPER_LIMITS['daily_new_symbols']),
              'daily_loss_krw': clamp((live.get('budget') or {}).get('daily_loss_krw') or 20_000, PAPER_LIMITS['daily_loss_krw'])}
    first = min(first, limits['order_max_krw'])
    per_symbol = max(first, min(clamp(capital // positions, BUDGET_LIMITS['paper']['per_symbol_krw']), limits['held_max_krw']))
    return {'budget': {**(paper.get('budget') or {}), 'first_buy_krw': first, 'per_symbol_krw': per_symbol}, 'limits': limits}


def matched_values(paper, live, positions, manual=None):
    values = match_values(paper, live, positions)
    budget, limits = values['budget'], values['limits']
    overrides = manual if isinstance(manual, dict) else {}
    for field in ('first_buy_krw', 'per_symbol_krw'):
        if field in overrides:
            budget[field] = overrides[field]
    budget['first_buy_krw'] = min(budget['first_buy_krw'], limits['order_max_krw'])
    budget['per_symbol_krw'] = max(budget['first_buy_krw'], min(budget['per_symbol_krw'], limits['held_max_krw']))
    return values


def set_match(account, positions=2, on=True, path=FILE, who='dashboard', *, manual=None):
    """Switch the paper account's match to a live account on (values written now, the previous ones kept) or off
    (the previous budget and limits restored). Returns the paper record written."""
    with _settings_lock(path):
        return _set_match(account, positions, on, path, who, manual)


def _set_match(account, positions, on, path, who, manual):
    accounts = stored(path)
    paper = accounts.get('paper-shared') or load(path)['paper-shared']
    current = paper.get('match_live') if isinstance(paper.get('match_live'), dict) else None
    if not on:
        if not current:
            return paper
        before = current.get('before') or {}
        limits = dict(before.get('limits') or paper_limits(paper))
        limits['daily_buy_krw'] = paper_limits(paper)['daily_buy_krw']
        return _save_one('paper-shared', {'budget': before.get('budget') or paper['budget'],
                                         'limits': limits, 'match_live': None}, path, False, who)
    live = accounts.get(account)
    if not live or live.get('kind') != 'live' or live.get('engine') != 'jev' or problems(live):
        raise ValueError('맞출 실계좌를 찾지 못했습니다.')
    if type(positions) is not int or not MATCH_POSITIONS[0] <= positions <= MATCH_POSITIONS[1]:
        raise ValueError(f'동시 보유 종목 수는 {MATCH_POSITIONS[0]}~{MATCH_POSITIONS[1]}개입니다.')
    before = current['before'] if current else {'budget': paper.get('budget'), 'limits': paper.get('limits')}
    if manual is not None:
        bounds = BUDGET_LIMITS['paper']
        if (not isinstance(manual, dict) or any(k not in bounds or type(v) is not int
                or not bounds[k][0] <= v <= bounds[k][1] for k, v in manual.items())):
            raise ValueError('직접 지정한 매수 금액이 올바르지 않습니다.')
    values = matched_values(paper, live, positions, manual)
    if manual and any(values['budget'][k] != v for k, v in manual.items()):
        raise ValueError('직접 지정한 매수 금액은 회당 매수·보유 금액 한도와 종목당 최대를 넘을 수 없습니다.')
    return _save_one('paper-shared', {**values, 'match_live': {
        'account': account, 'positions': positions, 'before': before, **({'manual': manual} if manual else {}),
    }}, path, False, who)


def _finish_live_change(db, uid, state):
    if state == 'applied':
        db.execute("CREATE TABLE IF NOT EXISTS changes (time TEXT NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL, "
                   "old TEXT, new TEXT, who TEXT NOT NULL)")
        row = db.execute("SELECT time,action,accounts FROM live_account_changes WHERE id=? AND state='prepared'", (uid,)).fetchone()
        if row:
            stamp, action, raw = row
            body = json.loads(raw)
            keys, who = (body['keys'], body['who']) if isinstance(body, dict) else (body, 'dashboard')
            db.execute('INSERT INTO changes VALUES (?,?,?,?,?,?)',
                       (stamp, 'accounts', 'live_account.' + action, None, json.dumps(keys), who))
    db.execute('UPDATE live_account_changes SET state=? WHERE id=?', (state, uid))


def _recover_live_change(path):
    """Resolve interrupted lifecycle writes before any newer configuration can replace their marker."""
    import sqlite3
    from contextlib import closing
    import config_store

    audit = config_store.history_path(saved=path)
    if not audit.exists():
        return
    with closing(sqlite3.connect(audit, timeout=5)) as db, db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='live_account_changes'").fetchone():
            return
        pending = db.execute("SELECT id FROM live_account_changes WHERE registry=? AND state='prepared'",
                             (str(Path(path).resolve()),)).fetchall()
        if pending:
            marker = json.loads(Path(path).read_text(encoding='utf-8')).get('live_change') if Path(path).exists() else None
            for uid, in pending:
                _finish_live_change(db, uid, 'applied' if uid == marker else 'aborted')


def _write_live_change(records, path, action, who):
    import sqlite3
    from contextlib import closing
    from uuid import uuid4
    import config_store

    if not _file(path)[1]:
        raise ValueError('계좌 설정 파일을 읽을 수 없어 저장할 수 없습니다.')
    uid = uuid4().hex
    previous = stored(path)
    keys = sorted(key for key, record in records.items() if previous.get(key) != record)
    audit = config_store.history_path(saved=path)
    audit.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    stamp = datetime.now(ZoneInfo('Asia/Seoul')).isoformat()
    with closing(sqlite3.connect(audit, timeout=5)) as db:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS live_account_changes (id TEXT PRIMARY KEY, registry TEXT NOT NULL, "
                       "time TEXT NOT NULL, action TEXT NOT NULL, accounts TEXT NOT NULL, state TEXT NOT NULL)")
            db.execute("INSERT INTO live_account_changes VALUES (?,?,?,?,?,'prepared')",
                       (uid, str(Path(path).resolve()), stamp, action, json.dumps({'keys': keys, 'who': who})))
        audit.chmod(0o600)
        config_store.write_json(path, {'version': 1, 'updated': stamp, 'accounts': records, 'live_change': uid})
        with db:
            _finish_live_change(db, uid, 'applied')


def _write(accounts, path, required=False, who='dashboard'):
    """Write accounts.json (config_store) and record what changed in the settings history; `required`: the history
    must be written (the live-order switch audit), else a history failure does not block the save."""
    import config_store
    if not _file(path)[1]:  # writing now would drop every account the file holds
        raise ValueError('계좌 설정 파일을 읽을 수 없어 저장하지 않습니다. 파일을 확인하거나 백업에서 되돌리세요.')
    before = stored(path)
    clean = {key: {k: v for k, v in record.items() if k not in ('invalid', 'mode')} for key, record in accounts.items()}
    if required:  # the audit comes first: a switch that could not be recorded must not take effect
        config_store.record('accounts', before, clean, who, required=True, saved=path)
    config_store.write_json(path, {'version': 1, 'updated': datetime.now(ZoneInfo('Asia/Seoul')).isoformat(), 'accounts': clean})
    if not required:
        config_store.record('accounts', before, clean, who, saved=path)


def save(accounts, path=FILE):
    for key, record in accounts.items():
        issues = problems(record)
        if issues:
            raise ValueError(f'{record.get("label", key)}: ' + ' '.join(issues))
    with _settings_lock(path):
        previous = stored(path)
        for key, target in accounts.items():
            record = previous.get(key) or {}
            if any(target.get(field) != record.get(field) for field in ('connected_at', 'archived_at', 'connection_periods')):
                raise ValueError('계좌 연결 상태는 계좌 관리에서만 바꿀 수 있습니다.')
        for key, record in previous.items():
            target = accounts.get(key) or {}
            if record.get('archived_at') and record != target:
                raise ValueError('일괄 저장에서 연결 해제 기록을 변경할 수 없습니다.')
            if record.get('kind') == 'live' and record.get('hash') and target.get('hash') != record['hash']:
                raise ValueError('실계좌 식별자는 일괄 저장에서 변경할 수 없습니다.')
        _write(accounts, path)


def mask(number):
    digits = ''.join(ch for ch in str(number) if ch.isdigit())
    return f'{digits[:3]}-{digits[3:5]}-****{digits[-2:]}' if len(digits) == 11 else '***'


def digest(number):
    """The stored identity of an account: SHA-256 of its digits (the number itself is never stored)."""
    return hashlib.sha256(''.join(ch for ch in str(number) if ch.isdigit()).encode()).hexdigest()


def resolve(records, linked):
    """{key: account number} for live records whose hash matches a broker-linked account; kept in memory only."""
    numbers = {digest(row.get('acct_no')): row['acct_no'] for row in linked
               if isinstance(row, dict) and row.get('acct_type') in ('01', '02') and row.get('acct_no')}
    return {key: numbers[r['hash']] for key, r in records.items() if r.get('kind') == 'live' and r.get('hash') in numbers}


def paper_limits(record=None):
    """The shared paper account's order-guard limits: its saved values within PAPER_LIMITS, defaults otherwise."""
    limits = (record or {}).get('limits') if isinstance((record or {}).get('limits'), dict) else {}
    out = dict(DEFAULT_PAPER_LIMITS)
    for key, (low, high) in PAPER_LIMITS.items():
        value = limits.get(key)
        if type(value) is int and low <= value <= high:
            out[key] = value
    return out


LIVE_ORDER_LOG = 'live-order-switch.jsonl'


def set_live_orders(key, on, path=FILE, log_root=None, who='dashboard'):
    """Turn one live account's live-order switch on or off. The change (time, account key, off -> on; never the
    number) is recorded in the settings history (config_store) and must be, or the call fails. The old
    live-order-switch.jsonl audit is moved into that history the first time."""
    import config_store
    record = load(path).get(key)
    if not record or record.get('kind') != 'live' or record.get('invalid'):
        raise ValueError('live account unavailable or invalid')
    config_store.import_jsonl(Path(log_root or Path(path).parent) / LIVE_ORDER_LOG, 'accounts',
                              lambda e: (e['time'], f"{e['account']}.live_orders", None, bool(e['live_orders'])), saved=path)
    return save_one(key, {'live_orders': bool(on)}, path, required=True, who=who)


def discover_live(linked):
    """Return only account fingerprints and masked labels to the dashboard."""
    return {digest(row['acct_no']): mask(row['acct_no']) for row in linked
            if isinstance(row, dict) and row.get('acct_type') in ('01', '02')
            and isinstance(row.get('acct_no'), str) and len(row['acct_no']) == 11
            and row['acct_no'].isascii() and row['acct_no'].isdigit()}



def available_live_accounts(linked, records):
    active = {record.get('hash') for record in records.values()
              if record.get('kind') == 'live' and not record.get('archived_at')}
    return {fingerprint: masked for fingerprint, masked in discover_live(linked).items()
            if fingerprint not in active}

def live_label(label):
    if not isinstance(label, str) or not 0 < len(label.strip()) <= 40 or not label.isprintable():
        raise ValueError('계좌 이름을 1~40자로 입력하세요.')
    if sum(c.isdigit() for c in label) >= 11:
        raise ValueError('계좌 이름에서 계좌번호를 지워 주세요.')
    return label.strip()


def _register_live(records, linked, fingerprint, label, *, require_available=False):
    discovery = discover_live(linked)
    if fingerprint not in discovery:
        raise ValueError('NH에서 연결 계좌를 확인하지 못했습니다.')
    label = live_label(label)
    matches = [key for key, rec in records.items() if rec.get('kind') == 'live' and rec.get('hash') == fingerprint]
    if len(matches) > 1:
        raise ValueError('중복된 계좌 설정을 먼저 확인해 주세요.')
    if matches:
        key = matches[0]
        if not records[key].get('archived_at'):
            if require_available:
                raise ValueError('이미 Omni에 연결된 계좌입니다. 목록을 새로 확인해 주세요.')
            return key
        record = records[key].copy()
        if not record.get('connection_periods'):
            record['connection_periods'] = [[record.get('connected_at'), record['archived_at']]]
        record.pop('archived_at')
    else:
        sequence = [int(key[5:]) for key in records if key.startswith('live-') and key[5:].isascii() and key[5:].isdigit()]
        key = f'live-{max(sequence, default=0) + 1}'
        record = {'kind': 'live', 'engine': 'jev', 'budget': dict(DEFAULT_BUDGET['live']), 'hash': fingerprint}
    records[key] = {**record, 'label': label, 'masked': discovery[fingerprint], 'auto': False, 'live_orders': False,
                    'connected_at': datetime.now(ZoneInfo('Asia/Seoul')).isoformat()}
    return key


def register_live(linked, fingerprint, label, path=FILE, *, who='dashboard', require_available=False):
    with _settings_lock(path):
        records = stored(path)
        before = records.copy()
        key = _register_live(records, linked, fingerprint, label, require_available=require_available)
        if (before.get(key) or {}).get('archived_at'):
            _check_queued_requests(path, key)
        if records != before:
            _write_live_change(records, path, 'register', who)
        return key


def _active_live(records, key, expected=None):
    record = records.get(key)
    if not record or record.get('kind') != 'live' or record.get('archived_at') or problems(record):
        raise ValueError('활성 실계좌를 찾을 수 없습니다.')
    if expected is not None and record != expected:
        raise ValueError('다른 화면에서 설정이 바뀌었습니다. 다시 확인해 주세요.')
    return record


def rename_live(key, label, path=FILE, *, expected=None, who='dashboard'):
    with _settings_lock(path):
        records = stored(path)
        record = _active_live(records, key, expected)
        renamed = {**record, 'label': live_label(label)}
        if renamed != record:
            records[key] = renamed
            _write_live_change(records, path, 'rename', who)
        return renamed


def check_live_disconnect(records, key, expected=None):
    record = _active_live(records, key, expected)
    match = (records.get('paper-shared') or {}).get('match_live') or {}
    if record.get('auto') is True or record.get('live_orders') is True:
        raise ValueError('자동매매·실주문이 모두 꺼진 계좌만 연결을 해제할 수 있습니다. 보유·주문 상태를 먼저 확인해 주세요.')
    if match.get('account') == key:
        raise ValueError('공유 모의 운용금 맞춤 대상입니다. 계좌·자동매매에서 맞춤 설정을 먼저 확인해 주세요.')
    return record


def _archive_live(records, key, expected):
    record = check_live_disconnect(records, key, expected)
    archived_at = datetime.now(ZoneInfo('Asia/Seoul')).isoformat()
    periods = [*record.get('connection_periods', ()), [record.get('connected_at'), archived_at]]
    records[key] = {**record, 'archived_at': archived_at, 'connection_periods': periods}


@contextmanager
def order_lock(path, fingerprint, *, blocking=True):
    from src import file_lock
    parent = Path(path).parent
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    safe_hash = hashlib.sha256(fingerprint.encode()).hexdigest()
    with (parent / f'live-account-{safe_hash}.lock').open('a', encoding='utf-8') as lock:
        file_lock.lock(lock, blocking=blocking)
        yield


def order_allowed(number, path, op, *, binding=None):
    """Check registered accounts at the transport boundary, including archived identities."""
    current, readable = _file(path)
    if not readable:
        return False
    matches = [r for r in (current or {}).values() if isinstance(r, dict)
               and r.get('kind') == 'live' and r.get('hash') == digest(number)]
    if binding is not None:
        key, connected_at = binding
        record = (current or {}).get(key)
        if not matches or record != matches[0] or record.get('connected_at') != connected_at:
            return False
    if not matches:
        return True  # legacy guarded tool for individually authorized accounts
    if len(matches) != 1 or matches[0].get('archived_at') or problems(matches[0]):
        return False
    record = matches[0]
    return op == 'krstockOrderCancel' or (record.get('auto') is True and record.get('live_orders') is True)


def _check_queued_requests(path, key):
    for prefix in ('live-exit-requests', 'live-manual-buys'):
        request = Path(path).parent / f'{prefix}-{key}.json'
        if request.with_name(request.name + '.claim').exists():
            raise ValueError('처리 중인 매매 요청을 먼저 확인해 주세요.')
        if request.exists() and json.loads(request.read_text(encoding='utf-8')):
            raise ValueError('저장된 매매 요청을 먼저 확인해 주세요.')


def _disconnect(key, verify, path, expected, who, replacement=None):
    record = _active_live(stored(path), key, expected)
    fingerprint = record.get('hash')
    if not fingerprint:
        raise ValueError('계좌 식별 정보를 확인할 수 없습니다.')
    with order_lock(path, fingerprint, blocking=False):
        # Run the broker check while excluding order submission, but outside the settings lock.
        checked = stored(path)
        _archive_live(checked, key, record)
        _check_queued_requests(path, key)
        verify(record)
        with _settings_lock(path):
            records = stored(path)
            _archive_live(records, key, record)
            _check_queued_requests(path, key)
            result = None
            if replacement is not None:
                linked, target, label = replacement
                if any(r.get('hash') == target and (k == key or not r.get('archived_at')) for k, r in records.items()):
                    raise ValueError('이미 연결된 실계좌입니다.')
                result = _register_live(records, linked, target, label)
                _check_queued_requests(path, result)
            _write_live_change(records, path, 'replace' if replacement else 'disconnect', who)
            return result


def disconnect_live(key, path=FILE, *, verify, expected=None, who='dashboard'):
    return _disconnect(key, verify, path, expected, who)


def replace_live(key, linked, fingerprint, label, path=FILE, *, verify, expected=None, who='dashboard'):
    return _disconnect(key, verify, path, expected, who, (linked, fingerprint, label))
