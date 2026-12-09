"""Regional OnStar client, based on observed myChevrolet 8.19 requests."""
from __future__ import annotations

import base64
from contextlib import closing, contextmanager
import fcntl
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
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
_JOURNAL_LOCKS: dict[str, threading.Lock] = {}
_JOURNAL_LOCKS_GUARD = threading.Lock()
ENGINE_STORAGE_WAIT = 5.0  # Every local storage phase, including after dispatch.
ENGINE_PRECAUTION = 30 * 60  # Local uncertainty window, NOT physical engine state.
ENGINE_MAX_BUDGET = 180.0
ENGINE_UNCERTAINTY_WINDOW = ENGINE_MAX_BUDGET + ENGINE_PRECAUTION
ENGINE_BODY_LIMIT = 1024 * 1024
_ENGINE_CONTEXT = threading.local()


def _engine_remaining():
    remaining = _ENGINE_CONTEXT.deadline - time.monotonic()
    if remaining <= 0:
        raise OnStarError("Presupuesto total de motor agotado; sin envío nuevo")
    return remaining


def _engine_http(url, data, headers, method):
    """A reaped child bounds DNS, headers AND trickling/error bodies.

    Never cancel/abandon a future wrapping blocking I/O. Inherit the worker's
    actual flock open-file-description, so even owner death cannot admit a new
    command beneath this child. Its own OS timer survives parent death.
    Credentials go through the private pipe, not argv, environment or disk.
    """
    remaining = _engine_remaining()
    payload = json.dumps({"url": url, "data": None if data is None else _b64(data),
                          "headers": headers, "method": method}).encode()
    worker_fd = getattr(_ENGINE_CONTEXT, "worker_fd", None)
    child = subprocess.Popen(
        [sys.executable, "-I", "-S", str(Path(__file__).with_name("engine_http.py")),
         str(_ENGINE_CONTEXT.deadline), str(ENGINE_BODY_LIMIT)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        close_fds=True, pass_fds=() if worker_fd is None else (worker_fd,))
    try:
        output, _ = child.communicate(payload, timeout=min(remaining, _engine_remaining()))
        if child.returncode != 0 or len(output) > ENGINE_BODY_LIMIT * 6 + 1024:
            raise OnStarError("Transporte de motor no confirmado")
        _engine_remaining()
        status, body = json.loads(output)
        return status, body
    finally:
        # Includes BaseException/caller interruption. Never release worker locks
        # under a surviving transport. The child also enforces its own expiry.
        if child.poll() is None:
            child.kill()
        child.communicate()


def _engine_lock_for(vin: str):
    with _ENGINE_LOCKS_GUARD:
        return _ENGINE_LOCKS.setdefault(vin, threading.Lock())


def _check_storage_wait(cancelled, deadline):
    if ((cancelled is not None and cancelled())
            or (deadline is not None and time.monotonic() >= deadline)):
        raise OnStarError("Espera local revocada o agotada; sin envío nuevo")


@contextmanager
def _journal_access(path, *, reader=False, cancelled=None, deadline=None):
    """Serialize SQLite lifetimes per FILE, not VIN (DELETE readers block commit).

    The process mutex covers all clients/entries/VINs using this database. flock
    also coordinates current-code CLI/other processes before opening SQLite.
    Never acquire a VIN/worker lock from here: the ordering is VIN -> file only.
    An old CLI does not honor this new lock: stop Core before CLI/rollback as before.
    Every phase has a deadline. Failure to persist evidence leaves the original
    durable precaution intact; no storage wait may retain a worker indefinitely.
    """
    path = Path(path).resolve()
    with _JOURNAL_LOCKS_GUARD:
        lock = _JOURNAL_LOCKS.setdefault(str(path), threading.Lock())
    if deadline is None:
        deadline = time.monotonic() + ENGINE_STORAGE_WAIT
    deadline = min(deadline, time.monotonic() + ENGINE_STORAGE_WAIT,
                   getattr(_ENGINE_CONTEXT, "deadline", float("inf")))
    while True:
        _check_storage_wait(cancelled, deadline)
        if lock.acquire(timeout=min(0.05, max(0, deadline - time.monotonic()))):
            break
    try:
        _check_storage_wait(cancelled, deadline)
        fd = os.open(str(path) + ".access.lock", os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(fd, "a+b") as handle:
            mode = fcntl.LOCK_SH if reader else fcntl.LOCK_EX
            while True:
                _check_storage_wait(cancelled, deadline)
                try:
                    fcntl.flock(handle, mode | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    time.sleep(min(0.05, max(0, deadline - time.monotonic())))
            _check_storage_wait(cancelled, deadline)
            yield
    finally:
        lock.release()


class OnStarError(Exception):
    """A safe error message without account identifiers or response bodies."""


class OnStarAuthError(OnStarError):
    """The token endpoint rejected the stored credentials."""


class OnStarRejectedError(OnStarError):
    """Explicit provider rejection, not evidence of physical engine state."""


def canonical_vin(vin):
    """A real VIN has 17 ASCII characters; reject ambiguous/non-VIN aliases."""
    if not isinstance(vin, str):
        raise OnStarError("VIN inválido")
    value = vin.strip().upper()
    if not re.fullmatch(r"[A-HJ-NPR-Z0-9]{17}", value, flags=re.ASCII):
        raise OnStarError("VIN inválido")
    return value


class EngineJournal:
    """Local safety ledger, shared by ALL accounts. Never automatically provision/reset.

    SQLite FULL commits and a fresh read precede POST. Execution locks and durable
    uncertainty are separate. Pending expires locally, never by command replay.
    Version-1 rows are retained for old clients and rollback compatibility.
    Advisory file locks cover worker lifetime and human reconciliation across processes.
    """

    def __init__(self, path):
        self.path = Path(path)

    @classmethod
    def initialize(cls, path):
        """Explicit offline provisioning only; an existing ledger is never replaced."""
        path = Path(path)
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
                PRAGMA synchronous=FULL;
                CREATE TABLE attempts (
                    attempt TEXT PRIMARY KEY NOT NULL,
                    vin TEXT NOT NULL, action TEXT NOT NULL,
                    request_id TEXT,
                    resolved INTEGER NOT NULL DEFAULT 0 CHECK(resolved IN (0,1,2))
                );
                CREATE UNIQUE INDEX pending_vin ON attempts(vin) WHERE resolved=0;
                PRAGMA user_version=1;
            """)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        return cls(path)

    @contextmanager
    def _db(self, *, cancelled=None, deadline=None):
        try:
            with _journal_access(self.path, cancelled=cancelled, deadline=deadline):
                with self._db_transaction() as db:
                    yield db
        except Exception:
            raise OnStarError("Registro durable inaccesible o inválido; motor bloqueado") from None

    @contextmanager
    def _db_transaction(self):
        db = None
        try:
            # mode=rw: missing storage is an error, never a new empty ledger.
            db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=rw", uri=True, timeout=0)
            deadline = getattr(_ENGINE_CONTEXT, "deadline", None)
            if deadline is not None:
                db.set_progress_handler(lambda: time.monotonic() >= deadline, 1000)
            db.execute("PRAGMA synchronous=FULL")
            if (db.execute("PRAGMA user_version").fetchone() != (1,)
                    or db.execute("PRAGMA quick_check").fetchall() != [("ok",)]):
                raise ValueError()
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("SELECT attempt, vin, action, request_id, resolved FROM attempts").fetchall()
            for attempt, vin, action, request_id, resolved in rows:
                if (not isinstance(attempt, str) or not attempt
                        or canonical_vin(vin) != vin
                        or action not in {"start_engine", "cancel_engine_start"}
                        or (request_id is not None and (not isinstance(request_id, str) or not request_id))
                        or resolved not in (0, 1, 2)
                        or (resolved == 2 and request_id is None)):
                    raise ValueError()
            # Validate the critical uniqueness even if an index was damaged/removed.
            pending = [row[1] for row in rows if row[4] == 0]
            if len(pending) != len(set(pending)):
                raise ValueError()
            yield db
            if deadline is not None:
                _engine_remaining()
            db.commit()
        except Exception:
            if db is not None:
                db.rollback()
            raise OnStarError("Registro durable inaccesible o inválido; motor bloqueado") from None
        finally:
            if db is not None:
                db.close()

    @contextmanager
    def worker(self, vin):
        """A surviving worker cannot be resolved/rearmed underneath its POST."""
        handle = None
        try:
            key = hashlib.sha256(canonical_vin(vin).encode("ascii")).hexdigest()
            handle = open(str(self.path) + "." + key + ".lock", "a+b")
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            if handle is not None:
                handle.close()
            raise OnStarError("Motor bloqueado: storage inaccesible o control en curso") from None
        try:
            yield handle.fileno()
        finally:
            # Close only: LOCK_UN would also unlock the helper's inherited open
            # description after owner interruption. Last close releases the flock.
            handle.close()

    def inspect(self, vin, *, cancelled=None, deadline=None):
        """Local read only, no authentication or network; contains private identifiers."""
        vin = canonical_vin(vin)
        with self._db(cancelled=cancelled, deadline=deadline) as db:
            return db.execute("SELECT attempt, action, request_id, resolved FROM attempts "
                              "WHERE vin=? ORDER BY rowid DESC", (vin,)).fetchall()

    @staticmethod
    def _expire(db, vin):
        # Additive v1 migration. Missing legacy timestamps start a FULL precaution
        # on first observation; never infer age from rowid, mtime or old SUCCESS.
        db.execute("CREATE TABLE IF NOT EXISTS engine_windows ("
                   "attempt TEXT PRIMARY KEY NOT NULL, observed_at REAL NOT NULL, "
                   "expires_at REAL NOT NULL, outcome TEXT NOT NULL)")
        now = time.time()
        if not math.isfinite(now) or not 0 <= now <= 253402300799 - ENGINE_UNCERTAINTY_WINDOW:
            raise ValueError()
        rows = db.execute("SELECT attempt FROM attempts WHERE vin=? AND resolved=0", (vin,)).fetchall()
        for (attempt,) in rows:
            window = db.execute("SELECT observed_at, expires_at, outcome FROM engine_windows "
                                "WHERE attempt=?", (attempt,)).fetchone()
            if window is None:
                db.execute("INSERT INTO engine_windows VALUES (?,?,?,?)",
                           (attempt, now, now + ENGINE_UNCERTAINTY_WINDOW, "uncertain"))
                continue
            observed, expires, outcome = window
            if (not isinstance(observed, (int, float)) or not math.isfinite(observed)
                    or not isinstance(expires, (int, float)) or not math.isfinite(expires)
                    or not 0 <= observed <= expires <= 253402300799
                    or expires - observed < ENGINE_PRECAUTION
                    or outcome not in {"uncertain", "expired", "rejected"}):
                raise ValueError()
            # Older code reserved only 30 minutes. Extend additively before
            # considering expiry; a missing cleanup must never shorten the budget.
            if expires - observed < ENGINE_UNCERTAINTY_WINDOW:
                expires = observed + ENGINE_UNCERTAINTY_WINDOW
                db.execute("UPDATE engine_windows SET expires_at=? WHERE attempt=?", (expires, attempt))
            if now < observed:
                # Clock rollback: restart a FULL precaution, never expire early.
                db.execute("UPDATE engine_windows SET observed_at=?, expires_at=? WHERE attempt=?",
                           (now, now + ENGINE_UNCERTAINTY_WINDOW, attempt))
            elif now >= expires:
                db.execute("UPDATE attempts SET resolved=1 WHERE attempt=? AND resolved=0", (attempt,))
                db.execute("UPDATE engine_windows SET outcome='expired' WHERE attempt=?", (attempt,))

    def recover_local(self, vin):
        """Offline expiration only. Never runs beneath a surviving POST worker."""
        vin = canonical_vin(vin)
        with self.worker(vin):
            with self._db() as db:
                self._expire(db, vin)

    def defer_uncertainty(self, vin, attempt, *, cancelled=None):
        """Anchor uncertainty to the last worker observation, not waiter lifetime."""
        with self._db(cancelled=cancelled) as db:
            row = db.execute("SELECT resolved FROM attempts WHERE vin=? AND attempt=?",
                             (vin, attempt)).fetchone()
            if row == (0,):
                now = time.time()
                if not math.isfinite(now) or not 0 <= now <= 253402300799 - ENGINE_UNCERTAINTY_WINDOW:
                    raise ValueError()
                if db.execute("UPDATE engine_windows SET observed_at=?, expires_at=? "
                              "WHERE attempt=?", (now, now + ENGINE_UNCERTAINTY_WINDOW, attempt)).rowcount != 1:
                    raise ValueError()

    def reject(self, vin, attempt):
        with self._db() as db:
            if db.execute("UPDATE attempts SET resolved=1 WHERE vin=? AND attempt=? AND resolved=0",
                          (vin, attempt)).rowcount != 1:
                raise ValueError()
            db.execute("UPDATE engine_windows SET outcome='rejected' WHERE attempt=?", (attempt,))
        if self.inspect(vin)[0][3] != 1:
            raise OnStarError("Rechazo durable no verificado")

    def reserve(self, vin, action, *, cancelled=None, deadline=None):
        attempt = uuid.uuid4().hex
        with self._db(cancelled=cancelled, deadline=deadline) as db:
            self._expire(db, vin)
        # Commit conservative legacy timestamps even when admission is denied.
        # The caller's worker lock spans both transactions.
        with self._db(cancelled=cancelled, deadline=deadline) as db:
            rows = db.execute("SELECT attempt, resolved FROM attempts WHERE vin=? "
                              "ORDER BY rowid DESC", (vin,)).fetchall()
            if any(row[1] == 0 for row in rows):
                raise ValueError()
            db.execute("INSERT INTO attempts(attempt,vin,action) VALUES (?,?,?)", (attempt, vin, action))
            now = time.time()
            db.execute("INSERT INTO engine_windows VALUES (?,?,?,?)",
                       (attempt, now, now + ENGINE_UNCERTAINTY_WINDOW, "uncertain"))
        if self.inspect(vin, cancelled=cancelled, deadline=deadline)[0] != (attempt, action, None, 0):
            raise OnStarError("No se pudo verificar el marcador durable")
        return attempt

    def remember_request(self, vin, attempt, request_id):
        with self._db() as db:
            if db.execute("UPDATE attempts SET request_id=? WHERE vin=? AND attempt=? AND resolved=0",
                          (request_id, vin, attempt)).rowcount != 1:
                raise ValueError()
        if self.inspect(vin)[0][2] != request_id:
            raise OnStarError("No se pudo verificar requestId")

    def confirm_provider(self, vin, attempt, *, estimated_end=None):
        """Atomically retain SUCCESS and its local estimate, never physical telemetry.

        The auxiliary table is additive: version 1 attempts/admission and the old
        CLI remain unchanged. Old-code SUCCESS rows have no estimate and mask older
        estimates, so rollback/upgrade cannot resurrect a previously cancelled one.
        """
        with self._db() as db:
            if db.execute("UPDATE attempts SET resolved=2 WHERE vin=? AND attempt=? AND resolved=0 "
                          "AND request_id IS NOT NULL", (vin, attempt)).rowcount != 1:
                raise ValueError()
            # This window no longer blocks admission once the attempt is resolved.
            # Keep its original timestamps as history, but record the terminal outcome.
            db.execute("UPDATE engine_windows SET outcome='confirmed' WHERE attempt=?", (attempt,))
            db.execute("CREATE TABLE IF NOT EXISTS estimated_sessions ("
                       "attempt TEXT PRIMARY KEY NOT NULL, ends_at REAL NOT NULL)")
            if estimated_end is not None:
                if not math.isfinite(estimated_end):
                    raise ValueError()
                db.execute("INSERT INTO estimated_sessions VALUES (?, ?)", (attempt, estimated_end))
        row = self.inspect(vin)[0]
        if row[0] != attempt or row[3] != 2:
            raise OnStarError("Cierre durable no verificado")

    def estimated_session_end(self, vin):
        """Read the latest durable SUCCESS only; no network, recovery or writes.

        A failed/pending/reconciled attempt never changes the estimate. A newer
        SUCCESS from old software masks it even if that software knows no table.
        """
        vin = canonical_vin(vin)
        try:
            # Read-only is NOT lock-free in DELETE mode. Hold the same per-file
            # coordination as every writer until the connection closes.
            with _journal_access(self.path, reader=True), closing(sqlite3.connect(
                    self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
                db.execute("BEGIN")
                if db.execute("PRAGMA user_version").fetchone() != (1,):
                    raise ValueError()
                row = db.execute("SELECT attempt, action FROM attempts WHERE vin=? AND resolved=2 "
                                 "ORDER BY rowid DESC LIMIT 1", (vin,)).fetchone()
                if not row or row[1] != "start_engine":
                    return None
                if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                  "AND name='estimated_sessions'").fetchone():
                    return None
                end = db.execute("SELECT ends_at FROM estimated_sessions WHERE attempt=?", (row[0],)).fetchone()
                if not end:
                    return None
                if (not isinstance(end[0], (float, int)) or not math.isfinite(end[0])
                        or not 0 <= end[0] <= 253402300799):
                    raise ValueError()
                return end[0]
        except Exception:
            raise OnStarError("Estimación local inaccesible o inválida") from None

    def reconcile(self, vin, attempt, *, acknowledgement):
        """Human-only, exact pending attempt; never dispatches or logs into OnStar."""
        vin = canonical_vin(vin)
        if acknowledgement != "VERIFIQUE PRESENCIALMENTE Y RECONCILIE LA ORDEN":
            raise OnStarError("Se requiere reconciliación humana explícita")
        with self.worker(vin):
            with self._db() as db:
                if db.execute("UPDATE attempts SET resolved=1 WHERE vin=? AND attempt=? AND resolved=0",
                              (vin, attempt)).rowcount != 1:
                    raise ValueError()
            rows = self.inspect(vin)
            if not any(row[0] == attempt and row[3] == 1 for row in rows):
                raise OnStarError("Reconciliación no verificada")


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
        self._login_lock = threading.RLock()
        self._last_refresh = float("-inf")
        self._refresh_result = None
        self._engine_gate = threading.RLock()
        self._engine_journal = None
        self._engine_revoked = False
        self._engine_dispatched = None

    def configure_engine_storage(self, path):
        # A new client has no in-flight admission; never initialize storage here.
        with self._engine_gate:
            self._engine_journal = EngineJournal(path)

    def request_engine_revocation(self):
        # Nonblocking intent: HA calls this BEFORE queueing executor work. A
        # queued old worker must see reload even if all executor slots are busy.
        self._engine_revoked = True

    def revoke_engine(self):
        self.request_engine_revocation()
        # Barrier for admission only; never hold this gate during network I/O.
        # A crossed POST may finish under its worker/VIN/flock exclusion.
        with self._engine_gate:
            pass

    def recover_engine(self, vin):
        """At most one original-history GET; no authentication or command replay.

        First expire local precaution, never beneath a surviving worker. Without
        a persisted requestId, uncertainty can only expire locally.
        """
        vin = canonical_vin(vin)
        if self._engine_journal is None:
            raise OnStarError("Registro durable no configurado")
        self._engine_journal.recover_local(vin)
        rows = self._engine_journal.inspect(vin)
        if rows and rows[0][3] == 1:
            return "PRECAUCION_FINALIZADA_MOTOR_NO_VERIFICADO"
        if not rows or rows[0][3] != 0 or rows[0][2] is None:
            raise OnStarError("Sin requestId pendiente; sólo precaución temporal local")
        if not self._token or time.monotonic() >= self._expires:
            raise OnStarAuthError("Se requiere sesión de lectura vigente; recuperación no autentica")
        _, action, request_id, _ = rows[0]
        path = "/veh/cmd/v3/history/" + CONTROLS[action][0] + "/requests/" + urllib.parse.quote(request_id, safe="")
        try:
            status, body = self._request(path, token=self._token)
            result = json.loads(body)["status"] if status == 200 else None
            if result not in {"SUCCESS", "FAILED", "TIMEOUT", "IN_PROGRESS", "PENDING", "QUEUED", "REQUESTED"}:
                raise ValueError()
            return result
        except Exception:
            raise OnStarError("Historial no confirmado; pendiente conservado") from None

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
        if getattr(_ENGINE_CONTEXT, "deadline", None) is not None:
            return _engine_http(API_BASE + path, data, headers, method)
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

    @contextmanager
    def _login_access(self):
        if getattr(_ENGINE_CONTEXT, "deadline", None) is None:
            acquired = self._login_lock.acquire()
        else:
            acquired = self._login_lock.acquire(timeout=_engine_remaining())
        if not acquired:
            raise OnStarError("Tiempo agotado esperando la autenticación de OnStar")
        try:
            if getattr(_ENGINE_CONTEXT, "deadline", None) is not None:
                _engine_remaining()
            yield
        finally:
            self._login_lock.release()

    def _session_token(self, rejected=None):
        with self._login_access():
            # Another executor may already have renewed the rejected token.
            if not self._token or self._token == rejected or time.monotonic() >= self._expires:
                self.login()
            return self._token

    def login(self) -> dict:
        with self._login_access():
            return self._login()

    def _login(self) -> dict:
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
        token = self._session_token()
        options = {"method": method, "data": data if data is not None else b""} if method == "POST" else {}
        status, body = self._request(path, token=token, **options)
        if status == 401:
            status, body = self._request(path, token=self._session_token(rejected=token), **options)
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
        vin = canonical_vin(vin)
        # Acquired by the synchronous worker before any login/HTTP. A cancelled
        # asyncio waiter or entry reload cannot release this worker's VIN lock.
        engine_lock = _engine_lock_for(vin)
        if not engine_lock.acquire(blocking=False):
            raise OnStarError("Ya hay un control de motor en curso")
        try:
            with self._engine_gate:
                if self._engine_revoked or self._engine_journal is None:
                    raise OnStarError("Motor no disponible")
                if not math.isfinite(timeout) or timeout < 0 or not math.isfinite(interval) or interval <= 0:
                    raise ValueError()
                journal = self._engine_journal
                timeout = min(timeout, ENGINE_MAX_BUDGET)
                _ENGINE_CONTEXT.deadline = time.monotonic() + timeout
                _engine_remaining()  # Zero budget cannot authenticate or POST.
            with journal.worker(vin) as worker_fd:
                # Thread-local, scoped to this synchronous worker (not client or
                # entry lifetime). CLI/reloads use the same kernel VIN exclusion.
                _ENGINE_CONTEXT.worker_fd = worker_fd
                # Never retain the POST/revocation gate while waiting on storage.
                # A cancelled pre-dispatch wait cannot authenticate or send.
                attempt = journal.reserve(vin, action, cancelled=lambda: self._engine_revoked,
                                          deadline=time.monotonic() + ENGINE_STORAGE_WAIT)
                try:
                    self._control(vin, action, timeout, interval, engine_attempt=attempt)
                except Exception:
                    try:
                        journal.defer_uncertainty(vin, attempt, cancelled=lambda:
                            self._engine_revoked and self._engine_dispatched != attempt)
                    except OnStarError:
                        pass  # Original committed window still blocks; never resend.
                    raise
            return "PROVEEDOR_CONFIRMADO_MOTOR_NO_VERIFICADO"
        except OnStarRejectedError:
            raise OnStarRejectedError("Proveedor rechazó la orden; no se repitió") from None
        except OnStarAuthError:
            raise OnStarAuthError("Autenticación requerida; no se repitió la orden") from None
        except Exception:
            # Never expose a transport exception, response body, VIN or request ID.
            raise OnStarError("Orden no confirmada; pudo ejecutarse y no se repitió") from None
        finally:
            if hasattr(_ENGINE_CONTEXT, "worker_fd"):
                del _ENGINE_CONTEXT.worker_fd
            if hasattr(_ENGINE_CONTEXT, "deadline"):
                del _ENGINE_CONTEXT.deadline
            engine_lock.release()

    def _control(self, vin: str, action: str, timeout: float, interval: float,
                 *, engine_attempt=None) -> str:
        """Send one physical command, without retrying an uncertain submission.

        Cancellation aliases use the same observed cancelAlert route. Command
        completion does not provide an independent door or window state.
        """
        if action not in CONTROLS or not vin:
            raise OnStarError("Control o vehículo inválido")
        engine = action in {"start_engine", "cancel_engine_start"}
        if engine and (engine_attempt is None or self._engine_journal is None):
            raise OnStarError("Admisión de motor ausente")
        if engine and self._engine_revoked:
            raise OnStarError("Sesión revocada; sin envío nuevo")
        if engine:
            _engine_remaining()
        token = self._session_token()
        if engine:
            _engine_remaining()
        command, payload = CONTROLS[action]
        path = "/veh/cmd/v3/" + command + "/" + urllib.parse.quote(vin, safe="")
        data = json.dumps(payload).encode() if payload is not None else b""
        if engine:
            # The VIN worker/flock still excludes reconciliation/new commands.
            # Validate outside the POST gate: bounded/revocable storage waits must
            # not block revoke_engine/unload. The durable marker is never cleared.
            # Refresh after authentication: a slow login must not consume the
            # precaution reserved for an uncertain command submission.
            self._engine_journal.defer_uncertainty(
                vin, engine_attempt, cancelled=lambda: self._engine_revoked)
            if self._engine_journal.inspect(
                    vin, cancelled=lambda: self._engine_revoked,
                    deadline=time.monotonic() + ENGINE_STORAGE_WAIT)[0] != (engine_attempt, action, None, 0):
                raise OnStarError("Marcador durable inválido")
            # Reload and admission into POST have one ordering. The gate covers
            # only that decision, NOT DNS/HTTP. A crossed POST may finish, while
            # surviving worker/flock exclusion still prevents replacement sends.
            with self._engine_gate:
                if self._engine_revoked:
                    raise OnStarError("Sesión revocada; sin envío nuevo")
                _engine_remaining()
                self._engine_dispatched = engine_attempt
            status, body = self._request(path, data=data, token=token, method="POST")
        else:
            status, body = self._request(path, data=data, token=token, method="POST")
        if engine:
            # Keep a usable requestId even when the HTTP status rejects the
            # submission. It is evidence for recovery, never permission to resend.
            try:
                returned = json.loads(body)
                known_id = returned.get("requestId") if isinstance(returned, dict) else None
            except (ValueError, TypeError):
                known_id = None
            if isinstance(known_id, str) and known_id:
                self._engine_journal.remember_request(vin, engine_attempt, known_id)
        if engine and status in (400, 401, 403, 404, 422) and not known_id:
            self._engine_journal.reject(vin, engine_attempt)
            if status not in (401, 403):
                raise OnStarRejectedError("Proveedor rechazó la orden; no se repitió")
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
        if engine:
            return self._poll_control(path, token, interval, vin, action, engine_attempt)
        _ENGINE_CONTEXT.deadline = time.monotonic() + timeout
        try:
            return self._poll_control(path, token, interval, vin, action, None)
        finally:
            del _ENGINE_CONTEXT.deadline

    def _poll_control(self, path, token, interval, vin, action, engine_attempt):
        """Poll only the original order; renew once within the same deadline."""
        engine = engine_attempt is not None
        deadline = _ENGINE_CONTEXT.deadline
        renewed = False
        while time.monotonic() < deadline:
            status, body = self._request(path, token=token)
            _engine_remaining()
            if status == 401 and not renewed:
                renewed = True
                token = self._session_token(rejected=token)
                continue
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
                if engine:
                    # User-facing estimate anchored to the first provider SUCCESS
                    # received here, NOT physical execution, POST or disk commit.
                    estimated_end = time.time() + 15 * 60 if action == "start_engine" else None
                    self._engine_journal.confirm_provider(vin, engine_attempt, estimated_end=estimated_end)
                return result
            if engine and result == "FAILED":
                self._engine_journal.reject(vin, engine_attempt)
                raise OnStarRejectedError("Proveedor rechazó la orden; no se repitió")
            if result not in ("IN_PROGRESS", "PENDING", "QUEUED", "REQUESTED"):
                raise OnStarError("OnStar no confirmó la ejecución del control")
            time.sleep(min(interval, max(0, deadline - time.monotonic())))
        raise OnStarError("Terminó la espera sin confirmación; la orden pudo ejecutarse y no se repitió")

    def estimated_session_end(self, vin):
        """Local durable estimate, also readable after entry revocation."""
        if self._engine_journal is None:
            raise OnStarError("Registro durable no configurado")
        lock = _engine_lock_for(canonical_vin(vin))
        if lock.acquire(blocking=False):
            try:
                self._engine_journal.recover_local(vin)
            finally:
                lock.release()
        return self._engine_journal.estimated_session_end(vin)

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
