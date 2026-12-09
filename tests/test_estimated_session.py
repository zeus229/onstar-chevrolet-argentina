"""Offline session invariants: fake transport, real SQLite and worker threads."""
import asyncio
import concurrent.futures
from contextlib import closing, contextmanager
import fcntl
import importlib.util
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'custom_components/onstar_uy/client.py'
spec = importlib.util.spec_from_file_location('session_client', SOURCE)
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)
VIN = '1G1AA1AA1A1000001'
OTHER_VIN = '1G1AA1AA1A1000002'
BASE = '6d625084605a8c82708bc1278eb864b14f3567c2'


def load_sensor():
    # Stub HA API boundaries only; exercise actual entity lifecycle/countdown code.
    package = types.ModuleType('session_test_package')
    package.DOMAIN = 'onstar_uy'
    package.__path__ = []
    platform = types.ModuleType('homeassistant.components.sensor')
    class SensorEntity:
        async def async_added_to_hass(self): pass
        async def async_will_remove_from_hass(self):
            for remove in self.removers: remove()
        def async_on_remove(self, remove): self.removers = [remove]
        def async_write_ha_state(self): self.writes = getattr(self, 'writes', 0) + 1
    platform.SensorEntity = SensorEntity
    event = types.ModuleType('homeassistant.helpers.event')
    event.async_track_time_interval = Mock(return_value=Mock())
    spec = importlib.util.spec_from_file_location('session_test_package.estimated_session',
        ROOT / 'custom_components/onstar_uy/estimated_session.py')
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {'session_test_package': package,
        'session_test_package.client': client, 'homeassistant.components.sensor': platform,
        'homeassistant.helpers.event': event}):
        spec.loader.exec_module(module)
    return module, event


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'journal.sqlite'
        self.journal = client.EngineJournal.initialize(self.path)
        self.c = self.make_client()

    def make_client(self, module=client):
        c = module.OnStarClient('fake', 'fake', 'fake', 'fake')
        c.configure_engine_storage(self.path)
        c._token, c._expires = 'fake', time.monotonic() + 1000
        c._request = Mock(side_effect=lambda route, **kw:
            (202, '{"requestId":"fake-id"}') if kw.get('method') == 'POST'
            else (200, '{"status":"SUCCESS","completionTime":"2099-01-01T00:00:00Z"}'))
        c.login = Mock(side_effect=AssertionError('Network forbidden'))
        return c

    def command(self, action='start_engine', c=None, **kw):
        return (c or self.c).control(VIN, action, engine_start_enabled=True, **kw)

    def test_anchor_first_success_not_post_login_or_durable_commit(self):
        clock = [1000.0]
        transport = self.c._request.side_effect
        def request(route, **kw):
            if kw.get('method') == 'POST':
                self.assertEqual(clock[0], 1100)
                # Not visible before durable SUCCESS.
                self.assertIsNone(self.journal.estimated_session_end(VIN))
                clock[0] += 120
            return transport(route, **kw)
        self.c._request.side_effect = request
        self.c._token = None
        def login():
            clock[0] += 100
            self.c._token = 'fake'
        self.c.login = login
        confirm = self.c._engine_journal.confirm_provider
        def slow_confirm(*args, **kwargs):
            clock[0] += 60
            return confirm(*args, **kwargs)
        self.c._engine_journal.confirm_provider = slow_confirm
        with patch.object(client.time, 'time', side_effect=lambda: clock[0]):
            self.command()
            self.assertEqual(self.journal.estimated_session_end(VIN), 2120)
            self.assertEqual(self.journal.estimated_session_end(VIN) - clock[0], 840)
        self.assertEqual(self.c._request.call_count, 2)

    def test_pending_failed_and_reconciled_do_not_change_existing_estimate(self):
        with patch.object(client.time, 'time', return_value=1000): self.command()
        for action in ('start_engine', 'cancel_engine_start'):
            for failure in ((500, '{}'), (200, '{"status":"FAILED"}'), OSError('fake')):
                c = self.make_client()
                c._request.side_effect = [(202, '{"requestId":"fake-id"}'), failure]
                with self.assertRaises(client.OnStarError): self.command(action, c)
                self.assertEqual(self.journal.estimated_session_end(VIN), 1900)
                if self.journal.inspect(VIN)[0][3] == 0:
                    self.journal.reconcile(VIN, self.journal.inspect(VIN)[0][0],
                        acknowledgement='VERIFIQUE PRESENCIALMENTE Y RECONCILIE LA ORDEN')
                self.assertEqual(self.journal.estimated_session_end(VIN), 1900)

    def _held_ui_read_at_success(self, action, reader_vin, *, revoke=False):
        """Real SHARED SQLite lock, paused deterministically during SUCCESS."""
        if action == 'cancel_engine_start': self.command(c=self.make_client())
        c = self.make_client()
        history, allow_success, reading, release_read, confirming = [threading.Event() for _ in range(5)]
        transport = c._request.side_effect
        def request(route, **kw):
            if not kw.get('method'):
                history.set()
                if not allow_success.wait(4): raise AssertionError('history barrier')
            return transport(route, **kw)
        c._request.side_effect = request
        confirm = c._engine_journal.confirm_provider
        def confirmed(*args, **kw):
            confirming.set()
            return confirm(*args, **kw)
        c._engine_journal.confirm_provider = confirmed
        real_connect = sqlite3.connect
        class HeldRead(sqlite3.Connection):
            def execute(self, sql, parameters=()):
                result = super().execute(sql, parameters)
                if (threading.current_thread().name.startswith('held-ui')
                        and sql.startswith('SELECT attempt, action')):
                    reading.set()
                    if not release_read.wait(4): raise AssertionError('reader barrier')
                return result
        with closing(real_connect(self.path)) as db:
            self.assertEqual(db.execute('PRAGMA journal_mode').fetchone(), ('delete',))
        with patch.object(client.sqlite3, 'connect', side_effect=lambda *a, **k:
                real_connect(*a, **k, factory=HeldRead)), \
                concurrent.futures.ThreadPoolExecutor(max_workers=2) as workers, \
                concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix='held-ui') as readers:
            worker = workers.submit(self.command, action, c)
            try:
                self.assertTrue(history.wait(3))
                reader = readers.submit(self.make_client().estimated_session_end, reader_vin)
                self.assertTrue(reading.wait(3))
                allow_success.set()
                self.assertTrue(confirming.wait(3))
                if revoke:
                    c.request_engine_revocation()
                    workers.submit(c.revoke_engine).result(timeout=0.5)
                # Before this fix, commit fails immediately with SQLITE_BUSY and
                # resolved=0. The corrected writer waits BEFORE opening SQLite.
                with self.assertRaises(concurrent.futures.TimeoutError): worker.result(timeout=0.15)
            finally:
                release_read.set()
                allow_success.set()
            reader.result(timeout=3)
            self.assertEqual(worker.result(timeout=3), 'PROVEEDOR_CONFIRMADO_MOTOR_NO_VERIFICADO')
        self.assertEqual(self.journal.inspect(VIN)[0][3], 2)
        end = self.journal.estimated_session_end(VIN)
        if action == 'start_engine': self.assertIsNotNone(end)
        else: self.assertIsNone(end)
        self.assertEqual(c._request.call_count, 2)  # Exactly one fake POST and one history GET.

    def test_start_success_waits_for_ui_reader_same_file_across_vins_and_clients(self):
        for reader_vin in (VIN, OTHER_VIN):
            with self.subTest(reader_vin=reader_vin): self._held_ui_read_at_success('start_engine', reader_vin)

    def test_cancel_success_waits_for_ui_reader_same_file_across_vins_and_clients(self):
        for reader_vin in (VIN, OTHER_VIN):
            with self.subTest(reader_vin=reader_vin): self._held_ui_read_at_success('cancel_engine_start', reader_vin)

    def test_start_success_stays_durable_when_revoked_during_storage_wait(self):
        self._held_ui_read_at_success('start_engine', OTHER_VIN, revoke=True)

    def test_cancel_success_stays_durable_when_revoked_during_storage_wait(self):
        self._held_ui_read_at_success('cancel_engine_start', OTHER_VIN, revoke=True)

    def test_success_survives_revocation_during_external_flock_wait(self):
        for action in ('start_engine', 'cancel_engine_start'):
            with self.subTest(action=action):
                c = self.make_client()
                history, allow_success, confirming = [threading.Event() for _ in range(3)]
                ends = []
                transport = c._request.side_effect
                def request(route, **kwargs):
                    if not kwargs.get('method'):
                        history.set()
                        if not allow_success.wait(3): raise AssertionError('history barrier')
                    return transport(route, **kwargs)
                c._request.side_effect = request
                confirm = c._engine_journal.confirm_provider
                def confirmed(*args, **kwargs):
                    ends.append(kwargs['estimated_end'])
                    confirming.set()
                    return confirm(*args, **kwargs)
                c._engine_journal.confirm_provider = confirmed
                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                    worker = pool.submit(self.command, action, c)
                    try:
                        self.assertTrue(history.wait(3))
                        with self._storage_blocker('flock'):
                            allow_success.set()
                            self.assertTrue(confirming.wait(3))
                            c.request_engine_revocation()
                            pool.submit(c.revoke_engine).result(timeout=0.5)
                            with self.assertRaises(concurrent.futures.TimeoutError): worker.result(timeout=0.15)
                        self.assertEqual(worker.result(timeout=3), 'PROVEEDOR_CONFIRMADO_MOTOR_NO_VERIFICADO')
                    finally:
                        allow_success.set()
                self.assertEqual(self.journal.inspect(VIN)[0][3], 2)
                self.assertEqual(self.journal.estimated_session_end(VIN), ends[0])
                self.assertEqual(c._request.call_count, 2)

    @contextmanager
    def _storage_blocker(self, kind):
        if kind == 'mutex':
            with client._journal_access(self.path, reader=True):
                yield
        else:
            # Independent open description, real kernel flock contention without
            # holding the process mutex (the worker must pass that mutex first).
            with open(str(self.path.resolve()) + '.access.lock', 'a+b') as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                yield

    def _blocked_before_dispatch(self, kind, phase, action, *, revoke=True):
        c = self.make_client()
        if phase == 'reserve': c._token = None  # Waiting cannot even authenticate.
        preflight, allow_preflight, waiting = [threading.Event() for _ in range(3)]
        inspect = c._engine_journal.inspect
        calls = [0]
        def at_preflight(vin, **kwargs):
            calls[0] += 1
            if phase == 'preflight' and calls[0] == 2:
                preflight.set()
                if not allow_preflight.wait(3): raise AssertionError('preflight barrier')
            return inspect(vin, **kwargs)
        c._engine_journal.inspect = at_preflight
        check = client._check_storage_wait
        checks = [0]
        def observed(cancelled, deadline):
            if (threading.current_thread().name.startswith('wait-worker')
                    and deadline is not None):
                checks[0] += 1
                # Observe a RETRY, not just arrival before lock acquisition:
                # mutex check #2 follows a failed timed acquire; flock #4
                # follows a failed LOCK_NB and its local sleep.
                if checks[0] >= (2 if kind == 'mutex' else 4): waiting.set()
            return check(cancelled, deadline)
        with patch.object(client, '_check_storage_wait', side_effect=observed), \
                patch.object(client, 'ENGINE_STORAGE_WAIT', 5.0 if revoke else 0.15), \
                concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix='wait-worker') as pool:
            worker = None
            try:
                if phase == 'preflight':
                    worker = pool.submit(self.command, action, c)
                    self.assertTrue(preflight.wait(3))
                with self._storage_blocker(kind):
                    waiting.clear()
                    checks[0] = 0
                    if phase == 'reserve': worker = pool.submit(self.command, action, c)
                    else: allow_preflight.set()
                    self.assertTrue(waiting.wait(3))
                    if revoke:
                        c.request_engine_revocation()
                        # The lock is STILL HELD. unload must not depend on it.
                        pool.submit(c.revoke_engine).result(timeout=0.5)
                    with self.assertRaises(client.OnStarError): worker.result(timeout=1)
                    c.login.assert_not_called()
                    c._request.assert_not_called()
            finally:
                allow_preflight.set()
        rows = self.journal.inspect(VIN)
        if phase == 'reserve': self.assertEqual(rows, [])
        else:
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0][1:], (action, None, 0))
        self.assertIsNone(self.journal.estimated_session_end(VIN))

    def test_unload_revokes_mutex_wait_during_reserve(self):
        for action in ('start_engine', 'cancel_engine_start'):
            with self.subTest(action=action): self._blocked_before_dispatch('mutex', 'reserve', action)

    def test_unload_revokes_flock_wait_during_reserve(self):
        for action in ('start_engine', 'cancel_engine_start'):
            with self.subTest(action=action): self._blocked_before_dispatch('flock', 'reserve', action)

    def test_unload_revokes_mutex_wait_during_preflight(self):
        # Fresh journal per action: an abandoned durable marker must stay blocking.
        self._blocked_before_dispatch('mutex', 'preflight', 'start_engine')

    def test_unload_revokes_flock_wait_during_preflight(self):
        self._blocked_before_dispatch('flock', 'preflight', 'cancel_engine_start')

    def test_unload_revokes_mutex_wait_during_cancel_preflight(self):
        self._blocked_before_dispatch('mutex', 'preflight', 'cancel_engine_start')

    def test_unload_revokes_flock_wait_during_start_preflight(self):
        self._blocked_before_dispatch('flock', 'preflight', 'start_engine')

    def test_predispatch_mutex_and_flock_waits_expire_without_revocation(self):
        for kind in ('mutex', 'flock'):
            with self.subTest(kind=kind): self._blocked_before_dispatch(kind, 'reserve', 'start_engine', revoke=False)

    def test_preflight_wait_expires_preserving_pending_marker(self):
        self._blocked_before_dispatch('flock', 'preflight', 'start_engine', revoke=False)

    def test_preflight_mutex_wait_expires_preserving_pending_marker(self):
        self._blocked_before_dispatch('mutex', 'preflight', 'cancel_engine_start', revoke=False)

    def test_current_cli_process_waits_for_ui_read_without_sqlite_busy(self):
        self.command()
        code = ('import importlib.util,sys; s=importlib.util.spec_from_file_location("offline",sys.argv[1]); '
                'm=importlib.util.module_from_spec(s); s.loader.exec_module(m); '
                'print("ready",flush=True); print(m.EngineJournal(sys.argv[2]).inspect(sys.argv[3])[0][3])')
        with client._journal_access(self.path, reader=True), closing(sqlite3.connect(self.path)) as db:
            db.execute('BEGIN')
            db.execute('SELECT * FROM attempts').fetchall()
            child = subprocess.Popen([sys.executable, '-c', code, str(SOURCE), str(self.path), VIN],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                self.assertEqual(child.stdout.readline().strip(), 'ready')
                with self.assertRaises(subprocess.TimeoutExpired): child.wait(timeout=0.15)
            except BaseException:
                child.kill()
                child.communicate()
                raise
        stdout, stderr = child.communicate(timeout=3)
        self.assertEqual(child.returncode, 0, stderr)
        self.assertEqual(stdout.strip(), '2')

    def test_revocation_after_waiting_prepost_validation_prevents_submission(self):
        inspect = self.c._engine_journal.inspect
        calls = [0]
        def revoke_at_prepost(vin, **kwargs):
            rows = inspect(vin, **kwargs)
            calls[0] += 1
            if calls[0] == 2: self.c.request_engine_revocation()
            return rows
        self.c._engine_journal.inspect = revoke_at_prepost
        with self.assertRaises(client.OnStarError): self.command()
        self.c._request.assert_not_called()
        self.assertEqual(self.journal.inspect(VIN)[0][3], 0)

    def test_first_uncertain_start_never_creates_session(self):
        self.c._request.side_effect = OSError('fake interrupted submission')
        with self.assertRaises(client.OnStarError): self.command()
        self.assertIsNone(self.journal.estimated_session_end(VIN))
        self.assertEqual(self.journal.inspect(VIN)[0][3], 0)

    def test_long_submission_delay_does_not_consume_success_window(self):
        clock = [1000]
        transport = self.c._request.side_effect
        def request(route, **kw):
            clock[0] = 2000
            return transport(route, **kw)
        self.c._request.side_effect = request
        with patch.object(client.time, 'time', side_effect=lambda: clock[0]): self.command()
        self.assertEqual(self.journal.estimated_session_end(VIN), 2900)
        self.assertEqual(self.journal.inspect(VIN)[0][3], 2)

    def test_cancel_success_and_replacement_start_ordering(self):
        with patch.object(client.time, 'time', return_value=1000): self.command()
        self.command('cancel_engine_start')
        self.assertIsNone(self.journal.estimated_session_end(VIN))
        replacement = self.make_client()
        with patch.object(client.time, 'time', return_value=1100): self.command(c=replacement)
        self.assertEqual(self.journal.estimated_session_end(VIN), 2000)

    def test_atomic_auxiliary_insert_and_commit_failure_preserve_old_session(self):
        with patch.object(client.time, 'time', return_value=1000): self.command()
        real_connect = sqlite3.connect
        for phase in ('insert', 'commit'):
            class Broken(sqlite3.Connection):
                def execute(self, sql, parameters=()):
                    if phase == 'insert' and sql.startswith('INSERT INTO estimated_sessions'):
                        raise sqlite3.OperationalError('fake')
                    return super().execute(sql, parameters)
                def commit(self):
                    row = self.execute('SELECT resolved FROM attempts ORDER BY rowid DESC LIMIT 1').fetchone()
                    if phase == 'commit' and row == (2,): raise sqlite3.OperationalError('fake')
                    return super().commit()
            c = self.make_client()
            with patch.object(client.sqlite3, 'connect', side_effect=lambda *a, **k:
                real_connect(*a, **k, factory=Broken)):
                with self.assertRaises(client.OnStarError): self.command(c=c)
            self.assertEqual(self.journal.inspect(VIN)[0][3], 0)
            self.assertEqual(self.journal.estimated_session_end(VIN), 1900)
            self.journal.reconcile(VIN, self.journal.inspect(VIN)[0][0],
                acknowledgement='VERIFIQUE PRESENCIALMENTE Y RECONCILIE LA ORDEN')

    def test_exact_f914_rollback_upgrade_no_resurrection_or_schema_change(self):
        old = types.ModuleType('old_session_client')
        source = subprocess.check_output(['git', 'show', BASE + ':custom_components/onstar_uy/client.py'], cwd=ROOT, text=True)
        exec(compile(source, '<f914-client>', 'exec'), old.__dict__)
        for action in ('cancel_engine_start', 'start_engine'):
            with patch.object(client.time, 'time', return_value=1000): self.command()
            old_c = self.make_client(old)
            self.command(action, old_c)
            self.assertIsNone(self.make_client().estimated_session_end(VIN))
            self.assertEqual(old.EngineJournal(self.path).inspect(VIN), self.journal.inspect(VIN))
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone(), (1,))
            self.assertEqual([r[1] for r in db.execute('PRAGMA table_info(attempts)')],
                ['attempt', 'vin', 'action', 'request_id', 'resolved'])

    def test_expiry_survives_actual_new_process_without_network(self):
        with patch.object(client.time, 'time', return_value=1000): self.command()
        code = ('import importlib.util,sys; s=importlib.util.spec_from_file_location("offline",sys.argv[1]); '
                'm=importlib.util.module_from_spec(s); s.loader.exec_module(m); '
                'print(m.EngineJournal(sys.argv[2]).estimated_session_end(sys.argv[3]))')
        result = subprocess.run([sys.executable, '-c', code, str(SOURCE), str(self.path), VIN], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), '1900.0')
        self.assertEqual(self.c._request.call_count, 2)

    def test_late_success_after_waiter_cancel_and_revocation_is_durable(self):
        entered, release = threading.Event(), threading.Event()
        transport = self.c._request.side_effect
        def request(route, **kw):
            if not kw.get('method'):
                entered.set()
                if not release.wait(3): raise AssertionError('test release missing')
            return transport(route, **kw)
        self.c._request.side_effect = request
        async def scenario():
            worker = asyncio.create_task(asyncio.to_thread(self.command))
            waiter = asyncio.ensure_future(asyncio.shield(worker))
            self.assertTrue(await asyncio.to_thread(entered.wait, 3))
            waiter.cancel()
            with self.assertRaises(asyncio.CancelledError): await waiter
            self.c.request_engine_revocation()
            await asyncio.to_thread(self.c.revoke_engine)
            release.set()
            await worker
        try: asyncio.run(scenario())
        finally: release.set()
        self.assertIsNotNone(self.make_client().estimated_session_end(VIN))
        self.command('cancel_engine_start', self.make_client())
        self.assertIsNone(self.make_client().estimated_session_end(VIN))

    def test_missing_storage_never_created_by_sensor_read(self):
        missing = self.path.with_name('missing.sqlite')
        with self.assertRaises(client.OnStarError): client.EngineJournal(missing).estimated_session_end(VIN)
        self.assertFalse(missing.exists())

    def test_native_entity_countdown_reload_expiry_cancel_and_remove(self):
        module, event = load_sensor()
        with patch.object(client.time, 'time', return_value=1000): self.command()
        class Hass:
            async def async_add_executor_job(self, fn, *args): return await asyncio.to_thread(fn, *args)
        def entity():
            e = module.OnStarEstimatedSession({'client': self.make_client(), 'vin': VIN})
            e.hass = Hass()
            return e
        async def scenario():
            e = entity()
            with patch.object(module.time, 'time', return_value=1120):
                await e.async_added_to_hass()
                self.assertEqual(e.native_value, 780)
                self.assertEqual(e.extra_state_attributes['fin_estimado_utc'], '1970-01-01T00:31:40+00:00')
                self.assertFalse(e.extra_state_attributes['motor_verificado'])
            await e.async_will_remove_from_hass()
            event.async_track_time_interval.return_value.assert_called_once()
            writes = e.writes
            await e._async_tick()
            self.assertEqual(e.writes, writes)
            restored = entity()
            with patch.object(module.time, 'time', return_value=1200):
                await restored.async_added_to_hass()
                self.assertEqual(restored.native_value, 700)
            with patch.object(module.time, 'time', return_value=1901):
                await restored._async_tick()
                self.assertEqual(restored.native_value, 0)
                self.assertFalse(restored.extra_state_attributes['sesion_estimada_activa'])
            self.assertEqual(self.journal.estimated_session_end(VIN), 1900)  # expiry writes nothing
            self.command('cancel_engine_start', self.make_client())
            await restored._async_tick()
            self.assertIsNone(restored.extra_state_attributes['fin_estimado_utc'])
            await restored.async_will_remove_from_hass()
        asyncio.run(scenario())
        self.assertEqual(self.c._request.call_count, 2)

    def test_native_entity_storage_error_does_not_destroy_estimate(self):
        module, _ = load_sensor()
        c = Mock()
        c.estimated_session_end.side_effect = [1900, client.OnStarError('fake'), 1900]
        e = module.OnStarEstimatedSession({'client': c, 'vin': VIN})
        class Hass:
            async def async_add_executor_job(self, fn, *args): return fn(*args)
        e.hass = Hass()
        async def scenario():
            await e.async_added_to_hass()
            await e._async_tick()
            self.assertFalse(e._attr_available)
            self.assertEqual(e._end, 1900)
            await e._async_tick()
            self.assertTrue(e._attr_available)
            await e.async_will_remove_from_hass()
        asyncio.run(scenario())
