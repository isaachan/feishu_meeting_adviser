"""Bounded recurrence expansion for the Feishu calendar RRULE subset."""
import re
from datetime import date as _date, datetime as _datetime
from datetime import time as _dtime, timedelta as _timedelta
from datetime import timezone as _timezone

WEEKDAY_CODES = {'MO': 0, 'TU': 1, 'WE': 2, 'TH': 3, 'FR': 4, 'SA': 5, 'SU': 6}
RRULE_ITERATION_CAP = 100_000


def _parse_until(raw: str | None) -> int | None:
    """UNTIL bound (inclusive). Date-only form covers the whole local day."""
    if raw is None:
        return None
    match = re.fullmatch(r'(\d{8})(?:T(\d{6})Z?)?', raw)
    if match is None:
        raise ValueError(raw)
    day = _datetime.strptime(match.group(1), '%Y%m%d').date()
    if match.group(2):
        digits = match.group(2)
        moment = _dtime(int(digits[:2]), int(digits[2:4]), int(digits[4:6]))
        return int(_datetime.combine(day, moment, tzinfo=_timezone.utc).timestamp())
    next_day = _datetime.combine(day + _timedelta(days=1), _dtime(0),
                                 tzinfo=_timezone(_timedelta(hours=8))).timestamp()
    return int(next_day) - 1


def _parse_weekdays(raw: str) -> list[int]:
    days = []
    for token in raw.split(','):
        code = token[-2:]
        if len(token) > 2 or code not in WEEKDAY_CODES:
            raise ValueError(raw)
        days.append(WEEKDAY_CODES[code])
    return sorted(set(days))


def _parse_monthdays(raw: str) -> list[int]:
    values = [int(token) for token in raw.split(',')]
    if any(value == 0 or abs(value) > 31 for value in values):
        raise ValueError(raw)
    return values


def parse_rrule(rule: str) -> dict | None:
    """Minimal RFC5545 subset sufficient for Feishu UI recurrences:
    FREQ=DAILY/WEEKLY/MONTHLY/YEARLY, INTERVAL, COUNT, UNTIL, BYDAY (weekly),
    BYMONTHDAY (monthly). Returns None when the rule is unsupported -> the
    caller falls back to treating the master as a single first-occurrence
    event (pre-fix behavior)."""
    try:
        parts = {}
        for chunk in rule.split(';'):
            key, sep, value = chunk.partition('=')
            if not sep or not key.strip():
                return None
            parts[key.strip().upper()] = value.strip().upper()
        freq = parts.get('FREQ')
        allowed = {'FREQ', 'INTERVAL', 'COUNT', 'UNTIL', 'BYDAY', 'BYMONTHDAY', 'WKST'}
        if freq not in ('DAILY', 'WEEKLY', 'MONTHLY', 'YEARLY') or set(parts) - allowed:
            return None
        if 'WKST' in parts and parts['WKST'] != 'MO':
            return None
        interval = int(parts['INTERVAL']) if 'INTERVAL' in parts else 1
        count = int(parts['COUNT']) if 'COUNT' in parts else None
        if interval < 1 or (count is not None and count < 1):
            return None
        until = _parse_until(parts.get('UNTIL'))
        byday = bymonthday = None
        if freq == 'WEEKLY':
            if 'BYMONTHDAY' in parts:
                return None
            if 'BYDAY' in parts:
                byday = _parse_weekdays(parts['BYDAY'])
        elif freq == 'MONTHLY':
            if 'BYDAY' in parts:  # nth-weekday (e.g. 2TU) unsupported
                return None
            if 'BYMONTHDAY' in parts:
                bymonthday = _parse_monthdays(parts['BYMONTHDAY'])
        elif 'BYDAY' in parts or 'BYMONTHDAY' in parts:
            return None
        return {'freq': freq, 'interval': interval, 'count': count,
                'until': until, 'byday': byday, 'bymonthday': bymonthday}
    except (ValueError, OverflowError):
        return None


