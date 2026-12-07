"""Public sync contract: fixed first import, lossless catch-up, bounded backfill."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from games_sync import reviewable_sgf, select_games, result_label, sgf_rank


def game(i, **kw):
    return {'id': i, 'ended': f'2026-12-01T00:{i % 60:02d}:{i % 60:02d}Z', 'mode': 'game', **kw}


def ogs_row(i, own_rank, **kw):
    row = dict(game(i), width=19, height=19,
               players={'black': {'id': 519303, 'username': 'me'}, 'white': {'id': 7, 'username': 'op'}})
    row.update(kw)
    return row


class Ranks(unittest.TestCase):
    def test_ing_rules_become_chinese(self):
        self.assertEqual(reviewable_sgf(b'(;RU[GOE]KM[7.5])'), b'(;RU[Chinese]KM[7.5])')
        self.assertEqual(reviewable_sgf(b'(;RU[Japanese])'), b'(;RU[Japanese])')

    def test_kyu_and_dan_read_as_a_single_strength_scale(self):
        self.assertEqual(sgf_rank(b'(;GM[1]WR[5k]BR[6k];B[aa])', 'white'), 5)
        self.assertEqual(sgf_rank(b'(;GM[1]WR[5k]BR[6k];B[aa])', 'black'), 6)
        self.assertEqual(sgf_rank(b'(;BR[1d])', 'black'), 0)
        self.assertIsNone(sgf_rank(b'(;BR[?])', 'black'))
        self.assertIsNone(sgf_rank(b'(;WR[])', 'white'))

    def test_rank_filter_imports_every_strong_game_regardless_of_age(self):
        ranks = {60: 4, 59: 6, 58: 30, 57: 5, 56: None}
        rows = [ogs_row(i, r) for i, r in ranks.items()]
        seen = []

        def read(url):
            seen.append(url)
            gid = int(url.split('/games/')[1].split('/')[0])
            return b'(;BR[' + str(ranks[gid]).encode() + b'k])' if ranks[gid] is not None else b'(;BR[?])'

        chosen = select_games(rows, [], backfill=0, min_rank=5, get=read)
        self.assertEqual([g['id'] for g in chosen], [60, 57])
        self.assertEqual(len(seen), 5)

    def test_rank_filter_skips_known_and_games_without_the_player(self):
        rows = [ogs_row(60, 4), ogs_row(59, 4, players={'black': {'id': 1}, 'white': {'id': 2}})]
        chosen = select_games(rows, [{'id': 60, 'provider': 'ogs', 'ended': '2026-12-01T00:00:00Z'}],
                              backfill=0, min_rank=5, get=lambda url: b'(;BR[4k])')
        self.assertEqual(chosen, [])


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
