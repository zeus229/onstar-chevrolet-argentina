# OnStar Chevrolet Uruguay — versión de Diego (`v0.8.3-diego.1`)

> **Candidata de seguridad offline, no autorizada para uso vivo:** el piloto de motor
> conserva la habilitación inicial y admite un intento interno por clic explícito,
> sin armado manual por uso. El journal por VIN bloquea tras timeout o incertidumbre,
> incluso después de reinicio o reauth, hasta reconciliación humana. Ver
> [operación y límites del journal](docs/ENGINE-SAFETY.md); las instrucciones históricas
> de instalación de abajo no autorizan desplegar ni habilitar esta candidata.
> Se agrega un [contador de sesión estimada](docs/ESTIMATED-SESSION.md): 15 minutos
> desde la recepción de SUCCESS del proveedor, persistente tras reinicio/reload,
> sin nuevas consultas remotas. **No indica ni garantiza motor encendido/apagado.**

> **Esto es un fork** de [`dgg006/onstar-chevrolet-uruguay`](https://github.com/dgg006/onstar-chevrolet-uruguay) (v0.8.3), con sensores agregados y tests. El código base y casi toda la documentación de más abajo son del autor original. **No es oficial de GM, Chevrolet ni OnStar.** Cuando el autor incorpore estos cambios (o los que le propuse en su [issue #3](https://github.com/dgg006/onstar-chevrolet-uruguay/issues/3)), conviene volver a la versión original.

## Qué agrega este fork

Todo lo de la versión original más lo siguiente. Los nombres de entidad dependen del nombre que le pongas a la integración (acá se muestran como los ve HA por defecto).

| Entidad | Tipo | Qué muestra |
|---|---|---|
| Presión neumático delantero izquierdo / delantero derecho / trasero izquierdo / trasero derecho | `sensor` (presión) | **Presión medida** de cada rueda. Se guarda en kPa y HA la muestra en PSI. |
| Último cambio de aceite | `sensor` (fecha) | Fecha informada por el auto. |
| Diagnóstico del vehículo | `sensor` | Resumen del diagnóstico avanzado (por ejemplo "Sin acción requerida"). Los atributos traen el detalle por sistema y subsistema con sus códigos de falla. |
| Problema de diagnóstico | `binary_sensor` (problema) | Se enciende si cualquier sistema reporta una falla. |
| Problema de motor y transmisión / ABS / StabiliTrak / airbags / emisiones / sistema OnStar | 6 `binary_sensor` (problema) | Uno por sistema. Si el auto no manda ese sistema queda en `desconocido`, **no** en "sin problema". |
| Volcar diagnóstico | `button` | Guarda en `/config/onstar_uy_dump.json` lo que el servidor devuelve para tu auto, **sin VIN ni coordenadas**. Solo lectura. Viene **deshabilitado**: se activa a mano desde la entidad. Sirve para pedir soporte o ver qué datos entrega tu vehículo. |

Notas:

- La versión original aclara que los sensores de "presión recomendada" no son presión medida. Los sensores de neumáticos de este fork **sí** son medición real: el servidor de Uruguay entrega la presión de las 4 ruedas dentro de `healthstatus`, y la integración original la descartaba. En pruebas con un Onix, los valores coinciden con la app de myChevrolet con una diferencia de ±1 PSI. La fecha del dato es la del último refresco, no la de la medición.
- El diagnóstico avanzado también viene de `healthstatus` (6 sistemas, 24 subsistemas).
- No se agregaron ni se cambiaron los botones de bloqueo/desbloqueo, luces y bocina.
- Se suman tests (`tests/test_advanced.py`, `tests/test_dump.py` y uno de runtime de HA) que corren en GitHub Actions, no en tu equipo.

## Instalación (HACS, repositorio personalizado)

Requisitos: Home Assistant 2026.10.0 o posterior, HACS instalado, cuenta de **myChevrolet** con el auto asociado y plan OnStar activo. Probado con el servidor de **Uruguay**; en otros países puede no funcionar.

1. Abrir **HACS** → menú ⋮ (arriba a la derecha) → **Repositorios personalizados**.
2. Pegar `https://github.com/dcupaiolo/onstar-chevrolet-uruguay`, elegir categoría **Integración** y agregar.
3. Buscar **OnStar Chevrolet Uruguay** en HACS, abrirlo y en **Descargar** elegir la versión **`v0.8.3-diego.1`** (no la rama `main`, que es idéntica al original y no tiene los sensores nuevos).
4. **Reiniciar Home Assistant**.
5. **Ajustes → Dispositivos y servicios → Agregar integración → OnStar Chevrolet Uruguay**. Ingresar el correo y la contraseña de myChevrolet. Si hay un solo vehículo, se selecciona solo.
6. Verificar en el dispositivo que aparezcan los sensores de neumáticos y los de diagnóstico. Pulsar **Actualizar datos** una vez para forzar la primera lectura.

Si ya tenés instalada la versión original, se actualiza sobre la misma integración (mismo dominio `onstar_uy`): no hace falta borrar la configuración.

### Instalación manual (sin HACS)

Copiar la carpeta `custom_components/onstar_uy` de este repositorio (rama `release/diego`) a la carpeta `custom_components` de Home Assistant y reiniciar.

## Recomendaciones de uso

- **Cuidar la batería de 12 V.** El auto entra en hibernación después de unas 4 o 5 solicitudes seguidas con el motor apagado. Conviene **desactivar la solicitud automática de datos** (Reconfigurar) y actualizar por eventos, por ejemplo con una automatización que dispare el botón **Actualizar datos** al conectar y desconectar Android Auto o Bluetooth del auto. En la desconexión, esperar unos 45 s antes de pedir la actualización.
- No bajar el intervalo de consulta de 30 minutos: por debajo, el servidor puede responder HTTP 429.
- Después de actualizar a mano o desde HACS, revisar que las entidades nuevas sigan existiendo: una actualización de HACS desde el repositorio original **pisa** estos cambios.

## Qué NO incluye este repositorio

Los sensores de plantilla, la tarjeta del auto en el dashboard y las automatizaciones propias de Diego (consumo y repostaje con Drivvo, saldo de combustible, estacionamiento) viven en su configuración de HA y no forman parte de la integración.

## Cambios respecto del original

Siete commits sobre `v0.8.3` de `dgg006/onstar-chevrolet-uruguay`: botón de volcado de diagnóstico, diagnóstico avanzado (sensor general y problema general), fecha del último cambio de aceite, presión por rueda y un binary sensor de problema por sistema; más los tests correspondientes. La comparación completa está en [`main...release/diego`](https://github.com/dcupaiolo/onstar-chevrolet-uruguay/compare/main...release/diego).

Este fork se preparó con asistencia de IA (Claude) y fue revisado por su autor.

---

# OnStar Chevrolet Uruguay

<img src="https://raw.githubusercontent.com/dgg006/onstar-chevrolet-uruguay/main/custom_components/onstar_uy/brand/icon.png" alt="Icono de OnStar Chevrolet Uruguay" width="96" height="96">

Integración comunitaria de Chevrolet OnStar para Home Assistant, instalable mediante HACS.

**Probada con el servidor de OnStar de Uruguay. La compatibilidad con otros países de Latinoamérica no está comprobada.** Las funciones disponibles dependen del vehículo, la cuenta y el plan contratado. No es una integración oficial de GM, Chevrolet ni OnStar.

## Configuración del cliente móvil

Los valores compartidos del cliente de myChevrolet Android **8.19.0** vienen preconfigurados en `custom_components/onstar_uy/app_client.json`. Son valores extraídos de la aplicación, separados de las credenciales de cada cuenta. Pueden cambiar entre versiones del APK y se desconoce hasta cuándo serán aceptados. Se pueden reemplazar desde **Reconfigurar → Configuración avanzada**. Consultar la [guía del cliente móvil](docs/CLAVE-CLIENTE.md).

## Funciones

- Combustible, autonomía, kilometraje, aceite y otros diagnósticos disponibles.
- Ubicación y solicitud de actualización de datos al vehículo.
- Bloquear y desbloquear puertas.
- Activar y detener destellos de luces y bocina.
- Sensores experimentales de ventanas y cierres, que muestran desconocido si no hay datos.

Los comandos de luces y bocina usan la duración predeterminada de la app. Los botones de apagado permiten detenerlos antes y comparten la orden de cancelación, que puede detener ambas acciones. Una orden no se reenvía automáticamente si su resultado es incierto.

El resultado de una orden de bloqueo no se presenta como el estado actual de las puertas. Los sensores de presión recomendada no representan presión medida de neumáticos. Los campos ausentes no se convierten en cero ni en cerrado; las referencias en cero recibidas del servidor tampoco acreditan una medición de presión.

## Requisitos

- Home Assistant 2026.10.0 o posterior.
- HACS instalado y configurado, para la instalación desde HACS.
- Cuenta de myChevrolet con el vehículo asociado y un plan OnStar que habilite las funciones utilizadas.

## Instalación desde HACS

La integración está incluida en el catálogo de HACS.

1. Abrir **HACS** y buscar **OnStar Chevrolet Uruguay**.
2. Abrir la integración y seleccionar **Descargar**.
3. Reiniciar Home Assistant.
4. Continuar con la configuración indicada más abajo.

### Acceso directo con el botón de HACS

[![Abrir repositorio en HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=dgg006&repository=onstar-chevrolet-uruguay&category=integration)

1. Pulsar el botón y elegir la dirección de tu Home Assistant si se solicita.
2. Abrir **OnStar Chevrolet Uruguay** en HACS.
3. Descargar **OnStar Chevrolet Uruguay** y reiniciar Home Assistant.
4. Continuar con la configuración indicada más abajo.

El botón abre la página del repositorio en HACS; la descarga requiere confirmación. Si no abre tu instancia, buscar la integración directamente en HACS como se indica arriba.

### Alternativa: repositorio personalizado

Si la integración todavía no aparece en el catálogo de tu instancia, también se puede agregar manualmente:

1. Abrir HACS y entrar en el menú de **Repositorios personalizados**.
2. Agregar `https://github.com/dgg006/onstar-chevrolet-uruguay`.
3. Seleccionar la categoría **Integración** y confirmar.
4. Buscar **OnStar Chevrolet Uruguay**, descargar y reiniciar Home Assistant.

## Configuración

1. Ir a **Ajustes → Dispositivos y servicios → Agregar integración**.
2. Buscar **OnStar Chevrolet Uruguay**.
3. Ingresar el correo y la contraseña de myChevrolet; no hace falta modificar la configuración avanzada.
4. Si hay un solo vehículo, se selecciona automáticamente. Si hay varios, elegir uno de la lista.

No requiere ingresar el VIN manualmente, configurar MQTT ni usar un emulador. No pide PIN: el acceso regional y los controles se comprobaron sin él. Las cuentas que exijan otro método de autenticación todavía no están verificadas. Esta versión permite una cuenta y un vehículo seleccionado por instancia.

Las instalaciones anteriores conservan su configuración. También se admite el archivo opcional `onstar_uy_private.json`; una modificación explícita desde la configuración avanzada tiene prioridad. Las modificaciones guardadas en Home Assistant sobreviven a las actualizaciones por HACS. No incluir información de la cuenta o el vehículo en archivos de distribución ni incidencias.

## Actualización y opciones

En instalaciones nuevas, los datos se solicitan al vehículo cada 30 minutos. Las instalaciones existentes conservan su intervalo configurado. El botón **Actualizar datos** permite una solicitud manual. El servidor puede entregar información anterior: cada lectura conserva la fecha informada por el vehículo.

Si OnStar rechaza las credenciales, Home Assistant detiene los reintentos automáticos y solicita ingresar nuevamente la contraseña. Se conservan el vehículo y los ajustes existentes. Los errores de conexión se reintentan sin solicitar otra contraseña.

Desde **Reconfigurar** se puede cambiar la contraseña, el intervalo —mínimo 5 minutos— y la solicitud automática de datos nuevos. Si esta última se desactiva, se siguen consultando los datos guardados por GM y se conserva el botón de actualización manual.

En **Configuración avanzada** se puede ajustar el identificador, la clave y la versión de la aplicación. Cambiar el identificador exige ingresar su clave correspondiente. La clave se muestra oculta y vacía en el formulario: dejarla vacía conserva la actual. Antes de guardar se valida el acceso y que el vehículo siga perteneciendo a la cuenta, sin enviar comandos. Si falla, la configuración anterior permanece intacta. El icono del auto está incluido en la integración.

Los decimales de presentación se pueden ajustar en Home Assistant; los valores almacenados mantienen su precisión.

## Compatibilidad y limitaciones

| Función | Estado |
|---|---|
| Acceso al servidor de Uruguay | Comprobado |
| Diagnósticos, ubicación y actualización | Comprobados |
| Comandos de puertas, luces y bocina | Comprobados |
| Lectura del estado de ventanas y bloqueos | Experimental; sin datos en el vehículo de prueba |
| Otros modelos, planes y cuentas | Depende de los datos y permisos que entregue OnStar |
| Otros países de Latinoamérica | Sin verificar |

Que el servidor anuncie una capacidad no garantiza que entregue una lectura. Los sensores experimentales se pueden desactivar individualmente.

## Demoras y errores de OnStar

- Los controles pueden tardar más de un minuto. La integración espera hasta 180 segundos y consulta el resultado cada 5 segundos; no vuelve a enviar la orden física.
- Un resultado no confirmado no equivale a que el auto esté bloqueado o desbloqueado. Comprobar el vehículo si la acción es importante.
- Si aparece HTTP 429, el servicio está limitando solicitudes. Evitar pulsar repetidamente, aumentar el intervalo o desactivar temporalmente la solicitud automática de datos nuevos desde Reconfigurar.
- Si también falla myChevrolet, comprobar cobertura, estado del servicio y permisos del plan. Cambiar la configuración del cliente no soluciona por sí solo un problema de comunicación con el vehículo.
- Las fechas de las lecturas corresponden a los datos entregados por GM, que pueden ser anteriores a la última consulta.

## Desinstalación

Eliminar la entrada de OnStar Chevrolet Uruguay en Ajustes → Dispositivos y servicios. Después se pueden quitar sus archivos desde HACS y reiniciar Home Assistant. Esto elimina la configuración de esta integración en HA; no cancela la cuenta ni el plan de OnStar.

## Instalación sin HACS

Copiar `custom_components/onstar_uy` a la carpeta `custom_components` de Home Assistant, reiniciar y agregar la integración desde la interfaz.

## Reconocimientos

Durante el desarrollo se consultaron estos proyectos para contrastar rutas de la API, formatos de comandos, seguimiento de solicitudes, tiempos de espera y límites de consulta:

- [BigThunderSR/OnStarJS](https://github.com/BigThunderSR/OnStarJS): referencia técnica sobre comandos y respuestas de OnStar.
- [BigThunderSR/onstar2mqtt](https://github.com/BigThunderSR/onstar2mqtt): referencia sobre el funcionamiento de las consultas, las demoras y los límites del servicio.
- [samrum/OnStarJS](https://github.com/samrum/OnStarJS): biblioteca original y antecedente del trabajo comunitario sobre la API.

Gracias a sus autores y colaboradores por compartir su trabajo y documentar el comportamiento de OnStar. La investigación de la autenticación y del servicio regional uruguayo se realizó también mediante el análisis de myChevrolet y comprobaciones con un vehículo real.

### Asistencia de IA

Esta integración se desarrolló con asistencia de **ChatGPT (OpenAI)** para investigar el protocolo regional, escribir y revisar código, preparar pruebas y redactar documentación. Las comprobaciones de los controles con el vehículo real se realizaron con la colaboración de su propietario.

## Privacidad y soporte

Las credenciales personales se guardan en la configuración de tu Home Assistant y se envían a GM mediante HTTPS. Los tokens se conservan en memoria. No se registran contraseñas, tokens ni cuerpos de respuesta.

Para informar un problema, indicar versiones, país y mensaje de error, sin contraseñas, tokens, VIN ni ubicación. Consultar [SECURITY.md](SECURITY.md) y [CHANGELOG.md](CHANGELOG.md).

Los nombres Chevrolet y OnStar y el emblema de Chevrolet identifican los servicios compatibles y no implican afiliación ni aprobación de sus propietarios. La licencia del código no concede derechos sobre esas marcas.
