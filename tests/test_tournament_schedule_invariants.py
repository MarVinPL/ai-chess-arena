"""Deterministic invariant tests for tournament schedules, knockout brackets, and AI PGN round-trip (Issue #836).

No production scheduling, bracket, or PGN logic is mocked: round-robin pairings
and knockout brackets run against isolated temporary SQLite databases, and PGN
round-trips are verified directly with ``chess.pgn.read_game``.
"""
import io
import json
import math
import random
import sqlite3
import tempfile
import unittest
from collections import Counter
from pathlib import Path

import chess
import chess.pgn

import league
import tournament_statistics
import web_panel_read_api
from admission_fixture import pin_fixture_models
from elimination_chess import EliminationBoard


def _register_and_pin_models(count, *, prefix='Model', format_name='PURE_AI', start_idx=1):
    """Register ``count`` deterministic models with valid manifests and pin them."""
    ids = []
    for offset in range(count):
        idx = start_idx + offset
        name = f'{prefix}-{idx:02d}'
        slug = name.lower()
        res = league.register_model(
            name,
            source=f'https://example.test/{slug}.gguf',
            license='Apache-2.0',
            format=format_name,
            license_verified=True,
            metadata={
                'filename': f'{slug}.gguf',
                'sha256': format(idx, '064x'),
                'size_bytes': 1024 + idx,
            },
        )
        ids.append(int(res['id']))
    pin_fixture_models()
    return ids


def _ensure_games_table(conn):
    conn.execute(
        'CREATE TABLE IF NOT EXISTS games('
        'id INTEGER PRIMARY KEY, tournament_id INTEGER, pairing_id INTEGER, '
        'white_model TEXT, black_model TEXT, result TEXT, '
        'started_at TEXT, ended_at TEXT, move_count INTEGER, '
        'adjudication_status TEXT, adjudication_json TEXT, '
        'inference_metadata_json TEXT, pgn TEXT, '
        'illegal_attempts INTEGER, avg_move_seconds REAL, '
        'failure_reason TEXT, failure_fen TEXT, failure_color TEXT, '
        'failure_side_to_move TEXT, failure_model_id INTEGER)'
    )


def _complete_league_games(conn, tournament_id, result_fn):
    """Complete all league pairings for ``tournament_id`` using ``result_fn(w_id, b_id, leg)``."""
    names = {
        int(r['id']): r['name']
        for r in conn.execute('SELECT id, name FROM league_models').fetchall()
    }
    pairings = conn.execute(
        "SELECT id, white_model_id, black_model_id, leg FROM tournament_pairings "
        "WHERE tournament_id=? AND stage='league' ORDER BY id",
        (tournament_id,),
    ).fetchall()
    for p in pairings:
        w, b, leg = int(p['white_model_id']), int(p['black_model_id']), int(p['leg'])
        result = result_fn(w, b, leg)
        cur = conn.execute(
            'INSERT INTO games(tournament_id, pairing_id, white_model, black_model, result, '
            "started_at, ended_at, move_count, adjudication_status) "
            "VALUES(?,?,?,?,?,'2026-12-20T10:00:00Z','2026-12-20T10:01:00Z',10,'not_applicable')",
            (tournament_id, int(p['id']), names[w], names[b], result),
        )
        conn.execute(
            "UPDATE tournament_pairings SET status='completed', game_id=? WHERE id=?",
            (cur.lastrowid, int(p['id'])),
        )