def _resolve_monthday(year: int, month: int, day_number: int):
    """Calendar date for a (possibly negative) BYMONTHDAY; None when invalid."""
    length = _month_length(year, month)
    if day_number < 0:
        day_number += length + 1
    if 1 <= day_number <= length:
        return _date(year, month, day_number)
    return None


def _month_length(year: int, month: int) -> int:
    if month == 12:
        nxt = _date(year + 1, 1, 1)
    else:
        nxt = _date(year, month + 1, 1)
    return (nxt - _timedelta(days=1)).day


def occurrence_starts(start0: int, tz, rule: dict, lo: int, hi: int):
    """Yield occurrence start timestamps of a series within [lo, hi].

    Chronological from the master's first occurrence so COUNT/UNTIL apply
    correctly even when lo is far ahead of the series start. Absolute-second
    daily stepping and same-local-time weekly/monthly/yearly stepping follow
    the event timezone (no DST in the default Asia/Shanghai)."""
    count, until, interval = rule['count'], rule['until'], rule['interval']
    produced = 0
    if rule['freq'] == 'DAILY':
        cursor = start0
        step = interval * 86400
        while cursor <= hi:
            if count is not None and produced >= count:
                return
            if until is not None and cursor > until:
                return
            if cursor >= lo:
                yield cursor
            produced += 1
            if produced > RRULE_ITERATION_CAP:
                return
            cursor += step
        return
    local0 = _datetime.fromtimestamp(start0, tz)
    moment = local0.timetz()
    if rule['freq'] == 'WEEKLY':
        days = rule['byday'] or [local0.weekday()]
        week0 = local0.date() - _timedelta(days=local0.weekday())
        if until is not None and start0 > until:
            return
        if local0.weekday() not in days:  # RFC5545: DTSTART is occurrence #1
            produced = 1
            if start0 >= lo:
                yield start0
        week = 0
        while True:
            base_date = week0 + _timedelta(days=7 * interval * week)
            if _datetime.combine(base_date, _dtime(0), tzinfo=tz).timestamp() > hi:
                return
            for weekday in days:
                moment_dt = _datetime.combine(base_date + _timedelta(days=weekday),
                                              moment)
                ts = int(moment_dt.timestamp())
                if ts < start0 or ts > hi:
                    continue
                if count is not None and produced >= count:
                    return
                if until is not None and ts > until:
                    return
                if ts >= lo:
                    yield ts
                produced += 1
                if produced > RRULE_ITERATION_CAP:
                    return
            week += 1
    elif rule['freq'] == 'MONTHLY':
        day_numbers = rule['bymonthday'] or [local0.day]
        months = local0.year * 12 + local0.month - 1
        step = 0
        while True:
            year, month = divmod(months + interval * step, 12)
            month += 1
            if _datetime.combine(_date(year, month, 1), _dtime(0),
                                 tzinfo=tz).timestamp() > hi:
                return
            for day_number in day_numbers:
                day = _resolve_monthday(year, month, day_number)
                if day is None:
                    continue
                ts = int(_datetime.combine(day, moment).timestamp())
                if ts < start0 or ts > hi:
                    continue
                if count is not None and produced >= count:
                    return
                if until is not None and ts > until:
                    return
                if ts >= lo:
                    yield ts
                produced += 1
                if produced > RRULE_ITERATION_CAP:
                    return
            step += 1
    else:  # YEARLY
        step = 0
        while True:
            try:
                day = _date(local0.year + interval * step, local0.month, local0.day)
            except ValueError:  # Feb 29 in a non-leap year
                day = None
            if day is not None:
                ts = int(_datetime.combine(day, moment).timestamp())
                if ts > hi:
                    return
                if ts >= start0:
                    if count is not None and produced >= count:
                        return
                    if until is not None and ts > until:
                        return
                    if ts >= lo:
                        yield ts
                    produced += 1
                    if produced > RRULE_ITERATION_CAP:
                        return
            step += 1


