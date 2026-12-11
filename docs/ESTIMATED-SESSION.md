# Sesión de arranque estimada

**Estado actual:** incluida en `v0.8.4` estable. El propietario comprobó repetidamente el arranque y la cancelación con el mismo código funcional instalado desde Marketplace. El contador se verificó con pruebas automatizadas; es una estimación y no telemetría. Los detalles de las candidatas anteriores se conservan como referencia histórica.

Base histórica de esta extensión: `f91423cc7e7ed55402769e6a261f31f1c9ddb1e5`.
La evidencia de esa extensión inicial correspondía exclusivamente a laboratorio; no describe el estado de despliegue actual.

## Qué muestra

Se agrega un sensor nativo HA, **Sesión de arranque estimada restante**, con ID
único `<VIN>_estimated_start_remaining`, segundos enteros y actualización local cada
segundo. Los IDs previos no cambian. No requiere helpers, servicios, dependencias
nuevas ni consultas nuevas a OnStar. Cada tick lee **solo SQLite local**, en modo
read-only y executor; no refresca el coordinador ni llama login, historial o comandos.
**Read-only no significa libre de locks:** en SQLite DELETE el lector adquiere
SHARED, que puede impedir el commit de un escritor con `timeout=0`. Se corrigió
este defecto de la candidata `f8d5b0f` coordinando cada conexión, no cambiando SQLite.

Atributos: `estimado: true`, `motor_verificado: false`, `referencia_temporal`
(recepción de SUCCESS del proveedor, no hora física), `fin_estimado_utc` (ISO UTC),
`sesion_estimada_activa` y advertencia explícita. **Cero significa que no hay una
ventana estimada vigente, nunca motor apagado.** No distingue físicamente encendido,
apagado, intervención manual, llave, arranque oficial ni una orden de otra app.
No interpreta RPM/telemetría especulativa. El contador no es un mecanismo de seguridad.

- Ventana de **15 minutos**, desde UTC local capturado al recibir el primer SUCCESS
  inequívoco del historial original de `start`. Es la referencia pedida por el usuario,
  no la hora de envío, escritura durable ni restauración, y **no es hora física**.
- Solo después del cierre durable se publica la estimación. La demora envío→SUCCESS
  no consume los 15 minutos; la demora SUCCESS→escritura/publicación sí se descuenta.
  No se usa `completionTime` ni `requestTime` como hora de ejecución física; no hay
  una hora de ejecución física fiable validada. **SUCCESS puede diferir del momento
  de encendido y el contador no garantiza encendido ni apagado.**
- SUCCESS durable de `cancelStart` termina la estimación, no prueba motor apagado.
- Errores, timeout, resultado incierto, revocación, cancelación del waiter o
  reconciliación humana no inician, prolongan ni eliminan una estimación previa.
  Se conservan los bloqueos de admisión originales tras un pendiente.
- Expirar únicamente calcula cero, no escribe ni envía una cancelación. No se envía
  nada al retirar el sensor, descargar/reload de la entrada o reiniciar.
- Reinicio/reload lee el vencimiento original, sin reiniciar los 15 minutos. Un worker
  superviviente persiste su SUCCESS aunque el waiter ya no exista; el sensor nuevo
  lo descubre localmente. Hasta el siguiente tick puede mostrar el valor anterior
  (aproximadamente un segundo, más latencia del executor). No se encolan ticks.
- Error de lectura local: sensor no disponible, conservando la estimación en disco
  y en memoria, sin interpretar el error como cancelación. Recupera al volver a leer.
- Depende del reloj UTC local correcto. Cambios manuales/NTP del reloj pueden alterar
  el tiempo mostrado, también al restaurar. No es un cronómetro físico verificado.

## Persistencia, ordering y rollback

No se recrea ni provisiona el journal. Se conserva `PRAGMA user_version=1`, tabla
`attempts`, índice de pendientes y contratos de CLI/admisión. La tabla auxiliar
`estimated_sessions(attempt PRIMARY KEY, ends_at REAL)` se crea de forma aditiva
solo dentro del cierre SUCCESS. El cambio `resolved=2` y la inserción del vencimiento
se confirman en **la misma transacción FULL**. Fallar insert/commit revierte ambos.
`cancelStart` no necesita vencimiento auxiliar: su fila SUCCESS es suficiente.

Se consulta exclusivamente la última fila `resolved=2` por orden durable `rowid`.
Si es cancelación, no hay sesión; si es start sin vencimiento (software anterior),
tampoco se reutiliza un vencimiento viejo. Pendientes y reconciliados no reemplazan
un SUCCESS previo. Los locks VIN/flock del worker siguen serializando órdenes de
cuentas/clientes y el cierre queda dentro de ese worker. Los ticks se serializan
por entidad para que un resultado anterior no sobrescriba una lectura más nueva.
No se actualiza una sesión desde el resultado de un waiter ni desde un callback viejo.

### Coordinación de conexiones (corrección de f8d5b0f)

