"""Deterministic invariant and stress tests for Elimination Chess and league scoring (Issue #690).

No production logic is exercised through mocks: positions come from fixed FENs
and from simulated games driven by ``random.Random(seed)``, and standings come
from a temporary SQLite league database.
"""
import random
import tempfile
import unittest
from pathlib import Path

import chess

import league
import tournament_statistics
from elimination_chess import EliminationBoard, board_for_variant

SEEDS = range(24)
MAX_PLIES = 160
PROMOTIONS = (chess.QUEEN, chess.ROOK, chess.BISHOP, chess.KNIGHT)
# Side to move has no piece-legal move at all (both kings present).
NO_MOVES_FEN = 'kBBBBBBB/PRPPPPPP/PPPPPPPP/PPPPPPPP/PPPPPPPP/PPPPPPPP/PPPPPPPP/KBBBBBBB w - - 0 1'


def simulate(board_cls, seed, max_plies=MAX_PLIES, on_position=None):
    """Play a reproducible random game; returns the final board and UCI moves."""
    rng = random.Random(seed)
    board = board_cls()
    moves = []
    for _ in range(max_plies):
        if on_position:
            on_position(board)
        legal = sorted(board.legal_moves, key=chess.Move.uci)
        if not legal or board.outcome(claim_draw=False) is not None:
            break
        move = rng.choice(legal)
        board.push(move)
        moves.append(move.uci())
    if on_position:
        on_position(board)
    return board, moves


