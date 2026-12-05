"""Fluid warnings with explicit unknown handling."""
from homeassistant.components.binary_sensor import BinarySensorEntity, BinarySensorDeviceClass
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from . import DOMAIN

# systemLabel reported by the vehicle, display name
SYSTEMS = (
    ("ENGINE_AND_TRANSMISSION_SYSTEM", "Problema de motor y transmisión"),
    ("ANTILOCK_BRAKING_SYSTEM", "Problema de ABS"),
    ("STABILITRAK_STABILITY_CONTROL_SYSTEM", "Problema de StabiliTrak"),
    ("AIRBAG_SYSTEM", "Problema de airbags"),
    ("EMISSIONS_SYSTEM", "Problema de emisiones"),
    ("ONSTAR_SYSTEM", "Problema del sistema OnStar"),
)


async def async_setup_entry(hass, entry, async_add_entities):
    state = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([FluidWarning(state, "BRAKE_FLUID_LOW", "Líquido de frenos bajo"),
                        FluidWarning(state, "WASHER_FLUID_LOW", "Líquido limpiaparabrisas bajo"),
                        AdvancedDiagnosticProblem(state)]
                       + [SystemProblem(state, *system) for system in SYSTEMS])


class FluidWarning(CoordinatorEntity, BinarySensorEntity):
    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, state, key, name):
        super().__init__(state["coordinator"])
        self.key = key
        self._attr_name = name
        self._attr_unique_id = state["vin"] + "_" + key.lower()
        self._attr_device_info = {"identifiers": {(DOMAIN, state["vin"])}}

    @property
    def is_on(self):
        value = self.coordinator.data["readings"].get(self.key, {}).get("value")
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.upper() in ("TRUE", "FALSE"):
            return value.upper() == "TRUE"
        return None

    @property
    def extra_state_attributes(self):
        return {"actualizado_por_vehiculo": self.coordinator.data["readings"].get(self.key, {}).get("updated_at")}


class AdvancedDiagnosticProblem(CoordinatorEntity, BinarySensorEntity):
    """On when advanced diagnostics report a non-green status or any trouble code."""
    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_name = "Problema de diagnóstico"

    def __init__(self, state):
        super().__init__(state["coordinator"])
        self._attr_unique_id = state["vin"] + "_adv_diagnostics_problem"
        self._attr_device_info = {"identifiers": {(DOMAIN, state["vin"])}}

    @property
    def is_on(self):
        advanced = self.coordinator.data.get("advanced")
        return advanced["has_problem"] if advanced else None


class SystemProblem(CoordinatorEntity, BinarySensorEntity):
    """One advanced-diagnostics system: on if not green or any trouble code is present."""
    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, state, label, name):
        super().__init__(state["coordinator"])
        self.label = label
        self._attr_name = name
        self._attr_unique_id = state["vin"] + "_system_" + label.lower()
        self._attr_device_info = {"identifiers": {(DOMAIN, state["vin"])}}

    @property
    def _system(self):
        advanced = self.coordinator.data.get("advanced") or {}
        return (advanced.get("systems_detail") or {}).get(self.label)

    @property
    def is_on(self):
        system = self._system
        return system["has_problem"] if system else None

    @property
    def extra_state_attributes(self):
        system = self._system
        if not system:
            return {}
        return {"estado": system["estado"], "color": system["color"],
                "subsistemas": system["subsistemas"]}