Se mantiene el tick local y la lectura durable, sin caché que pueda quedar desfasada
tras cancelación, reload, otra entrada o un worker superviviente. **Todas** las
conexiones `_db` y del sensor se coordinan antes de abrir SQLite y hasta después de
cerrarlo, incluida la finalización commit/rollback. Un mutex de proceso se identifica
por la ruta real de **todo el archivo**, nunca por VIN. Así cubre cuentas/entradas
distintas y VINs diferentes alojados en el mismo SQLite. Además, un `flock` sobre
`<journal>.access.lock` coordina CLI y procesos de esta versión (SHARED para sensor,
EXCLUSIVE para transacciones del journal). No manipular ni borrar manualmente este
archivo vacío mientras haya procesos vivos: su inode es parte de la coordinación.

Orden de locks: VIN/worker → archivo; el lector nunca solicita un lock VIN. La
espera sucede antes de abrir SQLite; no se cambia `journal_mode=delete`, `timeout=0`,
FULL, el schema/admisión base ni el tratamiento fail-closed de errores reales o de
un acceso externo que no coopera. Una lectura UI larga retrasa el cierre durable;
no pierde SUCCESS ni reancla el vencimiento: sigue siendo recepción de SUCCESS+900.
Después de la validación pre-POST se comprueba de nuevo la revocación bajo el gate
de despacho. Las esperas de storage no retienen ese gate (corrección siguiente).

### Unload y esperas pre-despacho (corrección de 37c04b4)

La coordinación anterior podía esperar indefinidamente con `_engine_gate` tomado
en `reserve` o preflight, bloqueando `revoke_engine`/unload. Se separan las dos
políticas, sin eliminar la coordinación entre conexiones ni modificar el journal:

- **Antes de despachar:** reserva y validación pre-POST se ejecutan fuera del gate.
  Cada fase tiene un deadline monotónico de **5 segundos** para adquirir mutex/flock;
  la reserva comparte ese deadline con su lectura de verificación. Se comprueba
  revocación y deadline al adquirir y durante reintentos locales cada 50 ms
  (más latencia del scheduler). No es polling de red ni un nuevo timeout OnStar.
- La revocación se observa sin necesitar el gate retenido por otra espera de
  storage. `revoke_engine` puede terminar con ese mutex/flock **todavía retenido**
  por el lector/otro proceso. El worker abandona la espera sin login/POST durante
  reserva; en preflight no envía la orden física. No se reintenta la orden.
- El gate solo protege el último check de revocación y el POST original; conserva
  su semántica de barrera si un POST ya cruzó el check. Puede esperar ese POST real,
  **no** la espera local de reserva/preflight. El lock VIN/worker sigue tomado
  durante todo el intento: nadie puede reconciliar o admitir otra orden del mismo
  VIN entre la verificación durable fuera del gate y el despacho.
- Si no hubo reserva, la espera fallida no crea una fila. Si el marcador ya se
  confirmó antes de revocar/agotar la espera, se conserva pendiente y bloquea:
  **no se borra automáticamente**, aunque este worker no haya llegado a enviar.
- **Después del despacho:** conservar requestId y cerrar SUCCESS no reciben callback
  de cancelación ni deadline de admisión. Esperan storage fuera del gate y pueden
  persistir después del unload, conservando recepción de SUCCESS+900. Revocación o
  cancelación del waiter nunca descarta esa confirmación. No se reancla al escribir.

El límite anterior acota esperas de mutex/flock, no un filesystem colgado ni la
duración de I/O SQLite ya iniciada. Esos trabajos también quedan fuera del gate.
UI, CLI y cierre post-despacho conservan espera coordinada sin ese deadline de
admisión; no debe confundirse terminar unload con terminar el worker superviviente.

Código anterior, CLI f914 y clientes SQLite externos **no** adquieren este nuevo
flock. No se promete coordinación con versiones simultáneas que lo ignoran:
**detener Core antes de administración/rollback**, como exige el contrato original.
El rollback/upgrade secuencial exacto sigue probado; no debe hacerse sustitución en
vivo dejando workers viejos corriendo. Las pruebas también cubren un proceso actual
que ejecuta el mismo `EngineJournal.inspect` que utiliza la CLI.

**Rollback exacto a f914:** su cliente y CLI leen el mismo journal y aceptan la tabla
auxiliar sin cambiar versión. Una cancelación SUCCESS bajo f914 oculta cualquier
estimación anterior al volver a esta candidata. Un start SUCCESS bajo f914 también
oculta la estimación anterior: queda sin contador, porque no se guardó su UTC de recepción de SUCCESS.
Esto se prueba cargando el código real de f914 con transporte falso. La expiración
original tampoco se reancla al regresar. No borrar filas ni tablas auxiliares.

Esta garantía requiere conservar el **journal actual completo**, un solo config-dir
por VIN y el historial inalterado. **No garantiza** recuperación tras restaurar un
backup anterior, borrar/recrear SQLite, manipular filas o usar versiones que ignoran
el journal. Esas operaciones siguen prohibidas; mantener el piloto inaccesible para
rollback a versiones anteriores al journal. No se ejecutó rollback real en HA.

## Protocolo de validación presencial

