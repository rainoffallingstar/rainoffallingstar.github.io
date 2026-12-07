#!/usr/bin/env python3
"""Import finished public OGS games as SGF and sgf2gif replay JSON. Run before games_colab.py."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen

from games_data import compact_bytes as compact_replay

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'content/Games/data'
PLAYER = 519303
OGS = 'https://online-go.com'


def select_games(rows, existing, *, backfill):
    """The API orders by end time. Older game IDs can finish after newer ones.

    Fox games share the index but have their own cursor, so they are excluded:
    a recent Fox game must not hide a new OGS game as "older than latest".
    """
    existing = [g for g in existing if g.get('provider', 'ogs') == 'ogs']
    known = {g['id'] for g in existing}
    latest = max((datetime.fromisoformat(g['ended'].replace('Z', '+00:00')) for g in existing), default=None)
    chosen = []
    for g in rows:
        if not g.get('ended') or g.get('annulled') or g.get('mode') not in (None, 'game'):
            continue
        stamp = datetime.fromisoformat(g['ended'].replace('Z', '+00:00'))
        if latest and stamp < latest and backfill == 0:
            break
        if g['id'] in known:
            continue
        known.add(g['id'])
        if latest and stamp < latest:
            backfill -= 1
        chosen.append(g)
        if latest is None and len(chosen) == 20:
            break
    return chosen


def result_label(g):
    value = str(g.get('outcome') or '').strip()
    if bool(g.get('black_lost')) == bool(g.get('white_lost')):
        return value or '?'
    reason = {'resignation': 'R', 'timeout': 'T', 'disconnection': 'F'}.get(value.lower(), re.sub(r'\s+points?$', '', value, flags=re.I))
    return ('W+' if g['black_lost'] else 'B+') + (reason or '?')


def fetch(url):
    if urlsplit(url).scheme != 'https' or urlsplit(url).netloc != 'online-go.com':
        raise ValueError(f'unexpected OGS URL: {url}')
    for attempt in range(4):
        try:
            with urlopen(Request(url, headers={'User-Agent': 'OGS-game-journal/1.0'}), timeout=40) as response:
                return response.read()
        except HTTPError as error:
            if error.code not in (429, 500, 502, 503, 504) or attempt == 3:
                raise
            delay = error.headers.get('Retry-After', '')
            if delay.isdigit() and int(delay) > 120:
                raise
            time.sleep(int(delay) if delay.isdigit() else 2 ** attempt)
        except (TimeoutError, URLError):
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)


def pages():
    url = f'{OGS}/api/v1/players/{PLAYER}/games/?ended__isnull=false&ordering=-ended&page_size=50'
    seen = set()
    while url:
        if url in seen:
            raise ValueError('OGS repeated its pagination cursor')
        seen.add(url)
        page = json.loads(fetch(url))
        yield from page['results']
        url = urljoin(OGS, page['next']) if page['next'] else None


def load_index(folder):
    index = folder / 'index.json'
    if not index.exists():
        return {'schemaVersion': 1, 'playerId': PLAYER, 'games': []}
    manifest = json.loads(index.read_bytes())
    if (manifest['schemaVersion'], manifest['playerId']) != (1, PLAYER):
        raise ValueError('unexpected manifest version or OGS account')
    return manifest


def sync(folder, binary, backfill, *, rows=None, get=fetch):
    manifest = load_index(folder)
    added = select_games(rows if rows is not None else pages(), manifest['games'], backfill=backfill)
    if not added:
        print('No new finished games.')
        return 0
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder.parent, prefix='.ogs-') as scratch:
        stage = Path(scratch)
        if binary is None:
            binary = stage / 'sgf2gif'
            subprocess.run(['go', 'build', '-o', str(binary), '.'], cwd=ROOT/'vendor/sgf2gif', check=True)
        for g in added:
            gid = int(g['id'])
            sides = [side for side in ('black', 'white') if PLAYER == g['players'][side]['id'] or PLAYER in (g.get(f'rengo_{side}_team') or [])]
            if len(sides) != 1:
                raise ValueError(f'game {gid} does not include player {PLAYER}')
            sgf = stage / f'{gid}.sgf'
            review = sgf.with_suffix('.json')
            raw = get(f'{OGS}/api/v1/games/{gid}/sgf?without-comments=1')
            if not raw.lstrip().startswith(b'(;'):
                raise ValueError(f'{gid}: OGS did not return SGF')
            sgf.write_bytes(raw)
            subprocess.run([str(binary), '-input', str(sgf), '-review-json', str(review)], check=True)
            replay = json.loads(review.read_bytes())
            if replay.get('schemaVersion') not in (1, 2) or replay['size'] != g['width'] or replay['size'] != g['height'] or replay.get('positions') is not None:
                raise ValueError(f'{gid}: unexpected replay format')
            review.write_bytes(compact_replay(replay))
            manifest['games'].append({'id': gid, 'black': g['players']['black']['username'], 'white': g['players']['white']['username'], 'blackId': g['players']['black']['id'], 'whiteId': g['players']['white']['id'], 'ended': g['ended'], 'result': result_label(g), 'size': replay['size'], 'moveCount': len(replay['moves']), 'review': review.name, 'sgf': sgf.name, 'playerColor': sides[0], 'rengo': bool(g.get('rengo')), 'provider': 'ogs', 'sgfSha256': hashlib.sha256(raw).hexdigest(), 'status': 'pending'})
            print(f'{gid}: {len(replay["moves"])} moves', flush=True)
        manifest['games'].sort(key=lambda g: (g['ended'], str(g['id'])), reverse=True)
        index = stage / 'index.json'
        index.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        # A reader only observes a new list after every referenced file exists.
        for path in stage.iterdir():
            if path.suffix in ('.sgf', '.json') and path != index:
                os.replace(path, folder/path.name)
        os.replace(index, folder/index.name)
    return len(added)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backfill', type=int, default=0, metavar='N', help='also import up to N older finished games after bootstrap')
    parser.add_argument('--data', type=Path, default=DATA)
    parser.add_argument('--binary', type=Path, help='use an already-built sgf2gif')
    args = parser.parse_args()
    if args.backfill < 0:
        parser.error('--backfill must be non-negative')
    sync(args.data.resolve(), args.binary.resolve() if args.binary else None, args.backfill)


if __name__ == '__main__':
    main()
