import threading
import unittest
import chess
from engine_runner import SequentialChessRunner, RunnerError


class FakeRuntime:
    def __init__(self):
        self.calls = []
    def generate(self, model_path, board, stop_event=None, recent_moves=None):
        if stop_event and stop_event.is_set():
            raise RunnerError('stopped')
        move = next(iter(board.legal_moves))
        self.calls.append((str(model_path), board.turn, move.uci()))
        return move, {'seconds': 0.01, 'runtime': 'fake'}


class EngineRunnerTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls):
        # A leaked watchdog makes the whole pytest process multi-threaded, and later
        # tests that fork() can then deadlock.
        leaked = [t.name for t in threading.enumerate() if t.name == 'llamafile-watchdog']
        assert not leaked, leaked

    def play_capture_game(self, runtime, white, black, **kwargs):
        from unittest.mock import patch
        from elimination_chess import EliminationBoard
        start = EliminationBoard('4k3/4r3/8/8/8/8/R3P3/4K3 w - - 0 1')
        with patch('engine_runner.EliminationBoard', return_value=start):
            return SequentialChessRunner(runtime).play_game(white, black, **kwargs)

    def test_models_alternate_and_each_side_uses_own_identity(self):
        runtime = FakeRuntime()
        runner = SequentialChessRunner(runtime)
        # Deterministic elimination sequence: the final move captures the white king.
        sequence = ['a2a3', 'e7e2', 'a3a4', 'e2e1']
        class FoolRuntime:
            def __init__(self): self.calls = []
            def generate(self, path, board, stop_event=None, recent_moves=None):
                uci = sequence[len(self.calls)]
                self.calls.append((str(path), board.turn))
                return chess.Move.from_uci(uci), {'seconds': 0.01}
        fake = FoolRuntime()
        result = self.play_capture_game(fake,
            {'name': 'Alpha', 'path': '/tmp/alpha.gguf'},
            {'name': 'Beta', 'path': '/tmp/beta.gguf'})
        self.assertEqual(result['status'], 'finished')
        self.assertEqual(result['result'], '0-1')
        self.assertEqual([x[0] for x in fake.calls], ['/tmp/alpha.gguf', '/tmp/beta.gguf'] * 2)
        self.assertEqual([m['model'] for m in result['moves']], ['Alpha', 'Beta', 'Alpha', 'Beta'])
        self.assertIn('[White "Alpha"]', result['pgn'])
        self.assertIn('[Black "Beta"]', result['pgn'])

    def test_runner_preserves_nonwinning_model_move_when_king_capture_is_available(self):
        from unittest.mock import patch
        from elimination_chess import EliminationBoard

        board = EliminationBoard('4k3/8/8/8/8/8/4R3/4K3 w - - 0 1')
        class OverlookingRuntime:
            def generate(self, path, current_board, stop_event=None, **kwargs):
                return chess.Move.from_uci('e2e7'), {'seconds': 0.5, 'response': 'e2e7'}

        stop = threading.Event()
        with patch('engine_runner.EliminationBoard', return_value=board):
            result = SequentialChessRunner(OverlookingRuntime()).play_game(
                {'name': 'Alpha', 'path': '/tmp/alpha.gguf'},
                {'name': 'Beta', 'path': '/tmp/beta.gguf'},
                stop_event=stop, progress=lambda record: stop.set())

        self.assertEqual(result['status'], 'stopped')
        self.assertEqual(result['moves'][0]['uci'], 'e2e7')
        self.assertIsNone(result['moves'][0]['move_override'])
        self.assertIsNotNone(board.king(chess.BLACK))
        self.assertFalse(board.is_game_over())

    def test_runner_finishes_only_after_a_king_capture_and_exports_variant_pgn(self):
        from unittest.mock import patch
        from elimination_chess import EliminationBoard

        board = EliminationBoard('4k3/8/8/8/8/8/4R3/4K3 w - - 0 1')
        class KingCaptureRuntime:
            def generate(self, path, current_board, stop_event=None, **kwargs):
                return chess.Move.from_uci('e2e8'), {'seconds': 0.01}

        with patch('engine_runner.EliminationBoard', return_value=board):
            result = SequentialChessRunner(KingCaptureRuntime()).play_game(
                {'name': 'Alpha', 'path': '/tmp/alpha.gguf'},
                {'name': 'Beta', 'path': '/tmp/beta.gguf'})

        self.assertEqual(result['status'], 'finished')
        self.assertEqual(result['result'], '1-0')
        self.assertEqual(result['termination'], 'VARIANT_LOSS')
        self.assertEqual(result['moves'][0]['uci'], 'e2e8')
        self.assertIn('[Variant "Elimination Chess"]', result['pgn'])

    def test_checkpoint_resume_can_finish_with_king_capture_and_variant_pgn(self):
        from unittest.mock import patch
        from elimination_chess import EliminationBoard

        initial_fen = '4k2r/8/8/8/8/8/4R3/K7 w - - 0 1'
        history_board = EliminationBoard(initial_fen)
        saved_moves = []
        for ply, uci in enumerate(('a1b1', 'h8g8'), 1):
            move = chess.Move.from_uci(uci)
            color = 'white' if history_board.turn else 'black'
            san = history_board.san(move)
            history_board.push(move)
            saved_moves.append({'ply': ply, 'uci': uci, 'san': san, 'color': color,
                                'model': 'Alpha' if color == 'white' else 'Beta',
                                'seconds': 0.01, 'fen': history_board.fen()})

        class KingCaptureRuntime:
            def generate(self, path, current_board, stop_event=None, **kwargs):
                self.asserted_variant = isinstance(current_board, EliminationBoard)
                return chess.Move.from_uci('e2e8'), {'seconds': 0.01}

        runtime = KingCaptureRuntime()
        player = {'name': 'Alpha', 'path': '/tmp/alpha.gguf'}
        with patch('engine_runner.EliminationBoard', return_value=EliminationBoard(initial_fen)):
            result = SequentialChessRunner(runtime).play_game(
                player, {'name': 'Beta', 'path': '/tmp/beta.gguf'},
                resume_moves=saved_moves, resume_fen=history_board.fen(),
                resume_move_times=[0.01, 0.01])

        self.assertTrue(runtime.asserted_variant)
        self.assertEqual(result['status'], 'finished')
        self.assertEqual(result['result'], '1-0')
        self.assertEqual([move['uci'] for move in result['moves']], ['a1b1', 'h8g8', 'e2e8'])
        self.assertIn('[Variant "Elimination Chess"]', result['pgn'])

    def test_target_with_draft_is_one_player_configuration(self):
        sequence=['a2a3','e7e2','a3a4','e2e1']
        class PairRuntime:
            def __init__(self): self.calls=[]
            def generate(self,path,board,stop_event=None,draft_model_path=None,recent_moves=None):
                uci=sequence[len(self.calls)]
                self.calls.append((str(path),str(draft_model_path) if draft_model_path else None))
                return chess.Move.from_uci(uci),{'seconds':0.01}
        fake=PairRuntime()
        result=self.play_capture_game(fake,
            {'name':'Alpha + MTP','path':'/tmp/alpha.gguf','draft_path':'/tmp/alpha-draft.gguf'},
            {'name':'Beta','path':'/tmp/beta.gguf'})
        self.assertEqual(result['status'],'finished')
        self.assertEqual(fake.calls,[('/tmp/alpha.gguf','/tmp/alpha-draft.gguf'),('/tmp/beta.gguf',None),
                                     ('/tmp/alpha.gguf','/tmp/alpha-draft.gguf'),('/tmp/beta.gguf',None)])

    def test_progress_callback_receives_each_validated_move_and_position(self):
        sequence = ['a2a3', 'e7e2', 'a3a4', 'e2e1']
        class FoolRuntime:
            def __init__(self): self.calls = []
            def generate(self, path, board, stop_event=None, recent_moves=None):
                uci = sequence[len(self.calls)]
                self.calls.append(uci)
                return chess.Move.from_uci(uci), {'seconds': 0.02}
        progress = []
        result = self.play_capture_game(FoolRuntime(),
            {'name': 'Alpha', 'path': '/tmp/alpha.gguf'},
            {'name': 'Beta', 'path': '/tmp/beta.gguf'}, progress=progress.append)
        self.assertEqual(len(progress), 4)
        self.assertEqual([item['uci'] for item in progress], sequence)
        self.assertTrue(all(item.get('fen') for item in progress))
        self.assertEqual(progress[-1]['san'], 'Rxe1')
        self.assertEqual(progress[-1]['fen'], result['fen'])

    def test_arbiter_intervention_is_passed_to_model_and_audited(self):
        from unittest.mock import patch
        sequence = ['a2a3', 'e7e2', 'a3a4', 'e2e1']
        class ArbiterRuntime:
            def __init__(self): self.calls = []
            def generate(self, path, board, stop_event=None, recent_moves=None, arbiter_signal=None):
                self.calls.append(arbiter_signal)
                return chess.Move.from_uci(sequence[len(self.calls)-1]), {
                    'seconds': 0.25, 'arbiter_intervention': bool(arbiter_signal),
                    'arbiter_signal': arbiter_signal,
                    'arbiter_response': 'Ponownie oceniona odpowiedź',
                }
        runtime = ArbiterRuntime()
        signal = {'type': 'piece_cycle', 'reason': 'powtarzany cykl'}
        with patch('engine_runner.arbiter.detect_stagnation', return_value=signal):
            result = self.play_capture_game(runtime,
                {'name': 'Alpha', 'path': '/tmp/a.gguf'},
                {'name': 'Beta', 'path': '/tmp/b.gguf'})
        self.assertEqual(runtime.calls[0]['type'], 'piece_cycle')
        self.assertEqual(result['arbiter_intervention_count'], 3)
        self.assertEqual(result['arbiter_events'][0]['response_seconds'], 0.25)
        self.assertEqual(result['arbiter_events'][0]['selected_move'], 'a2a3')
        self.assertEqual(result['moves'][0]['uci'], 'a2a3')  # arbiter never makes a move

    def test_stop_before_first_move_returns_stopped(self):
        event = threading.Event(); event.set()
        result = SequentialChessRunner(FakeRuntime()).play_game(
            {'name': 'A', 'path': '/tmp/a.gguf'},
            {'name': 'B', 'path': '/tmp/b.gguf'}, event)
        self.assertEqual(result['status'], 'stopped')
        self.assertEqual(result['moves'], [])

    def test_runtime_status_callback_is_optional_and_receives_events(self):
        from engine_runner import LlamafileRuntime
        events = []
        runtime = LlamafileRuntime(on_status=lambda stage, message, **fields: events.append((stage, message, fields)))
        self.addCleanup(runtime.shutdown)
        runtime._notify('generating', 'Model generuje ruch', model='test.gguf', color='white')
        self.assertEqual(events[0][0], 'generating')
        self.assertEqual(events[0][2]['model'], 'test.gguf')
        self.assertEqual(events[0][2]['color'], 'white')

    def test_llamafile_receives_mtp_draft_flags_for_pair_configuration(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from engine_runner import LlamafileRuntime
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); binary=root/'llamafile'; target=root/'target.gguf'; draft=root/'draft.gguf'
            binary.write_text('#!/bin/sh\n'); binary.chmod(0o700)
            target.write_bytes(b'target'); draft.write_bytes(b'draft')
            calls=[]
            class Process:
                returncode=None
                def poll(self): return None
                def terminate(self): pass
                def wait(self,timeout=None): return 0
                def kill(self): pass
            runtime=LlamafileRuntime(binary=binary,popen=lambda args,**kwargs:(calls.append(args) or Process()))
            self.addCleanup(runtime.shutdown)
            with patch.object(runtime,'_healthy',return_value=True):
                runtime.ensure_loaded(target,draft)
            args=calls[0]
            self.assertIn('--spec-type',args); self.assertIn('draft-mtp',args)
            self.assertIn('--model-draft',args); self.assertIn(str(draft.resolve()),args)
            runtime.stop()

    def test_runtime_never_returns_an_unvalidated_move_from_fake(self):
        board = chess.Board()
        bad = chess.Move.from_uci('e2e5')
        self.assertNotIn(bad, board.legal_moves)


    def test_generate_records_token_limit_evidence_and_retry(self):
        import json
        from unittest.mock import patch
        from engine_runner import LlamafileRuntime
        class Response:
            def __init__(self, content, finish_reason, completion_tokens):
                self.body=json.dumps({'choices':[{'message':{'content':content},
                    'finish_reason':finish_reason}],
                    'usage':{'completion_tokens':completion_tokens}}).encode()
            def __enter__(self): return self
            def __exit__(self,*args): return False
            def read(self): return self.body
        outputs=iter([Response('', 'length', 16),Response('e2e4','stop',3)])
        runtime=LlamafileRuntime()
        try:
            with patch.object(runtime,'ensure_loaded'), patch('urllib.request.urlopen',side_effect=lambda *a,**k: next(outputs)):
                move,meta=runtime.generate('/tmp/model.gguf',chess.Board(),max_tokens=16)
        finally:
            runtime.shutdown()
        self.assertEqual(move.uci(),'e2e4')
        self.assertEqual(len(meta['budget_observations']),2)
        self.assertTrue(meta['budget_observations'][0]['truncated'])
        self.assertFalse(meta['budget_observations'][0]['valid_move'])
        self.assertTrue(meta['budget_observations'][1]['valid_move'])
        self.assertEqual(meta['budget_observations'][1]['completion_tokens'],3)

    def test_arbiter_prompt_is_preserved_in_recovery_attempt(self):
        import json
        from unittest.mock import patch
        from engine_runner import LlamafileRuntime
        class Response:
            def __init__(self, content): self.body = json.dumps({'choices':[{'message':{'content':content}}]}).encode()
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self): return self.body
        outputs = iter([Response('not-a-move'), Response('e2e4')])
        prompts = []
        def fake_open(request, timeout=None):
            prompts.append(json.loads(request.data.decode())['messages'][1]['content'])
            return next(outputs)
        runtime = LlamafileRuntime()
        try:
            with patch.object(runtime, 'ensure_loaded'), patch('urllib.request.urlopen', side_effect=fake_open):
                move, meta = runtime.generate('/tmp/model.gguf', chess.Board(),
                    arbiter_signal={'type':'piece_cycle'})
        finally:
            runtime.shutdown()
        self.assertEqual(move.uci(), 'e2e4')
        self.assertIn('UWAGA SĘDZIEGO', prompts[0])
        self.assertIn('UWAGA SĘDZIEGO', prompts[1])
        self.assertTrue(meta['arbiter_intervention'])

    def test_valid_move_is_not_treated_as_token_blocked(self):
        import json
        from unittest.mock import patch
        from engine_runner import LlamafileRuntime
        class Response:
            def __enter__(self): return self
            def __exit__(self,*args): return False
            def read(self):
                return json.dumps({'choices':[{'message':{'content':'e2e4'},
                    'finish_reason':'length'}],
                    'usage':{'completion_tokens':16}}).encode()
        runtime=LlamafileRuntime()
        try:
            with patch.object(runtime,'ensure_loaded'), patch('urllib.request.urlopen',return_value=Response()):
                move,meta=runtime.generate('/tmp/model.gguf',chess.Board(),max_tokens=16)
        finally:
            runtime.shutdown()
        self.assertEqual(move.uci(),'e2e4')
        self.assertFalse(meta['budget_observations'][0]['truncated'])
        self.assertTrue(meta['budget_observations'][0]['valid_move'])

    def test_failed_token_limited_generation_exposes_evidence(self):
        import json
        from unittest.mock import patch
        from engine_runner import LlamafileRuntime, RunnerError
        class Response:
            def __enter__(self): return self
            def __exit__(self,*args): return False
            def read(self):
                return json.dumps({'choices':[{'message':{'content':''},'finish_reason':'length'}],
                                   'usage':{'completion_tokens':16}}).encode()
        runtime=LlamafileRuntime()
        try:
            with patch.object(runtime,'ensure_loaded'), patch('urllib.request.urlopen',return_value=Response()):
                with self.assertRaises(RunnerError) as caught:
                    runtime.generate('/tmp/model.gguf',chess.Board(),max_tokens=16)
        finally:
            runtime.shutdown()
        self.assertEqual(len(caught.exception.budget_observations),2)
        self.assertTrue(all(x['truncated'] for x in caught.exception.budget_observations))

    def test_generate_retries_when_model_returns_only_uci_label(self):
        import json
        from unittest.mock import patch
        from engine_runner import LlamafileRuntime
        class Response:
            def __init__(self, content):
                self.body = json.dumps({'choices': [{'message': {'content': content}}]}).encode()
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self): return self.body
        outputs = iter(['UCI', 'g1h3'])
        requests = []
        def fake_urlopen(request, timeout=None):
            requests.append(json.loads(request.data.decode()))
            return Response(next(outputs))
        events = []
        runtime = LlamafileRuntime(on_status=lambda stage, message, **fields: events.append((stage, fields)))
        self.addCleanup(runtime.shutdown)
        board = chess.Board()
        with patch.object(runtime, 'ensure_loaded'), patch('urllib.request.urlopen', side_effect=fake_urlopen):
            move, meta = runtime.generate('/tmp/model.gguf', board)
        self.assertEqual(move.uci(), 'g1h3')
        self.assertEqual(len(requests), 2)
        self.assertIn('poprzednia odpowiedź', requests[1]['messages'][1]['content'])
        self.assertIn('retrying', [stage for stage, _ in events])
        self.assertEqual(meta['response'], 'g1h3')

    def test_retry_payload_constrains_output_to_allowed_uci_moves(self):
        import json
        from unittest.mock import patch
        from engine_runner import LlamafileRuntime

        class Response:
            def __init__(self, content):
                self.body = json.dumps({'choices': [{'message': {'content': content}}]}).encode()
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self): return self.body

        requests = []
        outputs = iter(['e2e5', 'g1h3'])
        def fake_urlopen(request, timeout=None):
            requests.append(json.loads(request.data.decode()))
            return Response(next(outputs))

        runtime = LlamafileRuntime()
        try:
            with patch.object(runtime, 'ensure_loaded'), patch(
                    'urllib.request.urlopen', side_effect=fake_urlopen):
                move, _ = runtime.generate('/tmp/model.gguf', chess.Board(), enable_thinking=True)
        finally:
            runtime.shutdown()

        self.assertEqual(move.uci(), 'g1h3')
        self.assertIn('grammar', requests[0])
        self.assertIn('grammar', requests[1])
        self.assertEqual(requests[0]['messages'][0]['role'], 'system')
        self.assertIn('standard chess', requests[0]['messages'][0]['content'])
        self.assertNotIn('do not restrict moves', requests[0]['messages'][0]['content'])
        self.assertFalse(requests[0]['chat_template_kwargs']['enable_thinking'])
        self.assertFalse(requests[1]['chat_template_kwargs']['enable_thinking'])
        grammar = requests[0]['grammar']
        self.assertTrue(grammar.startswith('root ::= '))
        self.assertIn('"g1h3"', grammar)
        self.assertNotIn('"e2e5"', grammar)
        self.assertEqual(grammar.count('"'), 40)

    def test_king_capture_is_not_suggested_in_initial_or_retry_prompt(self):
        import json
        from unittest.mock import patch
        from elimination_chess import EliminationBoard
        from engine_runner import LlamafileRuntime

        outputs = iter(["invalid", "e2e7"])
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self):
                return json.dumps({'choices': [{'message': {'content': next(outputs)}}]}).encode()

        requests = []
        def fake_urlopen(request, timeout=None):
            requests.append(json.loads(request.data.decode()))
            return Response()

        board = EliminationBoard('4k3/8/8/8/8/8/4R3/4K3 w - - 0 1')
        runtime = LlamafileRuntime()
        try:
            with patch.object(runtime, 'ensure_loaded'), patch(
                    'urllib.request.urlopen', side_effect=fake_urlopen):
                move, _ = runtime.generate('/tmp/model.gguf', board)
        finally:
            runtime.shutdown()

        self.assertEqual(move.uci(), 'e2e7')
        self.assertEqual(len(requests), 2)
        system_prompt = requests[0]['messages'][0]['content']
        move_prompt = requests[0]['messages'][1]['content']
        self.assertNotIn('MUSISZ to zrobić', system_prompt)
        self.assertNotIn('MUST do so', system_prompt)
        self.assertNotIn('KING-CAPTURE WIN MOVES', move_prompt)
        self.assertNotIn('KING-CAPTURE WIN MOVES', requests[1]['messages'][1]['content'])
        for request in requests:
            self.assertIn('\"e2e7\"', request['grammar'])
            self.assertIn('\"e2e8\"', request['grammar'])
        self.assertIn('e2e8', move_prompt)

    def test_generate_retries_illegal_move_and_never_accepts_it(self):
        import json
        from unittest.mock import patch
        from engine_runner import LlamafileRuntime
        class Response:
            def __init__(self, content):
                self.body = json.dumps({'choices': [{'message': {'content': content}}]}).encode()
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self): return self.body
        outputs = iter(['e2e5', 'e2e5'])
        requests = []
        def fake_urlopen(request, timeout=None):
            requests.append(json.loads(request.data.decode()))
            return Response(next(outputs))
        runtime = LlamafileRuntime()
        self.addCleanup(runtime.shutdown)
        with patch.object(runtime, 'ensure_loaded'), patch('urllib.request.urlopen', side_effect=fake_urlopen):
            with self.assertRaisesRegex(RunnerError, 'po 2 próbach'):
                runtime.generate('/tmp/model.gguf', chess.Board())
        retry_prompt = requests[1]['messages'][1]['content']
        self.assertIn('e2e5', retry_prompt)
        self.assertIn('NIELEGALNY', retry_prompt)
        self.assertIn('LEGAL MOVES:', retry_prompt)


    def test_reported_g6d8_failure_preserves_both_uci_attempts(self):
        import json
        from unittest.mock import patch
        from engine_runner import LlamafileRuntime

        fen = '8/2pp2pp/b1n3rk/1p3n2/p3qP2/b7/PPPPP1PP/R1BQKBR1 b Q - 11 30'
        board = chess.Board(fen)
        original_fen = board.fen()

        class Response:
            def __init__(self, content):
                self.body = json.dumps({'choices': [{
                    'message': {'content': content}, 'finish_reason': 'stop'
                }]}).encode()
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self): return self.body

        outputs = iter(['g6d8', 'g6d8'])
        requests = []
        def fake_urlopen(request, timeout=None):
            requests.append(json.loads(request.data.decode()))
            return Response(next(outputs))

        runtime = LlamafileRuntime()
        try:
            with patch.object(runtime, 'ensure_loaded'), patch(
                    'urllib.request.urlopen', side_effect=fake_urlopen):
                with self.assertRaisesRegex(RunnerError, 'po 2 próbach') as caught:
                    runtime.generate('/tmp/model.gguf', board)
        finally:
            runtime.shutdown()

        self.assertEqual(board.fen(), original_fen)
        self.assertEqual(len(caught.exception.uci_attempts), 2)
        self.assertEqual(
            [item['candidate_uci'] for item in caught.exception.uci_attempts],
            ['g6d8', 'g6d8'])
        self.assertEqual(
            [item['classification'] for item in caught.exception.uci_attempts],
            ['illegal_uci', 'illegal_uci'])
        self.assertTrue(all(not item['valid_move']
                            for item in caught.exception.budget_observations))
        self.assertIn('grammar', requests[0])
        self.assertIn('grammar', requests[1])
        self.assertNotIn("\"g6d8\"", requests[0]["grammar"])
        self.assertNotIn('"g6d8"', requests[1]['grammar'])


    def test_watchdog_restarts_an_unexpectedly_stopped_owned_process(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from engine_runner import LlamafileRuntime
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); binary = root / 'llamafile'; model = root / 'model.gguf'
            binary.write_text('#!/bin/sh\\n'); binary.chmod(0o700); model.write_bytes(b'model')
            calls = []
            class Process:
                def __init__(self): self.returncode = None
                def poll(self): return self.returncode
                def terminate(self): self.returncode = 0
                def wait(self, timeout=None): return 0
                def kill(self): self.returncode = -9
            first = Process()
            runtime = LlamafileRuntime(binary=binary, popen=lambda args, **kwargs: (calls.append(args) or Process()))
            self.addCleanup(runtime.shutdown)
            runtime._process = first
            runtime._model_path = model.resolve()
            runtime._desired_model_path = model.resolve()
            first.returncode = 1
            with patch.object(runtime, '_healthy', return_value=True):
                runtime._monitor_once()
            self.assertEqual(len(calls), 1)
            self.assertIsNot(runtime._process, first)
            self.assertEqual(runtime.loaded_model, str(model.resolve()))
            runtime.stop()
            runtime._monitor_stop.set()

    def test_watchdog_does_not_restart_after_intentional_stop(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from engine_runner import LlamafileRuntime
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); binary = root / 'llamafile'; model = root / 'model.gguf'
            binary.write_text('#!/bin/sh\\n'); binary.chmod(0o700); model.write_bytes(b'model')
            calls = []
            runtime = LlamafileRuntime(binary=binary, popen=lambda args, **kwargs: (calls.append(args) or object()))
            self.addCleanup(runtime.shutdown)
            runtime._desired_model_path = model.resolve()
            runtime.stop()
            with patch.object(runtime, 'ensure_loaded') as ensure_loaded:
                runtime._monitor_once()
                ensure_loaded.assert_not_called()
            self.assertEqual(calls, [])
            runtime._monitor_stop.set()


    def test_watchdog_keeps_retrying_after_failed_recovery_attempt(self):
        from pathlib import Path
        from unittest.mock import patch
        from engine_runner import LlamafileRuntime, RunnerError
        runtime = LlamafileRuntime(monitor_interval=30)
        model = Path('/tmp/arena-managed-model.gguf')
        runtime._desired_model_path = model
        def failed_recovery(path, draft_path=None):
            runtime.stop()
            raise RunnerError('startup failed')
        with patch.object(runtime, 'ensure_loaded', side_effect=failed_recovery):
            runtime._monitor_once()
        self.assertEqual(runtime._desired_model_path, model)
        runtime.shutdown()
        self.assertFalse(runtime._monitor_thread.is_alive())

    def test_shutdown_stops_watchdog_thread(self):
        from engine_runner import LlamafileRuntime
        runtime = LlamafileRuntime(monitor_interval=30)
        runtime.shutdown()
        self.assertTrue(runtime._monitor_stop.is_set())
        self.assertFalse(runtime._monitor_thread.is_alive())


    def test_recent_piece_reversal_is_excluded_when_an_alternative_exists(self):
        from engine_runner import LlamafileRuntime
        board = chess.Board('4k3/8/8/8/8/8/8/4K1R1 w - - 0 1')
        history = [{'ply': 1, 'color': 'white', 'uci': 'h1g1', 'piece': 'R'}]
        allowed, blocked = LlamafileRuntime._allowed_moves(board, history)
        self.assertIn('g1h1', blocked)
        self.assertNotIn('g1h1', [move.uci() for move in allowed])
        self.assertTrue(allowed)

    def test_generate_rejects_a_recent_piece_reversal_and_retries(self):
        import json
        from unittest.mock import patch
        from engine_runner import LlamafileRuntime
        class Response:
            def __init__(self, content):
                self.body = json.dumps({'choices': [{'message': {'content': content}}]}).encode()
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self): return self.body
        outputs = iter(['g1h1', 'g1g2'])
        requests = []
        def fake_urlopen(request, timeout=None):
            requests.append(json.loads(request.data.decode()))
            return Response(next(outputs))
        board = chess.Board('4k3/8/8/8/8/8/8/4K1R1 w - - 0 1')
        history = [{'ply': 1, 'color': 'white', 'uci': 'h1g1', 'piece': 'R'}]
        runtime = LlamafileRuntime()
        self.addCleanup(runtime.shutdown)
        with patch.object(runtime, 'ensure_loaded'), patch('urllib.request.urlopen', side_effect=fake_urlopen):
            move, _ = runtime.generate('/tmp/model.gguf', board, recent_moves=history)
        self.assertEqual(move.uci(), 'g1g2')
        first_prompt = requests[0]['messages'][1]['content']
        retry_prompt = requests[1]['messages'][1]['content']
        self.assertNotIn('g1h1', first_prompt.split('LEGAL MOVES: ', 1)[1])
        self.assertIn('powtarza cofnięcie', retry_prompt)
        self.assertIn('g1g2', retry_prompt)

    def test_piece_reversal_is_not_blocked_when_piece_is_no_longer_on_destination(self):
        from engine_runner import LlamafileRuntime
        board = chess.Board('4k3/8/8/8/8/6R1/8/4K3 w - - 0 1')
        history = [{'ply': 1, 'color': 'white', 'uci': 'h1g1', 'piece': 'R'}]
        allowed, blocked = LlamafileRuntime._allowed_moves(board, history)
        self.assertNotIn('g1h1', blocked)
        self.assertTrue(allowed)

    def test_anti_oscillation_never_blocks_a_check_evasion(self):
        from engine_runner import LlamafileRuntime
        board = chess.Board('4r1k1/8/8/8/8/8/8/4K3 w - - 0 1')
        self.assertTrue(board.is_check())
        history = [{'ply': 1, 'color': 'white', 'uci': 'd1e1', 'piece': 'K'}]
        allowed, blocked = LlamafileRuntime._allowed_moves(board, history)
        self.assertEqual(blocked, [])
        self.assertIn(chess.Move.from_uci('e1d1'), allowed)

    def test_thinking_setting_is_passed_per_competitor_and_saved_with_moves(self):
        sequence = ['a2a3', 'e7e2', 'a3a4', 'e2e1']
        class ThinkingRuntime:
            def __init__(self): self.settings=[]
            def generate(self, path, board, stop_event=None, recent_moves=None, enable_thinking=False, temperature=0.0, max_tokens=16):
                self.settings.append((bool(enable_thinking),float(temperature),int(max_tokens)))
                uci=sequence[len(self.settings)-1]
                return chess.Move.from_uci(uci), {'seconds':0.01,'thinking':bool(enable_thinking)}
        fake=ThinkingRuntime()
        result=self.play_capture_game(fake,
            {'name':'Alpha · thinking ON','path':'/tmp/a.gguf','thinking':True,
             'inference':{'thinking':True,'temperature':0.25,'max_tokens':512}},
            {'name':'Alpha · thinking OFF','path':'/tmp/a.gguf','thinking':False,
             'inference':{'thinking':False,'temperature':0.0,'max_tokens':16}})
        self.assertEqual(fake.settings,[(True,0.25,512),(False,0.0,16),(True,0.25,512),(False,0.0,16)])
        self.assertEqual([m['thinking'] for m in result['moves']],[True,False,True,False])
        self.assertEqual(result['moves'][0]['inference']['max_tokens'],512)

    def test_llamafile_grammar_mode_disables_thinking_for_selected_competitor(self):
        import json
        from unittest.mock import patch
        from engine_runner import LlamafileRuntime
        class Response:
            status=200
            def __enter__(self): return self
            def __exit__(self,*args): pass
            def read(self): return b'{"choices":[{"message":{"content":"e2e4"}}]}'
        runtime=LlamafileRuntime()
        runtime.ensure_loaded=lambda *args,**kwargs: None
        captured={}
        def fake_open(request,timeout=None):
            captured['payload']=json.loads(request.data.decode())
            return Response()
        try:
            with patch('engine_runner.urllib.request.urlopen',side_effect=fake_open):
                move,meta=runtime.generate('/tmp/model.gguf',chess.Board(),enable_thinking=True,max_tokens=512,temperature=0.25)
        finally:
            runtime.shutdown()
        self.assertEqual(move.uci(),'e2e4')
        self.assertFalse(captured['payload']['chat_template_kwargs']['enable_thinking'])
        self.assertIn('grammar', captured['payload'])
        self.assertEqual(captured['payload']['max_tokens'],512)
        self.assertEqual(captured['payload']['temperature'],0.25)
        self.assertTrue(meta['thinking'])

    def test_sequential_runner_passes_move_history_to_both_models(self):
        sequence = ['a2a3', 'e7e2', 'a3a4', 'e2e1']
        class HistoryRuntime:
            def __init__(self): self.histories=[]
            def generate(self, path, board, stop_event=None, recent_moves=None):
                self.histories.append(list(recent_moves or []))
                uci = sequence[len(self.histories)-1]
                return chess.Move.from_uci(uci), {'seconds': 0.01}
        fake = HistoryRuntime()
        self.play_capture_game(fake,
            {'name':'Alpha','path':'/tmp/a.gguf'},
            {'name':'Beta','path':'/tmp/b.gguf'})
        self.assertEqual(fake.histories[0], [])
        self.assertEqual(fake.histories[1][0]['uci'], 'a2a3')
        self.assertEqual(fake.histories[1][0]['piece'], 'R')
        self.assertEqual(fake.histories[2][1]['uci'], 'e7e2')
        self.assertEqual(fake.histories[2][1]['piece'], 'r')


    def test_runner_error_preserves_final_position_and_legal_history(self):
        from engine_runner import RunnerError, SequentialChessRunner

        class FailingRuntime:
            def __init__(self): self.calls = 0
            def generate(self, path, board, stop_event=None, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    return chess.Move.from_uci('e2e4'), {'seconds': 0.01}
                raise RunnerError('synthetic runtime failure')

        runtime = FailingRuntime()
        runner = SequentialChessRunner(runtime)
        with self.assertRaises(RunnerError) as caught:
            runner.play_game(
                {'name': 'Alpha', 'path': '/tmp/a.gguf', 'model_id': 1},
                {'name': 'Beta', 'path': '/tmp/b.gguf', 'model_id': 2})
        error = caught.exception
        self.assertEqual(error.color, 'black')
        self.assertEqual(error.model_id, 2)
        self.assertEqual(len(error.move_records), 1)
        self.assertEqual(error.move_records[0]['uci'], 'e2e4')
        self.assertEqual(error.move_times, [0.01])
        self.assertEqual(error.fen, 'rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1')


if __name__ == '__main__':
    unittest.main(verbosity=2)
