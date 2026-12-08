#!/usr/bin/env python3
"""Import a Xingzhen (星阵围棋, 19x19.com) player's games via sgf2gif.

`sgf2gif --download-sgf --download-manifest xingzhen-user:CODE` fetches the
player's games against people and against the Xingzhen engine, plus a per-game
manifest; this module turns that into pending Games index entries. Xingzhen
identifies an account by a numeric user code that survives nickname changes,
so the code is the source of truth. Run before games_colab.py.

    python3 tools/games_xingzhen.py             # fallingstar10, every rated game
    python3 tools/games_xingzhen.py --limit 10  # newest 10 only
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
DEFAULT_PLAYER = '68917272'
# Xingzhen reports game times in Beijing local time (UTC+8); the index stores UTC.
XINGZHEN_TZ = timezone(timedelta(hours=8))


def select_games(entries: list[dict], player_code: str, limit: int) -> list[dict]:
    """Keep the player's games against people and the engine, newest first."""
    chosen = []
    for entry in entries:
        meta = entry.get('meta') or {}
        game_id = meta.get('gameId', '')
        # Xingzhen game ids are positive integers; keep the index key shape strict.
        if not (game_id.isdigit() and game_id[0] != '0'):
            continue
        if meta.get('provider') != 'xingzhen':
            continue
        if player_code not in (meta.get('blackId'), meta.get('whiteId')):
            continue
        chosen.append(entry)
        if len(chosen) >= limit:
            break
    return chosen


def entry_from_manifest(entry: dict, player_code: str, folder: Path,
                        binary: str | None = None) -> tuple[dict, bytes]:
    """Return the index entry and the schema-v2 replay bytes for one game."""
    meta = entry['meta']
    sgf = folder / entry['file']
    raw = sgf.read_bytes()
    replay = compact_replay(_review(sgf, folder, binary))
    compact = json.loads(replay)
    if compact.get('positions') is not None:
        raise ValueError(f'{sgf.name}: new games must start with positions null')
    black_id = _int(meta.get('blackId'))
    item = {
        'id': meta['gameId'],
        'black': meta.get('black', ''),
        'white': meta.get('white', ''),
        'blackId': black_id,
        'whiteId': _int(meta.get('whiteId')),
        'ended': _iso(meta.get('endTime') or meta.get('startTime')),
        'result': result_from_sgf(raw) or meta.get('result') or '?',
        'size': _int(meta.get('boardSize')) or compact['size'],
        'moveCount': len(compact['moves']),
        'review': f"{meta['gameId']}.json",
        'sgf': f"{meta['gameId']}.sgf",
        'playerColor': 'black' if black_id == _int(player_code) else 'white',
        'rengo': False,
        'provider': 'xingzhen',
        'sgfSha256': hashlib.sha256(raw).hexdigest(),
        'status': 'pending',
    }
    return item, replay


def result_from_sgf(raw: bytes) -> str | None:
    """Read the SGF RE[] result, e.g. B+1.5 or W+R."""
    match = re.search(rb'RE\[([^\]]*)\]', raw)
    return match.group(1).decode('utf-8', 'replace').strip() if match else None


def _review(sgf: Path, scratch: Path, binary: str | None = None) -> bytes:
    out = scratch / 'review.json'
    binary = binary or os.environ.get('SGF2GIF', 'sgf2gif')
    subprocess.run([binary, '-review-json', str(out), '-input', str(sgf)],
                   check=True, capture_output=True)
    return out.read_bytes()


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _iso(stamp: str | None) -> str:
    if not stamp:
        return '1970-01-01T00:00:00Z'
    parsed = datetime.strptime(stamp, '%Y-%m-%d %H:%M:%S').replace(tzinfo=XINGZHEN_TZ)
    return parsed.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')


def load_index(folder: Path) -> dict:
    index = folder / 'index.json'
    if not index.exists():
        return {'schemaVersion': 1, 'games': []}
    manifest = json.loads(index.read_bytes())
    # Early entries predate `provider`; a long id string marks a Fox game and an
    # integer id an OGS game. Xingzhen entries always carry the field.
    for game in manifest['games']:
        game.setdefault('provider', 'ogs' if type(game.get('id')) is int else 'fox')
    return manifest


def download(entries_manifest: Path, folder: Path, player: str, limit: int,
             binary: Path | None) -> list[dict]:
    command = [str(binary) if binary else 'sgf2gif', '--download-sgf',
               '--download-limit', str(limit), '--download-manifest', str(entries_manifest),
               f'xingzhen-user:{player}', str(folder)]
    subprocess.run(command, check=True)
    return json.loads(entries_manifest.read_bytes())


def sync(folder: Path, player: str, limit: int, binary: Path | None = None) -> int:
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder.parent, prefix='.xingzhen-') as scratch:
        stage = Path(scratch)
        entries = download(stage / 'manifest.json', stage, player, limit, binary)
        chosen = select_games(entries, player, limit)
        if not chosen:
            print('No matching games.')
            return 0
        index = load_index(folder)
        known = {g['id'] for g in index['games']}
        added = 0
        for entry in chosen:
            if entry['meta']['gameId'] in known:
                continue
            item, replay = entry_from_manifest(entry, player, stage,
                                               str(binary) if binary else None)
            os.replace(stage / entry['file'], folder / item['sgf'])
            (folder / item['review']).write_bytes(replay)
            index['games'].append(item)
            known.add(item['id'])
            added += 1
            print(f"{item['id']}: {item['moveCount']} moves", flush=True)
        if not index['games']:
            return 0
        index['games'].sort(key=lambda g: (g['ended'], str(g['id'])), reverse=True)
        # `playerId` stays the OGS account; Xingzhen games identify their source alone.
        (folder / 'index.json').write_text(
            json.dumps(index, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return added


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--player', default=DEFAULT_PLAYER, help='Xingzhen user code')
    parser.add_argument('--limit', type=int, default=100, help='maximum games to fetch and import')
    parser.add_argument('--data', type=Path, default=DATA)
    parser.add_argument('--binary', type=Path, help='use an already-built sgf2gif')
    args = parser.parse_args()
    if args.limit < 1:
        parser.error('--limit must be positive')
    added = sync(args.data.resolve(), args.player, args.limit,
                 args.binary.resolve() if args.binary else None)
    print(f'Imported {added} game(s).')


if __name__ == '__main__':
    main()
