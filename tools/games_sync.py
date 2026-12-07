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


def select_games(rows, existing, *, backfill, min_rank=None, get=None, keep=None):
    """The API orders by end time. Older game IDs can finish after newer ones.

    Fox games share the index but have their own cursor, so they are excluded:
    a recent Fox game must not hide a new OGS game as "older than latest".

    `min_rank` keeps only this player's own games at that rank or stronger,
    read from each game's SGF header. Without it the cursor stops at the newest
    existing game, so only recent games are imported. `keep` trims rows before
    the header read, so an expensive scan skips boards you do not want.
    """
    get = get or fetch
    existing = [g for g in existing if g.get('provider', 'ogs') == 'ogs']
    known = {g['id'] for g in existing}
    latest = max((datetime.fromisoformat(g['ended'].replace('Z', '+00:00')) for g in existing), default=None)
    chosen = []
    seen_rows = 0
    for g in rows:
        if not g.get('ended') or g.get('annulled') or g.get('mode') not in (None, 'game'):
            continue
        if keep and not keep(g):
            continue
        seen_rows += 1
        if seen_rows % 100 == 0:
            print(f'  scanned {seen_rows} games, kept {len(chosen)}', flush=True)
        stamp = datetime.fromisoformat(g['ended'].replace('Z', '+00:00'))
        if min_rank is not None:
            if g['id'] in known:
                continue
            gid = int(g['id'])
            sides = [side for side in ('black', 'white')
                     if PLAYER == g['players'][side]['id'] or PLAYER in (g.get(f'rengo_{side}_team') or [])]
            if len(sides) != 1:
                continue
            raw = get(f'{OGS}/api/v1/games/{gid}/sgf?without-comments=1')
            rank = sgf_rank(raw, sides[0])
            if rank is None or rank > min_rank:
                continue
            known.add(g['id'])
            chosen.append(g)
            continue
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


def sgf_rank(raw: bytes, side: str) -> int | None:
    """Own rank from an OGS SGF header.

    Kaya ranks read as their number (5k → 5); dan reads as 1 − N (1d → 0), so a
    smaller value means a stronger player.
    """
    letter = b'B' if side == 'black' else b'W'
    match = re.search(rb'(?<![A-Z])' + letter + rb'R\[([^\]]*)\]', raw)
    if not match:
        return None
    parsed = re.fullmatch(r'(\d+)\s*([kd])', match.group(1).decode('utf-8', 'replace').strip())
    if not parsed:
        return None
    number = int(parsed.group(1))
    return number if parsed.group(2) == 'k' else 1 - number



_last_request = [0.0]


def fetch(url):
    if urlsplit(url).scheme != 'https' or urlsplit(url).netloc != 'online-go.com':
        raise ValueError(f'unexpected OGS URL: {url}')
    # Bulk imports read one SGF header per game; pace them so the API does not
    # answer 429 for most of the run.
    wait = _last_request[0] + 0.15 - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    _last_request[0] = time.monotonic()
    for attempt in range(6):
        try:
            with urlopen(Request(url, headers={'User-Agent': 'OGS-game-journal/1.0'}), timeout=40) as response:
                return response.read()
        except HTTPError as error:
            if error.code not in (429, 500, 502, 503, 504) or attempt == 5:
                raise
            delay = error.headers.get('Retry-After', '')
            if delay.isdigit() and int(delay) > 180:
                raise
            time.sleep(int(delay) if delay.isdigit() else min(2 ** attempt, 30))
        except (TimeoutError, URLError):
            if attempt == 5:
                raise
            time.sleep(min(2 ** attempt, 30))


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


def reviewable_sgf(raw: bytes) -> bytes:
    """Map Ing rules to the Chinese set before analysis.

    OGS writes RU[GOE] for Ing games; KataGo has no separate Ing mode, and area
    scoring with the recorded komi is its Chinese set. Without this the review
    batch refuses the game.
    """
    return re.sub(rb'RU\[GOE\]', b'RU[Chinese]', raw)


def load_index(folder):
    index = folder / 'index.json'
    if not index.exists():
        return {'schemaVersion': 1, 'playerId': PLAYER, 'games': []}
    manifest = json.loads(index.read_bytes())
    if (manifest['schemaVersion'], manifest['playerId']) != (1, PLAYER):
        raise ValueError('unexpected manifest version or OGS account')
    return manifest


def sync(folder, binary, backfill, *, rows=None, get=fetch, min_rank=None, sizes=None):
    manifest = load_index(folder)
    fetched = {}

    def cached(url):
        # select_games already read the SGF header when filtering by rank.
        if url not in fetched:
            fetched[url] = get(url)
        return fetched[url]

    def keep(game):
        return not sizes or (game['width'], game['height']) in sizes

    added = select_games(rows if rows is not None else pages(), manifest['games'],
                         backfill=backfill, min_rank=min_rank, get=cached, keep=keep)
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
            raw = reviewable_sgf(cached(f'{OGS}/api/v1/games/{gid}/sgf?without-comments=1'))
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
    parser.add_argument('--min-rank', type=int, metavar='N', help='import every finished game where the player was N kyu or stronger (e.g. 5)')
    parser.add_argument('--size', type=int, action='append', metavar='N', help='keep only N×N boards (repeatable)')
    parser.add_argument('--data', type=Path, default=DATA)
    parser.add_argument('--binary', type=Path, help='use an already-built sgf2gif')
    args = parser.parse_args()
    if args.backfill < 0:
        parser.error('--backfill must be non-negative')
    sizes = {(n, n) for n in args.size} if args.size else None
    sync(args.data.resolve(), args.binary.resolve() if args.binary else None, args.backfill,
         min_rank=args.min_rank, sizes=sizes)


if __name__ == '__main__':
    main()