El propietario confirmó físicamente arranque y cancelación en un Onix Premier 2025 en Argentina con el código promovido a estable. La observación física de los comandos no convierte al contador en telemetría. Que myChevrolet no muestre la sesión de HA
no sirve como confirmación de motor apagado.

Con aprobación específica y revisión independiente previa:

1. Operador presente, vehículo a la vista en sitio abierto/ventilado, condiciones
   del manual satisfechas, nadie expuesto y app/llave/procedimiento oficial de
   respaldo disponible. Confirmar journal sin pendientes y evitar automatizaciones
   u otros operadores. Si hay incertidumbre o storage fallando, no enviar.
2. Solo una orden de arranque explícita para el escenario autorizado; observar el
   vehículo y anotar UTC de envío/SUCCESS sin publicar VIN/requestId. Verificar que
   el contador comienza cerca de 900 s desde recepción de SUCCESS, sin descontar la
   demora de envío, y fin UTC igual a recepción de SUCCESS+900. No confundirlo con
   la observación independiente del encendido físico.
3. Con el arranque confirmado y observación directa, enviar **una sola** cancelación
   HA `cancelStart`. Verificar por separado SUCCESS durable, contador sin ventana y
   resultado físico observado. **Ninguna** de las dos primeras cosas prueba la tercera.
4. Si no se observa el resultado esperado, no repetir cancelStart, no variar endpoint,
   no reiniciar para reintentar. Usar el procedimiento/app/llave **oficial de respaldo**
   según el manual y confirmar presencialmente. Conservar el journal y resolver el
   pendiente mediante el procedimiento humano de ENGINE-SAFETY, nunca borrando SQLite.
5. La expiración natural y el restart/reload se validan como escenarios **separados**
   con autorización propia: restaurar mismo fin UTC, no reenviar órdenes y llegar a
   cero sin POST. Una captura del timer, un reinicio o su expiración no prueba apagado;
   documentar la observación física aparte. No generar otro arranque solo para probar
   el contador sin que se haya autorizado ese escenario.

## Evidencia local y límites

Intérprete `/usr/local/bin/python`, **Python 3.13.16**. `unittest` del proyecto, sin
pytest/conftest alternativos. Transporte enteramente falso, SQLite temporal real,
threads y subprocesos reales; ningún paquete instalado ni Core compilado.

- `python -m unittest discover -s tests -p test_estimated_session.py -q`: 28 passed,
  0 failed, 0 skipped; exit 0.
- `python -m unittest discover -s tests -q`: 128 passed, 0 failed, 0 skipped; exit 0.
- `python scripts/check_engine_regression.py`: exit 0; incertidumbre base 2 POST
  falsos/candidata 1; rollback a base histórica con piloto inaccesible 0 POST;
  clases previas y definiciones de controles de cuatro plataformas conservadas.
- `python scripts/check_public_files.py`: exit 0, public file checks passed.
- `git diff --check`: exit 0.

Las 28 pruebas de sesión incluyen UTC del primer SUCCESS vs login/POST/escritura
demorados, envío demorado sin consumir el TTL desde SUCCESS, incertidumbre inicial
y sesión previa, cancelación y nuevo start,
fallos atómicos de inserción/commit, rollback/upgrade real del código f914,
restauración por nuevo proceso sin red, waiter cancelado/revocación con worker vivo,
SQLite ausente sin creación, countdown/reload/expiración/unload y error de lectura.
La corrección de f8d5b0f agregó cuatro pruebas: start y cancel frente a una lectura SQLite
real retenida al recibir SUCCESS (cada una con lector de mismo VIN y de otro VIN,
clientes separados y modo DELETE verificado), proceso CLI coordinado y revocación
tras validación pre-POST. En ambas acciones el cierre queda en `resolved=2`, sin
POST adicional: start conserva estimación, cancel la termina. La misma barrera se
ejecutó cargando el cliente original de `f8d5b0f`, reproduciendo para ambas acciones
el error y `resolved=0`; start sin estimación/cancel manteniendo la anterior.
Las pruebas de la corrección de unload incluyen matriz mutex/flock × reserva/preflight
para start y cancel, deadline sin revocación en ambas fases y ambos locks, y SUCCESS
post-despacho coincidente con revocación para ambas acciones. Los bloqueos son
reales y las barreras observan reintentos después de un acquire/LOCK_NB fallido;
se exige terminar revocación y worker antes de liberar el bloqueo en pre-despacho.
En SUCCESS se retiene tanto lector UI como flock externo: unload termina antes de
liberarlos pero el worker conserva la confirmación, luego cierra `resolved=2` y
start/cancel actualizan la estimación. El flock externo también verifica el mismo
vencimiento absoluto capturado antes de esperar, sin reanclarlo al commit.
El helper de crash solo se adapta para reenviar los keywords de espera; conserva
sus puntos de caída y las pruebas de fail-closed originales.
Las fronteras HA de estas pruebas son dobles de API; se ejecuta la lógica real de
la entidad. **No se ejecutó `tests/ha_runtime`, no se instaló Core ni se verificó el
registro/scheduler de HA real**, el proveedor, cancelación física ni comportamiento
eléctrico del vehículo. La revisión independiente queda pendiente sobre el SHA final.
