"""Fuel and odometer sensors with original vehicle timestamps."""
import math
from datetime import date
from homeassistant.components.sensor import SensorEntity, SensorStateClass
try:
    from homeassistant.components.sensor import SensorDeviceClass
except ImportError:  # unit tests stub the platform without it
    SensorDeviceClass = None
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import DOMAIN

# key, label, unit (None for text), icon, precision, experimental
SENSORS = (
    ("ODO_READ", "Kilometraje", "km", "mdi:counter", 1, False),
    ("FUEL_LEVEL", "Combustible", "%", "mdi:gas-station", 1, False),
    ("FUEL_REMAINING", "Combustible restante", "L", "mdi:gas-station", 2, False),
    ("FUEL_RANGE", "Autonomía", "km", "mdi:map-marker-distance", 1, False),
    ("AVERAGE_FUEL_ECONOMY", "Consumo promedio", "L/100km", "mdi:gas-station", 2, False),
    ("TRIP_A_ODO", "Kilometraje parcial A", "km", "mdi:counter", 1, False),
    ("EOL_READ", "Vida del aceite", "%", "mdi:oil", 0, False),
    ("FUEL_USED", "Combustible consumido", "L", "mdi:gas-station", 2, False),
    ("FUEL_CAPACITY", "Capacidad del tanque", "L", "mdi:gas-station", 1, False),
    ("BATT_SAVER_MODE_COUNTER", "Contador de ahorro de batería", "", "mdi:battery", 0, False),
    ("BATT_SAVER_MODE_SEV_LVL", "Nivel de ahorro de batería", "", "mdi:battery", 0, False),
    ("FRONT_PLACARD", "Presión recomendada delantera", "kPa", "mdi:car-tire-alert", 0, False),
    ("REAR_PLACARD", "Presión recomendada trasera", "kPa", "mdi:car-tire-alert", 0, False),
    ("FRONT_PLACARD_IN_PSI", "Presión recomendada delantera PSI", "psi", "mdi:car-tire-alert", 0, False),
    ("REAR_PLACARD_IN_PSI", "Presión recomendada trasera PSI", "psi", "mdi:car-tire-alert", 0, False),
    ("ENGINE_TYPE", "Tipo de motor", None, "mdi:engine", None, False),
    ("WINDOW_POSITION_STATUS", "Posición de ventanas (experimental)", None, "mdi:car-door", None, True),
    ("DRIVER_DOOR_OPEN_STATUS_AUTHENTICATED", "Puerta del conductor (experimental)", None, "mdi:car-door", None, True),
    ("LEFT_REAR_DOOR_AJAR_STATUS", "Puerta trasera izquierda (experimental)", None, "mdi:car-door", None, True),
    ("RIGHT_REAR_DOOR_AJAR_STATUS", "Puerta trasera derecha (experimental)", None, "mdi:car-door", None, True),
    ("FRONT_CLOSURE_LOCK_STATUS", "Bloqueo del cierre delantero (experimental)", None, "mdi:lock-question", None, True),
    ("REAR_CLOSURE_LOCK_STATUS", "Bloqueo del cierre trasero (experimental)", None, "mdi:lock-question", None, True),
)

# Real per-tire pressure reported by the vehicle (not the placard reference).
TIRE_SENSORS = (
    ("LEFT_FRONT_TIRE_PRESSURE", "Presión neumático delantero izquierdo", "kPa", "mdi:car-tire-alert", 0, False),
    ("RIGHT_FRONT_TIRE_PRESSURE", "Presión neumático delantero derecho", "kPa", "mdi:car-tire-alert", 0, False),
    ("LEFT_REAR_TIRE_PRESSURE", "Presión neumático trasero izquierdo", "kPa", "mdi:car-tire-alert", 0, False),
    ("RIGHT_REAR_TIRE_PRESSURE", "Presión neumático trasero derecho", "kPa", "mdi:car-tire-alert", 0, False),
)


async def async_setup_entry(hass, entry, async_add_entities):
    from .estimated_session import OnStarEstimatedSession

    state = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([OnStarSensor(state, *description) for description in SENSORS]
                       + [OnStarTireSensor(state, *description) for description in TIRE_SENSORS]
                       + [OnStarOilChangeDate(state), OnStarAdvancedDiagnostics(state),
                          OnStarEstimatedSession(state)])


