"""Adapted from Diego's MIT test_review_regressions.py (85d6c72). No live I/O."""
import concurrent.futures
import json
import threading
import time
import unittest
from unittest.mock import Mock

from test_setup import SetupTests as _SetupBase
from test_engine_durable import DurableEngineTests as _EngineBase, client, VIN


class RefreshFailureTests(_SetupBase):
    async def test_refresh_failure_keeps_cached_readings(self):
        self.entry.data['auto_refresh'] = True
        self.client.refresh = Mock(side_effect=self.network_error('HTTP 429'))
        self.client.health = Mock(wraps=self.client.health)
        await self.module.async_setup_entry(self.hass, self.entry)
        self.client.health.assert_called_once()


class ReviewEngineTests(_EngineBase):
    def test_mid_polling_401_retries_the_same_get_without_replaying_order(self):
        c = self.make_client()
        old_token = c._token
        c._request.side_effect = [(202, '{"requestId":"test/request"}'), (401, ''),
                                  (200, '{"status":"SUCCESS"}')]

        def relogin():
            c._token, c._expires = 'new-token', time.monotonic() + 1000

        c.login.side_effect = relogin
        self.assertEqual(self.command(c), 'PROVEEDOR_CONFIRMADO_MOTOR_NO_VERIFICADO')
        c.login.assert_called_once()
        post, first, second = c._request.call_args_list
        self.assertEqual(post.kwargs['method'], 'POST')
        self.assertEqual(first.args, second.args)
        self.assertTrue(first.args[0].endswith('/test%2Frequest'))
        self.assertEqual((first.kwargs['token'], second.kwargs['token']), (old_token, 'new-token'))
        self.assertEqual(self.journal.inspect(VIN)[0][3], 2)

    def test_login_lock_wait_does_not_extend_engine_polling_budget(self):
        c = self.make_client()
        held, release = threading.Event(), threading.Event()

        def occupy_login():
            with c._login_lock:
                held.set()
                release.wait(3)

        def transport(path, **kwargs):
            if kwargs.get('method') == 'POST':
                return 202, '{"requestId":"test/request"}'
            pool.submit(occupy_login)
            self.assertTrue(held.wait(1))
            return 401, ''

        c._request.side_effect = transport
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            try:
                now = time.monotonic()
                with self.assertRaises(client.OnStarError):
                    self.command(c, timeout=0.25)
                self.assertLess(time.monotonic() - now, 1.5)
            finally:
                release.set()
        c.login.assert_not_called()
        self.assertEqual(c._request.call_count, 2)
        self.assertEqual(self.journal.inspect(VIN)[0][2:], ('test/request', 0))


class LoginRaceTests(unittest.TestCase):
    def test_concurrent_reads_share_one_authentication(self):
        c = client.OnStarClient('fake-user', 'fake-password', 'fake-key', 'fake-device')
        start = threading.Barrier(3, timeout=2)

        def request(path, *args, **kwargs):
            if path == '/api/v1/oauth/token':
                time.sleep(0.05)
                return 200, json.dumps({'access_token': 't', 'scope': 'onstar', 'expires_in': 1800})
            return 200, '{}'

        def get():
            start.wait()
            return c.get('/fake/read')

        c._request = Mock(side_effect=request)
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(get) for _ in range(3)]
            self.assertEqual([f.result(timeout=3) for f in futures], [{}, {}, {}])
        self.assertEqual(sum(call.args[0] == '/api/v1/oauth/token' for call in c._request.call_args_list), 1)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite([
        RefreshFailureTests('test_refresh_failure_keeps_cached_readings'),
        ReviewEngineTests('test_mid_polling_401_retries_the_same_get_without_replaying_order'),
        ReviewEngineTests('test_login_lock_wait_does_not_extend_engine_polling_budget'),
        *loader.loadTestsFromTestCase(LoginRaceTests),
    ])
