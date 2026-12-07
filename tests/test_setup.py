"""Authentication failures stop setup/polling; transport failures remain retryable."""
import asyncio
from functools import partial
import importlib.util
import threading
import time
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1] / 'custom_components/onstar_uy'


class SetupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        class ConfigEntryError(Exception):
            pass
        class ConfigEntryAuthFailed(ConfigEntryError):
            pass
        class ConfigEntryNotReady(ConfigEntryError):
            pass
        self.auth_failed = ConfigEntryAuthFailed
        self.not_ready = ConfigEntryNotReady
        self.entry_error = ConfigEntryError
        exceptions = types.ModuleType('homeassistant.exceptions')
        exceptions.ConfigEntryError = ConfigEntryError
        exceptions.ConfigEntryAuthFailed = ConfigEntryAuthFailed
        exceptions.ConfigEntryNotReady = ConfigEntryNotReady
        class Coordinator:
            def __init__(self, hass, logger, **kwargs):
                self.update = kwargs['update_method']
            async def async_config_entry_first_refresh(self):
                await self.update()
        updates = types.ModuleType('homeassistant.helpers.update_coordinator')
        updates.DataUpdateCoordinator = Coordinator
        updates.UpdateFailed = type('UpdateFailed', (Exception,), {})
        self.update_failed = updates.UpdateFailed
        helpers = types.ModuleType('homeassistant.helpers')
        helpers.config_validation = types.SimpleNamespace(string=str, boolean=bool)
        vol = types.ModuleType('probatio')
        vol.Schema = lambda value, **kwargs: value
        vol.Required = vol.Optional = lambda value, **kwargs: value
        vol.All = lambda *args: args
        vol.Coerce = lambda value: value
        vol.Range = lambda **kwargs: kwargs
        vol.ALLOW_EXTRA = True
        spec = importlib.util.spec_from_file_location('setup_test_package.client', ROOT / 'client.py')
        client_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(client_module)
        self.client_module = client_module
        self.auth_error = client_module.OnStarAuthError
        self.network_error = client_module.OnStarError
        self.client = types.SimpleNamespace(
            vehicles=lambda: [{'vin':'FAKE-A'}],
            health=lambda vin: {}, extra_readings=lambda vin: {}, location=lambda vin: None)
        credentials = types.ModuleType('setup_test_package.credentials')
        credentials.KEY_FILENAME = 'test.json'
        credentials.SigningKeyError = type('SigningKeyError', (self.network_error,), {})
        self.signing_error = credentials.SigningKeyError
        credentials.make_client = lambda *args: self.client
        spec = importlib.util.spec_from_file_location('setup_test_package', ROOT / '__init__.py', submodule_search_locations=[str(ROOT)])
        self.module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'setup_test_package':self.module,
                'setup_test_package.client':client_module, 'setup_test_package.credentials':credentials,
                'probatio':vol,'homeassistant':types.ModuleType('homeassistant'),
                'homeassistant.helpers':helpers,'homeassistant.exceptions':exceptions,
                'homeassistant.helpers.update_coordinator':updates}):
            spec.loader.exec_module(self.module)
        self.hass = types.SimpleNamespace(data={},config=types.SimpleNamespace(path=lambda p:p),
            async_add_executor_job=AsyncMock(side_effect=lambda func,*args:func(*args)),
            config_entries=types.SimpleNamespace(async_forward_entry_setups=AsyncMock()))
        self.entry = types.SimpleNamespace(data={'vin':'FAKE-A','auto_refresh':False,'scan_interval':1800},entry_id='test')

    async def test_cancel_and_reload_keep_engine_exclusion_until_worker_finishes(self):
        """Real client/button/setup/unload, real threads, only HTTP and HA are fake."""
        button_api = types.ModuleType('homeassistant.components.button')
        button_api.ButtonEntity = type('ButtonEntity', (), {})
        coordinator_api = types.ModuleType('homeassistant.helpers.update_coordinator')
        coordinator_api.CoordinatorEntity = type('CoordinatorEntity', (), {})
        exceptions = types.ModuleType('homeassistant.exceptions')
        exceptions.HomeAssistantError = RuntimeError
        spec = importlib.util.spec_from_file_location('setup_test_package.button', ROOT / 'button.py')
        buttons = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {
                'setup_test_package': self.module,
                'setup_test_package.client': self.client_module,
                'homeassistant.components.button': button_api,
                'homeassistant.helpers.update_coordinator': coordinator_api,
                'homeassistant.exceptions': exceptions}):
            spec.loader.exec_module(buttons)

        self.entry.data.update(remote_start_pilot=True,
                               remote_start_pilot_ack='ACEPTO PILOTO NO VALIDADO')
        self.entry.async_start_reauth = Mock()
        self.hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
        loop = asyncio.get_running_loop()
        success = 'PROVEEDOR_CONFIRMADO_MOTOR_NO_VERIFICADO'

        def new_client():
            c = self.client_module.OnStarClient('fake-user', 'fake-password', 'fake-key', 'fake-device')
            c._token, c._expires = 'fake-token', time.monotonic() + 1000
            c.vehicles = lambda: [{'vin': 'FAKE-A'}]
            c.health = c.extra_readings = lambda vin: {}
            c.location = lambda vin: None
            c._request = Mock(side_effect=lambda path, **kw: (
                (202, '{"requestId":"fake"}') if kw.get('method') == 'POST'
                else (200, '{"status":"SUCCESS"}')))
            return c

        def button(state, action):
            b = buttons.OnStarControlButton(state, action, '', '')
            b.hass = self.hass
            b.async_write_ha_state = Mock()
            return b

        for action in ('start_engine', 'cancel_engine_start'):
            for phase in ('POST', 'history'):
                for cancel_executor in (False, True):
                    with self.subTest(action=action, phase=phase, cancel_executor=cancel_executor):
                        entered, release, finished = (threading.Event() for _ in range(3))
                        old = self.client = new_client()
                        transport = old._request.side_effect
                        executor_futures = []

                        def blocked_transport(path, **kwargs):
                            if not entered.is_set() and ((kwargs.get('method') == 'POST') == (phase == 'POST')):
                                entered.set()
                                if not release.wait(5):
                                    raise AssertionError('Test worker did not release')
                            return transport(path, **kwargs)

                        old._request.side_effect = blocked_transport

                        def executor(func, *args):
                            def run():
                                try:
                                    return func(*args)
                                finally:
                                    if isinstance(func, partial) and func.func == old.control:
                                        finished.set()
                            future = loop.run_in_executor(None, run)
                            if isinstance(func, partial) and func.func == old.control:
                                executor_futures.append(future)
                            return future

                        self.hass.async_add_executor_job = executor
                        await self.module.async_setup_entry(self.hass, self.entry)
                        old_state = self.hass.data['onstar_uy']['test']
                        active = button(old_state, action)
                        pending = asyncio.create_task(active.async_press())
                        try:
                            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                            pending.cancel()
                            with self.assertRaises(asyncio.CancelledError):
                                await pending
                            if cancel_executor:
                                self.assertTrue(executor_futures[0].cancel())
                                await asyncio.sleep(0)
                            self.assertTrue(await self.module.async_unload_entry(self.hass, self.entry))
                            self.assertNotIn('test', self.hass.data['onstar_uy'])
                            replacement = self.client = new_client()
                            await self.module.async_setup_entry(self.hass, self.entry)
                            state = self.hass.data['onstar_uy']['test']
                            self.assertIsNot(state['client'], old_state['client'])
                            self.assertIsNot(state['control_lock'], old_state['control_lock'])
                            # Both commands must fail closed on the replacement client.
                            for blocked in ('start_engine', 'cancel_engine_start'):
                                with self.assertRaises(RuntimeError):
                                    await button(state, blocked).async_press()
                            replacement._request.assert_not_called()
                            # Another VIN stays independent, even on the active client.
                            self.assertEqual(await asyncio.to_thread(
                                old.control, 'FAKE-B', action, engine_start_enabled=True), success)
                            self.assertEqual(sum(call.kwargs.get('method') == 'POST'
                                                 for call in old._request.call_args_list), 2)
                        finally:
                            release.set()
                            self.assertTrue(await asyncio.to_thread(finished.wait, 2))
                            try:
                                await asyncio.wait_for(active._engine_task, 2)
                            except asyncio.CancelledError:
                                if not cancel_executor:
                                    raise
                        # Only real worker completion allows a new command after reload.
                        self.assertEqual(await asyncio.to_thread(
                            replacement.control, 'FAKE-A', action, engine_start_enabled=True), success)
                        self.assertEqual(replacement._request.call_count, 2)
                        await self.module.async_unload_entry(self.hass, self.entry)

    async def test_setup_auth_failure_is_not_retryable(self):
        self.client.vehicles = lambda: (_ for _ in ()).throw(self.auth_error('Rejected'))
        with self.assertRaises(self.auth_failed):
            await self.module.async_setup_entry(self.hass,self.entry)
        self.hass.config_entries.async_forward_entry_setups.assert_not_awaited()

    async def test_setup_transport_failure_is_retryable(self):
        self.client.vehicles = lambda: (_ for _ in ()).throw(self.network_error('Offline'))
        with self.assertRaises(self.not_ready):
            await self.module.async_setup_entry(self.hass,self.entry)

    async def test_missing_or_ambiguous_vehicle_is_entry_error(self):
        for vehicles, vin in [([], 'FAKE-A'), ([{'vin':'OTHER'}], 'FAKE-A'),
                              ([{'vin':'A'},{'vin':'B'}], None)]:
            with self.subTest(vehicles=vehicles):
                self.client.vehicles = lambda: vehicles
                self.entry.data['vin'] = vin
                with self.assertRaises(self.entry_error) as raised:
                    await self.module.async_setup_entry(self.hass,self.entry)
                self.assertNotIsInstance(raised.exception,self.not_ready)

    async def test_update_auth_failures_propagate_including_optional_queries(self):
        for method in ('health','extra_readings','location'):
            with self.subTest(method=method):
                original = getattr(self.client,method)
                def reject(vin):
                    raise self.auth_error('Rejected')
                setattr(self.client,method,reject)
                with self.assertRaises(self.auth_failed):
                    await self.module.async_setup_entry(self.hass,self.entry)
                setattr(self.client,method,original)

    async def test_update_transport_failure_is_update_failed(self):
        self.client.health = lambda vin: (_ for _ in ()).throw(self.network_error('Offline'))
        with self.assertRaises(self.update_failed):
            await self.module.async_setup_entry(self.hass,self.entry)

    async def test_invalid_client_configuration_does_not_retry(self):
        self.client.vehicles = lambda: (_ for _ in ()).throw(self.signing_error('Invalid client'))
        with self.assertRaises(self.entry_error) as raised:
            await self.module.async_setup_entry(self.hass, self.entry)
        self.assertNotIsInstance(raised.exception, self.not_ready)
        self.assertNotIsInstance(raised.exception, self.auth_failed)
