"""Regression for HA overwriting ButtonEntity.state when a button is pressed."""
import importlib.util
import asyncio
from pathlib import Path
import sys
import threading
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch


class ButtonTests(unittest.IsolatedAsyncioTestCase):
    async def test_press_preserves_refresh_state_after_ha_sets_button_timestamp(self):
        button_module = types.ModuleType('homeassistant.components.button')
        coordinator_module = types.ModuleType('homeassistant.helpers.update_coordinator')

        class ButtonEntity:
            state = 'last-pressed-timestamp'

        class CoordinatorEntity:
            def __init__(self, coordinator):
                self.coordinator = coordinator

        button_module.ButtonEntity = ButtonEntity
        coordinator_module.CoordinatorEntity = CoordinatorEntity
        package = types.ModuleType('button_test_package')
        package.DOMAIN = 'onstar_uy'
        package.__path__ = []
        exceptions = types.ModuleType('homeassistant.exceptions')
        exceptions.HomeAssistantError = RuntimeError
        client_module = types.ModuleType('button_test_package.client')
        client_module.OnStarError = RuntimeError
        client_module.OnStarAuthError = type("OnStarAuthError", (RuntimeError,), {})
        client_module.OnStarRejectedError = type("OnStarRejectedError", (RuntimeError,), {})
        path = Path(__file__).resolve().parents[1] / 'custom_components/onstar_uy/button.py'
        spec = importlib.util.spec_from_file_location('button_test_package.button', path)
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'button_test_package': package,
                    'homeassistant.components.button': button_module,
                    'homeassistant.exceptions': exceptions,
                    'button_test_package.client': client_module,
                    'homeassistant.helpers.update_coordinator': coordinator_module}):
            spec.loader.exec_module(module)
            coordinator = types.SimpleNamespace(async_request_refresh=AsyncMock())
            refresh_state = {'force_refresh': False}
            button = module.OnStarRefreshButton({'state': refresh_state, 'coordinator': coordinator, 'vin': 'test-vin'})
            # HA sets the public state to its press timestamp before async_press.
            button.state = 'new-last-pressed-timestamp'
            await button.async_press()
            self.assertTrue(refresh_state['force_refresh'])
            coordinator.async_request_refresh.assert_awaited_once()

            lock = asyncio.Lock()
            await lock.acquire()
            state = {'client': types.SimpleNamespace(control=lambda *args: 'SUCCESS'),
                     'vin': 'test-vin', 'control_lock': lock, 'entry': types.SimpleNamespace(async_start_reauth=Mock())}
            activate = module.OnStarControlButton(state, 'honk', 'Bocina', 'mdi:bullhorn')
            with self.assertRaisesRegex(RuntimeError, 'en curso'):
                await activate.async_press()
            stop = module.OnStarControlButton(state, 'cancel_honk', 'Apagar', 'mdi:bullhorn')
            stop.hass = types.SimpleNamespace(async_add_executor_job=AsyncMock(return_value='SUCCESS'))
            stop.async_write_ha_state = lambda: None
            await stop.async_press()
            stop.hass.async_add_executor_job.assert_awaited_once()
            self.assertEqual(stop.extra_state_attributes['resultado_ultimo_comando'], 'SUCCESS')
            lock.release()

            for error, reauth in [(client_module.OnStarAuthError('Rejected'), True),
                                   (RuntimeError('Offline'), False)]:
                state['entry'].async_start_reauth.reset_mock()
                stop.hass.async_add_executor_job = AsyncMock(side_effect=error)
                with self.assertRaises(RuntimeError):
                    await stop.async_press()
                stop.hass.async_add_executor_job.assert_awaited_once()
                self.assertEqual(state['entry'].async_start_reauth.called, reauth)

            start = module.OnStarControlButton(state, 'start_engine', 'Arranque', '')
            cancel = module.OnStarControlButton(state, 'cancel_engine_start', 'Cancelar', '')
            enabled = {'remote_start_pilot': True}
            self.assertTrue(module.remote_start_enabled({}, {'model': 'Chevrolet Onix Premier'}))
            self.assertFalse(module.remote_start_enabled({'remote_start_pilot': False}, {'model': 'Onix'}))
            self.assertFalse(module.remote_start_enabled({}, {'model': 'Unknown'}))
            result = 'PROVEEDOR_CONFIRMADO_MOTOR_NO_VERIFICADO'
            executor = AsyncMock(return_value=result)
            for control in (start, cancel):
                self.assertFalse(control._attr_entity_registry_enabled_default)
                control.hass = types.SimpleNamespace(async_add_executor_job=executor)
                control.async_write_ha_state = Mock()
                # Persisted entity registry enablement cannot bypass explicit opt-out.
                control._attr_entity_registry_enabled_default = True
                for data in ({}, {'remote_start_pilot': 'true'}, {'remote_start_pilot': False}):
                    state['entry'].data = data
                    self.assertFalse(control.available)
                    with self.assertRaisesRegex(RuntimeError, 'deshabilitado'):
                        await control.async_press()
            executor.assert_not_awaited()
            state['entry'].data = enabled
            entered, release = asyncio.Event(), asyncio.Event()

            async def fake_executor(command):
                self.assertTrue(command.keywords['engine_start_enabled'])
                entered.set()
                await release.wait()
                return result

            executor.side_effect = fake_executor
            # Test both directions and cancel the service await, not the worker.
            for active, other in ((start, cancel), (cancel, start)):
                entered.clear()
                release.clear()
                pending = asyncio.create_task(active.async_press())
                await asyncio.wait_for(entered.wait(), 1)
                with self.assertRaisesRegex(RuntimeError, 'en curso'):
                    await other.async_press()
                pending.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await pending
                self.assertTrue(lock.locked())
                for control in (active, other):
                    with self.assertRaisesRegex(RuntimeError, 'en curso'):
                        await control.async_press()
                release.set()
                await asyncio.wait_for(active._engine_task, 1)
                self.assertFalse(lock.locked())
                self.assertEqual(active.extra_state_attributes['resultado_ultimo_comando'], result)
            self.assertEqual(executor.await_count, 2)
            for control in (start, cancel):
                for error, expected in ((RuntimeError('secret-token'), 'NO_CONFIRMADO'),
                                        (client_module.OnStarRejectedError('secret-token'), 'RECHAZADO_POR_PROVEEDOR'),
                                        (client_module.OnStarAuthError('secret-token'), 'AUTENTICACION_REQUERIDA')):
                    control.hass.async_add_executor_job = AsyncMock(side_effect=error)
                    state['entry'].async_start_reauth.reset_mock()
                    with self.assertRaises(RuntimeError) as raised:
                        await control.async_press()
                    self.assertNotIn('secret-token', str(raised.exception))
                    self.assertEqual(control.extra_state_attributes['resultado_ultimo_comando'], expected)
                    self.assertEqual(state['entry'].async_start_reauth.called, expected == 'AUTENTICACION_REQUERIDA')
                    self.assertFalse(lock.locked())

            # Exercise a real executor thread with fake command transport.
            thread_entered, thread_release = threading.Event(), threading.Event()
            calls = []

            def blocking_control(vin, action, **kwargs):
                calls.append(action)
                thread_entered.set()
                if not thread_release.wait(2):
                    raise AssertionError('Test worker did not release')
                return result

            state['client'].control = blocking_control
            loop = asyncio.get_running_loop()
            start.hass.async_add_executor_job = lambda command: loop.run_in_executor(None, command)
            pending = asyncio.create_task(start.async_press())
            try:
                self.assertTrue(await asyncio.to_thread(thread_entered.wait, 1))
                pending.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await pending
                self.assertTrue(lock.locked())
                for control in (start, cancel):
                    with self.assertRaisesRegex(RuntimeError, 'en curso'):
                        await control.async_press()
                self.assertEqual(calls, ['start_engine'])
            finally:
                thread_release.set()
                await asyncio.wait_for(start._engine_task, 1)
            self.assertFalse(lock.locked())
