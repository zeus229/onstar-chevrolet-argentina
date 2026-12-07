"""Regional OnStar client, based on observed myChevrolet 8.19 requests."""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import hmac
import json
import math
import time
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid

API_BASE = "https://api.lam.ext.gm.com"
SCOPE = "onstar gmoc user_trailer user msso priv role_owner"
CONTROLS = {
    "lock": ("lock", {"lockDoorRequest": {"delay": 0}}),
    "unlock": ("unlock", {"unlockDoorRequest": {"delay": 0}}),
    "flash": ("alert", {"action": ["Flash"], "override": ["DoorOpen", "IgnitionOn"], "delay": 0, "duration": 1}),
    "honk": ("alert", {"action": ["Honk"], "override": ["DoorOpen", "IgnitionOn"], "delay": 0, "duration": 1}),
    "cancel_flash": ("cancelAlert", None),
    "cancel_honk": ("cancelAlert", None),
    # Experimental regional v3 compatibility; never fall back or resend.
    "start_engine": ("start", None),
    "cancel_engine_start": ("cancelStart", None),
}


# Process-wide: entry unload/setup replaces clients, but cannot stop HTTP workers.
# Keep VIN locks for the process lifetime; removing one during reload would let a
# replacement client submit while the old worker is still submitting or polling.
_ENGINE_LOCKS: dict[str, threading.Lock] = {}
_ENGINE_LOCKS_GUARD = threading.Lock()


def _engine_lock_for(vin: str):
    with _ENGINE_LOCKS_GUARD:
        return _ENGINE_LOCKS.setdefault(vin, threading.Lock())


class OnStarError(Exception):
    """A safe error message without account identifiers or response bodies."""


class OnStarAuthError(OnStarError):
    """The token endpoint rejected the stored credentials."""


def _b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def sign_payload(payload: dict, client_secret: str) -> str:
    header = _b64(b'{"typ":"JWS","alg":"HS256"}')
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    unsigned = header + "." + body
    signature = hmac.new(client_secret.encode(), unsigned.encode(), hashlib.sha256).digest()
    return unsigned + "." + _b64(signature)


def decode_response(body: str) -> dict:
    """Read JSON or GM's JWT envelope delivered over authenticated HTTPS."""
    try:
        result = json.loads(body)
    except json.JSONDecodeError:
        parts = body.strip().split(".")
        if len(parts) != 3:
            raise OnStarError("Formato de respuesta de autenticación desconocido") from None
        try:
            result = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
        except (ValueError, UnicodeDecodeError):
            raise OnStarError("Respuesta de autenticación inválida") from None
    if not isinstance(result, dict):
        raise OnStarError("Se esperaba una respuesta de objeto")
    return result


def health_readings(health: dict) -> dict:
    """Keep the unit and vehicle timestamp, including legitimate zero values."""
    readings = {}
    for group in health.get("diagnostics", []):
        for element in group.get("diagnosticElements", []):
            name = element.get("name")
            if name:
                readings[name] = {
                    "value": element.get("value"),
                    "unit": element.get("uom"),
                    "updated_at": element.get("cts") or group.get("cts") or health.get("cts"),
                }
    return readings


_ADVANCED_STATUS = {"NO_ACTION_REQUIRED": "Sin acción requerida", "NO ACTION REQUIRED": "Sin acción requerida"}


