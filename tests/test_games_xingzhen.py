"""Xingzhen import contract: source filtering, UTC timestamps, manifest → index entry."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from games_xingzhen import _iso, result_from_sgf, select_games


PLAYER = '68917272'


def entry(game_id, *, black=PLAYER, white='61825172', provider='xingzhen', result='W+R'):
    return {'file': f'{game_id}.sgf', 'meta': {
        'provider': provider, 'gameId': str(game_id), 'blackId': str(black), 'whiteId': str(white),
        'result': result}}


class Selection(unittest.TestCase):
    def test_keeps_the_players_newest_games_in_manifest_order(self):
        rows = [entry(93826513), entry(90394916, black='61238515', white=PLAYER), entry(54922744)]
        self.assertEqual([e['meta']['gameId'] for e in select_games(rows, PLAYER, 10)],
                         ['93826513', '90394916', '54922744'])

    def test_skips_games_that_do_not_include_the_player(self):
        rows = [entry(1, black='61238515', white='61825172'), entry(2)]
        self.assertEqual([e['meta']['gameId'] for e in select_games(rows, PLAYER, 10)], ['2'])

    def test_skips_other_providers_and_placeholder_ids(self):
        rows = [entry(1, provider='fox'), entry('0'), entry(9001)]
        self.assertEqual([e['meta']['gameId'] for e in select_games(rows, PLAYER, 10)], ['9001'])

    def test_keeps_games_against_the_engine(self):
        rows = [entry(81473680, black=PLAYER, white='66661100', result='B+R')]
        rows[0]['meta']['engine'] = 'true'
        self.assertEqual([e['meta']['gameId'] for e in select_games(rows, PLAYER, 10)], ['81473680'])

    def test_caps_at_limit(self):
        rows = [entry(i) for i in range(30, 24, -1)]
        self.assertEqual([e['meta']['gameId'] for e in select_games(rows, PLAYER, 3)],
                         ['30', '29', '28'])


class Timestamps(unittest.TestCase):
    def test_xingzhen_local_time_is_utc_plus_eight(self):
        self.assertEqual(_iso('2026-12-04 18:21:04'), '2026-12-04T10:21:04Z')

    def test_missing_time(self):
        self.assertEqual(_iso(None), '1970-01-01T00:00:00Z')


class Result(unittest.TestCase):
    def test_reads_sgf_result(self):
        self.assertEqual(result_from_sgf(b'(;GM[1]RE[B+R]KM[7.5])'), 'B+R')
        self.assertIsNone(result_from_sgf(b'(;GM[1])'))
