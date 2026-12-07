#!/usr/bin/env python3
"""Summarise the player's opening moves across every 19x19 game.

The Games list page draws an opening hotspot board from this file. It is small
(tens of KB) so the browser never needs the 7 MB of per-game reviews just to
render the list. Rebuild it after importing, publishing, or editing games:

    python3 tools/games_layout.py                # content/Games/data/layout.json
    python3 tools/games_layout.py --out /tmp/x.json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'content/Games/data'
OPENING_PLY = 50
SIZE = 19
LETTERS = 'ABCDEFGHJKLMNOPQRSTUVWXYZ'

# Symmetric corner shapes, keyed by the two distances from the nearest edges.
SHAPES = {
    (3, 3): '星位',
    (2, 3): '小目',
    (2, 2): '三三',
    (3, 4): '高目',
    (2, 4): '目外',
}


def corner_shape(x: int, y: int) -> str:
    """Name a move by its nearest corner shape, or 其他."""
    near_x, near_y = min(x, SIZE - 1 - x), min(y, SIZE - 1 - y)
    return SHAPES.get(tuple(sorted((near_x, near_y))), '其他')


def gtp(x: int, y: int) -> str:
    return f'{LETTERS[x]}{SIZE - y}'


def opening_counts(replay: dict, color: str, ply: int = OPENING_PLY) -> tuple[dict[str, int], str | None]:
    """Player's own move counts in the first `ply` plies, plus the first move."""
    counts: dict[str, int] = {}
    first = None
    for index, move in enumerate(replay.get('moves') or []):
        if index >= ply:
            break
        if move.get('color') != color:
            continue
        point = move.get('point')
        if not point:
            continue
        name = gtp(*point)
        counts[name] = counts.get(name, 0) + 1
        if first is None:
            first = name
    return counts, first


def empty_bucket() -> dict:
    return {'games': 0, 'points': {}, 'first': {}, 'top': []}


def summarise(data: Path) -> dict:
    index = json.loads((data / 'index.json').read_text(encoding='utf-8'))
    buckets = {'all': empty_bucket(), 'black': empty_bucket(), 'white': empty_bucket()}
    for game in index['games']:
        color = game.get('playerColor')
        if game.get('size') != SIZE or game.get('rengo') or color not in ('black', 'white'):
            continue
        try:
            replay = json.loads((data / game['review']).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if replay.get('size') != SIZE:
            continue
        counts, first = opening_counts(replay, 'B' if color == 'black' else 'W')
        for key in ('all', color):
            bucket = buckets[key]
            bucket['games'] += 1
            for name, n in counts.items():
                bucket['points'][name] = bucket['points'].get(name, 0) + n
            if first:
                bucket['first'][first] = bucket['first'].get(first, 0) + 1
    for bucket in buckets.values():
        # Ties break by move name so the output is deterministic.
        ranked = sorted(bucket['points'].items(), key=lambda item: (-item[1], item[0]))
        bucket['top'] = [[name, n] for name, n in ranked[:3]]
        bucket['max'] = ranked[0][1] if ranked else 0
        bucket['shapes'] = {}
        for name, n in bucket['first'].items():
            x, y = parse_gtp(name)
            shape = corner_shape(x, y)
            bucket['shapes'][shape] = bucket['shapes'].get(shape, 0) + n
    shapes = {name: corner_shape(*parse_gtp(name))
              for bucket in buckets.values() for name in bucket['points']}
    return {'schemaVersion': 1, 'size': SIZE, 'openingPly': OPENING_PLY,
            'games': buckets['all']['games'], 'pointShapes': dict(sorted(shapes.items())),
            'buckets': buckets}


def parse_gtp(name: str) -> tuple[int, int]:
    x = LETTERS.index(name[0].upper())
    return x, SIZE - int(name[1:])


def write(data: Path, out: Path | None = None) -> Path:
    target = out or data / 'layout.json'
    payload = summarise(data)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', type=Path, default=DATA)
    parser.add_argument('--out', type=Path)
    args = parser.parse_args()
    target = write(args.data.resolve(), args.out)
    payload = json.loads(target.read_text(encoding='utf-8'))
    print(f'{target}: {payload["games"]} 局 19 路，{len(payload["buckets"]["all"]["points"])} 个落点。')


if __name__ == '__main__':
    main()
