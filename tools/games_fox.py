#!/usr/bin/env python3
"""Import a Fox (野狐围棋) player's recent games via sgf2gif.

`sgf2gif --download-sgf --download-manifest fox-user:NAME` fetches the games and
a per-game manifest; this module turns that into pending Games index entries,
keeping only games at or above a minimum rank. Run before games_colab.py.

    python3 tools/games_fox.py                          # fallinstar, >=1 dan, latest 20
    python3 tools/games_fox.py --min-rank 2 --limit 20  # >=2 dan
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from games_data import compact_bytes as compact_replay

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'content/Games/data'
DEFAULT_PLAYER = 'fallinstar'
# Fox renders local times as UTC+8 while the epoch fields are UTC; the index
# stores UTC so Fox and OGS games sort and display on the same timeline.
FOX_TZ = timezone(timedelta(hours=8))

# Fox stores rank as dan + 17 (18 = 1 dan, 19 = 2 dan, 21 = 4 dan); kyu ranks
# are below 18 and never satisfy the default minimum.
def fox_rank(dan: int) -> int:
    return dan - 17


def result_label(winner: int) -> str:
    """Fox winner: 1 = Black won, 2 = White won. Used when the SGF has no RE."""
    return {1: 'B+?', 2: 'W+?'}.get(winner, '?')


def select_games(entries: list[dict], player_uid: int, min_rank: int, limit: int) -> list[dict]:
    """Newest first, keep the player's own rank >= min_rank, cap at limit."""
    chosen = []
    for entry in entries:
        meta = entry.get('meta') or {}
        game_id = meta.get('gameId', '')
        # Fox chessids are numeric; keep the index key shape strict.
        if not (game_id.isdigit() and game_id[0] != '0'):
            continue
        black_uid = _int(meta.get('blackId'))
        white_uid = _int(meta.get('whiteId'))
        if player_uid not in (black_uid, white_uid):
            continue
        own_dan = _int(meta.get('blackDan')) if player_uid == black_uid else _int(meta.get('whiteDan'))
        if own_dan is None or fox_rank(own_dan) < min_rank:
            continue
        chosen.append(entry)
        if len(chosen) >= limit:
            break
    return chosen


def entry_from_manifest(entry: dict, player_uid: int, folder: Path) -> tuple[dict, bytes]:
    """Return the index entry and the schema-v2 replay bytes for one game."""
    meta = entry['meta']
    sgf = folder / entry['file']
    original = sgf.read_bytes()
    raw = trim_broken_sgf(original)
    if raw != original:
        # Store and analyse the trimmed record; the index SHA matches what ships.
        sgf.write_bytes(raw)
    replay = compact_replay(_review(sgf, folder))
    compact = json.loads(replay)
    if compact.get('positions') is not None:
        raise ValueError(f'{sgf.name}: new games must start with positions null')
    black_uid = _int(meta.get('blackId'))
    black_is_player = black_uid == player_uid
    item = {
        'id': meta['gameId'],
        'black': meta.get('black', ''),
        'white': meta.get('white', ''),
        'blackId': black_uid,
        'whiteId': _int(meta.get('whiteId')),
        'ended': _iso(meta.get('endTime') or meta.get('startTime')),
        'result': result_from_sgf(raw) or result_label(_int(meta.get('winner')) or 0),
        'size': _int(meta.get('boardSize')) or compact['size'],
        'moveCount': len(compact['moves']),
        'review': f"{meta['gameId']}.json",
        'sgf': f"{meta['gameId']}.sgf",
        'playerColor': 'black' if black_is_player else 'white',
        'rengo': False,
        'provider': 'fox',
        'sgfSha256': hashlib.sha256(raw).hexdigest(),
        'status': 'pending',
    }
    return item, replay


def result_from_sgf(raw: bytes) -> str | None:
    """Read the SGF RE[] result, e.g. B+1.5 or W+R."""
    match = re.search(rb'RE\[([^\]]*)\]', raw)
    return match.group(1).decode('utf-8', 'replace').strip() if match else None


