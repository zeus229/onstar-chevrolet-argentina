"""Temporal recovery with fake clock/transport only. No HA or GM required."""
import concurrent.futures
from contextlib import closing
import importlib.util
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

SOURCE = Path(__file__).resolve().parents[1] / 'custom_components/onstar_uy/client.py'
spec = importlib.util.spec_from_file_location('recovery_client', SOURCE)
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)
VIN = '1G1AA1AA1A1000001'


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'engine.sqlite'
        self.journal = client.EngineJournal.initialize(self.path)
        self.now = 10000.0
        clock = patch.object(client.time, 'time', side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def make_client(self, responses=()):
        c = client.OnStarClient('fake', 'fake', 'fake', 'fake')
        c.configure_engine_storage(self.path)
        c._token, c._expires = 'fake', time.monotonic() + 1000
        c.login = Mock(side_effect=AssertionError('no authentication allowed'))
        c._request = Mock(side_effect=list(responses))
        return c

    def command(self, c, action='start_engine', **kwargs):
        return c.control(VIN, action, engine_start_enabled=True, **kwargs)

    def pending(self, responses=((202, '{"requestId":"fake/id"}'),)):
        c = self.make_client(responses)
        clock = [time.monotonic()]
        remember = c._engine_journal.remember_request
        def exhaust(*args):
            remember(*args)
            clock[0] += client.ENGINE_MAX_BUDGET + 1
        with patch.object(c._engine_journal, 'remember_request', side_effect=exhaust), \
                patch.object(client.time, 'monotonic', side_effect=lambda: clock[0]):
            with self.assertRaises(client.OnStarError):
                self.command(c)
        return c

    def test_timeout_restart_offline_expiration_no_replay_then_explicit_cancel(self):
        c = self.pending()
        attempt = self.journal.inspect(VIN)[0][0]
        replacement = self.make_client()
        self.now += client.ENGINE_UNCERTAINTY_WINDOW - 1
        with self.assertRaises(client.OnStarError):
            self.command(replacement, 'cancel_engine_start')
        replacement._request.assert_not_called()
        self.now += 1
        # No HA and no provider needed, including when expiration occurred offline.
        self.assertEqual(replacement.recover_engine(VIN), 'PRECAUCION_FINALIZADA_MOTOR_NO_VERIFICADO')
        self.assertEqual(self.journal.inspect(VIN)[0], (attempt, 'start_engine', 'fake/id', 1))
        replacement._request.assert_not_called()
        replacement.login.assert_not_called()
        replacement._request.side_effect = [(202, '{"requestId":"new"}'), (200, '{"status":"SUCCESS"}')]
        self.command(replacement, 'cancel_engine_start')
        self.assertEqual(len(self.journal.inspect(VIN)), 2)
        self.assertEqual(c._request.call_count, 1)
        self.assertEqual(sum(x.kwargs.get('method') == 'POST' for x in replacement._request.call_args_list), 1)

    def test_new_click_lazily_expires_without_sensor_or_recovery_call(self):
        self.pending()
        self.now += client.ENGINE_UNCERTAINTY_WINDOW + 100
        replacement = self.make_client([(202, '{"requestId":"new"}'), (200, '{"status":"SUCCESS"}')])
        self.command(replacement)
        self.assertEqual([r[3] for r in self.journal.inspect(VIN)], [2, 1])

    def test_network_exception_and_ambiguous_rejection_recover_without_ids(self):
        for failure in (OSError('private'), RuntimeError('private'), (500, '{}'),
                        (429, '{}'), (408, '{}'), (202, '{}')):
            with self.subTest(failure=type(failure).__name__):
                c = self.pending([failure])
                self.assertEqual(self.journal.inspect(VIN)[0][2:], (None, 0))
                self.now += client.ENGINE_UNCERTAINTY_WINDOW
                self.journal.recover_local(VIN)
                self.assertEqual(self.journal.inspect(VIN)[0][3], 1)
                self.assertEqual(c._request.call_count, 1)

    def test_explicit_rejection_distinct_from_uncertain_no_retry(self):
        for failure in ((400, '{}'), (404, '{}'), (422, '{}')):
            c = self.make_client([failure])
            with self.assertRaises(client.OnStarRejectedError):
                self.command(c)
            self.assertEqual(self.journal.inspect(VIN)[0][3], 1)
            self.assertEqual(c._request.call_count, 1)
        c = self.make_client([(202, '{"requestId":"failed"}'), (200, '{"status":"FAILED"}')])
        with self.assertRaises(client.OnStarRejectedError):
            self.command(c)
        self.assertEqual(self.journal.inspect(VIN)[0][2:], ('failed', 1))
        self.assertEqual(c._request.call_count, 2)

    def test_auth_rejection_keeps_auth_type_and_never_reauthenticates_or_replays(self):
        for status in (401, 403):
            c = self.make_client([(status, '{}')])
            with self.assertRaises(client.OnStarAuthError):
                self.command(c)
            self.assertEqual(self.journal.inspect(VIN)[0][3], 1)
            self.assertIsNone(c._token)
            c.login.assert_not_called()
            self.assertEqual(c._request.call_count, 1)

    def test_known_id_on_http_rejection_is_uncertain_and_get_uses_original_id(self):
        self.pending([(400, '{"requestId":"original/id"}')])
        replacement = self.make_client([(200, '{"status":"SUCCESS"}')])
        self.assertEqual(replacement.recover_engine(VIN), 'SUCCESS')
        self.assertEqual(replacement._request.call_args.args[0],
                         '/veh/cmd/v3/history/start/requests/original%2Fid')
        self.assertEqual(self.journal.inspect(VIN)[0][3], 0)
        self.assertNotIn('method', replacement._request.call_args.kwargs)

    def test_legacy_pending_without_timestamps_imports_full_window_once(self):
        # Exact original version-1 schema; no auxiliary table and no timestamp.
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('INSERT INTO attempts VALUES (?,?,?,?,?)', ('legacy', VIN, 'start_engine', None, 0))
        self.journal.recover_local(VIN)
        self.assertEqual(self.journal.inspect(VIN)[0][3], 0)
        self.now += client.ENGINE_UNCERTAINTY_WINDOW - 1
        client.EngineJournal(self.path).recover_local(VIN)
        self.assertEqual(self.journal.inspect(VIN)[0][3], 0)
        self.now += 1
        self.journal.recover_local(VIN)
        self.assertEqual(self.journal.inspect(VIN)[0][3], 1)

    def test_clock_rollback_restarts_full_precaution_not_early_expiry(self):
        self.pending()
        self.now -= 100
        self.journal.recover_local(VIN)
        self.now += client.ENGINE_UNCERTAINTY_WINDOW - 1
        self.journal.recover_local(VIN)
        self.assertEqual(self.journal.inspect(VIN)[0][3], 0)
        self.now += 1
        self.journal.recover_local(VIN)
        self.assertEqual(self.journal.inspect(VIN)[0][3], 1)

    def test_corrupt_window_fails_closed_and_missing_window_does_not_bypass(self):
        self.pending()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE engine_windows SET expires_at='bad'")
        c = self.make_client()
        with self.assertRaises(client.OnStarError):
            self.command(c)
        c._request.assert_not_called()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('DROP TABLE engine_windows')
        self.now += 100000
        with self.assertRaises(client.OnStarError):
            self.command(c)
        self.assertEqual(self.journal.inspect(VIN)[0][3], 0)
        self.now += client.ENGINE_UNCERTAINTY_WINDOW
        self.journal.recover_local(VIN)
        self.assertEqual(self.journal.inspect(VIN)[0][3], 1)

    def test_surviving_worker_blocks_even_after_window_and_reload(self):
        c = self.make_client()
        entered, release = threading.Event(), threading.Event()
        def request(path, **kwargs):
            entered.set()
            if not release.wait(3):
                raise AssertionError('test did not release worker')
            raise OSError('fake connection lost')
        c._request.side_effect = request
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(self.command, c)
            try:
                self.assertTrue(entered.wait(1))
                self.now += client.ENGINE_UNCERTAINTY_WINDOW + 100
                replacement = self.make_client()
                with self.assertRaises(client.OnStarError):
                    self.command(replacement)
                with self.assertRaises(client.OnStarError):
                    self.journal.recover_local(VIN)
                c.request_engine_revocation()
                replacement._request.assert_not_called()
            finally:
                release.set()
            with self.assertRaises(client.OnStarError):
                future.result(timeout=2)
        # Exit anchors a new full precaution; expiry during execution is not release.
        self.journal.recover_local(VIN)
        self.assertEqual(self.journal.inspect(VIN)[0][3], 0)
        self.now += client.ENGINE_UNCERTAINTY_WINDOW
        self.journal.recover_local(VIN)
        self.assertEqual(self.journal.inspect(VIN)[0][3], 1)
        self.assertEqual(c._request.call_count, 1)

    def test_post_dispatch_journal_wait_has_deadline_and_preserves_marker(self):
        c = self.make_client()
        entered, release, held = threading.Event(), threading.Event(), threading.Event()
        def holder():
            with client._journal_access(self.path):
                held.set()
                release.wait(3)
        def transport(path, **kwargs):
            entered.set()
            thread.start()
            self.assertTrue(held.wait(1))
            return 202, '{"requestId":"fake"}'
        thread = threading.Thread(target=holder)
        c._request.side_effect = transport
        started = time.monotonic()
        try:
            with patch.object(client, 'ENGINE_STORAGE_WAIT', 0.1):
                with self.assertRaises(client.OnStarError):
                    self.command(c)
            self.assertLess(time.monotonic() - started, 1)
        finally:
            release.set()
            thread.join(2)
        self.assertEqual(self.journal.inspect(VIN)[0][2:], (None, 0))
        self.assertEqual(c._request.call_count, 1)

    def test_denied_click_commits_legacy_timestamp_without_ha(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('INSERT INTO attempts VALUES (?,?,?,?,?)', ('legacy', VIN, 'start_engine', None, 0))
        c = self.make_client()
        with self.assertRaises(client.OnStarError):
            self.command(c)
        self.now += client.ENGINE_UNCERTAINTY_WINDOW
        c._request.side_effect = [(202, '{"requestId":"new"}'), (200, '{"status":"SUCCESS"}')]
        self.command(c)
        self.assertEqual([r[3] for r in self.journal.inspect(VIN)], [2, 1])

    def test_process_death_then_offline_expiration_without_replay(self):
        import subprocess
        import sys
        helper = Path(__file__).with_name('fake_engine_crash.py')
        for action in ('start_engine', 'cancel_engine_start'):
            for phase in ('after_reserve', 'during_post', 'after_post', 'after_request_id', 'history', 'before_close'):
                with self.subTest(action=action, phase=phase):
                    result = subprocess.run([sys.executable, '-B', str(helper), str(SOURCE), str(self.path),
                                             phase, action, VIN], capture_output=True, text=True, timeout=5)
                    self.assertEqual(result.returncode, 71, result.stderr)
                    with closing(sqlite3.connect(self.path)) as db:
                        self.now = db.execute('SELECT max(expires_at) FROM engine_windows').fetchone()[0]
                    replacement = self.make_client()
                    self.assertEqual(replacement.recover_engine(VIN), 'PRECAUCION_FINALIZADA_MOTOR_NO_VERIFICADO')
                    self.assertEqual(self.journal.inspect(VIN)[0][3], 1)
                    replacement._request.assert_not_called()
                    replacement.login.assert_not_called()
                    posts = Path(str(self.path) + '.fake-posts')
                    self.assertEqual(len(posts.read_text().splitlines()) if posts.exists() else 0,
                                     0 if phase == 'after_reserve' else 1)
                    if posts.exists():
                        posts.unlink()

    def test_success_storage_wait_is_bounded_and_preserves_id_for_recovery(self):
        c = self.make_client()
        held, release = threading.Event(), threading.Event()
        def holder():
            with client._journal_access(self.path):
                held.set()
                release.wait(3)
        thread = threading.Thread(target=holder)
        def transport(path, **kwargs):
            if kwargs.get('method') == 'POST':
                return 202, '{"requestId":"fake/id"}'
            thread.start()
            self.assertTrue(held.wait(1))
            return 200, '{"status":"SUCCESS"}'
        c._request.side_effect = transport
        started = time.monotonic()
        try:
            with patch.object(client, 'ENGINE_STORAGE_WAIT', 0.1):
                with self.assertRaises(client.OnStarError):
                    self.command(c)
            self.assertLess(time.monotonic() - started, 1)
        finally:
            release.set()
            thread.join(2)
        self.assertEqual(self.journal.inspect(VIN)[0][2:], ('fake/id', 0))
        self.assertEqual(c._request.call_count, 2)
        self.now += client.ENGINE_UNCERTAINTY_WINDOW
        replacement = self.make_client()
        replacement.recover_engine(VIN)
        replacement._request.assert_not_called()

    def test_default_budget_accepts_two_minute_provider_execution(self):
        c = self.make_client()
        elapsed = [0.0]
        gets = []
        def request(path, **kwargs):
            if kwargs.get('method') == 'POST':
                return 202, '{"requestId":"slow"}'
            gets.append(path)
            if len(gets) == 1:
                elapsed[0] += 120
                self.now += 120
                return 200, '{"status":"PENDING"}'
            return 200, '{"status":"SUCCESS"}'
        def sleep(seconds):
            elapsed[0] += seconds
            self.now += seconds
        c._request.side_effect = request
        with patch.object(client.time, 'monotonic', side_effect=lambda: elapsed[0]), \
                patch.object(client.time, 'sleep', side_effect=sleep):
            self.assertEqual(self.command(c), 'PROVEEDOR_CONFIRMADO_MOTOR_NO_VERIFICADO')
        self.assertEqual(len(gets), 2)
        self.assertEqual(self.journal.estimated_session_end(VIN), self.now + 900)
        self.assertEqual(c._request.call_count, 3)

    def test_engine_budget_cannot_be_extended_indefinitely(self):
        c = self.make_client()
        with patch.object(c, '_control', side_effect=client.OnStarError('fake')) as control:
            with self.assertRaises(client.OnStarError):
                self.command(c, timeout=1000000)
        self.assertEqual(control.call_args.args[2], 180)
        c._request.assert_not_called()

    def test_poll_sleep_capped_by_deadline(self):
        c = self.make_client()
        c._request.side_effect = lambda path, **kw: ((202, '{"requestId":"fake"}')
            if kw.get('method') == 'POST' else (200, '{"status":"PENDING"}'))
        real_sleep = time.sleep
        sleeps = []
        def bounded_sleep(seconds):
            sleeps.append(seconds)
            real_sleep(seconds)
        with patch.object(client.time, 'sleep', side_effect=bounded_sleep):
            with self.assertRaises(client.OnStarError):
                self.command(c, timeout=0.02, interval=100000)
        self.assertTrue(sleeps)
        self.assertTrue(all(0 <= seconds <= 0.02 for seconds in sleeps))
        self.assertEqual(sum(x.kwargs.get('method') == 'POST' for x in c._request.call_args_list), 1)
