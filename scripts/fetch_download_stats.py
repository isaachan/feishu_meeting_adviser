#!/usr/bin/env python3
"""Fetch desktop-client download stats and latest release links.

Runs on the official-site server. Counts stable release installer assets only;
``latest.json``, source archives and prerelease/draft assets are ignored. The
same GitHub response supplies the newest stable release's platform download
URLs. A GitHub token is supplied by systemd as a credential file, and the
previous output is kept whenever the fetch fails.
"""
import argparse
import json
import os
import re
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
TAG_PREFIX = 'gui-v'
DOWNLOAD_URL_PREFIX = (
    'https://github.com/isaachan/meetingadvisor-client/releases/download/'
)
VERSION_RE = re.compile(r'\d+\.\d+\.\d+\Z')
INSTALLERS = (
    ('macos-arm64', 'MeetingAdvisor-macos-arm64-', '.zip'),
    ('windows-x64', 'MeetingAdvisor-windows-x64-', '.exe'),
)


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


def _release_sort_key(release):
    value = release.get('created_at') or release.get('published_at')
    return value if isinstance(value, str) else ''


def _latest_stable_release(releases):
    stable = [
        release for release in releases
        if not release.get('draft') and not release.get('prerelease')
    ]
    return max(stable, key=_release_sort_key) if stable else None


def _release_version(release):
    tag = release.get('tag_name')
    if not isinstance(tag, str) or not tag.startswith(TAG_PREFIX):
        raise ValueError(f'invalid latest release tag {tag!r}')
    version = tag[len(TAG_PREFIX):]
    if not VERSION_RE.fullmatch(version):
        raise ValueError(f'invalid latest release version {version!r}')
    return version


def _asset_summary(asset):
    name = asset.get('name')
    if not _is_installer(name):
        return None
    url = asset.get('browser_download_url')
    if not isinstance(url, str) or not url.startswith(DOWNLOAD_URL_PREFIX):
        raise ValueError(f'invalid download URL for {name!r}')
    return {'name': name, 'url': url}


def _release_summary(release):
    version = _release_version(release)
    assets = release.get('assets')
    if not isinstance(assets, list):
        raise TypeError('GitHub release assets must be a list')
    selected = {}
    for platform, prefix, suffix in INSTALLERS:
        for asset in assets:
            if not isinstance(asset, dict):
                raise TypeError('GitHub asset must be an object')
            name = asset.get('name')
            if isinstance(name, str) and name.startswith(prefix) \
                    and name.endswith(suffix):
                selected[platform] = _asset_summary(asset)
                break
    summary = {
        'version': version,
        'tag': release.get('tag_name'),
        'assets': selected,
    }
    for key in ('published_at', 'html_url'):
        value = release.get(key)
        if isinstance(value, str):
            summary['notes_url' if key == 'html_url' else key] = value
    return summary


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
    payload = {'schema': 1, 'generated_at': generated_at, 'downloads': total}
    latest = _latest_stable_release(releases)
    if latest is not None:
        payload['release'] = _release_summary(latest)
    return payload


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
    release = payload.get('release')
    version = release.get('version', 'none') if isinstance(release, dict) else 'none'
    print('download stats updated: downloads={downloads} release={version} '
          'generated_at={generated_at}'.format(version=version, **payload))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
