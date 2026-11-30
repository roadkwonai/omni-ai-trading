"""Read-only short-lived NXT quote snapshots from NH's nb channel."""
import json
import re
import time
import urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

KST = ZoneInfo('Asia/Seoul')
SOURCE = 'NH NXT 실시간 호가'
URL = 'wss://api.nhplug.com:7070/websocket'
MAX_SYMBOLS = 10
MAX_AGE = timedelta(seconds=30)


def is_premarket(at):
    return at.weekday() < 5 and '08:00' <= at.strftime('%H:%M') < '08:50'


def parse_quote(message, symbols, received_at):
    if not isinstance(message, dict):
        return None
    header, body = message.get('header'), message.get('body')
    if not isinstance(header, dict) or not isinstance(body, dict):
        return None
    code = header.get('tr_key')
    if 'rsp_cd' in header or 'tr_type' in header or header.get('tr_cd') != 'nb' or code not in symbols or body.get('code') != code:
        return None
    try:
        stamp = datetime.strptime(body['hotime'], '%H:%M:%S').time()
        at = datetime.combine(received_at.date(), stamp, KST)
        age = received_at - at
        values = [body[field] for field in ('bid', 'offer', 'bidrem', 'offerrem')]
        if any(type(value) not in (int, str) for value in values):
            return None
        bid, ask, bid_size, ask_size = map(int, values)
        if not timedelta(0) <= age <= MAX_AGE or not is_premarket(at):
            return None
        if bid <= 0 or ask < bid or bid_size <= 0 or ask_size <= 0:
            return None
    except (ValueError, TypeError, KeyError):
        return None
    return {'code': code, 'bid': bid, 'ask': ask, 'bid_size': bid_size, 'ask_size': ask_size,
            'as_of': at.isoformat(), 'received_at': received_at.isoformat()}


def _connect():
    import websocket
    from dotenv import dotenv_values
    from nh_guarded_live import ENV, _NoRedirect, _token

    credentials = dotenv_values(ENV, interpolate=False)
    token = _token(urllib.request.build_opener(_NoRedirect()), credentials['APP_KEY'], credentials['APP_SECRET'])
    return websocket.create_connection(URL, timeout=5, enable_multithread=True), token


def requested_symbols(codes):
    return list(dict.fromkeys(code for code in codes if isinstance(code, str) and re.fullmatch(r'\d{6}', code)))


def collect(codes, now):
    if not is_premarket(now):
        return {'status': 'closed', 'data': [], 'note': '프리마켓 시간 밖'}
    requested = requested_symbols(codes)
    symbols = requested[:MAX_SYMBOLS]
    if not symbols:
        return {'status': 'empty', 'data': [], 'note': '조회 대상 없음'}
    subscribed = set(symbols)
    sock = None
    rows, acknowledged, rejected = {}, 0, 0
    try:
        import websocket
        sock, token = _connect()
        for code in symbols:
            sock.send(json.dumps({'header': {'token': token, 'tr_type': '1'},
                                  'body': {'tr_cd': 'nb', 'tr_key': code}}))
            time.sleep(0.15)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and len(rows) < len(symbols):
            sock.settimeout(min(1, max(0.01, deadline - time.monotonic())))
            try:
                raw = sock.recv()
            except websocket.WebSocketTimeoutException:
                continue
            if not raw:
                break
            try:
                message = json.loads(raw)
            except (TypeError, ValueError):
                continue
            header = message.get('header', {}) if isinstance(message, dict) else {}
            if not isinstance(header, dict):
                continue
            if header.get('tr_cd') == 'nb' and 'rsp_cd' in header:
                if header.get('rsp_cd') == '00000':
                    acknowledged += 1
                else:
                    rejected += 1
                continue
            received_at = datetime.now(KST)
            if received_at.date() != now.date() or not is_premarket(received_at):
                break
            quote = parse_quote(message, subscribed, received_at)
            if quote:
                code = quote['code']
                if code not in rows or rows[code]['as_of'] <= quote['as_of']:
                    rows[code] = quote
    except Exception as exc:
        return {'status': 'partial' if rows else 'error', 'data': list(rows.values()),
                'note': 'NH NXT 호가 연결 또는 구독 실패', 'error_type': type(exc).__name__, 'requested': len(requested),
                'symbols': requested}
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
    status = 'ok' if len(rows) == len(requested) and not rejected else 'partial' if rows else 'error' if rejected else 'unavailable'
    return {'status': status,
            'data': list(rows.values()), 'requested': len(requested), 'subscribed': len(symbols),
            'acknowledged': acknowledged, 'rejected': rejected, 'symbols': requested,
            'note': 'NXT 전용 호가 푸시. 호가 시각은 당일 수신 시각과 대조한 값입니다.'}
