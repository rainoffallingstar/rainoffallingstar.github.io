"""Compact schema-v1 replay JSON into schema v2 before publishing.

Schema v1 carried a full board snapshot after every move and every candidate
KataGo returned. The page only renders the first few candidates, so the shards
shipped far more bytes than it used. v2 drops the snapshots (the client replays
them from ``initialBoard`` and ``moves[].point``) and keeps the top candidates
with short principal variations.

Run ``python3 tools/games_data.py`` to migrate ``content/Games/data/`` in place.
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "content" / "Games" / "data"
MAX_CANDIDATES = 5
MAX_PV = 12
RATE_DECIMALS = 6
OWNERSHIP_DECIMALS = 3


def _round(value: object, digits: int) -> object:
    return round(value, digits) if isinstance(value, (int, float)) and not isinstance(value, bool) else value


def compact_review(doc: object) -> dict:
    """Return a schema-v2 copy; raise ValueError for malformed replays."""
    if not isinstance(doc, dict) or doc.get("schemaVersion") not in (1, 2):
        raise ValueError("replay must be a schemaVersion 1 or 2 object")
    out = copy.deepcopy(doc)
    out["schemaVersion"] = 2
    moves = out.get("moves")
    if not isinstance(moves, list):
        raise ValueError("replay has no moves array")
    for move in moves:
        if not isinstance(move, dict):
            raise ValueError("replay move is not an object")
        move.pop("board", None)
    positions = out.get("positions")
    if positions is not None:
        if not isinstance(positions, list):
            raise ValueError("replay positions is not an array")
        for position in positions:
            if position is None:
                continue
            if not isinstance(position, dict):
                raise ValueError("replay position is not an object")
            for key in ("blackWinrate", "blackScoreLead"):
                if key in position:
                    position[key] = _round(position[key], RATE_DECIMALS)
            if isinstance(position.get("ownership"), list):
                position["ownership"] = [_round(v, OWNERSHIP_DECIMALS) for v in position["ownership"]]
            candidates = position.get("candidates")
            if isinstance(candidates, list):
                trimmed = candidates[:MAX_CANDIDATES]
                for candidate in trimmed:
                    if isinstance(candidate, dict):
                        if "blackWinrate" in candidate:
                            candidate["blackWinrate"] = _round(candidate["blackWinrate"], RATE_DECIMALS)
                        if isinstance(candidate.get("pv"), list):
                            candidate["pv"] = candidate["pv"][:MAX_PV]
                position["candidates"] = trimmed
    return out


def compact_bytes(doc: object) -> bytes:
    if isinstance(doc, (bytes, bytearray, str)):
        doc = json.loads(doc)
    return (json.dumps(compact_review(doc), ensure_ascii=False, separators=(",", ":"),
                       allow_nan=False) + "\n").encode("utf-8")


def migrate(paths: list[Path]) -> tuple[int, int, int]:
    """Rewrite replay files in place. Returns (files, before_bytes, after_bytes)."""
    changed = before = after = 0
    for path in paths:
        raw = path.read_bytes()
        before += len(raw)
        compact = compact_bytes(json.loads(raw))
        after += len(compact)
        if compact != raw:
            path.write_bytes(compact)
            changed += 1
    return changed, before, after


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="*", type=Path,
                        help=f"replay JSON files (default: every <id>.json in {DATA_DIR})")
    args = parser.parse_args(argv)
    paths = args.paths or sorted(p for p in DATA_DIR.glob("[0-9]*.json"))
    changed, before, after = migrate(paths)
    print(f"{len(paths)} 个复盘文件，改写 {changed} 个："
          f"{before / 1e6:.1f} MB → {after / 1e6:.1f} MB", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