class EliminationRulesInvariantTests(unittest.TestCase):
    def check_elimination_position(self, board):
        legal = list(board.legal_moves)
        self.assertEqual(len(legal), len(set(legal)), board.fen())
        if board.is_variant_end():
            self.assertEqual(legal, [])
            self.assertEqual(board.winning_king_capture_moves(), [])
            outcome = board.outcome()
            self.assertEqual(outcome.termination, chess.Termination.VARIANT_LOSS)
            self.assertEqual(outcome.winner, board.king(chess.WHITE) is not None)
            self.assertEqual(board.result(), '1-0' if outcome.winner else '0-1')
            # A finished game (missing king) is never accepted as a live position.
            with self.assertRaises(ValueError):
                board_for_variant(board.fen(), 'elimination')
            return
        enemy_king = board.king(not board.turn)
        for move in legal:
            self.assertTrue(board.is_legal(move), (board.fen(), move.uci()))
            self.assertTrue(board.is_pseudo_legal(move), (board.fen(), move.uci()))
            piece = board.piece_at(move.from_square)
            self.assertIsNotNone(piece)
            self.assertEqual(piece.color, board.turn)
            target = board.piece_at(move.to_square)
            if target is not None and not board.is_castling(move):
                self.assertNotEqual(target.color, board.turn)
            if piece.piece_type == chess.PAWN and chess.square_rank(move.to_square) in (0, 7):
                self.assertIn(move.promotion, PROMOTIONS)
            else:
                self.assertIsNone(move.promotion)
        captures = board.winning_king_capture_moves()
        self.assertTrue(set(captures) <= set(legal))
        self.assertTrue(all(m.to_square == enemy_king for m in captures))
        self.assertEqual(set(captures), {m for m in legal if m.to_square == enemy_king})
        outcome = board.outcome()
        if outcome is not None:
            self.assertNotIn(outcome.termination, (
                chess.Termination.CHECKMATE, chess.Termination.INSUFFICIENT_MATERIAL,
                chess.Termination.VARIANT_LOSS))
        if not legal:
            self.assertEqual(outcome.termination, chess.Termination.STALEMATE)
        # FEN -> board_for_variant -> FEN is lossless and preserves the move set,
        # for the default FEN used by the Arena and the raw one used by #190.
        for fen in (board.fen(), board.fen(en_passant='fen')):
            reconstructed = board_for_variant(fen, 'elimination', active=True)
            self.assertIsInstance(reconstructed, EliminationBoard)
            self.assertEqual(set(reconstructed.legal_moves), set(legal))
        reconstructed = board_for_variant(board.fen(), 'elimination', active=True)
        self.assertEqual(reconstructed.fen(), board.fen())
        self.assertEqual(set(reconstructed.legal_moves), set(legal))

    def test_seeded_elimination_games_never_produce_illegal_states(self):
        endings = set()
        for seed in SEEDS:
            with self.subTest(seed=seed):
                board, moves = simulate(EliminationBoard, seed, on_position=self.check_elimination_position)
                replay = EliminationBoard()
                for uci in moves:
                    move = chess.Move.from_uci(uci)
                    self.assertIn(move, replay.legal_moves)
                    replay.push(move)
                self.assertEqual(replay.fen(), board.fen())
                endings.add('king' if board.is_variant_end() else 'other')
        self.assertIn('king', endings, 'stress run must reach at least one king capture')

    def test_simulation_is_deterministic_for_a_seed(self):
        for seed in (0, 7, 23):
            with self.subTest(seed=seed):
                first = simulate(EliminationBoard, seed)[1]
                self.assertEqual(first, simulate(EliminationBoard, seed)[1])
                self.assertEqual(simulate(chess.Board, seed)[1], simulate(chess.Board, seed)[1])

    def test_seeded_standard_games_round_trip_and_stay_legal(self):
        def check(board):
            if board.is_game_over():
                return
            legal = set(board.legal_moves)
            self.assertTrue(all(board.is_legal(m) for m in legal))
            self.assertTrue(board.is_valid())
            reconstructed = board_for_variant(board.fen(), 'standard')
            self.assertIs(type(reconstructed), chess.Board)
            self.assertEqual(reconstructed.fen(), board.fen())
            self.assertEqual(set(reconstructed.legal_moves), legal)
            # Elimination only relaxes the check constraint: it never forbids a standard move.
            self.assertTrue(legal <= set(EliminationBoard(board.fen()).legal_moves), board.fen())
        for seed in SEEDS:
            with self.subTest(seed=seed):
                simulate(chess.Board, seed, on_position=check)

    def test_capturing_last_king_ends_game_for_either_colour(self):
        for fen, uci, result in (
            ('4k3/8/8/8/8/8/4R3/4K3 w - - 0 1', 'e2e8', '1-0'),
            ('4k3/4r3/8/8/8/8/8/4K3 b - - 0 1', 'e7e1', '0-1'),
        ):
            with self.subTest(fen=fen):
                board = EliminationBoard(fen)
                board.push_uci(uci)
                self.assertTrue(board.is_variant_end())
                self.assertEqual(list(board.legal_moves), [])
                self.assertEqual(board.result(), result)
                self.assertFalse(board.is_pseudo_legal(chess.Move.from_uci('e1e2')))

    def test_en_passant_that_leaves_own_king_attacked_survives_raw_fen_round_trip(self):
        # Found by the seeded stress run (seed=1): standard chess forbids f4g3
        # here, Elimination Chess allows it.
        board = EliminationBoard('r1Q2b2/2pqn1p1/p1n5/Pp3p1r/1P2kp2/2PP1R1P/3PK1P1/R1B2BN1 w - - 0 25')
        board.push_uci('g2g4')
        move = chess.Move.from_uci('f4g3')
        self.assertIn(move, board.legal_moves)
        self.assertFalse(chess.Board(board.fen(en_passant='fen')).is_legal(move))
        restored = board_for_variant(board.fen(en_passant='fen'), 'elimination')
        self.assertEqual(set(restored.legal_moves), set(board.legal_moves))

    def test_default_fen_keeps_variant_legal_en_passant(self):
        # Regression for #690: board.fen() used python-chess's standard
        # generate_legal_ep() and dropped this ep square, so a position rebuilt
        # from the default FEN (prompt, Worker job, checkpoint) lost f4g3.
        board = EliminationBoard('r1Q2b2/2pqn1p1/p1n5/Pp3p1r/1P2kp2/2PP1R1P/3PK1P1/R1B2BN1 w - - 0 25')
        board.push_uci('g2g4')
        move = chess.Move.from_uci('f4g3')
        self.assertIn(' g3 ', board.fen())
        self.assertEqual(board.fen(), board.fen(en_passant='fen'))
        self.assertTrue(board.has_legal_en_passant())
        restored = board_for_variant(board.fen(), 'elimination')
        self.assertIn(move, restored.legal_moves)
        self.assertEqual(set(restored.legal_moves), set(board.legal_moves))

    def test_finished_game_has_no_en_passant(self):
        board = EliminationBoard('8/8/8/3pP3/8/8/8/4K3 w - d6 0 1')
        self.assertTrue(board.is_variant_end())
        self.assertEqual(list(board.generate_legal_ep()), [])
        self.assertFalse(board.has_legal_en_passant())

    def test_pawn_king_capture_on_last_rank_requires_promotion(self):
        board = EliminationBoard('3k4/4P3/8/8/8/8/8/4K3 w - - 0 1')
        to_king = {m for m in board.legal_moves if m.to_square == chess.D8}
        self.assertEqual({m.promotion for m in to_king}, set(PROMOTIONS))
        self.assertFalse(board.is_pseudo_legal(chess.Move.from_uci('e7d8')))
        self.assertFalse(board.is_legal(chess.Move.from_uci('e7d8')))
        self.assertFalse(board.is_pseudo_legal(chess.Move.from_uci('e7d8k')))
        board.push_uci('e7d8n')
        self.assertEqual(board.result(), '1-0')
        # A non-pawn piece cannot attach a promotion to a king capture.
        rook = EliminationBoard('4k3/8/8/8/8/8/4R3/4K3 w - - 0 1')
        self.assertFalse(rook.is_pseudo_legal(chess.Move(chess.E2, chess.E8, promotion=chess.QUEEN)))

    def test_standard_stalemate_is_playable_but_no_moves_is_a_draw(self):
        stalemate = 'k7/8/1Q6/8/8/8/8/7K b - - 0 1'
        self.assertTrue(chess.Board(stalemate).is_stalemate())
        board = EliminationBoard(stalemate)
        self.assertGreater(board.legal_moves.count(), 0)
        self.assertIsNone(board.outcome())
        blocked = EliminationBoard(NO_MOVES_FEN)
        self.assertEqual(blocked.legal_moves.count(), 0)
        self.assertEqual(blocked.outcome().termination, chess.Termination.STALEMATE)
        self.assertEqual(blocked.result(), '1/2-1/2')

    def test_board_for_variant_rejects_unknown_variant_and_invalid_boards(self):
        with self.assertRaises(ValueError):
            board_for_variant(chess.STARTING_FEN, 'atomic')
        with self.assertRaises(ValueError):
            board_for_variant('4k3/8/8/8/8/8/8/8 w - - 0 1', 'standard')
        with self.assertRaises(ValueError):
            board_for_variant('8/8/8/8/8/8/8/4K3 w - - 0 1', 'elimination')
        # A position with the opponent in check is invalid in standard chess only.
        fen = '4k3/4R3/8/8/8/8/8/4K3 w - - 0 1'
        with self.assertRaises(ValueError):
            board_for_variant(fen, 'standard')
        self.assertEqual(board_for_variant(fen, 'elimination').fen(), fen)


