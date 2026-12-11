# OnStar Chevrolet Argentina

Integración comunitaria de Chevrolet OnStar para Home Assistant, compatible con el servicio regional de Argentina y Uruguay. Permite consultar información del vehículo, recibir diagnósticos y ejecutar controles remotos desde Home Assistant.

**Versión estable:** [v0.8.4](https://github.com/zeus229/onstar-chevrolet-argentina/releases/tag/v0.8.4). Conserva el código funcional que el propietario validó en su Chevrolet Onix Premier 2025 en Argentina, con varias pruebas físicas exitosas de arranque remoto y cancelación. Con esta publicación se da por cerrado el desarrollo de esta versión.

No es una integración oficial de GM, Chevrolet ni OnStar. Las funciones disponibles dependen del vehículo, la cuenta y el plan contratado.

## Funcionalidades

| Categoría | Funciones disponibles |
|---|---|
| Motor | Arranque remoto, cancelación del arranque y contador estimado de 15 minutos. |
| Combustible | Nivel, combustible restante, autonomía y demás datos disponibles del vehículo. |
| Mantenimiento | Kilometraje, vida útil del aceite y fecha del último cambio de aceite. |
| Neumáticos | Cuatro sensores de presión medida: delantero izquierdo, delantero derecho, trasero izquierdo y trasero derecho; referencias de presión recomendada por separado. |
| Diagnóstico | Resumen general, indicador de problemas y diagnóstico por sistema: motor y transmisión, ABS, StabiliTrak, airbags, emisiones y OnStar. Los atributos incluyen detalles y códigos de falla cuando están disponibles. |
| Ubicación | Localización del vehículo y actualización de datos. |
| Controles remotos | Bloquear y desbloquear puertas, activar y detener destellos de luces y bocina. |
| Ventanas y cierres | Sensores de estado sujetos a disponibilidad de datos; actualmente experimentales. |
| Soporte | Botón Volcar diagnóstico, deshabilitado por defecto, para generar un diagnóstico local sin VIN ni coordenadas. |

Las presiones individuales son mediciones informadas por el vehículo, no valores recomendados. Se almacenan en kPa y Home Assistant puede mostrarlas en PSI. Los valores ausentes no se convierten en cero, cerrado ni sin problema. La información disponible depende de lo que informe OnStar.

### Arranque remoto

- Los botones **Arranque remoto** y **Cancelar arranque remoto** se habilitan por defecto cuando el modelo informado es Onix; requieren un vehículo y plan compatibles. Para otros modelos, la opción está en **Reconfigurar**, siempre que la función esté disponible en myChevrolet. Se respetan las deshabilitaciones expresas.
- No se requiere escribir una frase de aceptación experimental.
- El sensor **Sesión de arranque estimada restante** cuenta 15 minutos desde la confirmación del proveedor y finaliza cuando se confirma la cancelación. No es telemetría del motor ni confirma su estado físico.
- Una orden física nunca se reenvía automáticamente. Las consultas de confirmación pueden renovar la autenticación y continuar sobre la misma orden, dentro del plazo original. Las órdenes confirmadas no generan un bloqueo adicional; las realmente inciertas conservan una precaución temporal.

Utilizar únicamente en condiciones de seguridad compatibles con el manual del vehículo, al aire libre y con comprobación del estado físico. No utilizar como mecanismo de parada de emergencia. Ver [operación del registro local](docs/ENGINE-SAFETY.md) y [contador estimado](docs/ESTIMATED-SESSION.md).

## Requisitos

- Home Assistant 2026.10.0 o posterior.
- Marketplace (desde HA 2026.11) o HACS compatible, configurado para acceder al repositorio.
- Cuenta de myChevrolet con vehículo asociado y plan OnStar que habilite las funciones utilizadas.
- Configuración privada válida del cliente móvil regional. **La clave de firma no se distribuye con el proyecto** y no es la contraseña de la cuenta.

### Clave del cliente myChevrolet: requisito previo

**Sin una configuración válida del cliente móvil regional, la integración no puede autenticarse, aunque el usuario y la contraseña de myChevrolet sean correctos.**

La clave de firma del cliente móvil es compartida por la aplicación y no está asociada a una cuenta personal ni a un vehículo específico. Por precaución, este proyecto no la distribuye, ya que no tenemos constancia de una autorización expresa de GM para redistribuirla.

- **Si ya utilizás una integración regional de OnStar**, podés conservar y reutilizar tu configuración privada existente, siempre que sea válida y estés autorizado a utilizarla. No es necesario obtener una clave nueva para cada actualización.
- **Si instalás por primera vez**, necesitás disponer de una configuración válida y autorizada del cliente móvil. Actualmente no conocemos un procedimiento oficial de GM para que los usuarios de integraciones comunitarias la obtengan. El proyecto no proporciona esa clave ni recomienda obtenerla de publicaciones de terceros cuya autorización no pueda verificarse.

La configuración se guarda de forma privada en Home Assistant, mediante **Configuración avanzada** o el archivo privado descrito en la [guía del cliente móvil](docs/CLAVE-CLIENTE.md), y se conserva en futuras actualizaciones. Nunca compartas claves, contraseñas ni tokens en las incidencias del repositorio.

## Instalación

[![Abrir repositorio en Home Assistant](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=zeus229&repository=onstar-chevrolet-argentina&category=integration)

1. En **Ajustes → Marketplace**, agregar `https://github.com/zeus229/onstar-chevrolet-argentina` como repositorio personalizado de tipo **Integración**.
2. Seleccionar la versión estable `v0.8.4`. Descargar e instalar. Reiniciar Home Assistant.
3. En **Ajustes → Dispositivos y servicios → Agregar integración**, buscar **OnStar Chevrolet Argentina**.
4. Ingresar correo y contraseña de myChevrolet. Configurar de forma privada el cliente móvil desde **Configuración avanzada** o mediante `onstar_uy_private.json` junto a `configuration.yaml`. Consultar [configuración del cliente](docs/CLAVE-CLIENTE.md).
5. Seleccionar el vehículo si la cuenta tiene más de uno.

No requiere MQTT ni un emulador. No pide ingresar manualmente el VIN ni PIN en el flujo regional comprobado. Se admite una cuenta y un vehículo seleccionado por instancia.

**Importante para instalaciones nuevas:** el arranque remoto requiere además un registro local SQLite válido. Si no está provisionado, los controles de motor no pueden enviar órdenes. Consultar el procedimiento administrativo de [provisión inicial](docs/ENGINE-SAFETY.md#habilitación-inicial--provisión-única). No eliminar ni recrear un registro existente para resolver un error.

### Actualización y migración

Si ya utilizás este repositorio, instalar las nuevas versiones desde Marketplace sin eliminar ni recrear la integración. Mantener la configuración privada y respaldar los datos antes de actualizar.

Si utilizás otra distribución con dominio `onstar_uy`, Marketplace puede impedir la instalación porque el directorio pertenece a otro repositorio. Consultar [migración y actualización](docs/RELEASE-PREFLIGHT.md) antes de desinstalar: hacerlo puede eliminar la entrada y sus entidades. No gestionar simultáneamente el mismo dominio desde dos repositorios.

## Configuración y uso cotidiano

En **Reconfigurar** se puede cambiar la contraseña, intervalo de consulta (mínimo permitido de 5 minutos), solicitud automática de datos nuevos y disponibilidad del arranque remoto.

- El intervalo inicial es de 30 minutos; se recomienda no reducirlo para evitar HTTP 429 y consumo de batería. El vehículo puede entrar en hibernación tras varias solicitudes consecutivas con el motor apagado.
- Si se desactiva la solicitud automática al vehículo, se siguen consultando los datos guardados por GM. El botón **Actualizar datos** permite solicitar una lectura nueva cuando sea necesario. También se pueden usar eventos como la conexión o desconexión de Android Auto o Bluetooth.
- Si falla la solicitud de datos nuevos, la integración intenta recuperar las lecturas guardadas y, si tampoco responde, conserva las últimas lecturas disponibles en Home Assistant. No las presenta como mediciones nuevas.
- Si se rechazan las credenciales, se solicita reautenticación. Las solicitudes concurrentes comparten la renovación del token.
- Los controles pueden demorar más de un minuto. No pulsar repetidamente ante errores o resultados inciertos. Verificar el vehículo y utilizar los controles oficiales cuando corresponda.

En **Configuración avanzada** se puede ajustar el identificador, la clave y la versión del cliente. Cambiar el identificador requiere su clave correspondiente. Dejar vacía la clave conserva la configuración existente. Los cambios se validan sin enviar órdenes físicas antes de guardarse.

## Compatibilidad y pruebas

| Función | Resultado |
|---|---|
| Autenticación regional y acceso a datos | Comprobados en Argentina y Uruguay. |
| Combustible, autonomía, kilometraje, ubicación y actualización | Comprobados. |
| Presión medida de los cuatro neumáticos | Comprobada con un Onix; comparación con myChevrolet con diferencia de ±1 PSI según las pruebas documentadas. |
| Diagnóstico y mantenimiento | Lecturas y diagnóstico avanzado comprobados; los datos disponibles varían según el vehículo. |
| Bloqueo y desbloqueo, luces y bocina | Comprobados en el desarrollo regional. |
| Arranque remoto y cancelación | Comprobados físicamente varias veces por el propietario en un Onix Premier 2025 en Argentina, con el mismo código funcional de esta versión. |
| Contador de 15 minutos | Verificado mediante pruebas automatizadas. Muestra una estimación, no el estado físico del motor. |
| Instalación y actualizaciones desde Marketplace | Instalación inicial y actualización a RC3 comprobadas. El cotejo tras la migración inicial conservó los 49 entity IDs, sin faltantes ni duplicados. |
| Ventanas y estado físico de cierres | Experimentales; sin datos en el vehículo de prueba. |
| Otros modelos, planes y cuentas | Sujetos a compatibilidad y permisos de OnStar. |
| Otros países de Latinoamérica | Sin verificar, salvo Argentina y Uruguay. |

### Pruebas de software

Según el informe de validación del commit `39b276c`, se superaron **165 pruebas offline y 9 con Home Assistant Core (174 en total)**, además de una revisión independiente. Cubren sensores, configuración, autenticación, recuperación de lecturas, renovación de sesión durante la confirmación, exclusión de comandos duplicados, persistencia y contador. Las pruebas con transporte simulado no sustituyen una comprobación física del vehículo.

Las pruebas están en `tests/`. Ver [CHANGELOG](CHANGELOG.md) para el historial de versiones.

## Privacidad, soporte y desinstalación

Las credenciales personales y la configuración privada del cliente se guardan en Home Assistant. No compartir contraseñas, claves, tokens, VIN, ubicación ni copias de seguridad. Ver [SECURITY.md](SECURITY.md).

Para informar problemas, abrir un [issue](https://github.com/zeus229/onstar-chevrolet-argentina/issues) indicando versión de la integración, versión de Home Assistant, país, modelo y mensaje de error sin datos privados.

La integración no incluye tarjetas Lovelace ni automatizaciones personales. Cada usuario puede crear su propio panel usando las entidades disponibles.

Para desinstalar definitivamente, eliminar la entrada en **Ajustes → Dispositivos y servicios** y retirar los archivos desde Marketplace. Esta operación elimina la configuración de la integración en HA; no cancela el plan OnStar.

## Créditos y licencia

Proyecto comunitario bajo licencia MIT, derivado de [dgg006/onstar-chevrolet-uruguay](https://github.com/dgg006/onstar-chevrolet-uruguay) y [dcupaiolo/onstar-chevrolet-uruguay](https://github.com/dcupaiolo/onstar-chevrolet-uruguay). Se conserva la atribución a sus autores y colaboradores, incluidos los aportes de diagnóstico, presión de neumáticos y pruebas de robustez.

Referencias técnicas: [OnStarJS](https://github.com/samrum/OnStarJS), [OnStarJS2](https://github.com/BigThunderSR/OnStarJS) y [onstar2mqtt](https://github.com/BigThunderSR/onstar2mqtt). Desarrollo y documentación con asistencia de IA. Consultar [bases y sincronización](docs/UPSTREAM.md) para detalles de mantenimiento.

Los nombres y emblemas de Chevrolet y OnStar identifican los servicios compatibles y no implican afiliación ni aprobación de sus propietarios.