def advanced_status(health: dict) -> dict | None:
    """Summarise the vehicle's advanced diagnostics; None when the server omits them."""
    advanced = health.get("advDiagnostics") if isinstance(health, dict) else None
    if not isinstance(advanced, dict) or not advanced.get("advDiagnosticsStatus"):
        return None
    systems, detail, problems = {}, {}, []
    for system in advanced.get("diagnosticSystems") or []:
        label = system.get("systemLabel") or system.get("systemName") or "UNKNOWN"
        systems[label] = system.get("systemStatus")
        subsystems, has_codes = [], False
        for sub in system.get("subSystems") or []:
            codes = [str(code.get("dtcCode") or code.get("code") or code) if isinstance(code, dict)
                     else str(code) for code in sub.get("dtcList") or []]
            status = str(sub.get("subSystemStatus") or "")
            has_codes = has_codes or bool(codes)
            subsystems.append({"subsistema": sub.get("subSystemLabel"), "estado": status,
                               "color": sub.get("subSystemStatusColor"), "codigos": codes})
            if codes or status.upper().replace("_", " ") != "NO ACTION REQUIRED":
                problems.append({"sistema": label, "subsistema": sub.get("subSystemLabel"),
                                 "estado": status, "codigos": codes})
        system_status = str(system.get("systemStatus") or "")
        color = system.get("systemStatusColor")
        detail[label] = {
            "estado": system_status, "color": color, "subsistemas": subsystems,
            "has_problem": has_codes or system_status.upper().replace("_", " ") != "NO ACTION REQUIRED"
            or str(color or "").upper() not in ("", "GREEN")}
    status = str(advanced["advDiagnosticsStatus"])
    return {"status": status, "estado": _ADVANCED_STATUS.get(status.upper(), status),
            "color": advanced.get("advDiagnosticsStatusColor"),
            "recommended_action": advanced.get("recommendedAction") or None,
            "systems": systems, "systems_detail": detail, "problems": problems, "updated_at": advanced.get("cts"),
            "has_problem": bool(problems) or str(advanced.get("advDiagnosticsStatusColor") or "").upper()
            not in ("", "GREEN")}

# Campos candidatos para el volcado de diagnóstico. Son nombres conocidos de otras
# bibliotecas de OnStar y NO están verificados para el servidor de Uruguay: el volcado
# existe justamente para descubrir cuáles devuelve el vehículo.
PROBE_FIELDS = (
    "TIRE_PRESSURE_LF", "TIRE_PRESSURE_RF", "TIRE_PRESSURE_LR", "TIRE_PRESSURE_RR",
    "TIRE_PRESSURE_LF_IN_PSI", "TIRE_PRESSURE_RF_IN_PSI",
    "TIRE_PRESSURE_LR_IN_PSI", "TIRE_PRESSURE_RR_IN_PSI",
    "TIRE_PRESSURE_PLACARD_FRONT", "TIRE_PRESSURE_PLACARD_REAR",
    "WINDOW_POSITION_STATUS", "IGNITION_STATE", "ENGINE_RPM",
    "AMBIENT_AIR_TEMPERATURE", "HOOD_OPEN_STATUS", "TRUNK_OPEN_STATUS",
)
_HIDDEN_KEYS = frozenset((
    "vin", "lat", "lng", "long", "latitude", "longitude", "location", "position", "email",
    "username", "user", "token", "access_token", "password", "client_secret", "device_id", "deviceid"))


def redact(value, vin):
    """Return a copy without VIN, coordinates, account or device identifiers."""
    if isinstance(value, dict):
        return {key: "<oculto>" if str(key).lower() in _HIDDEN_KEYS
                else redact(item, vin) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item, vin) for item in value]
    if isinstance(value, str) and vin and vin in value:
        return value.replace(vin, "<VIN>")
    return value


