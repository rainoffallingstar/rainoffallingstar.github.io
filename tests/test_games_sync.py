"""Public sync contract: fixed first import, lossless catch-up, bounded backfill."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from games_sync import select_games, result_label


def game(i, **kw):
    return {'id': i, 'ended': f'2026-12-01T00:{i:02d}:00Z', 'mode': 'game', **kw}


class Discovery(unittest.TestCase):
    def test_first_twenty_finished_distinct(self):
        rows = [game(60, ended=None), game(59, annulled=True), game(58), game(58)]
        rows += [game(i) for i in range(57, 20, -1)]
        self.assertEqual([g['id'] for g in select_games(rows, [], backfill=0)], list(range(58, 38, -1)))

    def test_more_than_twenty_new_and_an_older_id_finishing_late(self):
        old = [game(30), game(29)]
        rows = [game(i) for i in range(59, 30, -1)] + [game(5, ended=old[0]['ended'])] + old + [game(28)]
        chosen = select_games(rows, old, backfill=0)
        self.assertEqual([g['id'] for g in chosen], list(range(59, 30, -1)) + [5])
        self.assertEqual(select_games(rows, old + chosen, backfill=0), [])

    def test_backfill_budget_separate_from_new(self):
        rows = [game(i) for i in range(20, 9, -1)]
        self.assertEqual([g['id'] for g in select_games(rows, rows[2:5], backfill=2)], [20, 19, 15, 14])

    def test_fox_games_do_not_move_the_ogs_cursor(self):
        newer_fox = {'id': '1796564035030022782', 'ended': '2026-12-06T14:04:08Z', 'provider': 'fox'}
        rows = [game(20), game(19)]
        self.assertEqual([g['id'] for g in select_games(rows, [newer_fox], backfill=0)], [20, 19])

    def test_result_is_from_color_not_user(self):
        self.assertEqual(result_label({'black_lost': True, 'white_lost': False, 'outcome': 'Timeout'}), 'W+T')
        self.assertEqual(result_label({'white_lost': True, 'black_lost': False, 'outcome': '0.5 points'}), 'B+0.5')
        self.assertEqual(result_label({'black_lost': False, 'white_lost': False, 'outcome': 'Draw'}), 'Draw')
