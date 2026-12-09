"""Real HA executor/cancellation and service errors; fake physical transport only."""
import asyncio
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from custom_components.onstar_uy.button import OnStarControlButton, async_setup_entry
from custom_components.onstar_uy.client import OnStarAuthError, OnStarError


class EngineButtonRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.hass = HomeAssistant(self.tmp.name)
        self.lock = asyncio.Lock()
        self.client = Mock()
        self.entry = SimpleNamespace(data={'remote_start_pilot': True}, async_start_reauth=Mock())
        self.button = OnStarControlButton({'client': self.client, 'entry': self.entry,
            'vin': '1G1AA1AA1A1000001', 'control_lock': self.lock},
            'start_engine', 'Fake engine', 'mdi:engine')
        self.button.hass = self.hass
        self.button.async_write_ha_state = Mock()

    async def asyncTearDown(self):
        await self.hass.async_stop()
        self.tmp.cleanup()

    async def test_registry_upgrade_preserves_ids_and_user_disable(self):
        vin = '1G1AA1AA1A1000001'
        self.entry.entry_id = 'test-entry'
        self.entry.data = {}
        self.hass.data['onstar_uy'] = {self.entry.entry_id: {
            'vehicle': {'model': 'Onix'}, 'vin': vin, 'client': self.client,
            'entry': self.entry, 'control_lock': self.lock, 'coordinator': Mock(), 'state': {},
        }}
        devices = self.hass.data[dr.DATA_REGISTRY] = dr.DeviceRegistry(self.hass)
        await devices.async_load()
        self.hass.config_entries = SimpleNamespace(async_wait_initialized=AsyncMock(),
                                                   async_get_entry=Mock(return_value=None))
        registry = er.async_get(self.hass)
        await registry.async_load()
        start = registry.async_get_or_create('button', 'onstar_uy', vin + '_control_start_engine',
            suggested_object_id='auto_onix_arranque_remoto_experimental',
            disabled_by=er.RegistryEntryDisabler.INTEGRATION)
        stop = registry.async_get_or_create('button', 'onstar_uy', vin + '_control_cancel_engine_start',
            suggested_object_id='auto_onix_cancelar_arranque_remoto_experimental',
            disabled_by=er.RegistryEntryDisabler.USER)
        added = Mock()
        await async_setup_entry(self.hass, self.entry, added)
        self.assertIsNone(registry.async_get(start.entity_id).disabled_by)
        self.assertEqual(registry.async_get(stop.entity_id).disabled_by, er.RegistryEntryDisabler.USER)
        by_uid = {entity.unique_id: entity for entity in added.call_args.args[0]}
        self.assertEqual(by_uid[start.unique_id].name, 'Arranque remoto')
        self.assertEqual(by_uid[stop.unique_id].name, 'Cancelar arranque remoto')
        self.client.control.assert_not_called()

    async def cancellation(self, owner, fail=False):
        entered, release = threading.Event(), threading.Event()
        def control(*args, **kwargs):
            entered.set()
            if not release.wait(3):
                raise AssertionError('test worker not released')
            if fail:
                raise OnStarError('fake late failure')
            return 'PROVEEDOR_CONFIRMADO_MOTOR_NO_VERIFICADO'
        self.client.control.side_effect = control
        caller = asyncio.create_task(self.button.async_press())
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 1))
            target = self.button._engine_task if owner else caller
            target.cancel()
            await asyncio.sleep(.03)
            self.assertTrue(self.lock.locked())
            self.assertFalse(self.button._engine_task.done())
            with self.assertRaises(HomeAssistantError):
                await self.button.async_press()
            if owner:
                target.cancel()  # Repeated cancellation cannot release early.
                await asyncio.sleep(.03)
                self.assertTrue(self.lock.locked())
        finally:
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await caller
            if not owner:
                if fail:
                    with self.assertRaises(HomeAssistantError):
                        await self.button._engine_task
                else:
                    await self.button._engine_task
        self.assertFalse(self.lock.locked())
        self.assertEqual(self.client.control.call_count, 1)

    async def test_cancelled_service_keeps_lock_until_worker_terminal(self):
        await self.cancellation(owner=False)

    async def test_cancelled_owner_keeps_lock_until_worker_terminal(self):
        await self.cancellation(owner=True)

    async def test_cancelled_service_late_failure_does_not_log_unhandled_exception(self):
        loop = asyncio.get_running_loop()
        original = loop.get_exception_handler()
        errors = []
        loop.set_exception_handler(lambda loop, context: errors.append(context))
        try:
            await self.cancellation(owner=False, fail=True)
            await asyncio.sleep(0)
            self.assertEqual(errors, [])
        finally:
            loop.set_exception_handler(original)

    async def test_cancelled_owner_late_failure_preserves_cancelled_error(self):
        await self.cancellation(owner=True, fail=True)

    async def test_auth_failure_remains_haerror_with_reauth_no_retry(self):
        self.client.control.side_effect = OnStarAuthError('private')
        with self.assertRaises(HomeAssistantError) as error:
            await self.button.async_press()
        self.assertNotIn('private', str(error.exception))
        self.entry.async_start_reauth.assert_called_once_with(self.hass)
        self.assertEqual(self.client.control.call_count, 1)
        self.assertFalse(self.lock.locked())

    async def test_uncertain_failure_remains_sanitized_haerror(self):
        self.client.control.side_effect = OnStarError('private')
        with self.assertRaises(HomeAssistantError) as error:
            await self.button.async_press()
        self.assertNotIn('private', str(error.exception))
        self.entry.async_start_reauth.assert_not_called()
        self.assertEqual(self.client.control.call_count, 1)
        self.assertFalse(self.lock.locked())
