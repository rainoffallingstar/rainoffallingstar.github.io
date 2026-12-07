"""Fox import contract: rank filter, UTC timestamps, manifest → index entry."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from games_fox import _iso, fox_rank, result_from_sgf, select_games, trim_broken_sgf


PLAYER = 27747677


def entry(game_id, *, black=PLAYER, white=1100773, black_dan=19, white_dan=19):
    return {'file': f'{game_id}.sgf', 'meta': {
        'gameId': str(game_id), 'blackId': str(black), 'whiteId': str(white),
        'blackDan': str(black_dan), 'whiteDan': str(white_dan)}}


class Rank(unittest.TestCase):
    def test_dan_offset(self):
        self.assertEqual(fox_rank(18), 1)
        self.assertEqual(fox_rank(19), 2)
        self.assertEqual(fox_rank(21), 4)


class Selection(unittest.TestCase):
    def test_keeps_own_latest_games_above_min_rank(self):
        rows = [entry(1, black_dan=18), entry(2, white=PLAYER, white_dan=19),
                entry(3, black_dan=17), entry(4, white_dan=18)]
        self.assertEqual([e['meta']['gameId'] for e in select_games(rows, PLAYER, 1, 10)],
                         ['1', '2', '4'])

    def test_uses_the_players_own_rank_not_the_opponent(self):
        rows = [entry(1, black_dan=18, white_dan=21),
                entry(2, black=26180238, white=PLAYER, white_dan=17, black_dan=20)]
        self.assertEqual([e['meta']['gameId'] for e in select_games(rows, PLAYER, 2, 10)], [])

    def test_skips_games_without_the_player_and_caps_at_limit(self):
        rows = [entry(9, black=1, white=2)] + [entry(i) for i in range(30, 24, -1)]
        self.assertEqual([e['meta']['gameId'] for e in select_games(rows, PLAYER, 1, 3)],
                         ['30', '29', '28'])

    def test_skips_placeholder_ids(self):
        rows = [entry('[BANK_CARD]'), entry('1796564035030022782')]
        self.assertEqual([e['meta']['gameId'] for e in select_games(rows, PLAYER, 1, 10)],
                         ['1796564035030022782'])


class Timestamps(unittest.TestCase):
    def test_fox_local_time_is_utc_plus_eight(self):
        self.assertEqual(_iso('2026-12-06 22:04:08'), '2026-12-06T14:04:08Z')

    def test_missing_time(self):
        self.assertEqual(_iso(None), '1970-01-01T00:00:00Z')


class Result(unittest.TestCase):
    def test_reads_sgf_result(self):
        self.assertEqual(result_from_sgf(b'(;GM[1]RE[B+R]KM[7.5])'), 'B+R')
        self.assertIsNone(result_from_sgf(b'(;GM[1])'))


class BrokenSequence(unittest.TestCase):
    def test_trims_before_a_repeated_colour(self):
        raw = b'(;GM[1]SZ[19];B[pd];W[dp];B[pp];W[dd];W[dc];B[cc])'
        self.assertEqual(trim_broken_sgf(raw), b'(;GM[1]SZ[19];B[pd];W[dp];B[pp];W[dd])')

    def test_keeps_a_clean_record_byte_for_byte(self):
        raw = b'(;GM[1]SZ[19];B[pd];W[dp];B[pp];W[dd])'
        self.assertIs(trim_broken_sgf(raw), raw)
