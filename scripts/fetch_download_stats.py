#!/usr/bin/env python3
"""Fetch desktop-client download counts from GitHub Releases.

Runs on the official-site server. Counts stable release installer assets only;
``latest.json``, source archives and prerelease/draft assets are ignored. A
GitHub token is supplied by systemd as a credential file, and the previous
output is kept whenever the fetch fails.
"""
import argparse
import json
import os
import sys
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

from fetch_public_stats import write_atomic

DEFAULT_API_URL = (
    'https://api.github.com/repos/isaachan/meetingadvisor-client/releases?per_page=100'
)
MAX_PAGE_BYTES = 8_000_000
DEFAULT_TIMEOUT_S = 20.0


def _token_file(explicit):
    if explicit:
        return Path(explicit)
    root = os.environ.get('CREDENTIALS_DIRECTORY')
    if root:
        return Path(root) / 'github-token'
    raise ValueError('GitHub token file is not configured')


def _read_token(path):
    try:
        token = path.read_text(encoding='utf-8').strip()
    except OSError as exc:
        raise ValueError(f'cannot read GitHub token file: {exc}') from None
    if not token:
        raise ValueError('GitHub token file is empty')
    return token


def _next_link(link):
    if not link:
        return None
    for part in link.split(','):
        if 'rel="next"' in part:
            start = part.find('<')
            end = part.find('>')
            if 0 <= start < end:
                return part[start + 1:end]
    return None


def _fetch_page(url, token, *, timeout, opener):
    request = urllib.request.Request(url, headers={
        'Accept': 'application/vnd.github+json',
        'Authorization': f'Bearer {token}',
        'User-Agent': 'meetingadvisor-public-stats',
        'X-GitHub-Api-Version': '2022-11-28',
    })
    with opener.open(request, timeout=timeout) as response:
        if response.status != 200:
            raise ValueError(f'unexpected GitHub status {response.status}')
        raw = response.read(MAX_PAGE_BYTES + 1)
        link = response.headers.get('Link')
    if len(raw) > MAX_PAGE_BYTES:
        raise ValueError('GitHub response exceeds size limit')
    try:
        data = json.loads(raw)
    except (UnicodeDecodeError, ValueError):
        raise ValueError('invalid GitHub JSON') from None
    if not isinstance(data, list):
        raise TypeError('GitHub releases response must be a list')
    return data, link


def fetch_releases(api_url, token, *, timeout=DEFAULT_TIMEOUT_S, opener=None):
    opener = opener or urllib.request.build_opener()
    releases = []
    url = api_url
    while url:
        page, link = _fetch_page(url, token, timeout=timeout, opener=opener)
        releases.extend(page)
        url = _next_link(link)
    return releases


def _is_installer(name):
    return isinstance(name, str) and name.startswith('MeetingAdvisor-') \
        and name.endswith(('.zip', '.exe'))


def summarize(releases):
    total = 0
    for release in releases:
        if not isinstance(release, dict):
            raise TypeError('GitHub release must be an object')
        if release.get('draft') or release.get('prerelease'):
            continue
        assets = release.get('assets')
        if not isinstance(assets, list):
            raise TypeError('GitHub release assets must be a list')
        for asset in assets:
            if not isinstance(asset, dict):
                raise TypeError('GitHub asset must be an object')
            name = asset.get('name')
            if not _is_installer(name):
                continue
            count = asset.get('download_count')
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise ValueError(f'invalid download_count for {name!r}')
            total += count
    generated_at = datetime.now(UTC).isoformat(
        timespec='seconds').replace('+00:00', 'Z')
    return {'schema': 1, 'generated_at': generated_at, 'downloads': total}


def main(argv=None):
    parser = argparse.ArgumentParser(description='Fetch GitHub client download counts')
    parser.add_argument('--api-url', default=DEFAULT_API_URL)
    parser.add_argument('--token-file')
    parser.add_argument('--output', required=True)
    parser.add_argument('--timeout', type=float, default=DEFAULT_TIMEOUT_S)
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        parser.error('--timeout must be positive')
    try:
        token = _read_token(_token_file(args.token_file))
        releases = fetch_releases(args.api_url, token, timeout=args.timeout)
        payload = summarize(releases)
        write_atomic(args.output, payload)
    except Exception as exc:  # noqa: BLE001 - CLI boundary; never print the token
        print(f'download stats fetch failed: {exc}', file=sys.stderr)
        return 1
    print('download stats updated: downloads={downloads} '
          'generated_at={generated_at}'.format(**payload))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
