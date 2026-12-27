import unittest
from unittest.mock import patch
import server


class ExecutionProgressTests(unittest.TestCase):
    def setUp(self):
        self.status = {'stage': 'idle', 'events': []}
        self.patch = patch.object(server, 'live_status', self.status)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        log = patch.object(server, '_append_jsonl')
        log.start()
        self.addCleanup(log.stop)

    def test_same_stage_keeps_start_time(self):
        with patch.object(server.time, 'time', side_effect=[10, 20, 30]):
            server.set_live('model_loading', 'loading', model='A')
            server.set_live('model_loading', 'still loading', model='A')
            self.assertEqual(self.status['stage_started_at'], 10)
            self.assertEqual(self.status['updated_at'], 20)
            server.set_live('model_ready', 'ready', model='A')
            self.assertEqual(self.status['stage_started_at'], 30)

    def test_new_model_resets_stage_clock(self):
        with patch.object(server.time, 'time', side_effect=[10, 20]):
            server.set_live('model_loading', 'loading', model='A')
            server.set_live('model_loading', 'loading', model='B')
        self.assertEqual(self.status['stage_started_at'], 20)

    def test_control_test_clears_previous_pair(self):
        server.set_live('game_running', 'running', pairing_id=9, white='A',
                        black='B', moves=[{'uci': 'e2e4'}], question_no=3)
        server.set_live('passkey_prepare', 'test', model='C',
                        execution_phase='model_test')
        self.assertIsNone(self.status.get('pairing_id'))
        self.assertIsNone(self.status.get('question_no'))
        self.assertEqual(self.status['moves'], [])
        self.assertEqual(self.status['execution_phase'], 'model_test')

    def test_new_pair_clears_previous_error(self):
        server.set_live('error', 'failed', error='old', model='A')
        server.set_live('game_prepare', 'prepare', pairing_id=10,
                        execution_phase='game', moves=[])
        self.assertIsNone(self.status.get('error'))
        self.assertIsNone(self.status.get('model'))
        self.assertEqual(self.status['pairing_id'], 10)



class DownloadProgressTests(unittest.TestCase):
    def test_rate_limit_and_final_update(self):
        from model_store import _progress_reporter
        received = []
        with patch('model_store.time.monotonic', side_effect=[0, .1, 1.1, 1.2]):
            report = _progress_reporter(lambda n, t: received.append((n, t)), 100)
            report(0, force=True)
            report(5)
            report(50)
            report(100, force=True)
        self.assertEqual(received, [(0, 100), (50, 100), (100, 100)])

    def test_progress_callback_failure_does_not_abort_download(self):
        from model_store import _progress_reporter
        def fail(*args):
            raise RuntimeError('telemetry failure')
        _progress_reporter(fail, 100)(0, force=True)

    def test_download_fields_cleared(self):
        with patch.object(server, 'live_status', {'stage':'idle','events':[]}), patch.object(server, '_append_jsonl'):
            server.set_live('model_downloading', 'download', download_received_bytes=4, download_total_bytes=10, asset_kind='draft')
            server.set_live('model_verifying', 'verify', asset_kind='draft')
            self.assertNotIn('download_received_bytes', server.live_status)
            server.set_live('model_loading', 'loading')
            self.assertNotIn('asset_kind', server.live_status)


class GameLifecycleTests(unittest.TestCase):
    def test_reservation_is_not_active_and_resume_is_explicit(self):
        with patch.object(server, 'live_status', {'stage':'idle','events':[]}), patch.object(server, '_append_jsonl'):
            for stage, expected in [('game_prepare','preparing'), ('model_loading','preparing'),
                                    ('game_ready','preparing'), ('game_running','active'),
                                    ('generating','active'), ('stopped','paused'),
                                    ('game_resume_prepare','preparing'), ('game_resumed','active'),
                                    ('game_finished','finished'), ('pairing_select','none')]:
                server.set_live(stage, stage)
                self.assertEqual(server.live_status['game_state'], expected, stage)

    def test_game_is_active_again_after_a_wait_for_a_phone(self):
        for stage in ('generating', 'move_played'):
            with patch.object(server, 'live_status', {'stage':'idle','events':[]}), patch.object(server, '_append_jsonl'):
                server.set_live('game_prepare', 'x', execution_phase='game')
                server.set_live('game_running', 'x')
                server.set_live('waiting_for_phones', 'x')
                self.assertEqual(server.live_status['game_state'], 'preparing')
                server.set_live(stage, 'x')
                self.assertEqual(server.live_status['game_state'], 'active', stage)

    def test_executor_and_resources_are_explicit(self):
        with patch.object(server, 'live_status', {'stage':'generating','execution_phase':'game','events':[{}]}), patch.object(server, '_local_execution_resources', return_value={'cpu_load_1m':1.5}):
            state = server.get_live()
        self.assertEqual(state['executor'], 'local')
        self.assertEqual(state['remote_worker_status'], 'unavailable')
        self.assertEqual(state['local_resources']['cpu_load_1m'], 1.5)


class LocalResourceSampleTests(unittest.TestCase):
    def test_host_cpu_uses_two_snapshots_and_ignores_guest_ticks(self):
        before = (100, 0, 10, 500, 0, 0, 0, 0)
        after = (120, 0, 20, 560, 10, 0, 0, 0)
        self.assertEqual(server._host_cpu_percent(before, after), 30.0)
        self.assertIsNone(server._host_cpu_percent(after, before))
        self.assertIsNone(server._host_cpu_percent(after, after))
        self.assertIsNone(server._host_cpu_percent(None, after))

    def test_snapshot_is_shared_for_five_seconds_and_preserves_zero_and_unknown(self):
        memory = {'MemTotal': 8 * 1048576, 'MemAvailable': 2 * 1048576,
                  'SwapTotal': 0, 'SwapFree': 0}
        cpu = (10, 0, 10, 70, 10, 0, 0, 0)
        next_cpu = (20, 0, 30, 130, 20, 0, 0, 0)
        with (
            patch.object(server, '_local_resource_measurement', None),
            patch.object(server.time, 'monotonic', side_effect=[10, 14.9, 15]),
            patch.object(server.time, 'time', side_effect=[100, 105]),
            patch.object(server.time, 'process_time', side_effect=[20, 26]),
            patch.object(server, '_read_host_cpu', side_effect=[cpu, next_cpu]) as read_cpu,
            patch.object(server, '_read_host_memory', side_effect=[memory, {}]),
            patch.object(server.shutil, 'disk_usage', side_effect=OSError) as usage,
        ):
            first = server._local_execution_resources()
            self.assertIsNone(first['host_cpu_percent'])
            self.assertEqual(first['memory_used_mib'], 6)
            self.assertEqual(first['swap_used_bytes'], 0)
            self.assertIsNone(first['model_disk_free_bytes'])
            first['observed_at'] = -1
            cached = server._local_execution_resources()
            self.assertEqual(cached['observed_at'], 100)
            last = server._local_execution_resources()
        self.assertEqual(last['observed_at'], 105)
        self.assertEqual(last['sample_window_seconds'], 5)
        self.assertEqual(last['host_cpu_percent'], 30)
        self.assertEqual(last['panel_process_cpu_percent'], 120)
        self.assertIsNone(last['memory_available_mib'])
        self.assertIsNone(last['swap_total_bytes'])
        self.assertEqual(read_cpu.call_count, 2)
        self.assertEqual(usage.call_count, 2)
        usage.assert_called_with(server.MODEL_DIR)