def _assert_double_round_robin_invariants(tc, conn, tournament_id, expected_entrants):
    """Verify full double round-robin schedule invariants for ``expected_entrants``."""
    entrants = sorted(int(x) for x in expected_entrants)
    n = len(entrants)
    entrant_set = set(entrants)

    stored_entrants = sorted(
        int(r[0])
        for r in conn.execute(
            'SELECT model_id FROM tournament_entries WHERE tournament_id=?',
            (tournament_id,),
        ).fetchall()
    )
    tc.assertEqual(stored_entrants, entrants)

    rows = conn.execute(
        "SELECT id, white_model_id, black_model_id, leg, status, stage "
        "FROM tournament_pairings WHERE tournament_id=? AND stage='league' ORDER BY id",
        (tournament_id,),
    ).fetchall()

    # Exact total number of league games: N * (N - 1)
    tc.assertEqual(len(rows), n * (n - 1))

    ordered_pairs = []
    unordered_legs = {}
    white_counts = Counter()
    black_counts = Counter()

    for row in rows:
        w, b, leg = int(row['white_model_id']), int(row['black_model_id']), int(row['leg'])
        tc.assertIn(w, entrant_set)
        tc.assertIn(b, entrant_set)
        # No self-play
        tc.assertNotEqual(w, b)
        tc.assertIn(leg, (1, 2))
        ordered_pairs.append((w, b))
        white_counts[w] += 1
        black_counts[b] += 1
        pair_key = (min(w, b), max(w, b))
        unordered_legs.setdefault(pair_key, []).append((leg, w, b))

    # Every ordered pair (w, b) with w != b occurs exactly once
    expected_ordered = {(a, b) for a in entrants for b in entrants if a != b}
    tc.assertEqual(len(ordered_pairs), len(set(ordered_pairs)))
    tc.assertEqual(set(ordered_pairs), expected_ordered)

    # Every unordered pair {a, b} meets exactly twice (leg 1 and leg 2) with reversed colors
    tc.assertEqual(len(unordered_legs), n * (n - 1) // 2)
    for (a, b), meetings in unordered_legs.items():
        tc.assertEqual(len(meetings), 2, f'Pair {(a, b)} must meet twice')
        legs = {m[0] for m in meetings}
        tc.assertEqual(legs, {1, 2}, f'Pair {(a, b)} must have legs 1 and 2')
        colors = {(m[1], m[2]) for m in meetings}
        tc.assertEqual(colors, {(a, b), (b, a)}, f'Pair {(a, b)} must swap colors between legs')

    # Exact color balance for both even and odd N: each player has N-1 White and N-1 Black
    for pid in entrants:
        tc.assertEqual(white_counts[pid], n - 1, f'Player {pid} white count mismatch for N={n}')
        tc.assertEqual(black_counts[pid], n - 1, f'Player {pid} black count mismatch for N={n}')


class RoundRobinScheduleInvariantTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.old_db = league.DB
        self.addCleanup(setattr, league, 'DB', self.old_db)

    def _fresh_db(self, label):
        league.DB = Path(self.tmp.name) / f'{label}.sqlite3'
        league.init()
        with league.connect() as c:
            _ensure_games_table(c)

    def test_double_round_robin_invariants_for_n_2_to_9(self):
        for n in range(2, 10):
            with self.subTest(n=n):
                self._fresh_db(f'rr-n{n}')
                entrant_ids = _register_and_pin_models(n)
                summary = league.create_round_robin(f'Cup N={n}', qualification_percent=80)
                expected_qualifiers = min(n, max(2, math.ceil(n * 80 / 100)))
                self.assertEqual(summary['players'], n)
                self.assertEqual(summary['games_planned'], n * (n - 1))
                self.assertEqual(summary['expected_qualifiers'], expected_qualifiers)
                self.assertEqual(summary['draft_games_planned'], expected_qualifiers - 1)
                self.assertEqual(summary['total_games_planned'], n * (n - 1) + expected_qualifiers - 1)
                self.assertEqual(summary['games_planned'] % 2, 0)
                with league.connect() as c:
                    _assert_double_round_robin_invariants(self, c, summary['id'], entrant_ids)

    def test_round_robin_schedule_is_deterministic_across_fresh_runs(self):
        for n in (2, 3, 5, 8, 9):
            with self.subTest(n=n):
                schedules = []
                for run in range(2):
                    self._fresh_db(f'det-n{n}-r{run}')
                    _register_and_pin_models(n)
                    t = league.create_round_robin(f'Det N={n}')
                    with league.connect() as c:
                        rows = [
                            (int(r['white_model_id']), int(r['black_model_id']), r['stage'], r['status'])
                            for r in league.pending_league_pairings(c, t['id']).fetchall()
                        ]
                        legs = [
                            (int(r['white_model_id']), int(r['black_model_id']), int(r['leg']))
                            for r in c.execute(
                                "SELECT white_model_id, black_model_id, leg FROM tournament_pairings "
                                "WHERE tournament_id=? AND stage='league' ORDER BY id",
                                (t['id'],),
                            ).fetchall()
                        ]
                    schedules.append((rows, legs))
                self.assertEqual(schedules[0], schedules[1])

    def test_qualification_percent_bounds_for_n_2_to_9(self):
        for n in range(2, 10):
            self._fresh_db(f'qpct-n{n}')
            _register_and_pin_models(n)
            for pct in (75, 80, 85, 90):
                with self.subTest(n=n, pct=pct):
                    summary = league.create_round_robin(f'Q {n}-{pct}', qualification_percent=pct)
                    expected = min(n, max(2, math.ceil(n * pct / 100)))
                    self.assertGreaterEqual(summary['expected_qualifiers'], 2)
                    self.assertLessEqual(summary['expected_qualifiers'], n)
                    self.assertEqual(summary['expected_qualifiers'], expected)
                    self.assertEqual(summary['draft_games_planned'], expected - 1)

    def test_prestart_roster_extension_preserves_round_robin_invariants(self):
        for initial_n, add_n in ((2, 1), (3, 2), (4, 5)):
            with self.subTest(initial_n=initial_n, add_n=add_n):
                self._fresh_db(f'prestart-{initial_n}-{add_n}')
                initial_ids = _register_and_pin_models(initial_n, prefix='Init', start_idx=1)
                t = league.create_round_robin('Prestart Test')
                extra_ids = _register_and_pin_models(add_n, prefix='Extra', start_idx=initial_n + 1)
                added = league.add_prestart_tournament_entries(t['id'], extra_ids)
                self.assertEqual(added['total_entrants'], initial_n + add_n)
                with league.connect() as c:
                    _assert_double_round_robin_invariants(self, c, t['id'], initial_ids + extra_ids)

    def test_late_admission_elimination_and_merge_preserve_round_robin_invariants(self):
        self._fresh_db('late-admission')
        base_ids = _register_and_pin_models(3, prefix='Base', start_idx=1)
        parent = league.create_round_robin('Parent Cup')
        league.initialize_late_admission_quota(parent['id'])
        cand_ids = _register_and_pin_models(3, prefix='Cand', start_idx=10)
        with league.connect() as c:
            c.execute("UPDATE tournaments SET status='stopped' WHERE id=?", (parent['id'],))
        batch = league.create_late_admission_batch(parent['id'], cand_ids)
        child_id = batch['qualification_tournament_id']
        with league.connect() as c:
            _assert_double_round_robin_invariants(self, c, child_id, cand_ids)
            # First two candidates win; third candidate draws/loses with zero wins
            _complete_league_games(
                c,
                child_id,
                lambda w, b, leg: '1-0' if w == cand_ids[0] else ('0-1' if b == cand_ids[0] else ('1-0' if w == cand_ids[1] else '0-1')),
            )
            c.execute("UPDATE tournaments SET status='completed' WHERE id=?", (child_id,))
        finalized = league.finalize_late_admission_batch(child_id)
        self.assertEqual(finalized['qualified_model_ids'], sorted(cand_ids[:2]))
        with league.connect() as c:
            _assert_double_round_robin_invariants(self, c, parent['id'], base_ids + cand_ids[:2])


class KnockoutBracketInvariantTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.old_db = league.DB
        self.addCleanup(setattr, league, 'DB', self.old_db)

    def _create_seeded_bracket_db(self, label, n_qualifiers):
        league.DB = Path(self.tmp.name) / f'{label}.sqlite3'
        league.init()
        with league.connect() as c:
            _ensure_games_table(c)
            for i in range(1, n_qualifiers + 1):
                c.execute(
                    "INSERT INTO league_models(id, name, format, created_at) VALUES(?, ?, 'PURE_AI', 'now')",
                    (i, f'Seed-{i:02d}'),
                )
            tid = c.execute(
                "INSERT INTO tournaments(name, format, created_at, rules_version, qualification_percent) "
                "VALUES(?, 'PURE_AI', 'now', '2', 80)",
                (f'Bracket-{n_qualifiers}',),
            ).lastrowid
            for i in range(1, n_qualifiers + 1):
                c.execute('INSERT INTO tournament_entries(tournament_id, model_id) VALUES(?, ?)', (tid, i))
                c.execute(
                    'INSERT INTO tournament_seeds(tournament_id, model_id, seed) VALUES(?, ?, ?)',
                    (tid, i, i),
                )
        return tid

    def _run_bracket_and_check_invariants(self, tid, n_qualifiers, outcome_fn):
        """Drive knockout bracket to completion while checking every structural invariant."""
        next_pow2 = 1
        while next_pow2 < n_qualifiers:
            next_pow2 *= 2
        is_pow2 = (n_qualifiers == next_pow2)
        expected_playin_players = 0 if is_pow2 else (2 * n_qualifiers - next_pow2)
        expected_byes = n_qualifiers - expected_playin_players

        eliminated = set()
        played_matches = []
        match = league.next_draft_match(tid)
        self.assertIsNotNone(match, f'Expected initial draft match for n={n_qualifiers}')

        while match is not None:
            # Before the final match is recorded, champion must not be prematurely declared.
            self.assertIsNone(league.draft_champion(tid))
            w = int(match['white_model_id'])
            b = int(match['black_model_id'])
            self.assertNotEqual(w, b, 'Knockout self-play detected')
            self.assertNotIn(w, eliminated, f'Eliminated player {w} reappeared')
            self.assertNotIn(b, eliminated, f'Eliminated player {b} reappeared')

            result = outcome_fn(match)
            winner = int(league.record_draft_result(match['id'], result))
            loser = b if winner == w else w
            self.assertIn(winner, (w, b))
            if result == '1-0':
                self.assertEqual(winner, w)
            elif result == '0-1':
                self.assertEqual(winner, b)
            else:
                # Draw advances higher seed (lower seed number == lower model_id here)
                self.assertEqual(winner, min(w, b))
            eliminated.add(loser)
            played_matches.append((int(match['round_no']), int(match['match_no']), w, b, winner))

            # If only a play-in match (round_no == 0) has completed, champion must still be None
            if int(match['round_no']) == 0:
                self.assertIsNone(
                    league.draft_champion(tid),
                    f'Play-in round_no=0 must never declare a champion (n={n_qualifiers})',
                )

            match = league.next_draft_match(tid)

        # Total matches in single-elimination bracket with n qualifiers == n - 1
        self.assertEqual(len(played_matches), n_qualifiers - 1)
        self.assertEqual(len(eliminated), n_qualifiers - 1)

        survivors = set(range(1, n_qualifiers + 1)) - eliminated
        self.assertEqual(len(survivors), 1)
        expected_champ = next(iter(survivors))
        champion = league.draft_champion(tid)
        self.assertEqual(champion, expected_champ)

        # Inspect persisted rounds
        with league.connect() as c:
            rows = c.execute(
                "SELECT round_no, match_no, white_model_id, black_model_id, winner_model_id, status "
                "FROM tournament_pairings WHERE tournament_id=? AND stage='draft' "
                "ORDER BY round_no, match_no",
                (tid,),
            ).fetchall()
            roster_counts = league.tournament_roster_counts(c, tid)

        self.assertEqual(roster_counts, {'eliminated': n_qualifiers - 1, 'remaining': 1, 'total': n_qualifiers})

        by_round = {}
        for r in rows:
            self.assertEqual(r['status'], 'completed')
            by_round.setdefault(int(r['round_no']), []).append(r)

        round_numbers = sorted(by_round)
        if is_pow2:
            # Power-of-two qualifiers start directly at round_no = 1 (no play-in round_no = 0)
            self.assertNotIn(0, by_round, f'Unexpected play-in round for power-of-two n={n_qualifiers}')
            self.assertEqual(round_numbers[0], 1)
            expected_order = league._seed_order(n_qualifiers)
            expected_r1_pairs = [
                (expected_order[i], expected_order[i + 1])
                for i in range(0, n_qualifiers, 2)
            ]
            actual_r1_pairs = [
                (int(r['white_model_id']), int(r['black_model_id']))
                for r in by_round[1]
            ]
            self.assertEqual(actual_r1_pairs, expected_r1_pairs)
        else:
            # Non-power-of-two qualifiers use play-in round_no = 0 for bottom seeds and byes for top seeds
            self.assertEqual(round_numbers[0], 0)
            self.assertIn(1, by_round)
            r0_matches = by_round[0]
            self.assertEqual(len(r0_matches), expected_playin_players // 2)
            r0_players = {
                p for m in r0_matches for p in (int(m['white_model_id']), int(m['black_model_id']))
            }
            bye_players = set(range(1, expected_byes + 1))
            self.assertEqual(r0_players, set(range(expected_byes + 1, n_qualifiers + 1)))
            self.assertTrue(r0_players.isdisjoint(bye_players))
            # Top-vs-bottom seeding within play-in round
            lower = list(range(expected_byes + 1, n_qualifiers + 1))
            expected_r0 = [(lower[i], lower[-1 - i]) for i in range(len(lower) // 2)]
            self.assertEqual(
                [(int(m['white_model_id']), int(m['black_model_id'])) for m in r0_matches],
                expected_r0,
            )
            r0_winners = {int(m['winner_model_id']) for m in r0_matches}
            r1_players = {
                p for m in by_round[1] for p in (int(m['white_model_id']), int(m['black_model_id']))
            }
            self.assertEqual(r1_players, bye_players | r0_winners)
            self.assertEqual(len(r1_players), next_pow2 // 2)

        # Every round: no duplicate players, consecutive round numbers, exact winner propagation
        self.assertEqual(round_numbers, list(range(round_numbers[0], round_numbers[-1] + 1)))
        for idx, rno in enumerate(round_numbers):
            matches = by_round[rno]
            self.assertEqual([int(m['match_no']) for m in matches], list(range(1, len(matches) + 1)))
            players_in_round = [
                p for m in matches for p in (int(m['white_model_id']), int(m['black_model_id']))
            ]
            self.assertEqual(
                len(players_in_round),
                len(set(players_in_round)),
                f'Duplicate player in round {rno} for n={n_qualifiers}',
            )
            if rno >= 1:
                # Main bracket match counts halve each round until final = 1
                if idx + 1 < len(round_numbers):
                    next_matches = by_round[round_numbers[idx + 1]]
                    self.assertEqual(len(matches), 2 * len(next_matches))
                    prev_winners = [int(m['winner_model_id']) for m in matches]
                    expected_next_pairs = [
                        (prev_winners[i], prev_winners[i + 1])
                        for i in range(0, len(prev_winners), 2)
                    ]
                    actual_next_pairs = [
                        (int(m['white_model_id']), int(m['black_model_id']))
                        for m in next_matches
                    ]
                    self.assertEqual(actual_next_pairs, expected_next_pairs)
                else:
                    self.assertEqual(len(matches), 1)
                    self.assertEqual(int(matches[0]['winner_model_id']), champion)

        return played_matches, champion

    def test_seed_order_invariants_for_powers_of_two(self):
        for size in (2, 4, 8, 16):
            with self.subTest(size=size):
                order = league._seed_order(size)
                self.assertEqual(len(order), size)
                self.assertEqual(sorted(order), list(range(1, size + 1)))
                for i in range(0, size, 2):
                    self.assertEqual(order[i] + order[i + 1], size + 1)
                # Top two seeds are in opposite halves and can only meet in the final
                half = size // 2
                self.assertIn(1, order[:half])
                self.assertIn(2, order[half:])
                if size >= 4:
                    quarter = size // 4
                    quarters = [set(order[q * quarter:(q + 1) * quarter]) for q in range(4)]
                    for top_seed in (1, 2, 3, 4):
                        self.assertEqual(sum(top_seed in q for q in quarters), 1)
                    # Higher-seed-always-wins simulation reaches final (1, 2)
                    cur = list(order)
                    while len(cur) > 2:
                        cur = [min(cur[i], cur[i + 1]) for i in range(0, len(cur), 2)]
                    self.assertEqual(cur, [1, 2])

    def test_knockout_bracket_invariants_for_qualifiers_2_to_10(self):
        policies = {
            'white_wins': lambda _m: '1-0',
            'black_wins': lambda _m: '0-1',
            'draws': lambda _m: '1/2-1/2',
        }
        for n in range(2, 11):
            for name, fn in policies.items():
                with self.subTest(n=n, policy=name):
                    tid = self._create_seeded_bracket_db(f'ko-n{n}-{name}', n)
                    _, champion = self._run_bracket_and_check_invariants(tid, n, fn)
                    if name == 'draws':
                        # Higher seed always wins drawn games -> seed 1 must win
                        self.assertEqual(champion, 1)
            for seed in (0, 7):
                with self.subTest(n=n, rng_seed=seed):
                    rng = random.Random(1000 * n + seed)
                    tid = self._create_seeded_bracket_db(f'ko-n{n}-rng{seed}', n)
                    self._run_bracket_and_check_invariants(
                        tid, n, lambda _m, r=rng: r.choice(('1-0', '0-1', '1/2-1/2'))
                    )

    def test_knockout_end_to_end_from_round_robin_is_deterministic(self):
        for n in (2, 3, 4, 5, 6, 7, 8, 9):
            with self.subTest(n=n):
                runs = []
                for run in range(2):
                    league.DB = Path(self.tmp.name) / f'e2e-n{n}-r{run}.sqlite3'
                    league.init()
                    with league.connect() as c:
                        _ensure_games_table(c)
                    _register_and_pin_models(n)
                    t = league.create_round_robin(f'Full N={n}', qualification_percent=80)
                    tid = t['id']
                    # Before league completion, next_draft_match must not create seeds or matches
                    self.assertIsNone(league.next_draft_match(tid))
                    with league.connect() as c:
                        self.assertEqual(
                            c.execute('SELECT COUNT(*) FROM tournament_seeds WHERE tournament_id=?', (tid,)).fetchone()[0],
                            0,
                        )
                        # Higher model_id loses to lower model_id -> strict total order 1 > 2 > ... > n
                        _complete_league_games(c, tid, lambda w, b, leg: '1-0' if w < b else '0-1')
                    rng = random.Random(500 + n)
                    played = []
                    m = league.next_draft_match(tid)
                    while m is not None:
                        res = rng.choice(('1-0', '0-1', '1/2-1/2'))
                        winner = league.record_draft_result(m['id'], res)
                        played.append((int(m['round_no']), int(m['match_no']), int(m['white_model_id']), int(m['black_model_id']), int(winner)))
                        m = league.next_draft_match(tid)
                    with league.connect() as c:
                        seeds = [
                            (int(r['seed']), int(r['model_id']))
                            for r in c.execute(
                                'SELECT seed, model_id FROM tournament_seeds WHERE tournament_id=? ORDER BY seed',
                                (tid,),
                            ).fetchall()
                        ]
                    champ = league.draft_champion(tid)
                    self.assertEqual(len(played), len(seeds) - 1)
                    self.assertIsNotNone(champ)
                    runs.append((seeds, played, champ))
                self.assertEqual(runs[0], runs[1])


    def test_power_of_two_qualifiers_start_at_round_one_and_n2_completes(self):
        # Regression for #836: when n is a power of 2 (n == size), next_draft_match
        # previously computed playin = 2*n - size = n instead of 0, placing all
        # matches into round_no=0 and crashing with KeyError: 2 for n=2.
        for n in (2, 4, 8):
            with self.subTest(n=n):
                tid = self._create_seeded_bracket_db(f'pow2-n{n}', n)
                first = league.next_draft_match(tid)
                self.assertEqual(int(first['round_no']), 1)
                played, champ = self._run_bracket_and_check_invariants(tid, n, lambda _m: '1-0')
                self.assertEqual(len(played), n - 1)
                self.assertEqual(champ, 1)

    def test_single_playin_match_winner_is_not_reported_as_champion(self):
        # Regression for #836: for n in {3, 5, 9} round_no=0 has 1 play-in match;
        # completing it before round_no=1 is created must not declare a champion.
        for n in (3, 5, 9):
            with self.subTest(n=n):
                tid = self._create_seeded_bracket_db(f'playin-champ-n{n}', n)
                playin = league.next_draft_match(tid)
                self.assertEqual(int(playin['round_no']), 0)
                league.record_draft_result(playin['id'], '1-0')
                self.assertIsNone(league.draft_champion(tid))


def _simulate_standard_game(seed, max_plies=60):
    rng = random.Random(seed)
    board = chess.Board()
    ucis = []
    for _ in range(max_plies):
        legal = sorted(board.legal_moves, key=chess.Move.uci)
        if not legal or board.is_game_over():
            break
        move = rng.choice(legal)
        board.push(move)
        ucis.append(move.uci())
    return board, ucis


def _make_pgn_from_board(board, *, event='Local AI Chess Arena', white='Alpha', black='Beta', result=None):
    game = chess.pgn.Game.from_board(board)
    game.headers['Event'] = event
    game.headers['White'] = white
    game.headers['Black'] = black
    game.headers['Result'] = result if result is not None else board.result()
    return str(game)


def _make_move_metadata(ucis, *, white_name='Alpha', black_name='Beta', white_worker='gpu-w1', black_worker='cpu-b1', seed=0):
    rng = random.Random(seed)
    meta = []
    for ply, uci in enumerate(ucis, 1):
        is_white = (ply % 2 == 1)
        retries = 1 if (ply % 5 == 0) else 0
        observations = [
            {'attempt': a, 'valid_move': False, 'completion_tokens': 5}
            for a in range(1, retries + 1)
        ] + [{'attempt': retries + 1, 'valid_move': True, 'completion_tokens': 4}]
        entry = {
            'ply': ply,
            'uci': uci,
            'color': 'white' if is_white else 'black',
            'model': white_name if is_white else black_name,
            'seconds': round(0.15 + rng.random() * 2.5, 2),
            'worker_id': white_worker if is_white else black_worker,
            'runtime': 'llama.cpp' if is_white else 'llamafile',
            'budget_observations': observations,
        }
        if ply % 11 == 0:
            entry['arbiter_intervention'] = True
        meta.append(entry)
    return meta


class _FakeReadHandler:
    def __init__(self):
        self.status = None
        self.headers = {}
        self.body = b''
        self.json_payload = None
        self.wfile = self

    def send_json(self, payload, status=200):
        self.status = status
        self.json_payload = payload

    def send_response(self, status):
        self.status = status

    def send_header(self, key, value):
        self.headers[key] = value

    def end_headers(self):
        pass

    def write(self, data):
        self.body += data

    def send_error(self, code, msg=''):
        self.status = code



def _node_comment(node) -> str:
    """Return joined move comment text across python-chess 1.x (.comment) and 2.x (.comments)."""
    if hasattr(node, "comments"):
        raw = getattr(node, "comments")
        if isinstance(raw, str):
            return raw
        return " ".join(str(part) for part in raw if part)
    return str(getattr(node, "comment", "") or "")


class AiPgnRoundTripInvariantTests(unittest.TestCase):
    def _assert_round_trip(self, enriched_pgn, expected_ucis, *, expected_white=None, expected_black=None,
                           expected_result=None, expected_final_fen=None, expect_elimination=False):
        parsed = chess.pgn.read_game(io.StringIO(enriched_pgn))
        self.assertIsNotNone(parsed, f'Failed to parse PGN:\n{enriched_pgn}')
        self.assertEqual(parsed.errors, [], f'PGN parser reported errors: {parsed.errors}\n{enriched_pgn}')
        actual_ucis = [m.uci() for m in parsed.mainline_moves()]
        self.assertEqual(actual_ucis, expected_ucis)
        if expect_elimination:
            self.assertIsInstance(parsed.board(), EliminationBoard)
            self.assertEqual(parsed.headers.get('Variant'), 'Elimination Chess')
        if expected_final_fen is not None:
            self.assertEqual(parsed.end().board().fen(), expected_final_fen)
        if expected_white is not None:
            self.assertEqual(parsed.headers.get('White'), expected_white)
        if expected_black is not None:
            self.assertEqual(parsed.headers.get('Black'), expected_black)
        if expected_result is not None:
            self.assertEqual(parsed.headers.get('Result'), expected_result)
        return parsed

    def test_seeded_standard_games_ai_pgn_round_trip(self):
        for seed in range(12):
            with self.subTest(seed=seed):
                board, ucis = _simulate_standard_game(seed, max_plies=56)
                result = board.result()
                raw_pgn = _make_pgn_from_board(board, white='Qwen-7B', black='Llama-8B', result=result)
                move_meta = _make_move_metadata(ucis, white_name='Qwen-7B', black_name='Llama-8B', seed=seed)
                row = {
                    'id': 100 + seed,
                    'tournament_id': 7,
                    'started_at': '2026-12-20T12:34:56Z',
                    'white_model': 'Qwen-7B',
                    'black_model': 'Llama-8B',
                    'result': result,
                    'avg_move_seconds': 1.25,
                    'illegal_attempts': sum(1 for m in move_meta if len(m['budget_observations']) > 1),
                    'adjudication_status': 'not_applicable',
                    'inference_metadata_json': json.dumps(move_meta),
                }
                enriched = tournament_statistics.enrich_pgn_with_metadata(raw_pgn, row)
                parsed = self._assert_round_trip(
                    enriched,
                    ucis,
                    expected_white='Qwen-7B',
                    expected_black='Llama-8B',
                    expected_result=result,
                    expected_final_fen=board.fen(),
                )
                self.assertEqual(parsed.headers['GameId'], str(100 + seed))
                self.assertEqual(parsed.headers['TournamentId'], '7')
                self.assertEqual(parsed.headers['WhiteModel'], 'Qwen-7B')
                self.assertEqual(parsed.headers['BlackModel'], 'Llama-8B')
                self.assertEqual(parsed.headers['UTCDate'], '2026.12.20')
                self.assertEqual(parsed.headers['UTCTime'], '12:34:56')

                nodes = list(parsed.mainline())
                self.assertEqual(len(nodes), len(ucis))
                for node, meta in zip(nodes, move_meta):
                    self.assertIn(f"{meta['seconds']:.2f}s", _node_comment(node))
                    self.assertIn(f"worker={meta['worker_id']}", _node_comment(node))
                    if meta.get('arbiter_intervention'):
                        self.assertIn('arbiter=1', _node_comment(node))

    def test_curated_chess_features_castling_en_passant_promotion_and_checkmate(self):
        cases = [
            (
                'castling_and_en_passant',
                chess.STARTING_FEN,
                ['e2e4', 'c7c5', 'e4e5', 'd7d5', 'e5d6', 'e7e6', 'g1f3', 'b8c6', 'f1b5', 'c8d7', 'e1g1', 'd8c7', 'b1c3', 'e8c8'],
                '*',
            ),
            (
                'fools_mate',
                chess.STARTING_FEN,
                ['f2f3', 'e7e5', 'g2g4', 'd8h4'],
                '0-1',
            ),
            (
                'underpromotion_and_queen_promotion',
                '7k/P6P/8/8/8/8/8/4K3 w - - 0 1',
                ['a7a8n', 'h8g7', 'h7h8q'],
                '*',
            ),
            (
                'black_to_move_fen',
                'rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1',
                ['e7e5', 'g1f3', 'b8c6'],
                '*',
            ),
        ]
        for name, start_fen, ucis, result in cases:
            with self.subTest(case=name):
                board = chess.Board(start_fen)
                for uci in ucis:
                    board.push_uci(uci)
                raw_pgn = _make_pgn_from_board(board, white='Model-W', black='Model-B', result=result)
                move_meta = _make_move_metadata(ucis, white_name='Model-W', black_name='Model-B', seed=len(ucis))
                enriched = tournament_statistics.enrich_pgn_with_metadata(
                    raw_pgn,
                    {
                        'id': 50,
                        'white_model': 'Model-W',
                        'black_model': 'Model-B',
                        'result': result,
                        'inference_metadata_json': json.dumps(move_meta),
                    },
                )
                self._assert_round_trip(
                    enriched,
                    ucis,
                    expected_white='Model-W',
                    expected_black='Model-B',
                    expected_result=result,
                    expected_final_fen=board.fen(),
                )

    def test_elimination_chess_king_capture_ai_pgn_round_trip(self):
        # Curated pawn promotion king capture
        eb = EliminationBoard('3k4/4P3/8/8/8/8/8/4K3 w - - 0 1')
        eb.push_uci('e7d8q')
        raw_pgn = _make_pgn_from_board(eb, white='Elim-W', black='Elim-B', result='1-0')
        enriched = tournament_statistics.enrich_pgn_with_metadata(
            raw_pgn,
            {
                'id': 77,
                'white_model': 'Elim-W',
                'black_model': 'Elim-B',
                'result': '1-0',
                'adjudication_status': 'adjudicated',
                'inference_metadata_json': json.dumps([
                    {'ply': 1, 'color': 'white', 'seconds': 0.42, 'worker_id': 'android-arm64', 'runtime': 'llama.cpp'},
                ]),
            },
        )
        parsed = self._assert_round_trip(
            enriched,
            ['e7d8q'],
            expected_white='Elim-W',
            expected_black='Elim-B',
            expected_result='1-0',
            expected_final_fen=eb.fen(),
            expect_elimination=True,
        )
        self.assertEqual(parsed.headers['AdjudicationStatus'], 'adjudicated')

        # Seeded Elimination Chess game played from starting position
        rng = random.Random(3)
        board = EliminationBoard()
        ucis = []
        for _ in range(40):
            legal = sorted(board.legal_moves, key=chess.Move.uci)
            if not legal or board.outcome(claim_draw=False) is not None:
                break
            mv = rng.choice(legal)
            board.push(mv)
            ucis.append(mv.uci())
        res = board.result()
        raw_seeded = _make_pgn_from_board(board, white='Elim-A', black='Elim-B', result=res)
        en_seeded = tournament_statistics.enrich_pgn_with_metadata(
            raw_seeded,
            {
                'id': 78,
                'white_model': 'Elim-A',
                'black_model': 'Elim-B',
                'result': res,
                'inference_metadata_json': json.dumps(_make_move_metadata(ucis, white_name='Elim-A', black_name='Elim-B', seed=3)),
            },
        )
        self._assert_round_trip(
            en_seeded,
            ucis,
            expected_white='Elim-A',
            expected_black='Elim-B',
            expected_result=res,
            expected_final_fen=board.fen(),
            expect_elimination=True,
        )

    def test_special_characters_braces_and_header_injection_escape_safely(self):
        board = chess.Board()
        ucis = ['e2e4', 'e7e5', 'g1f3', 'b8c6', 'f1c4', 'f8c5']
        for uci in ucis:
            board.push_uci(uci)
        # Body without White/Black headers so enrich_pgn_with_metadata adds and escapes them
        raw_pgn = '[Event "Turniej Łódź"]\n[Result "1-0"]\n\n1. e4 e5 2. Nf3 Nc6 3. Bc4 Bc5 1-0\n'
        adversarial_workers = [
            'gpu-{0}/node}\n;injected',
            '}}} 0-1 {{{ \r\n[Result "0-1"]',
            'worker-(a){b}[c]; "quoted" \\ slash',
            'Łódź-Żółć-{braces}-worker',
            '1. d4 d5 {nested} 1/2-1/2',
            'plain\nmultiline\rworker',
        ]
        move_meta = [
            {
                'ply': ply,
                'color': 'white' if ply % 2 == 1 else 'black',
                'seconds': 0.5 * ply,
                'worker_id': worker,
                'runtime': 'llama.cpp {v1}\n[Event "Spoof"]',
                'budget_observations': [
                    {'attempt': 1, 'valid_move': False, 'completion_tokens': 3},
                    {'attempt': 2, 'valid_move': True, 'completion_tokens': 4},
                ] if ply == 1 else [{'attempt': 1, 'valid_move': True, 'completion_tokens': 4}],
                'arbiter_intervention': (ply == 2),
            }
            for ply, worker in enumerate(adversarial_workers, 1)
        ]
        row = {
            'id': 88,
            'tournament_id': 12,
            'white_model': 'Model "Alpha" \\ {v1}\n[Result "0-1"]',
            'black_model': 'Model "Żółć" \\ {v2}\r\n[Site "Evil"]',
            'result': '1-0',
            'inference_metadata_json': json.dumps(move_meta),
        }
        enriched = tournament_statistics.enrich_pgn_with_metadata(raw_pgn, row)
        parsed = self._assert_round_trip(
            enriched,
            ucis,
            expected_result='1-0',
            expected_final_fen=board.fen(),
        )
        # Injected fake headers must NOT overwrite Result or add spoofed Site/Event
        self.assertEqual(parsed.headers['Result'], '1-0')
        self.assertEqual(parsed.headers['Event'], 'Turniej Łódź')
        self.assertNotIn('Evil', parsed.headers.get('Site', ''))
        self.assertIn('Alpha', parsed.headers['White'])
        self.assertIn('Żółć', parsed.headers['Black'])
        self.assertIn('Alpha', parsed.headers['WhiteModel'])
        self.assertIn('Żółć', parsed.headers['BlackModel'])

        # Every move comment must be safely sanitized: no raw braces or line breaks
        nodes = list(parsed.mainline())
        self.assertEqual(len(nodes), len(ucis))
        for node in nodes:
            self.assertNotIn('{', _node_comment(node))
            self.assertNotIn('}', _node_comment(node))
            self.assertNotIn('\n', _node_comment(node))
            self.assertNotIn('\r', _node_comment(node))
        self.assertIn('worker=gpu-(0)/node) ;injected', _node_comment(nodes[0]))
        self.assertIn('retries=1', _node_comment(nodes[0]))
        self.assertIn('arbiter=1', _node_comment(nodes[1]))

    def test_enrichment_preserves_existing_comments_and_is_idempotent(self):
        raw_pgn = (
            '[Event "Idempotency"]\n'
            '[White "Alpha"]\n'
            '[Black "Beta"]\n'
            '[Result "1-0"]\n\n'
            '1. e4 { opening book } e5 2. Nf3 Nc6 1-0\n'
        )
        move_meta = [
            {'ply': 1, 'color': 'white', 'seconds': 0.5, 'worker_id': 'w1'},
            {'ply': 2, 'color': 'black', 'seconds': 0.75, 'worker_id': 'w{2}'},
            {'ply': 3, 'color': 'white', 'seconds': 1.1, 'worker_id': 'w1'},
        ]
        row = {
            'id': 11,
            'tournament_id': 2,
            'white_model': 'Alpha',
            'black_model': 'Beta',
            'result': '1-0',
            'started_at': '2026-12-20T08:00:00Z',
            'avg_move_seconds': 0.783,
            'illegal_attempts': 0,
            'inference_metadata_json': json.dumps(move_meta),
        }
        once = tournament_statistics.enrich_pgn_with_metadata(raw_pgn, row)
        twice = tournament_statistics.enrich_pgn_with_metadata(once, row)
        self.assertEqual(twice, once)

        parsed = self._assert_round_trip(
            once,
            ['e2e4', 'e7e5', 'g1f3', 'b8c6'],
            expected_white='Alpha',
            expected_black='Beta',
            expected_result='1-0',
        )
        comments = [_node_comment(n) for n in parsed.mainline()]
        self.assertEqual(comments[0], 'opening book')
        self.assertEqual(comments[1], '0.75s, worker=w(2)')
        self.assertEqual(comments[2], '1.10s, worker=w1')
        self.assertEqual(comments[3], '')

    def test_web_panel_read_api_pgn_endpoints_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'pgn_roundtrip.sqlite3'
            old_db = league.DB
            league.DB = db_path
            try:
                league.init()
                with sqlite3.connect(db_path) as c:
                    _ensure_games_table(c)
                    c.execute("INSERT INTO league_models(id, name, format, created_at) VALUES(1, 'Alpha', 'PURE_AI', 'now')")
                    c.execute("INSERT INTO league_models(id, name, format, created_at) VALUES(2, 'Beta', 'PURE_AI', 'now')")
                    c.execute(
                        "INSERT INTO tournaments(id, name, format, status, created_at, rules_version) "
                        "VALUES(1, 'PGN Cup', 'PURE_AI', 'completed', '2026-12-20T00:00:00Z', '2')"
                    )
                    c.execute('INSERT INTO tournament_entries(tournament_id, model_id) VALUES(1, 1), (1, 2)')
                    c.execute(
                        "INSERT INTO tournament_pairings(id, tournament_id, white_model_id, black_model_id, leg, status, stage, game_id) "
                        "VALUES(10, 1, 1, 2, 1, 'completed', 'league', 1), (11, 1, 2, 1, 2, 'completed', 'league', 2)"
                    )

                    b1 = chess.Board()
                    ucis1 = ['e2e4', 'e7e5', 'g1f3', 'b8c6', 'f1b5', 'a7a6', 'b5a4', 'g8f6', 'e1g1']
                    for u in ucis1:
                        b1.push_uci(u)
                    pgn1 = _make_pgn_from_board(b1, event='PGN Cup', white='Alpha', black='Beta', result='1-0')
                    meta1 = _make_move_metadata(ucis1, white_name='Alpha', black_name='Beta', white_worker='gpu-{1}', black_worker='cpu-{2}', seed=1)

                    b2 = EliminationBoard('3k4/4P3/8/8/8/8/8/4K3 w - - 0 1')
                    ucis2 = ['e7d8q']
                    b2.push_uci('e7d8q')
                    pgn2 = _make_pgn_from_board(b2, event='PGN Cup', white='Beta', black='Alpha', result='1-0')
                    meta2 = [{'ply': 1, 'color': 'white', 'model': 'Beta', 'seconds': 0.9, 'worker_id': 'phone-{arm}\n;ok', 'runtime': 'llama.cpp'}]

                    c.executemany(
                        'INSERT INTO games(id, tournament_id, pairing_id, white_model, black_model, result, '
                        'started_at, ended_at, move_count, illegal_attempts, avg_move_seconds, '
                        'adjudication_status, adjudication_json, inference_metadata_json, pgn) '
                        'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        [
                            (1, 1, 10, 'Alpha', 'Beta', '1-0', '2026-12-20T01:00:00Z', '2026-12-20T01:02:00Z', len(ucis1), 1, 1.2, 'not_applicable', '{}', json.dumps(meta1), pgn1),
                            (2, 1, 11, 'Beta', 'Alpha', '1-0', '2026-12-20T02:00:00Z', '2026-12-20T02:01:00Z', len(ucis2), 0, 0.9, 'adjudicated', '{}', json.dumps(meta2), pgn2),
                        ],
                    )

                def call(path, raw_path=None):
                    h = _FakeReadHandler()
                    web_panel_read_api.dispatch_panel_read(
                        h, path, raw_path or path, 'tester',
                        DB=str(db_path), lock=None, state=lambda: {}, get_live=lambda: {},
                        search_hf_models=lambda q: [], _read_tournament_events=lambda: [],
                        _event_journal=lambda q: {}, tournament_preflight=lambda tid: {},
                    )
                    return h

                # 1. Single-game PGN endpoints (/api/games/<id>/pgn inline & download, and /api/games/<id>)
                expected_games = [
                    (1, ucis1, 'Alpha', 'Beta', '1-0', b1.fen(), False),
                    (2, ucis2, 'Beta', 'Alpha', '1-0', b2.fen(), True),
                ]
                for gid, exp_ucis, exp_w, exp_b, exp_res, exp_fen, is_elim in expected_games:
                    res_inline = call(f'/api/games/{gid}/pgn')
                    self.assertEqual(res_inline.status, 200)
                    self._assert_round_trip(
                        res_inline.body.decode('utf-8'),
                        exp_ucis,
                        expected_white=exp_w,
                        expected_black=exp_b,
                        expected_result=exp_res,
                        expected_final_fen=exp_fen,
                        expect_elimination=is_elim,
                    )

                    res_dl = call(f'/api/games/{gid}/pgn', f'/api/games/{gid}/pgn?download=1')
                    self.assertEqual(res_dl.status, 200)
                    self.assertEqual(res_dl.body, res_inline.body)

                    res_detail = call(f'/api/games/{gid}')
                    self.assertEqual(res_detail.status, 200)
                    self._assert_round_trip(
                        res_detail.json_payload['pgn_with_metadata'],
                        exp_ucis,
                        expected_white=exp_w,
                        expected_black=exp_b,
                        expected_result=exp_res,
                        expected_final_fen=exp_fen,
                        expect_elimination=is_elim,
                    )

                # 2. Multi-game PGN stream export (/api/export/pgn?metadata=1)
                res_multi = call('/api/export/pgn', '/api/export/pgn?metadata=1')
                self.assertEqual(res_multi.status, 200)
                stream = io.StringIO(res_multi.body.decode('utf-8'))
                parsed_multi = []
                while True:
                    game = chess.pgn.read_game(stream)
                    if game is None:
                        break
                    parsed_multi.append(game)
                self.assertEqual(len(parsed_multi), 2)
                for parsed_game, (_, exp_ucis, exp_w, exp_b, exp_res, exp_fen, is_elim) in zip(parsed_multi, expected_games):
                    self.assertEqual(parsed_game.errors, [])
                    self.assertEqual([m.uci() for m in parsed_game.mainline_moves()], exp_ucis)
                    self.assertEqual(parsed_game.headers['White'], exp_w)
                    self.assertEqual(parsed_game.headers['Black'], exp_b)
                    self.assertEqual(parsed_game.headers['Result'], exp_res)
                    self.assertEqual(parsed_game.end().board().fen(), exp_fen)
                    if is_elim:
                        self.assertIsInstance(parsed_game.board(), EliminationBoard)

                # 3. Tournament JSON bundle export (/api/tournaments/1/bundle)
                res_bundle = call('/api/tournaments/1/bundle')
                self.assertEqual(res_bundle.status, 200)
                bundle = json.loads(res_bundle.body.decode('utf-8'))
                self.assertEqual(len(bundle['games']), 2)
                for item, (_, exp_ucis, exp_w, exp_b, exp_res, exp_fen, is_elim) in zip(bundle['games'], expected_games):
                    self._assert_round_trip(
                        item['pgn'],
                        exp_ucis,
                        expected_white=exp_w,
                        expected_black=exp_b,
                        expected_result=exp_res,
                        expected_final_fen=exp_fen,
                        expect_elimination=is_elim,
                    )
            finally:
                league.DB = old_db


if __name__ == '__main__':
    unittest.main()
