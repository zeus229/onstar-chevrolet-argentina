# Piloto de motor: journal durable y admisión interna de un intento

Candidata local sobre `22971a4f8a8ca226dfb88825aeb4365965a935cd`, conservando
las entidades del fork Diego. La aprobación offline de esa base **no se extiende**
a esta candidata. La extensión de [sesión estimada](ESTIMATED-SESSION.md), sobre
`f91423cc7e7ed55402769e6a261f31f1c9ddb1e5`, agrega un sensor local de 15 minutos
desde recepción de SUCCESS del proveedor, **no telemetría del motor**. Su evidencia
actual y protocolo presencial futuro están en ese documento; la tabla final de
este documento conserva la evidencia histórica del journal anterior.
Revisión independiente, staging de Core real y contrato regional
de Argentina siguen pendientes. **No autoriza despliegue, habilitación ni órdenes reales.**

## Contrato final (sin armado manual por uso)

- Se mantiene la habilitación explícita inicial: `remote_start_pilot is True` y
  aceptación exacta `ACEPTO PILOTO NO VALIDADO`. Ambos botones experimentales siguen
  deshabilitados por defecto en el registro. No se retiran entidades ni cambian IDs;
  la extensión agrega únicamente el sensor explícitamente estimado.
- Cada clic explícito elegible admite **internamente un solo intento** de
  `start_engine` o `cancel_engine_start`, únicamente si el journal está limpio.
  No hay botón de armado, token persistente de autorización por intento, rearme
  programado ni reenvío. Solo otro clic explícito puede iniciar otro intento.
- El cliente nuevo no hereda admisiones. Unload/reload revoca el cliente viejo,
  aun si falla unload; revocación y entrada al POST se serializan por mutex. Si
  gana revocación, no hay POST; si el POST ya empezó, reload espera en executor
  hasta su timeout HTTP, sin bloquear el event loop. Un worker ya enviado puede
  terminar su polling: revocar no cancela una orden recibida por el proveedor.
- VIN canónico: strip + mayúsculas y 17 caracteres ASCII de VIN, sin I/O/Q. Se
  rechazan aliases/escapes. Cuenta y cliente no particionan el bloqueo de una unidad.
  Otros VIN tienen exclusión independiente.
- `.storage/onstar_uy_engine.sqlite` vive en el config-dir HA, no en el componente
  ni en una entrada. Se reserva un marcador **pendiente** mediante transacción
  SQLite `synchronous=FULL`, commit y lectura nueva **antes de login y POST**.
  Otra lectura comprueba el marcador en el límite del POST. Storage ausente,
  corrupto, bloqueado, fallo de escritura/commit/verificación o versión desconocida:
  **cero POST de motor**. No se inicializa, repara ni sustituye automáticamente.
- Un flock por VIN cubre el worker real, no solamente el await de HA. Cancelar el
  caller/future no permite reconciliar/admitir bajo un worker todavía vivo. Al morir
  el proceso, se libera flock, pero el marcador durable sigue bloqueando.
- Estados retenidos de cada fila: `resolved=0` pendiente; `1` reconciliación humana;
  `2` SUCCESS inequívoco del proveedor durante el intento original. No se borran filas.
  Solo tras SUCCESS y cierre durable verificado se permite otro clic normal sin
  reconciliación por uso. **No representa estado físico del motor.**
- Timeout, respuesta rechazada, error, reinicio con pendiente o muerte antes del
  cierre durable dejan ambas acciones bloqueadas hasta reconciliación humana.
  Una lectura de recuperación exitosa **no** resuelve automáticamente un pendiente.
- Un requestId válido se guarda/lee antes del polling, aun en respuesta HTTP
  rechazada. Si Core muere después de recibirlo pero antes de persistirlo, puede
  perderse el ID: el marcador previo sin ID permanece bloqueante. Fallar al guardar
  ID o al cerrar impide confirmar éxito. No existe atomicidad entre proveedor y disco.
- El journal no contiene cuenta, contraseña, token, clave, PIN ni cuerpos de respuesta.
  VIN/requestId siguen siendo privados: no publicar el journal ni su stdout.

## Operación exacta (etapa futura expresamente autorizada)

Estos comandos son **administración local sin red**, desde el checkout de esta
candidata, con Python ya disponible. Sustituir `/config` por el config-dir correcto
del runner autorizado. No apuntar ahora a una instalación real.

### Habilitación inicial / provisión única

Con Core detenido, comprobar presencialmente que no quedan órdenes previas sin
reconciliar. Si hay historial incierto del software anterior, **no provisionar ni
habilitar** hasta resolverlo humanamente. El directorio `.storage` debe existir.

```sh
python scripts/engine_journal.py --path /config/.storage/onstar_uy_engine.sqlite --initialize
```

Responder `REGISTRO NUEVO SIN ORDENES PREVIAS`. Rechaza archivos existentes; no hay
reset, force ni reparación. No borrar/renombrar un journal para repetir provisión.
Tras fallo, dejar bloqueado e investigar. Setup no exige el journal para sensores
o controles preexistentes: sin él se bloquea exclusivamente el piloto de motor.
Luego, solo con todos los gates y autorización específica resueltos, habilitar el
opt-in/aceptación y las dos entidades experimentales. Esto se hace inicialmente,
**no es un paso manual de armado para cada uso**.

### Uso normal (no ejecutado ni autorizado aquí)

