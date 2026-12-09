"""Real HA executor/cancellation and service errors; fake physical transport only."""
import asyncio
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from custom_components.onstar_uy.button import OnStarControlButton, REMOTE_START_ACK
from custom_components.onstar_uy.client import OnStarAuthError, OnStarError


class EngineButtonRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.hass = HomeAssistant(self.tmp.name)
        self.lock = asyncio.Lock()
        self.client = Mock()
        self.entry = SimpleNamespace(data={'remote_start_pilot': True,
            'remote_start_pilot_ack': REMOTE_START_ACK}, async_start_reauth=Mock())
        self.button = OnStarControlButton({'client': self.client, 'entry': self.entry,
            'vin': '1G1AA1AA1A1000001', 'control_lock': self.lock},
            'start_engine', 'Fake engine', 'mdi:engine')
        self.button.hass = self.hass
        self.button.async_write_ha_state = Mock()

    async def asyncTearDown(self):
        await self.hass.async_stop()
        self.tmp.cleanup()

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
