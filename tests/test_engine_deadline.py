"""Engine deadlines: fake provider and innocent HTTP loopback only, no GM access."""
import concurrent.futures
from contextlib import closing
import importlib.util
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import select
import signal
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from unittest.mock import Mock, patch

SOURCE = Path(__file__).resolve().parents[1] / 'custom_components/onstar_uy/client.py'
spec = importlib.util.spec_from_file_location('deadline_client', SOURCE)
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)
VIN = '1G1AA1AA1A1000001'


class DeadlineFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'journal.sqlite'
        self.journal = client.EngineJournal.initialize(self.path)
        self.c = client.OnStarClient('fake', 'fake', 'fake', 'fake')
        self.c.configure_engine_storage(self.path)
        self.c._token, self.c._expires = 'fake', time.monotonic() + 1000

    def command(self, **kwargs):
        return self.c.control(VIN, 'start_engine', engine_start_enabled=True, **kwargs)


class DeadlineTests(DeadlineFixture):
    def test_authentication_consumes_same_budget_before_post(self):
        clock = [0.0]
        self.c._token = None
        def login():
            clock[0] = 181
        self.c.login = Mock(side_effect=login)
        self.c._request = Mock()
        with patch.object(client.time, 'monotonic', side_effect=lambda: clock[0]):
            with self.assertRaises(client.OnStarError):
                self.command()
        self.c._request.assert_not_called()
        self.assertEqual(self.journal.inspect(VIN)[0][2:], (None, 0))

    def test_late_history_success_cannot_reset_or_exceed_deadline(self):
        clock = [0.0]
        def request(path, **kwargs):
            if kwargs.get('method') == 'POST':
                clock[0] += 100
                return 202, '{"requestId":"fake"}'
            clock[0] += 81
            return 200, '{"status":"SUCCESS"}'
        self.c._request = Mock(side_effect=request)
        with patch.object(client.time, 'monotonic', side_effect=lambda: clock[0]):
            with self.assertRaises(client.OnStarError):
                self.command()
        self.assertEqual(self.c._request.call_count, 2)
        self.assertEqual(self.journal.inspect(VIN)[0][2:], ('fake', 0))
        self.assertIsNone(self.journal.estimated_session_end(VIN))

    def test_reservation_covers_maximum_budget_without_cleanup(self):
        with patch.object(client.time, 'time', return_value=10000):
            attempt = self.journal.reserve(VIN, 'start_engine')
        with closing(sqlite3.connect(self.path)) as db:
            observed, expires = db.execute('SELECT observed_at, expires_at FROM engine_windows '
                                          'WHERE attempt=?', (attempt,)).fetchone()
        self.assertEqual(expires - observed, client.ENGINE_MAX_BUDGET + client.ENGINE_PRECAUTION)
        with patch.object(client.time, 'time', return_value=observed + client.ENGINE_PRECAUTION):
            self.journal.recover_local(VIN)
        self.assertEqual(self.journal.inspect(VIN)[0][3], 0)
        with patch.object(client.time, 'time', return_value=expires):
            self.journal.recover_local(VIN)
        self.assertEqual(self.journal.inspect(VIN)[0][3], 1)

    def test_old_window_extended_before_offline_expiry(self):
        with patch.object(client.time, 'time', return_value=10000):
            self.journal.reserve(VIN, 'start_engine')
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('UPDATE engine_windows SET expires_at=observed_at+?', (client.ENGINE_PRECAUTION,))
        with patch.object(client.time, 'time', return_value=10000 + client.ENGINE_PRECAUTION):
            self.journal.recover_local(VIN)
        self.assertEqual(self.journal.inspect(VIN)[0][3], 0)