class OnStarClient:
    """Blocking regional client: call through HA's executor."""

    def __init__(self, username: str, password: str, client_secret: str,
                 device_id: str, client_id: str = "OMB_CVY_AND_8T0", client_secret_loader=None,
                 app_version: str = "8.19.0"):
        self.username = username
        self.password = password
        self.client_secret = client_secret
        self.device_id = device_id
        self.client_id = client_id
        self.app_version = app_version
        self._client_secret_loader = client_secret_loader
        self._token = None
        self._expires = 0.0
        self._last_refresh = float("-inf")
        self._refresh_result = None

    def _request(self, path: str, data: bytes | None = None,
                 token: str | None = None, method: str | None = None) -> tuple[int, str]:
        headers = {
            "Accept": "application/json",
            "Content-Type": "text/plain" if path == "/api/v1/oauth/token" else "application/json",
            "locale": "es_UY",
            "Accept-Language": "es-UY",
            "appVersion": f"myOwner-chevrolet-android-{self.app_version}-0",
            "channel": "MOBILE",
            "app": "myChevrolet",
            "app-version": self.app_version,
        }
        if token:
            headers["Authorization"] = "Bearer " + token
        request = urllib.request.Request(API_BASE + path, data=data, headers=headers, method=method)
        try:
            # Do not forward credentials or bearer tokens to redirect destinations.
            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, req, fp, code, msg, hdrs, newurl):
                    return None
            opener = urllib.request.build_opener(NoRedirect())
            with opener.open(request, timeout=40) as response:
                return response.status, response.read().decode("utf-8")
        except urllib.error.HTTPError as error:
            with error:
                return error.code, error.read().decode("utf-8", errors="replace")
        except (OSError, urllib.error.URLError):
            raise OnStarError("No se pudo conectar con el servidor regional de OnStar") from None

    def login(self) -> dict:
        signing_key = self._client_secret_loader() if self._client_secret_loader else self.client_secret
        payload = {
            "scope": SCOPE, "device_id": self.device_id, "client_id": self.client_id,
            "username": self.username, "password": self.password,
            "nonce": str(uuid.uuid4()),
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "grant_type": "password",
        }
        status, body = self._request("/api/v1/oauth/token", sign_payload(payload, signing_key).encode())
        if status != 200:
            self._token = None
            error_type = OnStarAuthError if status in (400, 401, 403) else OnStarError
            raise error_type(f"OnStar rechazó el acceso (HTTP {status})")
        answer = decode_response(body)
        if not answer.get("access_token") or "onstar" not in answer.get("scope", "").split():
            self._token = None
            raise OnStarError("La sesión no recibió permiso OnStar")
        try:
            lifetime = float(answer["expires_in"])
            if lifetime <= 0:
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            raise OnStarError("Caducidad de sesión inválida") from None
        self._token = answer["access_token"]
        self._expires = time.monotonic() + max(0, lifetime - 60)
        return {"scope": answer.get("scope"), "expires_in": lifetime}

    def get(self, path: str) -> dict:
        return self._json_request(path)

    def _json_request(self, path: str, method: str | None = None, data: bytes | None = None) -> dict:
        if not self._token or time.monotonic() >= self._expires:
            self.login()
        options = {"method": method, "data": data if data is not None else b""} if method == "POST" else {}
        status, body = self._request(path, token=self._token, **options)
        if status == 401:
            self.login()
            status, body = self._request(path, token=self._token, **options)
        if status not in (200, 202):
            raise OnStarError(f"Consulta OnStar rechazada (HTTP {status})")
        try:
            answer = json.loads(body)
        except json.JSONDecodeError:
            raise OnStarError("Formato de consulta OnStar desconocido") from None
        if not isinstance(answer, dict):
            raise OnStarError("Respuesta de consulta OnStar inválida")
        return answer

    def vehicles(self) -> list[dict]:
        vehicles = self.get("/api/v1/account/vehicles").get("vehicles", {}).get("vehicle", [])
        return [vehicles] if isinstance(vehicles, dict) else vehicles

    def control(self, vin: str, action: str, timeout: float = 180, interval: float = 5,
                *, engine_start_enabled: bool = False) -> str:
        """Experimental start/cancel is opt-in; provider success is not engine telemetry."""
        if action not in {"start_engine", "cancel_engine_start"}:
            return self._control(vin, action, timeout, interval)
        if engine_start_enabled is not True:
            raise OnStarError("Piloto de arranque remoto deshabilitado")
        if not isinstance(vin, str) or not vin:
            raise OnStarError("Control o vehículo inválido")
        # Acquired by the synchronous worker before any login/HTTP. A cancelled
        # asyncio waiter or entry reload cannot release this worker's VIN lock.
        engine_lock = _engine_lock_for(vin)
        if not engine_lock.acquire(blocking=False):
            raise OnStarError("Ya hay un control de motor en curso")
        try:
            if not math.isfinite(timeout) or timeout < 0 or not math.isfinite(interval) or interval <= 0:
                raise ValueError()
            self._control(vin, action, timeout, interval)
            return "PROVEEDOR_CONFIRMADO_MOTOR_NO_VERIFICADO"
        except OnStarAuthError:
            raise OnStarAuthError("Autenticación requerida; no se repitió la orden") from None
        except Exception:
            # Never expose a transport exception, response body, VIN or request ID.
            raise OnStarError("Orden no confirmada; pudo ejecutarse y no se repitió") from None
        finally:
            engine_lock.release()

    def _control(self, vin: str, action: str, timeout: float, interval: float) -> str:
        """Send one physical command, without retrying an uncertain submission.

        Cancellation aliases use the same observed cancelAlert route. Command
        completion does not provide an independent door or window state.
        """
        if action not in CONTROLS or not vin:
            raise OnStarError("Control o vehículo inválido")
        if not self._token or time.monotonic() >= self._expires:
            self.login()
        token = self._token
        command, payload = CONTROLS[action]
        path = "/veh/cmd/v3/" + command + "/" + urllib.parse.quote(vin, safe="")
        data = json.dumps(payload).encode() if payload is not None else b""
        status, body = self._request(path, data=data, token=token, method="POST")
        if status in (401, 403):
            self._token = None
            raise OnStarAuthError("Autenticación requerida; no se repitió la orden")
        if status not in (200, 202):
            raise OnStarError(f"OnStar rechazó el control (HTTP {status})")
        try:
            answer = json.loads(body)
            request_id = answer["requestId"]
            if not isinstance(request_id, str) or not request_id:
                raise ValueError()
        except (ValueError, KeyError, TypeError):
            raise OnStarError("Orden enviada sin confirmación válida; no se repitió") from None
        path = "/veh/cmd/v3/history/" + command + "/requests/" + urllib.parse.quote(request_id, safe="")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status, body = self._request(path, token=token)
            if status in (401, 403):
                self._token = None
                raise OnStarAuthError("Autenticación requerida; no se repitió la orden")
            if status != 200:
                raise OnStarError(f"No se pudo confirmar el control (HTTP {status}); no se repitió")
            try:
                result = str(json.loads(body)["status"])
            except (ValueError, KeyError, TypeError):
                raise OnStarError("Respuesta de confirmación inválida; no se repitió") from None
            if result == "SUCCESS":
                return result
            if result not in ("IN_PROGRESS", "PENDING", "QUEUED", "REQUESTED"):
                raise OnStarError("OnStar no confirmó la ejecución del control")
            time.sleep(interval)
        raise OnStarError("Terminó la espera sin confirmación; la orden pudo ejecutarse y no se repitió")

    def health(self, vin: str) -> dict:
        return self.get("/api/v1/vh/vehiclehealth/v1/healthstatus/" + urllib.parse.quote(vin, safe=""))

    def extra_readings(self, vin: str) -> dict:
        """Read known schema fields; missing data remains unknown."""
        fields = ("DRIVER_DOOR_OPEN_STATUS_AUTHENTICATED", "LEFT_REAR_DOOR_AJAR_STATUS",
                  "RIGHT_REAR_DOOR_AJAR_STATUS", "FRONT_CLOSURE_LOCK_STATUS",
                  "REAR_CLOSURE_LOCK_STATUS")
        selection = " ".join(name + " { value uom cts }" for name in fields)
        query = ("query { vehicle(auth: AUTHZ, region: SA, vin: " + json.dumps(vin) +
                 ") { vehicleStatus { diagnostics { " + selection + " } } } }")
        answer = self._json_request("/veh/datadelivery/digitaltwin/gql/v1/graphql", "POST",
                                    json.dumps({"query": query}).encode())
        if answer.get("errors"):
            raise OnStarError("La consulta experimental no devolvió datos válidos")
        vehicle = (answer.get("data") or {}).get("vehicle") or {}
        diagnostics = (vehicle.get("vehicleStatus") or {}).get("diagnostics") or {}
        return {name: {"value": value.get("value"), "unit": value.get("uom"),
                       "updated_at": value.get("cts")}
                for name, value in diagnostics.items()
                if name in fields and isinstance(value, dict) and value.get("value") is not None}

    def dump_diagnostics(self, vin: str, pause: float = 1.0) -> dict:
        """Read-only dump of what this server returns, with identifiers redacted.

        Sends no vehicle command. Candidate fields are queried one by one because an
        unknown field makes the whole GraphQL query fail.
        """
        dump = {"health": self.health(vin), "probes": {}}
        for index, name in enumerate(PROBE_FIELDS):
            if index:
                time.sleep(pause)
            query = ("query { vehicle(auth: AUTHZ, region: SA, vin: " + json.dumps(vin) +
                     ") { vehicleStatus { diagnostics { " + name + " { value uom cts } } } } }")
            try:
                answer = self._json_request("/veh/datadelivery/digitaltwin/gql/v1/graphql", "POST",
                                            json.dumps({"query": query}).encode())
            except OnStarAuthError:
                raise
            except OnStarError as error:
                dump["probes"][name] = {"estado": "ERROR_HTTP", "detalle": str(error)}
                dump["interrumpido"] = True
                break
            vehicle = (answer.get("data") or {}).get("vehicle") or {}
            value = ((vehicle.get("vehicleStatus") or {}).get("diagnostics") or {}).get(name)
            if answer.get("errors"):
                dump["probes"][name] = {"estado": "RECHAZADO"}
            elif isinstance(value, dict) and value.get("value") is not None:
                dump["probes"][name] = {"estado": "CON_DATOS", "valor": value.get("value"),
                                        "unidad": value.get("uom"), "fecha": value.get("cts")}
            else:
                dump["probes"][name] = {"estado": "SIN_DATOS"}
        return redact(dump, vin)

    def location(self, vin: str) -> dict:
        """Read cached position without requesting an SMS refresh."""
        answer = self.get("/veh/datadelivery/digitaltwin/v1/vehicles/" +
                          urllib.parse.quote(vin, safe="") + "?sms=false")
        try:
            telemetry = answer["telemetry"]
            position = telemetry["data"]["position"]
            lat, lng = float(position["lat"]), float(position["lng"])
            if not math.isfinite(lat) or not math.isfinite(lng) or not (-90 <= lat <= 90 and -180 <= lng <= 180):
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            raise OnStarError("OnStar no devolvió una ubicación válida") from None
        return {"latitude": lat, "longitude": lng, "updated_at": telemetry.get("occurredTs"),
                "update_pending": telemetry.get("data", {}).get("session", {}).get("updatePending")}

    def refresh(self, vin: str, timeout: float = 75, interval: float = 3) -> dict:
        """Request fresh diagnostics and GPS, then poll known regional routes.

        HTTP 202 only acknowledges a request; SUCCESS confirms completion.
        Do not follow the internal GM host returned by diagnostic requests.
        """
        if time.monotonic() - self._last_refresh < 60 and self._refresh_result is not None:
            return self._refresh_result
        self._last_refresh = time.monotonic()
        self._refresh_result = None
        encoded = urllib.parse.quote(vin, safe="")
        started = {
            "location": self._json_request("/veh/cmd/v3/location/" + encoded, "POST"),
            "health": self._json_request("/vh/vehiclehealth/v1/healthstatus/probe/" + encoded, "POST"),
        }
        requests = {}
        result = {"location": "PENDING", "health": "PENDING", "position": None}
        for name, response in started.items():
            request_id = response.get("requestId")
            if not isinstance(request_id, str) or not request_id:
                raise OnStarError("La actualización no devolvió un identificador de solicitud")
            quoted = urllib.parse.quote(request_id, safe="")
            requests[name] = ("/veh/cmd/v3/history/location/requests/" + quoted if name == "location"
                              else "/vh/vehiclehealth/v1/healthstatus/probe/" + encoded + "/requests/" + quoted)
        deadline = time.monotonic() + timeout
        while requests:
            for name, path in list(requests.items()):
                if time.monotonic() >= deadline:
                    result[name] = "TIMEOUT"
                    del requests[name]
                    continue
                response = self.get(path)
                status = str(response.get("status", "UNKNOWN"))
                if status in ("IN_PROGRESS", "PENDING", "QUEUED", "REQUESTED"):
                    continue
                result[name] = status
                del requests[name]
                if name == "location" and status == "SUCCESS":
                    payload = response.get("payload") or {}
                    try:
                        lat = float(payload["location"]["lat"])
                        lng = float(payload["location"]["long"])
                        stamp = payload["timeStamp"]
                        datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                        if not math.isfinite(lat) or not math.isfinite(lng) or not (-90 <= lat <= 90 and -180 <= lng <= 180):
                            raise ValueError()
                    except (KeyError, TypeError, ValueError, AttributeError):
                        result[name] = "INVALID_RESPONSE"
                    else:
                        result["position"] = {"latitude": lat, "longitude": lng,
                                              "updated_at": stamp, "update_pending": "SUCCESS"}
            if requests:
                time.sleep(min(interval, max(0, deadline - time.monotonic())))
        self._refresh_result = result
        return result
