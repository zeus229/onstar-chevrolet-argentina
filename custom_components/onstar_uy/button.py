"""Refresh and vehicle controls."""
import asyncio
from functools import partial
import json
import re

from homeassistant.components.button import ButtonEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.exceptions import HomeAssistantError

try:
    from homeassistant.const import EntityCategory
    DIAGNOSTIC = EntityCategory.DIAGNOSTIC
except ImportError:  # unit tests run without Home Assistant installed
    DIAGNOSTIC = "diagnostic"

from . import DOMAIN
from .client import OnStarAuthError, OnStarError, OnStarRejectedError

REMOTE_START_OPTION = "remote_start_pilot"
ENGINE_ACTIONS = {"start_engine", "cancel_engine_start"}

CONTROL_BUTTONS = (
    ("lock", "Bloquear puertas", "mdi:lock"),
    ("unlock", "Desbloquear puertas", "mdi:lock-open"),
    ("flash", "Destellar luces", "mdi:car-light-high"),
    ("cancel_flash", "Apagar destellos", "mdi:car-light-dimmed"),
    ("honk", "Activar bocina", "mdi:bullhorn"),
    ("cancel_honk", "Apagar bocina", "mdi:bullhorn-outline"),
    ("start_engine", "Arranque remoto", "mdi:engine"),
    ("cancel_engine_start", "Cancelar arranque remoto", "mdi:engine-off"),
)


def remote_start_enabled(data, vehicle):
    if REMOTE_START_OPTION in data:
        return data[REMOTE_START_OPTION] is True
    # Onix is the model verified so far; the vehicle/account list does not
    # supply a validated remote-start capability flag.
    return bool(re.search(r"\bonix\b", str(vehicle.get("model", "")), re.IGNORECASE))


async def async_setup_entry(hass, entry, async_add_entities):
    state = hass.data[DOMAIN][entry.entry_id]
    if remote_start_enabled(entry.data, state["vehicle"]):
        from homeassistant.helpers import entity_registry as er

        registry = er.async_get(hass)
        for action in ENGINE_ACTIONS:
            entity_id = registry.async_get_entity_id("button", DOMAIN, state["vin"] + "_control_" + action)
            existing = registry.async_get(entity_id) if entity_id else None
            if existing is not None and existing.disabled_by == er.RegistryEntryDisabler.INTEGRATION:
                registry.async_update_entity(entity_id, disabled_by=None)
    async_add_entities([OnStarRefreshButton(state), OnStarDumpButton(state)] + [
        OnStarControlButton(state, *control) for control in CONTROL_BUTTONS])


class OnStarControlButton(ButtonEntity):
    _attr_has_entity_name = True
    _attr_available = True

    def __init__(self, state, action, name, icon):
        self._client = state["client"]
        self._entry = state["entry"]
        self._vin = state["vin"]
        self._vehicle = state.get("vehicle", {})
        self._action = action
        if action in ENGINE_ACTIONS:
            self._attr_entity_registry_enabled_default = self._remote_start_enabled()
        self._control_lock = state["control_lock"]
        self._attr_name = name
        self._attr_icon = icon
        self._attr_unique_id = self._vin + "_control_" + action
        self._attr_device_info = {"identifiers": {(DOMAIN, self._vin)}}
        self._result = "SIN_EJECUTAR"

    def _remote_start_enabled(self):
        return remote_start_enabled(getattr(self._entry, "data", {}), self._vehicle)

    @property
    def available(self):
        return self._action not in ENGINE_ACTIONS or self._remote_start_enabled()

    async def _engine_command(self):
        """Own the lock until the executor really finishes, not until the caller cancels."""
        cancelled = False
        try:
            command = partial(self._client.control, self._vin, self._action,
                              engine_start_enabled=True)
            future = asyncio.ensure_future(self.hass.async_add_executor_job(command))
            while True:
                try:
                    await asyncio.wait({future})
                    result = future.result()
                    break
                except asyncio.CancelledError:
                    # HA shutdown may cancel this owner, not just async_press.
                    # Do not release UI admission while its real worker survives.
                    cancelled = True
                    if future.cancelled():
                        raise  # Runtime teardown cancelled the executor future itself.
            if result != "PROVEEDOR_CONFIRMADO_MOTOR_NO_VERIFICADO":
                raise OnStarError("Confirmación de proveedor inválida")
            self._result = result
        except OnStarRejectedError:
            self._result = "RECHAZADO_POR_PROVEEDOR"
            raise HomeAssistantError("El proveedor rechazó la orden; no se repitió") from None
        except OnStarAuthError:
            self._result = "AUTENTICACION_REQUERIDA"
            self._entry.async_start_reauth(self.hass)
            raise HomeAssistantError("Ingresá nuevamente la contraseña de OnStar; no se repitió la orden") from None
        except Exception:
            self._result = "NO_CONFIRMADO"
            raise HomeAssistantError("No se pudo confirmar la orden; pudo ejecutarse y no se repitió. "
                                     "Precaución durable de al menos 30 minutos más presupuesto de ejecución; "
                                     "después sólo una nueva "
                                     "pulsación explícita puede enviar otra orden. No verifica el motor") from None
        finally:
            self._control_lock.release()
            self.async_write_ha_state()
            if cancelled:
                raise asyncio.CancelledError from None

    async def async_press(self):
        if self._action in ENGINE_ACTIONS:
            if not self._remote_start_enabled():
                raise HomeAssistantError("Arranque remoto deshabilitado en esta entrada")
            if self._control_lock.locked():
                raise HomeAssistantError("Ya hay un control en curso; esperá su resultado")
            await self._control_lock.acquire()
            self._result = "EN_CURSO_MOTOR_NO_VERIFICADO"
            self.async_write_ha_state()
            task = asyncio.create_task(self._engine_command())
            # Retrieve late exceptions when the service caller has gone away.
            self._engine_task = task
            task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
            try:
                # wait() does not propagate waiter cancellation into the task.
                # Unlike shield(), Python 3.14 does not log its late HAError.
                await asyncio.wait({task})
                task.result()
            except asyncio.CancelledError:
                if not task.done():
                    self._result = "ESPERA_CANCELADA_ORDEN_EN_CURSO"
                    self.async_write_ha_state()
                raise
            return
        # Non-engine stops retain their existing independent behavior.
        stop = self._action.startswith("cancel_")
        if not stop and self._control_lock.locked():
            raise HomeAssistantError("Ya hay un control en curso; esperá su resultado")
        self._result = "EN_CURSO"
        self.async_write_ha_state()
        try:
            if stop:
                self._result = await self.hass.async_add_executor_job(
                    self._client.control, self._vin, self._action)
            else:
                async with self._control_lock:
                    self._result = await self.hass.async_add_executor_job(
                        self._client.control, self._vin, self._action)
        except OnStarAuthError as error:
            self._result = "AUTENTICACION_REQUERIDA"
            self._entry.async_start_reauth(self.hass)
            raise HomeAssistantError("Ingresá nuevamente la contraseña de OnStar") from error
        except OnStarError as error:
            self._result = "NO_CONFIRMADO"
            raise HomeAssistantError(str(error)) from error
        finally:
            self.async_write_ha_state()

    @property
    def extra_state_attributes(self):
        return {"resultado_ultimo_comando": self._result}