class OnStarSensor(CoordinatorEntity, SensorEntity):
    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(self, state, key, name, unit, icon, precision, experimental):
        super().__init__(state["coordinator"])
        self.key = key
        self.unit = unit
        self.experimental = experimental
        self._attr_name = name
        self._attr_unique_id = state["vin"] + "_" + key.lower()
        if unit is not None:
            self._attr_state_class = SensorStateClass.MEASUREMENT
            self._attr_native_unit_of_measurement = unit or None
            self._attr_suggested_display_precision = precision
        self._attr_icon = icon
        self._attr_device_info = {
            "identifiers": {(DOMAIN, state["vin"])}, "name": "Chevrolet OnStar",
            "manufacturer": "Chevrolet", "model": state["vehicle"].get("model"),
        }

    @property
    def native_value(self):
        reading = self.coordinator.data["readings"].get(self.key, {})
        value = reading.get("value")
        if value is None or str(value).strip().upper() in ("", "N/A", "UNKNOWN", "UNAVAILABLE"):
            return None
        if self.unit is None:
            return "Combustión interna" if self.key == "ENGINE_TYPE" and value == "ICE" else str(value)
        actual_unit = str(reading.get("unit") or "").upper()
        if self.unit and actual_unit != self.unit.upper():
            return None
        if not self.unit and actual_unit not in ("", "N/A"):
            return None
        try:
            value = float(value)
            return value if math.isfinite(value) else None
        except (TypeError, ValueError):
            return None

    @property
    def extra_state_attributes(self):
        reading = self.coordinator.data["readings"].get(self.key, {})
        return {"actualizado_por_vehiculo": reading.get("updated_at"),
                "unidad_original": reading.get("unit"),
                "experimental": self.experimental,
                "consulta_experimental": self.coordinator.data.get("extra_status") if self.experimental else None,
                "resultado_actualizacion": self.coordinator.data.get("refresh", {}).get("health")}


class OnStarOilChangeDate(OnStarSensor):
    """Date of the last oil change recorded by the vehicle."""
    _attr_device_class = SensorDeviceClass.DATE if SensorDeviceClass else "date"

    def __init__(self, state):
        super().__init__(state, "LAST_OIL_CHANGE_DATE", "Último cambio de aceite", None, "mdi:oil", None, False)

    @property
    def native_value(self):
        value = self.coordinator.data["readings"].get(self.key, {}).get("value")
        try:
            return date.fromisoformat(str(value)[:10])
        except (TypeError, ValueError):
            return None


class OnStarAdvancedDiagnostics(CoordinatorEntity, SensorEntity):
    """Overall advanced-diagnostics status; systems and trouble codes as attributes."""
    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_name = "Diagnóstico del vehículo"
    _attr_icon = "mdi:car-wrench"

    def __init__(self, state):
        super().__init__(state["coordinator"])
        self._attr_unique_id = state["vin"] + "_adv_diagnostics"
        self._attr_device_info = {"identifiers": {(DOMAIN, state["vin"])}}

    @property
    def _advanced(self):
        return self.coordinator.data.get("advanced")

    @property
    def native_value(self):
        return self._advanced["estado"] if self._advanced else None

    @property
    def extra_state_attributes(self):
        advanced = self._advanced
        if not advanced:
            return {}
        return {"estado_original": advanced["status"], "color": advanced["color"],
                "accion_recomendada": advanced["recommended_action"],
                "sistemas": advanced["systems"], "problemas": advanced["problems"],
                "actualizado_por_vehiculo": advanced["updated_at"]}


class OnStarTireSensor(OnStarSensor):
    """Tire pressure as last reported by the vehicle; the time is its report, not a live read."""
    _attr_device_class = SensorDeviceClass.PRESSURE if SensorDeviceClass else "pressure"
    _attr_suggested_unit_of_measurement = "psi"

    @property
    def extra_state_attributes(self):
        attributes = dict(super().extra_state_attributes)
        status = self.coordinator.data["readings"].get(self.key + "_STATUS", {}).get("value")
        attributes["estado_tpms"] = status if str(status).strip().upper() not in ("", "NONE", "N/A") else None
        return attributes