class LoopbackDeadlineTests(DeadlineFixture):
    def setUp(self):
        super().setUp()
        self.calls = []
        self.responses = []
        self.entered = threading.Event()
        self.disconnected = threading.Event()
        owner = self
        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'
            def log_message(self, *args):
                pass
            def do_POST(self):
                self.rfile.read(int(self.headers.get('Content-Length', 0)))
                self.respond()
            def do_GET(self):
                self.respond()
            def respond(self):
                owner.calls.append((self.command, self.path))
                status, body, mode, delay = owner.responses.pop(0)
                owner.entered.set()
                try:
                    time.sleep(delay)
                    self.send_response(status)
                    if mode == 'redirect':
                        self.send_header('Location', '/must-not-follow')
                    if mode != 'unlengthened':
                        self.send_header('Content-Length', str(len(body)))
                    else:
                        self.send_header('Connection', 'close')
                        self.close_connection = True
                    self.end_headers()
                    if mode == 'trickle':
                        for byte in body:
                            self.wfile.write(bytes([byte]))
                            self.wfile.flush()
                            time.sleep(.02)
                    else:
                        self.wfile.write(body)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    owner.disconnected.set()
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.base = 'http://127.0.0.1:' + str(self.server.server_port)
        patcher = patch.object(client, 'API_BASE', self.base)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.children = []
        popen = subprocess.Popen
        def record(*args, **kwargs):
            process = popen(*args, **kwargs)
            self.children.append(process)
            return process
        patcher = patch.object(client.subprocess, 'Popen', side_effect=record)
        patcher.start()
        self.addCleanup(patcher.stop)

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        self.assertFalse(self.thread.is_alive())

    def assert_terminal(self):
        self.assertTrue(self.children)
        self.assertTrue(all(process.poll() is not None for process in self.children))
        self.assertFalse(client._engine_lock_for(VIN).locked())
        with self.journal.worker(VIN):
            pass
        self.assertFalse(hasattr(client._ENGINE_CONTEXT, 'deadline'))
        self.assertFalse(hasattr(client._ENGINE_CONTEXT, 'worker_fd'))

    def test_real_auth_post_poll_protocol_and_sensor_transport_unchanged(self):
        self.c._token = None
        self.responses = [(200, b'{"access_token":"fake","scope":"onstar","expires_in":3600}', '', 0),
                          (202, b'{"requestId":"fake/id"}', '', 0),
                          (200, b'{"status":"SUCCESS"}', '', 0)]
        with patch.object(client.urllib.request, 'build_opener', side_effect=AssertionError('sensor transport')):
            self.assertEqual(self.command(timeout=3), 'PROVEEDOR_CONFIRMADO_MOTOR_NO_VERIFICADO')
        self.assertEqual(self.calls, [('POST', '/api/v1/oauth/token'),
                                     ('POST', '/veh/cmd/v3/start/' + VIN),
                                     ('GET', '/veh/cmd/v3/history/start/requests/fake%2Fid')])
        self.assertEqual(len(self.children), 3)
        self.assert_terminal()

    def test_slow_trickle_success_and_http_error_have_total_bound(self):
        for status in (202, 500):
            with self.subTest(status=status):
                self.responses = [(status, b' ' * 200, 'trickle', 0)]
                started = time.monotonic()
                with self.assertRaises(client.OnStarError):
                    self.command(timeout=.4)
                self.assertLess(time.monotonic() - started, 1.2)
                self.assert_terminal()
                self.assertEqual(self.journal.inspect(VIN)[0][3], 0)
                self.assertTrue(self.disconnected.wait(1))
                self.disconnected.clear()
                self.journal.reconcile(VIN, self.journal.inspect(VIN)[0][0],
                                       acknowledgement='VERIFIQUE PRESENCIALMENTE Y RECONCILIE LA ORDEN')
        self.assertEqual(len(self.calls), 2)  # One POST per explicit call, no replay.

    def test_post_and_poll_share_budget_instead_of_resetting(self):
        self.responses = [(202, b'{"requestId":"fake"}', '', .25),
                          (200, b'{"status":"SUCCESS"}', 'trickle', 0)]
        started = time.monotonic()
        with self.assertRaises(client.OnStarError):
            self.command(timeout=.65)
        self.assertLess(time.monotonic() - started, 1.2)
        self.assertEqual([method for method, _ in self.calls], ['POST', 'GET'])
        self.assertEqual(self.journal.inspect(VIN)[0][2:], ('fake', 0))
        self.assert_terminal()

    def test_auth_slow_trickle_never_reaches_command_post(self):
        self.c._token = None
        self.responses = [(200, b' ' * 200, 'trickle', 0)]
        with self.assertRaises(client.OnStarError):
            self.command(timeout=.4)
        self.assertEqual(self.calls, [('POST', '/api/v1/oauth/token')])
        self.assert_terminal()

    def test_oversize_success_and_error_bodies_fail_closed(self):
        for status in (202, 500):
            for mode in ('', 'unlengthened'):
                self.responses = [(status, b'x' * 8192, mode, 0)]
                with patch.object(client, 'ENGINE_BODY_LIMIT', 1024):
                    with self.assertRaises(client.OnStarError):
                        self.command(timeout=2)
                self.assert_terminal()
                self.assertEqual(self.journal.inspect(VIN)[0][2:], (None, 0))
                self.journal.reconcile(VIN, self.journal.inspect(VIN)[0][0],
                                       acknowledgement='VERIFIQUE PRESENCIALMENTE Y RECONCILIE LA ORDEN')
        self.assertEqual(len(self.calls), 4)

    def test_redirect_never_followed(self):
        self.responses = [(307, b'', 'redirect', 0)]
        with self.assertRaises(client.OnStarError):
            self.command(timeout=2)
        self.assertEqual(len(self.calls), 1)
        self.assert_terminal()

    def test_revoke_returns_during_trickle_but_keeps_real_worker_locks(self):
        self.responses = [(202, b' ' * 200, 'trickle', 0)]
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.command, timeout=.7)
            self.assertTrue(self.entered.wait(1))
            self.c.revoke_engine()
            self.assertFalse(future.done())
            with self.assertRaises(client.OnStarError):
                self.journal.recover_local(VIN)
            with self.assertRaises(client.OnStarError):
                self.command()
            with self.assertRaises(client.OnStarError):
                future.result(timeout=2)
        self.assertEqual(len(self.calls), 1)
        self.assert_terminal()

    def test_owner_process_death_keeps_durable_window_and_child_self_expires(self):
        self.responses = [(202, b' ' * 200, 'trickle', 0)]
        code = ('import importlib.util,sys,time; '
                's=importlib.util.spec_from_file_location("offline",sys.argv[1]); '
                'm=importlib.util.module_from_spec(s); s.loader.exec_module(m); '
                'm.API_BASE=sys.argv[3]; c=m.OnStarClient("fake","fake","fake","fake"); '
                'c.configure_engine_storage(sys.argv[2]); '
                'c._token="fake"; c._expires=time.monotonic()+1000; '
                'c.control("1G1AA1AA1A1000001","start_engine",timeout=.8,engine_start_enabled=True)')
        owner = subprocess.Popen([sys.executable, '-I', '-c', code,
                                  str(SOURCE), str(self.path), self.base],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            self.assertTrue(self.entered.wait(2))
            owner.kill()  # No journal/transport cleanup executes in this owner.
            owner.wait(timeout=2)
            self.assertTrue(self.disconnected.wait(2))  # Orphan's own timer closes HTTP.
            self.assertEqual(len(self.calls), 1)
            self.assertEqual(self.journal.inspect(VIN)[0][2:], (None, 0))
            with closing(sqlite3.connect(self.path)) as db:
                observed, expires = db.execute('SELECT observed_at,expires_at FROM engine_windows').fetchone()
            self.assertGreaterEqual(expires - observed,
                                    client.ENGINE_MAX_BUDGET + client.ENGINE_PRECAUTION)
            self.journal.recover_local(VIN)
            self.assertEqual(self.journal.inspect(VIN)[0][3], 0)
            with patch.object(client.time, 'time', return_value=expires - .01):
                self.journal.recover_local(VIN)
            self.assertEqual(self.journal.inspect(VIN)[0][3], 0)
        finally:
            if owner.poll() is None:
                owner.kill()
            owner.wait()

    def _owner_death_pre_post(self, release_gate):
        # Instrument only the innocent loopback helper: gate AFTER its OS timer
        # is armed and BEFORE urllib can connect/send. Execute the real client,
        # Popen/pass_fds, journal and helper in separate OS processes.
        ready = Path(self.tmp.name) / 'helper-ready'
        gate = Path(self.tmp.name) / 'allow-post'
        wrapper = textwrap.dedent(f'''
            import json, os, pathlib, runpy, sys, time, urllib.request
            original = urllib.request.OpenerDirector.open
            def gated(self, *args, **kwargs):
                marker = pathlib.Path({str(ready)!r})
                pending = marker.with_suffix('.tmp')
                pending.write_text(json.dumps([os.getpid(), float(sys.argv[1])]))
                pending.replace(marker)
                while not pathlib.Path({str(gate)!r}).exists():
                    time.sleep(.01)
                return original(self, *args, **kwargs)
            urllib.request.OpenerDirector.open = gated
            path = sys.argv.pop(1)
            runpy.run_path(path, run_name='__main__')
        ''')
        code = textwrap.dedent(f'''
            import importlib.util, subprocess, sys, time
            spec = importlib.util.spec_from_file_location('offline', sys.argv[1])
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
            m.API_BASE = sys.argv[3]
            original = subprocess.Popen
            def instrument(args, **kwargs):
                return original(args[:3] + ['-c', {wrapper!r}] + args[3:], **kwargs)
            m.subprocess.Popen = instrument
            c = m.OnStarClient('fake', 'fake', 'fake', 'fake')
            c.configure_engine_storage(sys.argv[2])
            c._token, c._expires = 'fake', time.monotonic() + 1000
            c.control({VIN!r}, 'start_engine', timeout=2, engine_start_enabled=True)
        ''')
        self.responses = [(202, b' ' * 200, 'trickle', 0)] if release_gate else []
        owner = subprocess.Popen([sys.executable, '-I', '-c', code,
                                  str(SOURCE), str(self.path), self.base],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        pidfd = None
        try:
            wait_until = time.monotonic() + 3
            while not ready.exists() and time.monotonic() < wait_until:
                self.assertIsNone(owner.poll())
                time.sleep(.01)
            self.assertTrue(ready.exists(), 'helper did not reach PRE-POST gate')
            helper_pid, deadline = json.loads(ready.read_text())
            # pidfd readiness observes real process termination, not a server-side
            # disconnect, stale PID, or the dead owner's return code.
            pidfd = os.pidfd_open(helper_pid)
            terminal = select.poll()
            terminal.register(pidfd, select.POLLIN)
            self.assertEqual(self.calls, [])
            owner.kill()  # SIGKILL: no finally blocks or lock cleanup in owner.
            self.assertEqual(owner.wait(timeout=2), -signal.SIGKILL)
            self.assertFalse(terminal.poll(0))
            attempt = self.journal.inspect(VIN)[0][0]
            replacement = client.OnStarClient('fake', 'fake', 'fake', 'fake')
            replacement.configure_engine_storage(self.path)
            replacement._token, replacement._expires = 'fake', time.monotonic() + 1000

            def assert_excluded():
                self.assertFalse(terminal.poll(0))
                with self.assertRaises(client.OnStarError):
                    self.journal.reconcile(VIN, attempt, acknowledgement=
                        'VERIFIQUE PRESENCIALMENTE Y RECONCILIE LA ORDEN')
                with self.assertRaises(client.OnStarError):
                    self.journal.recover_local(VIN)
                with patch.object(replacement, '_request') as request:
                    with self.assertRaises(client.OnStarError):
                        replacement.control(VIN, 'start_engine', engine_start_enabled=True)
                    request.assert_not_called()
                self.assertEqual(self.journal.inspect(VIN)[0][2:], (None, 0))

            assert_excluded()  # Critical old race: orphan has not POSTed yet.
            self.assertEqual(self.calls, [])
            if release_gate:
                gate.touch()
                self.assertTrue(self.entered.wait(1))
                self.assertEqual(self.calls, [('POST', '/veh/cmd/v3/start/' + VIN)])
                assert_excluded()  # Also excluded throughout response trickle.
            self.assertTrue(terminal.poll(4000), 'orphan did not self-terminate')
            self.assertLess(time.monotonic(), deadline + 1)
            self.assertGreaterEqual(time.monotonic(), deadline - .05)
            self.assertEqual(len(self.calls), int(release_gate))
            if release_gate:
                self.assertTrue(self.disconnected.wait(1))
            # Only the helper's terminal exit permits lock acquisition. Durable
            # uncertainty still blocks a new explicit call until reconciliation.
            with self.journal.worker(VIN):
                pass
            self.journal.recover_local(VIN)
            with self.assertRaises(client.OnStarError):
                replacement.control(VIN, 'start_engine', engine_start_enabled=True)
            self.assertEqual(self.journal.inspect(VIN)[0][2:], (None, 0))
            with closing(sqlite3.connect(self.path)) as db:
                observed, expires = db.execute(
                    'SELECT observed_at, expires_at FROM engine_windows').fetchone()
            self.assertGreaterEqual(expires - observed, client.ENGINE_UNCERTAINTY_WINDOW)
            self.journal.reconcile(VIN, attempt, acknowledgement=
                'VERIFIQUE PRESENCIALMENTE Y RECONCILIE LA ORDEN')
            self.assertEqual(self.journal.inspect(VIN)[0][3], 1)
            # A subsequent explicit admission sends once; even 401 cannot retry
            # the response, authenticate again or replay the orphan's command.
            self.responses = [(401, b'{}', '', 0)]
            with self.assertRaises(client.OnStarAuthError):
                replacement.control(VIN, 'start_engine', timeout=2, engine_start_enabled=True)
            self.assertEqual(self.calls, [('POST', '/veh/cmd/v3/start/' + VIN)]
                             * (int(release_gate) + 1))
            self.assertEqual(len(self.journal.inspect(VIN)), 2)
            self.assert_terminal()
        finally:
            if owner.poll() is None:
                owner.kill()
            owner.wait()
            if pidfd is not None:
                try:
                    if not terminal.poll(0):
                        signal.pidfd_send_signal(pidfd, signal.SIGKILL)
                        terminal.poll(2000)
                finally:
                    os.close(pidfd)

    def test_owner_killed_pre_post_orphan_retains_flock_through_late_post(self):
        self._owner_death_pre_post(release_gate=True)

    def test_owner_killed_pre_post_orphan_retains_flock_until_unsent_timeout(self):
        self._owner_death_pre_post(release_gate=False)

    def test_stalled_dns_is_killed_by_child_timer_without_lookup(self):
        # Patch DNS INSIDE an isolated child: never resolve a provider hostname.
        code = ('import runpy,socket,sys,time; '
                'socket.getaddrinfo=lambda *a,**k: time.sleep(10); '
                'path=sys.argv.pop(1); runpy.run_path(path,run_name="__main__")')
        child = subprocess.Popen([sys.executable, '-I', '-c', code,
                                  str(SOURCE.with_name('engine_http.py')),
                                  str(time.monotonic() + .5), '1024'],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL)
        started = time.monotonic()
        try:
            output, _ = child.communicate(json.dumps({'url': self.base + '/innocent',
                'data': None, 'headers': {}, 'method': 'GET'}).encode(), timeout=2)
            self.assertEqual(child.returncode, -signal.SIGALRM)
            self.assertEqual(output, b'')
            self.assertLess(time.monotonic() - started, 1.5)
            self.assertEqual(self.calls, [])
        finally:
            if child.poll() is None:
                child.kill()
            child.communicate()

    def test_child_self_deadline_without_parent_timeout_cleanup(self):
        self.responses = [(500, b' ' * 200, 'trickle', 0)]
        deadline = time.monotonic() + .5
        child = subprocess.Popen([sys.executable, '-I', str(SOURCE.with_name('engine_http.py')),
                                  str(deadline), '1024'], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        child.stdin.write(json.dumps({'url': self.base + '/innocent', 'data': None,
                                      'headers': {}, 'method': 'GET'}).encode())
        child.stdin.close()
        try:
            self.assertEqual(child.wait(timeout=2), -signal.SIGALRM)
            self.assertTrue(self.disconnected.wait(1))
        finally:
            if child.poll() is None:
                child.kill()
            child.wait()
            child.stdout.close()


if __name__ == '__main__':
    unittest.main()