class OnStarRefreshButton(CoordinatorEntity, ButtonEntity):
    _attr_name = "Actualizar datos"
    _attr_has_entity_name = True
    _attr_icon = "mdi:refresh"

    def __init__(self, state):
        super().__init__(state["coordinator"])
        self._refresh_state = state["state"]
        self._attr_unique_id = state["vin"] + "_refresh"
        self._attr_device_info = {"identifiers": {(DOMAIN, state["vin"])}}

    async def async_press(self):
        self._refresh_state["force_refresh"] = True
        await self.coordinator.async_request_refresh()

    @property
    def available(self):
        # Allow a manual retry even after a failed remote query.
        return True

    @property
    def extra_state_attributes(self):
        return self.coordinator.data.get("refresh", {})


DUMP_FILENAME = "onstar_uy_dump.json"


class OnStarDumpButton(ButtonEntity):
    """Read-only: save what the server returns for this vehicle (redacted)."""
    _attr_name = "Volcar diagnóstico"
    _attr_has_entity_name = True
    _attr_icon = "mdi:file-search"
    _attr_entity_category = DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, state):
        self._client = state["client"]
        self._entry = state["entry"]
        self._vin = state["vin"]
        self._attr_unique_id = self._vin + "_dump_diagnostics"
        self._attr_device_info = {"identifiers": {(DOMAIN, self._vin)}}
        self._result = {"resultado": "SIN_EJECUTAR"}

    async def async_press(self):
        path = self.hass.config.path(DUMP_FILENAME)
        try:
            dump = await self.hass.async_add_executor_job(self._client.dump_diagnostics, self._vin)
        except OnStarAuthError as error:
            self._entry.async_start_reauth(self.hass)
            raise HomeAssistantError("Ingresá nuevamente la contraseña de OnStar") from error
        except OnStarError as error:
            self._result = {"resultado": "ERROR"}
            self.async_write_ha_state()
            raise HomeAssistantError(str(error)) from error

        def write():
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(dump, handle, ensure_ascii=False, indent=2)
        await self.hass.async_add_executor_job(write)
        probes = dump.get("probes", {})
        self._result = {
            "resultado": "INTERRUMPIDO" if dump.get("interrumpido") else "OK",
            "archivo": DUMP_FILENAME,
            "campos_con_datos": sorted(n for n, p in probes.items() if p.get("estado") == "CON_DATOS"),
            "campos_rechazados": sum(p.get("estado") == "RECHAZADO" for p in probes.values()),
        }
        self.async_write_ha_state()

    @property
    def extra_state_attributes(self):
        return self._result
