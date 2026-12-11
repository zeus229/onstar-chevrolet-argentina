# Pase a un repositorio personalizado de Marketplace (HACS)

## Origen y preservación

Original MIT: `dgg006/onstar-chevrolet-uruguay` v0.8.3. Base con sensores de Diego: `dcupaiolo/onstar-chevrolet-uruguay` v0.8.3-diego.1 (`4da32cb`). Las bases de desarrollo del piloto (`22971a4`), journal (`f91423c`, con dos arranques observados por el propietario) y contador (`7e3375d`) se conservan privadamente; una versión declarada en el catálogo de actualizaciones no prueba el SHA de los archivos cargados. No usar esas bases locales como refs de publicación sin auditar sus ancestros.

`app_client.json` de la base heredada contiene una clave de firma de la aplicación, no una credencial de una cuenta personal. No volver a distribuirla. Un fork literal que conserve los ancestros del upstream heredaría esa clave, aunque se vaciara en la punta. Para mantener el requisito de no republicarla, se necesita una base saneada por upstream o un repositorio derivado MIT con historial nuevo/saneado, preservando atribución e historial privado. Auditar desde las refs destinadas a publicar, no desde `--all` de un checkout que preserva respaldos privados. No publicar valores, hashes de secretos, kits anteriores, datos de servicio, hojas de inventario ni archivos reales de Home Assistant.

## Compatibilidad de actualización

- El paquete queda en `custom_components/onstar_uy`; el dominio y los IDs se conservan. Desde HA 2026.11 usar **Ajustes → Marketplace** y agregar `https://github.com/zeus229/onstar-chevrolet-argentina` como repositorio personalizado de tipo `integration`. Requiere que GitHub esté conectado en Marketplace. Seleccionar `v0.8.4` estable, sin habilitar versiones preliminares. Para publicar una actualización, crear una **release** de GitHub (no solo un tag) y cotejar el paquete descargable con el commit auditado.
- Antes de descargar la versión que excluye la clave del cliente: mantener la configuración avanzada vigente o trasladar la configuración efectiva a `onstar_uy_private.json` junto a `configuration.yaml` mediante la sesión privada de administración de HA. Confirmar que la ruta existente y los valores privados funcionan **sin** depender del directorio reemplazado; nunca pegar la clave en un ticket o chat. No recrear la entrada ni modificar `.storage` manualmente.
- Desactivar temporalmente los dos controles de motor antes del pase, revisar que no haya una orden en vuelo, respaldar el árbol exacto en uso y conservar su checksum en privado. Conservar el registro SQLite actual y los datos nuevos externos al componente también durante rollback. Evitar que dos catálogos distintos gestionen a la vez el mismo dominio; no desinstalar los archivos por un cambio de tracking sin comprobar sus efectos.
- Descargar la release verificada, revisar la configuración y reiniciar Core en la ventana acordada. Comparar existencia, disponibilidad e identidad de la entrada, sensores (incluidas las cuatro presiones), contador y dos botones contra el inventario previo. No editar Lovelace; comprobar que sus referencias anteriores sigan resolviendo. Si hay problemas, restaurar solo el árbol de código verificado con mandos de motor inaccesibles y volver a comprobar Core. No restaurar un estado durable anterior al envío de un comando.
- Ningún cambio de versión, restart o verificación de frontend debe enviar una orden. La observación física de arranque y cancelación se hace por separado, con el operador y vehículo en condiciones seguras, nunca de forma desatendida.

## Estado del pase (9 de diciembre de 2026)

La migración inicial desde el repositorio de Diego requirió reinstalar la entrada por el conflicto de propiedad del directorio en Marketplace. Se respaldó la configuración privada del cliente; el cotejo posterior conservó los 49 entity IDs (48 habilitados y uno deshabilitado), sin duplicados. El ID interno de la entrada cambió y los unique IDs no se verificaron individualmente. Las actualizaciones posteriores desde el repositorio de Argentina se realizan in situ; el propietario confirmó la instalación de RC3 desde Marketplace. No repetir la reinstalación inicial.

## GitHub Actions

Mantener Actions deshabilitado durante la publicación inicial de `v0.8.4rc1`. Para versiones futuras, usarlo de forma selectiva: priorizar la verificación del empaquetado y del artefacto en releases, y las comprobaciones relevantes de contribuciones externas. Evitar ejecutar la misma batería que ya pasó localmente sobre el mismo cambio. Este criterio no activa Actions ni modifica el workflow actual.

## Referencias ya relevantes para el diseño

- [OnStarJS](https://github.com/samrum/OnStarJS) y [OnStarJS2](https://github.com/BigThunderSR/OnStarJS) son de la misma familia; el segundo consulta el historial por GET con un límite configurable y distingue timeout de rechazo. [onstar2mqtt](https://github.com/BigThunderSR/onstar2mqtt) usa la biblioteca; no es validación independiente del protocolo regional. No portar autenticación norteamericana ni mecanismos de retry de POST.
- [Scrypted OnStar](https://github.com/natereprogle/scrypted-onstar) usa OnStarJS2 y su indicador de 15 min es una aproximación de UI ante falta de telemetría física. No acredita apagado ni persistencia tras reinicio.
- [Volvo en HA](https://github.com/home-assistant/core/blob/2026.12.1/homeassistant/components/volvo/lock.py) separa control de datos del coordinador y comunica fallos con excepciones de Home Assistant. La [biblioteca histórica de BMW](https://bimmer-connected.readthedocs.io/en/stable/_modules/bimmer_connected/vehicle/remote_services.html) manda una orden, consulta su `eventId` y tipa estados; intervalo 3,5 s y presupuesto de polling 240 s. No copiar su supuesto de éxito si falta el identificador. Ningún valor externo reemplaza la evidencia regional.
- [Marketplace: repositorios, versiones y migración desde HACS](https://www.home-assistant.io/integrations/marketplace/) y [metadatos](https://contributors.home-assistant.io/marketplace/how-it-works/).
