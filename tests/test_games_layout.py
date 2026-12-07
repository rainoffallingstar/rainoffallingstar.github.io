"""Opening hotspot contract: per-colour counts, first-move shapes, top list."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from games_layout import corner_shape, gtp, opening_counts, summarise


BOARD_19 = "\n".join(["." * 19] * 19)


def replay(size, moves):
    return {'schemaVersion': 2, 'size': size, 'initialBoard': BOARD_19.split()[:size] or ["." * size] * size,
            'moves': moves, 'positions': [None] * (len(moves) + 1)}


def move(color, x, y):
    return {'color': color, 'point': [x, y], 'gtp': gtp(x, y)}


class Counts(unittest.TestCase):
    def test_only_the_players_own_moves_within_the_opening(self):
        plays = [move("B", 2, 2), move("W", 3, 3), move("B", 15, 15), move("W", 16, 16)]
        counts, first = opening_counts({"moves": plays}, "B", ply=50)
        self.assertEqual(counts, {"C17": 1, "Q4": 1})
        self.assertEqual(first, "C17")

    def test_stops_at_the_ply_limit(self):
        plays = [move("B", 2, 2), move("W", 3, 3), move("B", 15, 15)]
        counts, _ = opening_counts({"moves": plays}, "B", ply=2)
        self.assertEqual(counts, {"C17": 1})

    def test_passes_have_no_point(self):
        plays = [{'color': 'B', 'point': None, 'gtp': 'pass'}, move("B", 2, 2)]
        counts, first = opening_counts({"moves": plays}, "B")
        self.assertEqual(counts, {"C17": 1})
        self.assertEqual(first, "C17")


class Shapes(unittest.TestCase):
    def test_corner_names_use_the_nearest_edge(self):
        self.assertEqual(corner_shape(3, 15), "星位")
        self.assertEqual(corner_shape(15, 15), "星位")
        self.assertEqual(corner_shape(2, 16), "三三")
        self.assertEqual(corner_shape(2, 2), "三三")
        self.assertEqual(corner_shape(4, 16), "目外")
        self.assertEqual(corner_shape(2, 4), "目外")
        self.assertEqual(corner_shape(9, 9), "其他")

    def test_gtp_uses_go_columns(self):
        self.assertEqual(gtp(0, 18), "A1")
        self.assertEqual(gtp(15, 15), "Q4")
        self.assertEqual(gtp(2, 2), "C17")


class Summary(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name)
        black = {"schemaVersion": 2, "size": 19, "moves": [move("B", 2, 2), move("W", 3, 3), move("B", 15, 15)],
                 "positions": [None] * 4}
        white = {"schemaVersion": 2, "size": 19, "moves": [move("B", 2, 2), move("W", 3, 3), move("W", 15, 15)],
                 "positions": [None] * 4}
        small = {"schemaVersion": 2, "size": 9, "moves": [move("B", 2, 2)], "positions": [None] * 2}
        for name, replay in (("a", black), ("b", white), ("c", small)):
            (self.data / f"{name}.json").write_text(json.dumps(replay), encoding="utf-8")
        self.index = {"schemaVersion": 1, "games": [
            {"id": 1, "review": "a.json", "size": 19, "playerColor": "black", "rengo": False},
            {"id": 2, "review": "b.json", "size": 19, "playerColor": "white", "rengo": False},
            {"id": 3, "review": "c.json", "size": 9, "playerColor": "black", "rengo": False},
            {"id": 4, "review": "a.json", "size": 19, "playerColor": "black", "rengo": True},
        ]}
        (self.data / "index.json").write_text(json.dumps(self.index), encoding="utf-8")

    def test_skips_small_and_rengo_games_and_splits_colours(self):
        result = summarise(self.data)
        self.assertEqual(result["games"], 2)
        self.assertEqual(result["buckets"]["all"]["games"], 2)
        self.assertEqual(result["buckets"]["black"]["points"], {"C17": 1, "Q4": 1})
        self.assertEqual(result["buckets"]["white"]["points"], {"D16": 1, "Q4": 1})

    def test_top_is_sorted_and_capped(self):
        top = summarise(self.data)["buckets"]["all"]["top"]
        self.assertEqual([name for name, _ in top], ["Q4", "C17", "D16"])


if __name__ == "__main__":
    unittest.main()