class LeagueScoringInvariantTests(unittest.TestCase):
    NAMES = ('Alpha', 'beta', 'Gamma', 'delta', 'Epsilon')

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.old_db = league.DB
        self.addCleanup(setattr, league, 'DB', self.old_db)
        league.DB = Path(self.tmp.name) / 'league.sqlite3'
        league.init()

    def build(self, games, names=NAMES, insertion_seed=None, swap_colours=False):
        """Create one tournament; games are (white, black, result, status) by name."""
        path = Path(self.tmp.name) / f'league-{id(games)}-{insertion_seed}-{swap_colours}.sqlite3'
        league.DB = path
        league.init()
        c = league.connect()
        self.addCleanup(c.close)
        c.execute('CREATE TABLE games(id INTEGER PRIMARY KEY,tournament_id INTEGER,pairing_id INTEGER,'
                  'white_model TEXT,black_model TEXT,result TEXT,started_at TEXT,ended_at TEXT,'
                  'adjudication_status TEXT,inference_metadata_json TEXT,moves_json TEXT)')
        order = list(names)
        rows = list(games)
        if insertion_seed is not None:
            rng = random.Random(insertion_seed)
            rng.shuffle(order)
            rng.shuffle(rows)
        ids = {}
        for name in order:
            ids[name] = c.execute("INSERT INTO league_models(name,format,created_at) VALUES(?,'PURE_AI','now')",
                                  (name,)).lastrowid
        tid = c.execute("INSERT INTO tournaments(name,created_at) VALUES('T','now')").lastrowid
        for name in order:
            c.execute('INSERT INTO tournament_entries(tournament_id,model_id) VALUES(?,?)', (tid, ids[name]))
        flip = {'1-0': '0-1', '0-1': '1-0'}
        for white, black, result, status in rows:
            if swap_colours:
                white, black, result = black, white, flip.get(result, result)
            leg = 1 if c.execute('SELECT 1 FROM tournament_pairings WHERE tournament_id=? AND white_model_id=? '
                                 'AND black_model_id=?', (tid, ids[white], ids[black])).fetchone() is None else 2
            pid = c.execute("INSERT INTO tournament_pairings(tournament_id,white_model_id,black_model_id,leg,status) "
                            'VALUES(?,?,?,?,?)', (tid, ids[white], ids[black], leg, status)).lastrowid
            if result is not None:
                gid = c.execute('INSERT INTO games(tournament_id,pairing_id,white_model,black_model,result,'
                                "started_at,ended_at) VALUES(?,?,?,?,?,'2026-12-01T10:00:00+00:00',"
                                "'2026-12-01T10:05:00+00:00')", (tid, pid, white, black, result)).lastrowid
                c.execute('UPDATE tournament_pairings SET game_id=? WHERE id=?', (gid, pid))
        c.commit()
        return c, tid

    def seeded_games(self, seed, names=NAMES, partial=False):
        rng = random.Random(seed)
        games = []
        for white in names:
            for black in names:
                if white == black:
                    continue
                if partial and rng.random() < 0.3:
                    games.append((white, black, rng.choice([None, '*']), rng.choice(['pending', 'running'])))
                    continue
                games.append((white, black, rng.choice(['1-0', '0-1', '1/2-1/2']), 'completed'))
        return games

    @staticmethod
    def summary(standings):
        return [(r['name'], r['played'], r['points'], r['wins'], r['draws'], r['losses']) for r in standings]

    def check_totals(self, standings, games):
        counted = [g for g in games if g[3] == 'completed' and g[2] in ('1-0', '0-1', '1/2-1/2')]
        for row in standings:
            self.assertEqual(row['wins'] + row['draws'] + row['losses'], row['played'], row)
            self.assertEqual(row['points'], 3 * row['wins'] + row['draws'], row)
        self.assertEqual(sum(r['played'] for r in standings), 2 * len(counted))
        self.assertEqual(sum(r['wins'] for r in standings), sum(r['losses'] for r in standings))
        self.assertEqual(sum(r['draws'] for r in standings), 2 * sum(g[2] == '1/2-1/2' for g in counted))
        keys = [(-r['points'], -r['wins'], -r['draws'], r['name'].casefold()) for r in standings]
        self.assertEqual(keys, sorted(keys))

    def test_standings_totals_hold_for_seeded_full_round_robins(self):
        for seed in range(12):
            with self.subTest(seed=seed):
                games = self.seeded_games(seed)
                c, tid = self.build(games)
                standings = league._league_standings(c, tid)
                self.check_totals(standings, games)
                self.assertEqual(league._league_standings(c, tid, strict_game_linkage=True), standings)

    def test_standings_ignore_partial_pending_and_unfinished_results(self):
        for seed in range(8):
            with self.subTest(seed=seed):
                games = self.seeded_games(100 + seed, partial=True)
                c, tid = self.build(games)
                self.check_totals(league._league_standings(c, tid), games)

    def test_empty_tournament_lists_every_entrant_with_zero_score_in_name_order(self):
        c, tid = self.build([])
        standings = league._league_standings(c, tid)
        self.assertEqual([r['name'] for r in standings], sorted(self.NAMES, key=str.casefold))
        self.assertTrue(all(r['played'] == r['points'] == r['wins'] == r['draws'] == r['losses'] == 0
                            for r in standings))

    def test_standings_are_independent_of_insertion_order(self):
        for seed in range(6):
            with self.subTest(seed=seed):
                games = self.seeded_games(200 + seed, partial=True)
                base = self.summary(league._league_standings(*self.build(games)))
                for shuffle in (1, 2, 3):
                    shuffled = self.summary(league._league_standings(*self.build(games, insertion_seed=shuffle)))
                    self.assertEqual(shuffled, base)

    def test_standings_are_colour_symmetric(self):
        for seed in range(6):
            with self.subTest(seed=seed):
                games = self.seeded_games(300 + seed, partial=True)
                base = self.summary(league._league_standings(*self.build(games)))
                swapped = self.summary(league._league_standings(*self.build(games, swap_colours=True)))
                self.assertEqual(swapped, base)

    def test_full_tie_breaks_by_case_insensitive_name(self):
        names = ('zeta', 'Alpha', 'beta')
        games = [(w, b, '1/2-1/2', 'completed') for w in names for b in names if w != b]
        standings = league._league_standings(*self.build(games, names=names))
        self.assertEqual([r['name'] for r in standings], ['Alpha', 'beta', 'zeta'])
        self.assertEqual({r['points'] for r in standings}, {4})

    def test_draft_qualifiers_keep_every_winner_and_league_order(self):
        for seed in range(12):
            with self.subTest(seed=seed):
                standings = league._league_standings(*self.build(self.seeded_games(400 + seed)))
                for percent in (0, 25, 50, 80, 100):
                    qualified = league._draft_qualifiers(standings, percent)
                    ids = [r['model_id'] for r in qualified]
                    self.assertEqual(ids, [r['model_id'] for r in standings if r['model_id'] in set(ids)])
                    self.assertTrue({r['model_id'] for r in standings if r['wins'] > 0} <= set(ids))
                    target = max(2, -(-len(standings) * percent // 100))
                    self.assertGreaterEqual(len(ids), min(target, len(standings)))

    def test_statistics_match_standings_and_head_to_head_is_antisymmetric(self):
        for seed in range(6):
            with self.subTest(seed=seed):
                games = self.seeded_games(500 + seed, partial=True)
                c, tid = self.build(games)
                stats = tournament_statistics.read_statistics(c, tid, 'league')
                again = tournament_statistics.read_statistics(c, tid, 'league')
                self.assertEqual(stats, again)
                by_name = {r['name']: r for r in league._league_standings(c, tid, strict_game_linkage=True)}
                for player in stats['players']:
                    row = by_name[player['name']]
                    self.assertEqual((player['wins'], player['draws'], player['losses']),
                                     (row['wins'], row['draws'], row['losses']))
                    played = player['wins'] + player['draws'] + player['losses']
                    expected = round(player['wins'] / played, 4) if played else None
                    self.assertEqual(player['win_rate'], expected)
                matrix = {r['model_id']: {cell['opponent_id']: cell for cell in r['cells'] if cell}
                          for r in stats['head_to_head']['matrix']}
                for a, row in matrix.items():
                    for b, cell in row.items():
                        mirror = matrix[b][a]
                        self.assertEqual((cell['wins'], cell['draws'], cell['losses']),
                                         (mirror['losses'], mirror['draws'], mirror['wins']))
                        self.assertEqual(cell['played'], mirror['played'])

    def test_elo_is_zero_sum_and_colour_symmetric(self):
        def ratings(swap):
            c, _ = self.build(self.seeded_games(600), swap_colours=swap)
            c.close()
            return league.elo_ratings()
        base = ratings(False)
        swapped = ratings(True)
        self.assertEqual(base, swapped)
        self.assertEqual(sum(r['wins'] for r in base), sum(r['losses'] for r in base))
        for row in base:
            self.assertEqual(row['wins'] + row['draws'] + row['losses'], row['games'])
        # Rounded ratings may drift by at most 0.5 per player from the exact zero-sum total.
        self.assertLessEqual(abs(sum(r['elo'] for r in base) - league.INITIAL_ELO * len(base)), len(base) / 2)


if __name__ == '__main__':
    unittest.main()
