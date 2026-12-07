"""Replay compaction contract: schema v2 drops per-move boards and trims search trees."""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import games_data


def review(**kw):
    doc = {
        'schemaVersion': 1,
        'size': 3,
        'initialBoard': ['...', '...', '...'],
        'moves': [
            {'color': 'B', 'point': [0, 0], 'board': ['B..', '...', '...'], 'gtp': 'A3'},
            {'color': 'W', 'point': None, 'board': ['B..', '...', '...'], 'gtp': 'pass'},
        ],
        'positions': [
            {'blackWinrate': 0.5123456789, 'blackScoreLead': -1.25, 'candidates': [
                {'move': 'A3', 'blackWinrate': 0.5, 'visits': 10, 'pv': ['A3']},
            ]},
            {'blackWinrate': 0.4123456789, 'blackScoreLead': 2.5, 'candidates': []},
            None,
        ],
    }
    doc.update(kw)
    return doc


class Compaction(unittest.TestCase):
    def test_upgrades_to_v2_and_drops_move_boards(self):
        out = games_data.compact_review(review())
        self.assertEqual(out['schemaVersion'], 2)
        self.assertTrue(all('board' not in move for move in out['moves']))
        self.assertEqual([m['gtp'] for m in out['moves']], ['A3', 'pass'])
        self.assertEqual(out['initialBoard'], review()['initialBoard'])

    def test_trims_candidates_and_pv(self):
        candidates = [{'move': f'C{i}', 'blackWinrate': 0.5, 'visits': i,
                       'pv': [f'D{j}' for j in range(20)]} for i in range(9)]
        out = games_data.compact_review(review(positions=[
            {'blackWinrate': 0.5, 'blackScoreLead': 0, 'candidates': candidates}] + [None, None]))
        kept = out['positions'][0]['candidates']
        self.assertEqual(len(kept), games_data.MAX_CANDIDATES)
        self.assertTrue(all(len(c['pv']) == games_data.MAX_PV for c in kept))

    def test_rounds_rates_and_keeps_nulls(self):
        out = games_data.compact_review(review())
        self.assertEqual(out['positions'][0]['blackWinrate'], 0.512346)
        self.assertEqual(out['positions'][0]['blackScoreLead'], -1.25)
        self.assertIsNone(out['positions'][2])

    def test_pending_replay_keeps_null_positions(self):
        out = games_data.compact_review(review(positions=None))
        self.assertIsNone(out['positions'])

    def test_ownership_is_rounded_when_present(self):
        out = games_data.compact_review(review(positions=[
            {'blackWinrate': 0.5, 'blackScoreLead': 0, 'candidates': [],
             'ownership': [0.123456789, -1, 0]}] + [None, None]))
        self.assertEqual(out['positions'][0]['ownership'], [0.123, -1, 0])

    def test_compact_bytes_are_compact_idempotent_and_newline_terminated(self):
        raw = games_data.compact_bytes(review())
        self.assertTrue(raw.endswith(b'\n'))
        self.assertNotIn(b'\n  ', raw)
        self.assertEqual(raw, games_data.compact_bytes(json.loads(raw)))
        self.assertEqual(len(raw), len(games_data.compact_bytes(review())))

    def test_rejects_unknown_schema_or_missing_moves(self):
        for doc in ({'schemaVersion': 3, 'moves': []}, {'schemaVersion': 2},
                    {'schemaVersion': 1, 'moves': [None]}):
            with self.assertRaises(ValueError):
                games_data.compact_review(doc)


if __name__ == '__main__':
    unittest.main()
