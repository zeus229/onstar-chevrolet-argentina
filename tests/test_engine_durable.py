"""Automatic internal one-shot admission. Fake identifiers/transport only, no GM I/O."""
import concurrent.futures
from contextlib import closing
import importlib.util
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

SOURCE = Path(__file__).resolve().parents[1] / 'custom_components/onstar_uy/client.py'
spec = importlib.util.spec_from_file_location('durable_client', SOURCE)
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)
VIN, OTHER = '1G1AA1AA1A1000001', '1G1AA1AA1A1000002'
ACTIONS = ('start_engine', 'cancel_engine_start')
ACK = 'VERIFIQUE PRESENCIALMENTE Y RECONCILIE LA ORDEN'


class DurableEngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'engine.sqlite'
        self.journal = client.EngineJournal.initialize(self.path)

    def make_client(self, account='fake-A'):
        c = client.OnStarClient(account, 'fake-password', 'fake-key', 'fake-device')
        c.configure_engine_storage(self.path)
        c._token, c._expires = 'fake-token', time.monotonic() + 1000
        c._request = Mock(side_effect=lambda path, **kw: (
            (202, '{"requestId":"fake/request"}') if kw.get('method') == 'POST'
            else (200, '{"status":"SUCCESS"}')))
        c.login = Mock(side_effect=AssertionError('No real login allowed'))
        return c

    def command(self, c, action='start_engine', vin=VIN, **kw):
        return c.control(vin, action, engine_start_enabled=True, **kw)

    def reconcile(self, vin=VIN):
        self.journal.reconcile(vin, self.journal.inspect(vin)[0][0], acknowledgement=ACK)

    def assert_blocked(self, c, vin=VIN):
        for action in ACTIONS:
            with self.assertRaises(client.OnStarError):
                self.command(c, action, vin)

    def pending(self, c, action='start_engine', vin=VIN):
        # Simulate exhaustion AFTER durable requestId, rather than using a zero
        # budget (which must now prevent the POST itself).
        clock = [time.monotonic()]
        remember = c._engine_journal.remember_request
        def exhaust(*args):
            remember(*args)
            clock[0] += client.ENGINE_MAX_BUDGET + 1
        with patch.object(c._engine_journal, 'remember_request', side_effect=exhaust), \
                patch.object(client.time, 'monotonic', side_effect=lambda: clock[0]):
            with self.assertRaises(client.OnStarError):
                self.command(c, action, vin)

    def test_no_implicit_storage_private_control_bypass_or_persistent_arm(self):
        c = self.make_client()
        self.assertFalse(hasattr(c, 'arm_engine_once'))
        with self.assertRaises(client.OnStarError):
            c._control(VIN, 'start_engine', 1, 1)
        c._request.assert_not_called()
        c.configure_engine_storage(self.path.with_name('missing.sqlite'))
        self.assert_blocked(c)
        self.assertFalse(self.path.with_name('missing.sqlite').exists())
        with self.assertRaises(FileExistsError):
            client.EngineJournal.initialize(self.path)

    def test_normal_clicks_admit_internally_without_manual_arm_and_keep_history(self):
        c = self.make_client()
        for action in ACTIONS:
            self.assertEqual(self.command(c, action), 'PROVEEDOR_CONFIRMADO_MOTOR_NO_VERIFICADO')
            attempt, *details = self.journal.inspect(VIN)[0]
            self.assertEqual(tuple(details), (action, 'fake/request', 2))
            with closing(sqlite3.connect(self.path)) as db:
                self.assertEqual(db.execute("SELECT outcome FROM engine_windows WHERE attempt=?",
                                            (attempt,)).fetchone(), ('confirmed',))
        replacement = self.make_client('fake-B')
        self.command(replacement)
        self.assertEqual(len(self.journal.inspect(VIN)), 3)
        self.assertTrue(all(row[3] == 2 for row in self.journal.inspect(VIN)))
        self.assertEqual(c._request.call_count, 4)
        self.assertEqual(replacement._request.call_count, 2)

    def test_timeout_remains_pending_across_accounts_restart_and_reauth(self):
        for action in ACTIONS:
            c = self.make_client()
            self.pending(c, action)
            row = self.journal.inspect(VIN)[0]
            self.assertEqual(row[1:], (action, 'fake/request', 0))
            with closing(sqlite3.connect(self.path)) as db:
                self.assertEqual(db.execute("SELECT outcome FROM engine_windows WHERE attempt=?",
                                            (row[0],)).fetchone(), ('uncertain',))
            self.assert_blocked(c)
            self.assertEqual(c._request.call_count, 1)
            c.revoke_engine()
            replacement = self.make_client('fake-B')
            self.assert_blocked(replacement)
            replacement._request.assert_not_called()
            self.reconcile()

    def test_canonical_vin_shared_between_accounts_and_independent_units(self):
        a, b = self.make_client(), self.make_client('fake-B')
        self.pending(a, vin=' ' + VIN.lower() + ' ')
        self.assert_blocked(b)
        b._request.assert_not_called()
        self.command(b, 'cancel_engine_start', OTHER)
        self.assertEqual(self.journal.inspect(OTHER)[0][3], 2)
        self.assertEqual(self.journal.inspect(VIN)[0][3], 0)

    def test_reconciliation_exact_ack_and_attempt_no_network_or_automatic_command(self):
        c = self.make_client()
        self.pending(c)
        attempt = self.journal.inspect(VIN)[0][0]
        for target, ack in [(attempt, ''), ('wrong-attempt', ACK)]:
            with self.assertRaises(client.OnStarError):
                self.journal.reconcile(VIN, target, acknowledgement=ack)
        self.assertEqual(self.journal.inspect(VIN)[0][3], 0)
        c._request.reset_mock()
        self.reconcile()
        c._request.assert_not_called()
        self.assertEqual(self.journal.inspect(VIN)[0][3], 1)
        # Only a NEW explicit invocation, not recovery itself, can admit again.
        self.command(c, 'cancel_engine_start')
        rows = self.journal.inspect(VIN)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][2:], ('fake/request', 1))
        self.assertEqual(c._request.call_count, 2)

    def test_recovery_is_get_only_never_login_resolve_or_resend(self):
        c = self.make_client()
        self.pending(c)
        replacement = self.make_client()
        self.assertEqual(replacement.recover_engine(VIN), 'SUCCESS')
        call = replacement._request.call_args
        self.assertEqual(call.args, ('/veh/cmd/v3/history/start/requests/fake%2Frequest',))
        self.assertNotIn('method', call.kwargs)
        self.assertEqual(self.journal.inspect(VIN)[0][3], 0)
        self.assert_blocked(replacement)
        replacement._token = None
        with self.assertRaises(client.OnStarAuthError):
            replacement.recover_engine(VIN)
        replacement.login.assert_not_called()
        self.assertEqual(replacement._request.call_count, 1)
        replacement._token = 'fake-token'
        for response in [(500, 'PRIVATE'), (200, '{}'), OSError('PRIVATE')]:
            replacement._request.side_effect = response if isinstance(response, Exception) else [response]
            with self.assertRaises(client.OnStarError) as error:
                replacement.recover_engine(VIN)
            self.assertNotIn('PRIVATE', str(error.exception))
        self.assertEqual(self.journal.inspect(VIN)[0][3], 0)

    def test_corrupt_missing_and_invalid_schema_fail_closed(self):
        for damage in ('missing', 'corrupt', 'schema', 'row'):
            with self.subTest(damage=damage):
                c = self.make_client()
                original = self.path.read_bytes()
                if damage == 'missing':
                    self.path.unlink()
                elif damage == 'corrupt':
                    self.path.write_bytes(b'not a sqlite database')
                else:
                    with closing(sqlite3.connect(self.path)) as db, db:
                        if damage == 'schema':
                            db.execute('PRAGMA user_version=99')
                        else:
                            db.execute("INSERT INTO attempts VALUES ('bad', 'not-vin', 'start_engine', NULL, 0)")
                self.assert_blocked(c)
                c._request.assert_not_called()
                self.path.write_bytes(original)  # fictitious test ledger only

    def test_write_commit_and_prepost_verification_failures_prevent_post(self):
        real_connect = sqlite3.connect
        for phase in ('insert', 'commit', 'verify'):
            with self.subTest(phase=phase):
                c = self.make_client()
                if phase == 'verify':
                    context = patch.object(c._engine_journal, 'inspect', side_effect=client.OnStarError('PRIVATE'))
                else:
                    class BrokenConnection(sqlite3.Connection):
                        def execute(self, sql, parameters=()):
                            if phase == 'insert' and sql.startswith('INSERT'):
                                raise sqlite3.OperationalError('PRIVATE')
                            return super().execute(sql, parameters)
                        def commit(self):
                            if phase == 'commit':
                                raise sqlite3.OperationalError('PRIVATE')
                            return super().commit()
                    context = patch.object(client.sqlite3, 'connect', side_effect=lambda *a, **k:
                        real_connect(*a, **k, factory=BrokenConnection))
                with context:
                    self.assert_blocked(c)
                c._request.assert_not_called()
                if self.journal.inspect(VIN):
                    self.reconcile()
        c = self.make_client()
        with closing(sqlite3.connect(self.path)) as blocker, blocker:
            blocker.execute('BEGIN IMMEDIATE')
            self.assert_blocked(c)
        c._request.assert_not_called()

    def test_request_id_or_completion_write_failure_keeps_pending_no_resubmit(self):
        for method in ('remember_request', 'confirm_provider'):
            c = self.make_client()
            with patch.object(c._engine_journal, method, side_effect=client.OnStarError('PRIVATE')):
                with self.assertRaises(client.OnStarError):
                    self.command(c)
            self.assertEqual(c._request.call_count, 1 if method == 'remember_request' else 2)
            self.assertEqual(self.journal.inspect(VIN)[0][3], 0)
            self.assert_blocked(self.make_client())
            self.reconcile()

    def test_revocation_before_worker_and_between_reserve_and_post(self):
        c = self.make_client()
        c.revoke_engine()
        self.assert_blocked(c)
        self.assertEqual(self.journal.inspect(VIN), [])
        c = self.make_client()
        c._token = None
        c.login = Mock(side_effect=c.revoke_engine)
        with self.assertRaises(client.OnStarError):
            self.command(c)
        c._request.assert_not_called()
        self.assertEqual(self.journal.inspect(VIN)[0][3], 0)

    def test_reload_and_human_reconcile_cannot_race_running_worker(self):
        entered, release, revoked = threading.Event(), threading.Event(), threading.Event()
        c = self.make_client()
        original = c._request.side_effect
        def transport(path, **kw):
            if kw.get('method') == 'POST':
                entered.set()
                if not release.wait(3):
                    raise AssertionError('worker not released')
                return original(path, **kw)
            return 500, '{}'
        c._request.side_effect = transport
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            worker = executor.submit(self.command, c)
            self.assertTrue(entered.wait(2))
            revoke = executor.submit(lambda: (c.revoke_engine(), revoked.set()))
            try:
                self.assertTrue(revoked.wait(.5))  # Reload never waits on HTTP.
                with self.assertRaises(client.OnStarError):
                    self.reconcile()
                replacement = self.make_client('fake-B')
                self.assert_blocked(replacement)
                replacement._request.assert_not_called()
            finally:
                release.set()
            with self.assertRaises(client.OnStarError):
                worker.result(timeout=2)
            revoke.result(timeout=2)
        self.assert_blocked(c)
        self.assertEqual(self.journal.inspect(VIN)[0][2:], ('fake/request', 0))

    def test_reload_intent_revokes_worker_already_queued_in_busy_executor(self):
        c = self.make_client()
        entered, release = threading.Event(), threading.Event()
        def occupy():
            entered.set()
            if not release.wait(2):
                raise AssertionError('executor was not released')
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            blocker = executor.submit(occupy)
            self.assertTrue(entered.wait(1))
            queued = executor.submit(self.command, c)
            c.request_engine_revocation()  # must not wait for a free executor slot
            release.set()
            blocker.result(timeout=2)
            with self.assertRaises(client.OnStarError):
                queued.result(timeout=2)
        c._request.assert_not_called()
        self.assertEqual(self.journal.inspect(VIN), [])

    def test_completion_commit_failure_rolls_back_to_pending(self):
        c = self.make_client()
        real_connect = sqlite3.connect
        class BrokenCompletion(sqlite3.Connection):
            closing_attempt = False
            def execute(self, sql, parameters=()):
                result = super().execute(sql, parameters)
                if sql.startswith('UPDATE attempts SET resolved=2'):
                    self.closing_attempt = True
                return result
            def commit(self):
                if self.closing_attempt:
                    raise sqlite3.OperationalError('PRIVATE')
                return super().commit()
        with patch.object(client.sqlite3, 'connect', side_effect=lambda *a, **k:
                real_connect(*a, **k, factory=BrokenCompletion)):
            with self.assertRaises(client.OnStarError):
                self.command(c)
        self.assertEqual(c._request.call_count, 2)
        self.assertEqual(self.journal.inspect(VIN)[0][2:], ('fake/request', 0))
        self.assert_blocked(self.make_client())

    def test_rejected_response_keeps_known_request_id(self):
        for action in ACTIONS:
            c = self.make_client()
            c._request.side_effect = [(500, '{"requestId":"fake-rejected"}')]
            with self.assertRaises(client.OnStarError):
                self.command(c, action)
            self.assertEqual(self.journal.inspect(VIN)[0][2], 'fake-rejected')
            self.assertEqual(c._request.call_count, 1)
            self.reconcile()

    def test_lockfile_write_and_request_id_sql_failure(self):
        c = self.make_client()
        with patch('builtins.open', side_effect=OSError('PRIVATE')):
            self.assert_blocked(c)
        c._request.assert_not_called()
        real_connect = sqlite3.connect
        class BrokenUpdate(sqlite3.Connection):
            def execute(self, sql, parameters=()):
                if sql.startswith('UPDATE attempts SET request_id'):
                    raise sqlite3.OperationalError('PRIVATE')
                return super().execute(sql, parameters)
        with patch.object(client.sqlite3, 'connect', side_effect=lambda *a, **k:
                real_connect(*a, **k, factory=BrokenUpdate)):
            with self.assertRaises(client.OnStarError):
                self.command(c)
        self.assertEqual(c._request.call_count, 1)
        self.assertEqual(self.journal.inspect(VIN)[0][2:], (None, 0))

    def test_offline_cli_inspect_reconcile_initialize_are_network_free(self):
        script = SOURCE.parents[2] / 'scripts/engine_journal.py'
        spec = importlib.util.spec_from_file_location('ledger_cli', script)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        new_path = self.path.with_name('new.sqlite')
        with patch.object(sys, 'argv', ['engine_journal', '--path', str(new_path), '--initialize']), \
                patch('builtins.input', return_value='REGISTRO NUEVO SIN ORDENES PREVIAS'), \
                patch('builtins.print'):
            self.assertEqual(cli.main(), 0)
            self.assertEqual(cli.main(), 1)
        c = self.make_client()
        self.pending(c)
        attempt = self.journal.inspect(VIN)[0][0]
        with patch.object(sys, 'argv', ['engine_journal', '--path', str(self.path), '--inspect']), \
                patch.object(cli.getpass, 'getpass', return_value=VIN), patch('builtins.print') as output:
            self.assertEqual(cli.main(), 0)
            self.assertEqual(json.loads(output.call_args.args[0])[0][0], attempt)
        with patch.object(sys, 'argv', ['engine_journal', '--path', str(self.path), '--reconcile']), \
                patch.object(cli.getpass, 'getpass', return_value=VIN), \
                patch('builtins.input', side_effect=[attempt, ACK]), patch('builtins.print'), \
                patch.object(cli.client.OnStarClient, '_request', side_effect=AssertionError('No network')):
            self.assertEqual(cli.main(), 0)
        self.assertEqual(self.journal.inspect(VIN)[0][3], 1)
        self.assertEqual(c._request.call_count, 1)

    def test_invalid_vin_never_partitions_vehicle_block(self):
        c = self.make_client()
        for vin in ('', 'FAKE/VIN', VIN + 'x', 'I' * 17, '1' * 16, '１' * 17):
            with self.assertRaises(client.OnStarError):
                self.command(c, vin=vin)
        c._request.assert_not_called()

    def test_actual_process_death_and_restart_at_dispatch_boundaries(self):
        phases = ('before_reserve', 'after_reserve', 'during_post', 'after_post',
                  'after_request_id', 'history', 'before_close', 'after_success')
        for action in ACTIONS:
            for phase in phases:
                with self.subTest(action=action, phase=phase):
                    helper = Path(__file__).with_name('fake_engine_crash.py')
                    result = subprocess.run([sys.executable, str(helper), str(SOURCE), str(self.path),
                                             phase, action, VIN], capture_output=True, text=True, timeout=5)
                    self.assertEqual(result.returncode, 71, result.stderr)
                    rows = self.journal.inspect(VIN)
                    replacement = self.make_client('fake-B')
                    if phase in ('before_reserve', 'after_success'):
                        self.assertTrue(all(row[3] != 0 for row in rows))
                        # No admission survives restart; a new call admits only because clean.
                    else:
                        self.assertEqual(rows[0][3], 0)
                        expected = 'fake-crash-request' if phase in (
                            'after_request_id', 'history', 'before_close') else None
                        self.assertEqual(rows[0][2], expected)
                        self.assert_blocked(replacement)
                        if expected is None:
                            with self.assertRaises(client.OnStarError):
                                replacement.recover_engine(VIN)
                        self.reconcile()
                    replacement._request.assert_not_called()
                    posts = Path(str(self.path) + '.fake-posts')
                    count = len(posts.read_text().splitlines()) if posts.exists() else 0
                    self.assertEqual(count, 0 if phase in ('before_reserve', 'after_reserve') else 1)
                    if posts.exists():
                        posts.unlink()
