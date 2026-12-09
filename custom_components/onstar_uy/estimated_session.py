"""Local countdown only: no vehicle telemetry and no remote requests."""
import asyncio
from datetime import datetime, timedelta, timezone
import math
import time

from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers.event import async_track_time_interval

from . import DOMAIN
from .client import OnStarError


class OnStarEstimatedSession(SensorEntity):
    """Read durable confirmation locally; expiration NEVER dispatches a command."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_name = "Sesión de arranque estimada restante"
    _attr_icon = "mdi:timer-outline"
    _attr_native_unit_of_measurement = "s"
    _attr_suggested_display_precision = 0

    def __init__(self, state):
        self._client = state["client"]
        self._vin = state["vin"]
        self._attr_unique_id = self._vin + "_estimated_start_remaining"
        self._attr_device_info = {"identifiers": {(DOMAIN, self._vin)}}
        self._attr_available = False
        self._end = None
        self._active = False
        self._update_lock = asyncio.Lock()

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self._active = True
        # Local SQLite only, also discovers a surviving worker's durable SUCCESS
        # after the service waiter was cancelled or the entry was reloaded.
        self.async_on_remove(async_track_time_interval(
            self.hass, self._async_tick, timedelta(seconds=1)))
        await self._async_tick()

    async def async_will_remove_from_hass(self):
        self._active = False
        await super().async_will_remove_from_hass()

    async def _async_tick(self, _now=None):
        # Do not queue ticks or allow an older read to overwrite a newer cancel.
        if not self._active or self._update_lock.locked():
            return
        async with self._update_lock:
            try:
                end = await self.hass.async_add_executor_job(
                    self._client.estimated_session_end, self._vin)
            except OnStarError:
                self._attr_available = False
            else:
                self._end = end
                self._attr_available = True
            if self._active:
                self.async_write_ha_state()

    @property
    def native_value(self):
        return max(0, math.ceil(self._end - time.time())) if self._end is not None else 0

    @property
    def extra_state_attributes(self):
        return {
            "estimado": True,
            "motor_verificado": False,
            "referencia_temporal": "Recepción de SUCCESS del proveedor; no hora física del motor",
            "fin_estimado_utc": datetime.fromtimestamp(self._end, timezone.utc).isoformat()
            if self._end is not None else None,
            "sesion_estimada_activa": self._end is not None and self.native_value > 0,
            "advertencia": "Estimado desde confirmación del proveedor; puede diferir del motor. No garantiza encendido ni apagado.",
        }