def _review(sgf: Path, scratch: Path) -> bytes:
    out = scratch / 'review.json'
    binary = os.environ.get('SGF2GIF', 'sgf2gif')
    subprocess.run([binary, '-review-json', str(out), '-input', str(sgf)],
                   check=True, capture_output=True)
    return out.read_bytes()


def trim_broken_sgf(raw: bytes) -> bytes:
    """Cut a Fox SGF at the first move that breaks colour alternation.

    A few Fox records contain consecutive moves by one side, which KataGo
    refuses to analyze as an ambiguous batch. The moves before that point are
    valid, so the replay keeps them.
    """
    text = raw.decode('utf-8', 'replace')
    moves = list(re.finditer(r';([BW])\[([a-z]*)\]', text))
    if not moves:
        return raw
    expect = moves[0].group(1)
    for index, move in enumerate(moves):
        if move.group(1) != expect:
            return (text[:moves[index - 1].end()] + ')').encode('utf-8')
        expect = 'W' if expect == 'B' else 'B'
    return raw


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _iso(stamp: str | None) -> str:
    if not stamp:
        return '1970-01-01T00:00:00Z'
    parsed = datetime.strptime(stamp, '%Y-%m-%d %H:%M:%S').replace(tzinfo=FOX_TZ)
    return parsed.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')


def load_index(folder: Path, player_uid: int) -> dict:
    index = folder / 'index.json'
    if not index.exists():
        return {'schemaVersion': 1, 'playerId': player_uid, 'games': []}
    # `playerId` stays the OGS account; Fox games identify their source alone.
    index = json.loads(index.read_bytes())
    # Early OGS entries predate the `provider` field; an integer id marks them.
    for game in index['games']:
        game.setdefault('provider', 'ogs' if type(game.get('id')) is int else 'fox')
    return index


def download(entries_manifest: Path, folder: Path, player: str, limit: int,
             binary: Path | None) -> list[dict]:
    """Fetch a window of games wide enough to cover the import limit after filtering."""
    command = [str(binary) if binary else 'sgf2gif', '--download-sgf',
               '--download-limit', str(limit * 2), '--download-manifest', str(entries_manifest),
               f'fox-user:{player}', str(folder)]
    subprocess.run(command, check=True)
    return json.loads(entries_manifest.read_bytes())


def sync(folder: Path, player: str, min_rank: int, limit: int, binary: Path | None = None) -> int:
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder.parent, prefix='.fox-') as scratch:
        stage = Path(scratch)
        entries = download(stage / 'manifest.json', stage, player, limit, binary)
        player_uid = _int(entries[0]['meta']['playerUid']) if entries else 0
        chosen = select_games(entries, player_uid, min_rank, limit)
        if not chosen:
            print('No matching games.')
            return 0
        index = load_index(folder, player_uid)
        known = {g['id'] for g in index['games']}
        added = 0
        for entry in chosen:
            if entry['meta']['gameId'] in known:
                continue
            item, replay = entry_from_manifest(entry, player_uid, stage)
            os.replace(stage / entry['file'], folder / item['sgf'])
            (folder / item['review']).write_bytes(replay)
            index['games'].append(item)
            known.add(item['id'])
            added += 1
            print(f"{item['id']}: {item['moveCount']} moves", flush=True)
        if not index['games']:
            return 0
        index['games'].sort(key=lambda g: (g['ended'], str(g['id'])), reverse=True)
        index.setdefault('playerId', player_uid)
        (folder / 'index.json').write_text(
            json.dumps(index, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return added


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--player', default=DEFAULT_PLAYER, help='Fox username or uid')
    parser.add_argument('--min-rank', type=int, default=1, metavar='N', help='minimum dan rank to keep')
    parser.add_argument('--limit', type=int, default=20, help='maximum games to import')
    parser.add_argument('--data', type=Path, default=DATA)
    parser.add_argument('--binary', type=Path, help='use an already-built sgf2gif')
    args = parser.parse_args()
    if args.limit < 1 or args.min_rank < 0:
        parser.error('--limit must be positive and --min-rank non-negative')
    added = sync(args.data.resolve(), args.player, args.min_rank, args.limit,
                 args.binary.resolve() if args.binary else None)
    print(f'Imported {added} game(s).')


if __name__ == '__main__':
    main()
