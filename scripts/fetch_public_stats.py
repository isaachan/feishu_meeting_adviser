#!/usr/bin/env python3
"""Pull the advisor's aggregate public stats into a local static JSON file.

Runs on the official-site server. The advisor endpoint is protected by the
production nginx IP allowlist; this script performs no authentication and
keeps the previous file when a fetch or validation fails.
"""
import argparse
import json
import os
import sys
import tempfile
import urllib.request
from datetime import datetime
from pathlib import Path

ALLOWED_KEYS = frozenset({'schema', 'generated_at', 'meetings', 'minutes', 'suggestions'})
MAX_PAYLOAD_BYTES = 4096
DEFAULT_TIMEOUT_S = 10.0


def fetch(url, *, timeout=DEFAULT_TIMEOUT_S, opener=None):
    request = urllib.request.Request(url, headers={'Accept': 'application/json'})
    opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=timeout) as response:
        if response.status != 200:
            raise ValueError(f'unexpected HTTP status {response.status}')
        raw = response.read(MAX_PAYLOAD_BYTES + 1)
    if len(raw) > MAX_PAYLOAD_BYTES:
        raise ValueError('response exceeds public stats size limit')
    return raw


def validate(raw):
    try:
        data = json.loads(raw)
    except (UnicodeDecodeError, ValueError):
        raise ValueError('invalid JSON') from None
    if not isinstance(data, dict):
        raise TypeError('public stats must be a JSON object')
    if set(data) != ALLOWED_KEYS:
        raise ValueError('unexpected public stats fields')
    schema = data['schema']
    if isinstance(schema, bool) or schema != 1:
        raise ValueError('unsupported public stats schema')
    for key in ('meetings', 'minutes', 'suggestions'):
        value = data[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f'invalid {key}')
    generated_at = data['generated_at']
    if not isinstance(generated_at, str) or not generated_at:
        raise ValueError('invalid generated_at')
    try:
        datetime.fromisoformat(generated_at)
    except ValueError:
        raise ValueError('invalid generated_at') from None
    return data


def write_atomic(path, payload):
    target = Path(path)
    parent = target.parent
    if not parent.is_dir():
        raise ValueError(f'output directory does not exist: {parent}')
    fd, temporary = tempfile.mkstemp(prefix='.stats.', suffix='.json', dir=parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump(payload, handle, ensure_ascii=False, separators=(',', ':'))
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, target)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description='Fetch advisor public stats')
    parser.add_argument('--url', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--timeout', type=float, default=DEFAULT_TIMEOUT_S)
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        parser.error('--timeout must be positive')
    try:
        payload = validate(fetch(args.url, timeout=args.timeout))
        write_atomic(args.output, payload)
    except Exception as exc:  # noqa: BLE001 - CLI boundary; never print the body
        print(f'public stats fetch failed: {exc}', file=sys.stderr)
        return 1
    print('public stats updated: meetings={meetings} minutes={minutes} '
          'suggestions={suggestions} generated_at={generated_at}'.format(**payload))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
