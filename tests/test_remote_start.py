"""Offline pilot contract tests. All transport calls are fake; no GM access."""
import asyncio
import concurrent.futures
import importlib.util
from pathlib import Path
import threading
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location(
    'pilot_client', Path(__file__).resolve().parents[1] / 'custom_components/onstar_uy/client.py')
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)
ACTIONS = {'start_engine': 'start', 'cancel_engine_start': 'cancelStart'}
SUCCESS = 'PROVEEDOR_CONFIRMADO_MOTOR_NO_VERIFICADO'


class RemoteStartTests(unittest.TestCase):
    def make_client(self, responses=()):
        c = client.OnStarClient('fake-user', 'fake-password', 'fake-key', 'fake-device')
        c._token, c._expires = 'fake-token', time.monotonic() + 1000
        c._request = Mock(side_effect=list(responses))
        c._test_storage = tempfile.TemporaryDirectory()
        self.addCleanup(c._test_storage.cleanup)
        path = Path(c._test_storage.name) / 'engine.sqlite'
        client.EngineJournal.initialize(path)
        c.configure_engine_storage(path)
        return c

    def invoke(self, c, action, **kwargs):
        return c.control('1G1AA1AA1A1000001', action, engine_start_enabled=True, **kwargs)

    def test_disabled_before_login_or_transport_for_both_actions(self):
        for action in ACTIONS:
            for enabled in (False, None, 1, 'true'):
                with self.subTest(action=action, enabled=enabled):
                    c = self.make_client()
                    c._token = None
                    c.login = Mock()
                    with self.assertRaises(client.OnStarError):
                        c.control('1G1AA1AA1A1000001', action, engine_start_enabled=enabled)
                    c.login.assert_not_called()
                    c._request.assert_not_called()

    def test_exact_candidate_routes_empty_post_and_provider_only_success(self):
        for action, route in ACTIONS.items():
            with self.subTest(action=action):
                c = self.make_client([(202, '{"requestId":"FAKE/REQUEST"}'),
                                      (200, '{"status":"PENDING"}'),
                                      (200, '{"status":"SUCCESS"}')])
                with patch.object(client.time, 'sleep'):
                    self.assertEqual(self.invoke(c, action), SUCCESS)
                calls = c._request.call_args_list
                self.assertEqual(calls[0].args[0], '/veh/cmd/v3/' + route + '/1G1AA1AA1A1000001')
                self.assertEqual(calls[0].kwargs['data'], b'')
                self.assertEqual(calls[0].kwargs['method'], 'POST')
                for call in calls[1:]:
                    self.assertEqual(call.args[0], '/veh/cmd/v3/history/' + route + '/requests/FAKE%2FREQUEST')
                    self.assertNotIn('method', call.kwargs)
                self.assertEqual(len(calls), 3)

    def test_submission_failures_never_fallback_or_retry_and_hide_secrets(self):
        failures = [(status, 'PRIVATE') for status in (301, 400, 401, 403, 404, 429, 500)]
        failures += [(202, body) for body in ('PRIVATE', '[]', 'null', '{}',
                     '{"requestId":null}', '{"requestId":7}')]
        failures += [OSError('PRIVATE'), UnicodeDecodeError('utf8', b'\xff', 0, 1, 'PRIVATE')]
        for action in ACTIONS:
            for failure in failures:
                with self.subTest(action=action, failure=type(failure).__name__):
                    c = self.make_client([failure])
                    c.login = Mock()
                    expected = client.OnStarAuthError if isinstance(failure, tuple) and failure[0] in (401, 403) else client.OnStarError
                    with self.assertRaises(expected) as raised:
                        self.invoke(c, action)
                    self.assertNotIn('PRIVATE', str(raised.exception))
                    self.assertTrue(raised.exception.__suppress_context__)
                    self.assertEqual(c._request.call_count, 1)
                    c.login.assert_not_called()

    def test_poll_failures_never_resubmit(self):
        failures = [(status, 'PRIVATE') for status in (401, 403, 404, 429, 500)]
        failures += [(200, body) for body in ('PRIVATE', '[]', 'null', '{}',
                     '{"status":null}', '{"status":"FAILED"}', '{"status":"TIMEOUT"}')]
        failures += [OSError('PRIVATE')]
        for action in ACTIONS:
            for failure in failures:
                with self.subTest(action=action, failure=type(failure).__name__):
                    c = self.make_client([(202, '{"requestId":"fake"}'), failure])
                    with self.assertRaises(client.OnStarError) as raised:
                        self.invoke(c, action)
                    self.assertNotIn('PRIVATE', str(raised.exception))
                    self.assertEqual(c._request.call_count, 3 if failure == (401, 'PRIVATE') else 2)
                    self.assertEqual(sum(call.kwargs.get('method') == 'POST' for call in c._request.call_args_list), 1)

    def test_timeout_is_unknown_not_failure_or_physical_state(self):
        for action in ACTIONS:
            c = self.make_client([(202, '{"requestId":"fake"}')])
            with self.assertRaisesRegex(client.OnStarError, 'pudo ejecutarse'):
                self.invoke(c, action, timeout=0)
            self.assertEqual(c._request.call_count, 0)  # No budget: no command.

    def test_invalid_timing_rejected_before_transport(self):
        for values in ({'timeout': float('nan')}, {'timeout': -1}, {'interval': 0}, {'interval': float('inf')}):
            c = self.make_client()
            with self.assertRaises(client.OnStarError):
                self.invoke(c, 'start_engine', **values)
            c._request.assert_not_called()

    def test_login_failure_sanitized_and_no_command(self):
        for error in (client.OnStarAuthError('PRIVATE'), TypeError('PRIVATE')):
            c = self.make_client()
            c._token = None
            c.login = Mock(side_effect=error)
            with self.assertRaises(client.OnStarError) as raised:
                self.invoke(c, 'start_engine')
            self.assertNotIn('PRIVATE', str(raised.exception))
            c._request.assert_not_called()

    def test_thread_exclusion_survives_future_cancel(self):
        for action, other in (('start_engine', 'cancel_engine_start'), ('cancel_engine_start', 'start_engine')):
            entered, release = threading.Event(), threading.Event()
            c = self.make_client()

            def transport(path, **kwargs):
                if kwargs.get('method') == 'POST':
                    entered.set()
                    if not release.wait(2):
                        raise AssertionError('Test worker did not release')
                    return 202, '{"requestId":"fake"}'
                return 200, '{"status":"SUCCESS"}'

            c._request.side_effect = transport
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(self.invoke, c, action)
                try:
                    self.assertTrue(entered.wait(1))
                    self.assertFalse(future.cancel())
                    for blocked in (action, other):
                        with self.assertRaisesRegex(client.OnStarError, 'en curso'):
                            self.invoke(c, blocked)
                    self.assertEqual(c._request.call_count, 1)
                finally:
                    release.set()
                self.assertEqual(future.result(timeout=2), SUCCESS)
            self.assertEqual(self.invoke(c, other), SUCCESS)


class ExecutorCancellationTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_async_executor_future_cannot_resend_running_command(self):
        for action, other in (('start_engine', 'cancel_engine_start'), ('cancel_engine_start', 'start_engine')):
            entered, release, finished = threading.Event(), threading.Event(), threading.Event()
            c = RemoteStartTests().make_client()
            self.addCleanup(c._test_storage.cleanup)

            def transport(path, **kwargs):
                if kwargs.get('method') == 'POST':
                    entered.set()
                    if not release.wait(2):
                        raise AssertionError('Test worker did not release')
                    return 202, '{"requestId":"fake"}'
                return 200, '{"status":"SUCCESS"}'

            c._request.side_effect = transport

            def invoke():
                try:
                    return c.control('1G1AA1AA1A1000001', action, engine_start_enabled=True)
                finally:
                    finished.set()

            future = asyncio.get_running_loop().run_in_executor(None, invoke)
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 1))
                self.assertTrue(future.cancel())
                with self.assertRaises(asyncio.CancelledError):
                    await future
                for blocked in (action, other):
                    with self.assertRaisesRegex(client.OnStarError, 'en curso'):
                        c.control('1G1AA1AA1A1000001', blocked, engine_start_enabled=True)
                self.assertEqual(c._request.call_count, 1)
            finally:
                release.set()
                self.assertTrue(await asyncio.to_thread(finished.wait, 1))
            self.assertEqual(c._request.call_count, 2)