Verificar las condiciones de seguridad y pulsar el botón deseado. Ese clic reserva
y verifica el único intento; no hay otro botón previo. Si el proveedor confirma
SUCCESS y el cierre durable se verifica, otro clic normal puede admitirse. Ningún
resultado prueba motor encendido/apagado. Ante incertidumbre, no volver a pulsar,
no buscar variantes ni usar cancelStart como parada de emergencia.

### Recuperación / reconciliación humana

1. No enviar. Verificar presencialmente y contrastar con app/proveedor. Si hay
   corrupción/fallo de storage, conservar evidencia y bloqueo: no recrear un journal
   limpio ni restaurar un snapshot viejo para omitir pendientes. La reparación
   administrativa requiere recuperar el historial correcto y revisión humana.
2. Lectura local, con Core detenido y sin workers:

   ```sh
   python scripts/engine_journal.py --path /config/.storage/onstar_uy_engine.sqlite --inspect
   ```

   Ingresar VIN en prompt privado, no como argumento. Devuelve filas privadas
   `[attempt, action, requestId, resolved]`, nuevas primero. No compartir stdout.
3. API opcional `client.recover_engine(vin)`: **un GET** del historial original con
   el ID durable. Requiere sesión de lectura vigente; nunca login/POST de token,
   POST de comando, poll/retry, cierre o nueva admisión. No tiene botón/service HA.
   Sin ID o token vigente rechaza sin red. SUCCESS en recuperación no prueba estado
   físico ni elimina la necesidad de reconciliación humana del pendiente.
4. Tras revisión humana y comprobación presencial, con Core detenido:

   ```sh
   python scripts/engine_journal.py --path /config/.storage/onstar_uy_engine.sqlite --reconcile
   ```

   Ingresar VIN, `attempt` pendiente exacto y
   `VERIFIQUE PRESENCIALMENTE Y RECONCILIE LA ORDEN`. Rechaza frase/ID erróneo, worker
   activo o storage inválido. Conserva fila/requestId, marca `resolved=1` y verifica
   por lectura. **No envía ni autentica.** Una nueva orden exige un clic nuevo, no
   se ejecuta al reconciliar. Si no puede demostrarse el historial, mantener bloqueado.

## Reauth, desinstalación y rollback

No hay hook que borre el journal al reautenticar, quitar entrada o restaurar código.
Respaldar y conservar el journal **actual** y los auxiliares SQLite. No restaurar un
snapshot anterior a una orden ni borrar locks con workers. Los `.lock` no sustituyen
los pendientes. Todas las cuentas deben compartir el mismo journal; no usar dos
config-dir independientes para una unidad.

Antes de volver a una versión que ignore el journal, mantener inaccesibles ambos
comandos (opt-in desactivado y entidades deshabilitadas; si no se puede demostrar,
no cargar el componente). **Volver a la base aprobada NO soluciona este gate.**
Restaurar/desinstalar el directorio del componente no debe tocar `.storage`. No hay
bypass de recuperación/rollback. Rollback real y HA runtime no fueron ejecutados.

## Pruebas y límites

`tests/test_engine_durable.py` usa el helper `tests/fake_engine_crash.py`, que mata
subprocesos reales con `os._exit(71)` y transporte falso: antes de reserva, después
del marcador, durante POST, después de respuesta antes de ID, después de ID,
durante historial, antes del cierre durable y después de SUCCESS durable, con ambas
acciones. Hay regresión de clics normales sin armado, cuentas/VIN, timeout, fallos de
write/commit/readback, recuperación GET-only y CLI offline. `tests/test_setup.py`
ejercita setup/unload/reload y revocación con HA falso y threads reales. La suite
conserva los tests de sensores, puertas, luces, bocina y configuración de Diego.

Esto no prueba cortes eléctricos, fsync de hardware, filesystem remoto, HA runtime,
HAOS, instalación, rollback real ni proveedor/vehículo. Requiere filesystem local
con SQLite/fsync/flock correctos (Linux/Core). No resiste manipulación administrativa,
borrado/reemplazo por otro journal válido o snapshot viejo: operaciones prohibidas.
HA permite automatizar botones: el clic explícito es el límite de la interfaz, no
una prueba criptográfica de presencia humana. No hay garantía de parada de emergencia.

## Validación local de esta implementación

Intérprete `/usr/local/bin/python`, Python **3.13.16**; sin instalar/compilar
ninguna dependencia. Sobre el árbol final de código, en esta sesión:

| Comando | Exit | Resultado |
|---|---:|---|
| `python -m unittest discover -s tests -p test_engine_durable.py -q` | 0 | 18 passed, 0 failed, 0 skipped |
| `python -m unittest discover -s tests -q` | 0 | 100 passed, 0 failed, 0 skipped |
| `python scripts/check_engine_regression.py` | 0 | Base: 2 POST falsos tras timeout; candidata: 1. Simulación de rollback con piloto deshabilitado: 0 POST, pendiente conservado al volver. Clases/definiciones de entidades conservadas en las 4 plataformas. |
| `python scripts/check_public_files.py` | 0 | Public file checks passed |
| `git diff --check` | 0 | Sin errores |

Las 18 pruebas incluyen 16 escenarios de muerte real de subproceso (8 límites por
2 acciones), todos con transporte ficticio; no son 16 pruebas adicionales al total.
Revisión independiente del SHA final la gestiona el coordinador por separado.
No hubo red OnStar, credenciales reales, VM, staging paralelo, producción ni push.
No se ejecutó `tests/ha_runtime` ni se afirma compatibilidad del runtime/proveedor.
