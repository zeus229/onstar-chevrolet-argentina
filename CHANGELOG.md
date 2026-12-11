# Cambios

## v0.8.4 — versión estable

- Cierre del desarrollo: el propietario validó varias veces el arranque remoto y su cancelación en un Onix Premier 2025 en Argentina, desde la versión instalada por Marketplace.
- Promueve a estable el código funcional de `v0.8.4rc3` (`39b276c`) sin cambios. Solo se actualizan la versión del manifest y la documentación. Se conservan la configuración privada de autenticación, los créditos y el historial de releases.

## v0.8.4rc3 — robustez de consultas y arranque remoto

Instalada desde Marketplace el 9 de diciembre de 2026; el propietario confirmó que desaparecieron los avisos experimentales y posteriormente validó físicamente el arranque y la cancelación. Validación del commit `39b276c`: 165 pruebas offline y 9 con Home Assistant Core, más revisión independiente.

- Si falla la solicitud de datos nuevos, se consulta la caché regional y, si tampoco responde, se conservan las últimas lecturas disponibles en Home Assistant. Un rechazo de autenticación sigue solicitando reautenticación.
- Un HTTP 401 durante la confirmación permite renovar una vez y consultar la misma orden dentro del plazo original. Las consultas concurrentes comparten la renovación y los controles físicos no se reenvían.
- Arranque y cancelación sin etiqueta experimental ni frase de aceptación; habilitación inicial para Onix, respetando las deshabilitaciones expresas. Se conservan los identificadores existentes, el contador y Lovelace.
- Textos en español e inglés alineados con OnStar Chevrolet Argentina y la configuración privada de la clave de firma regional. Gracias a Diego por las regresiones de refresh, consulta de resultados y autenticación concurrente.

## v0.8.4rc2 — resultado durable de arranque y cancelación

- Tras un `SUCCESS` del historial de OnStar, SQLite registra `confirmed` junto con el cierre de la orden. Una orden cerrada no bloqueaba antes ni bloquea ahora; las ventanas antiguas pueden conservar la etiqueta `uncertain`, pero el estado efectivo es `attempts.resolved`.
- Un identificador de solicitud sin confirmación sigue siendo insuficiente para cerrar la orden. No se modifica la precaución para resultados inciertos, no se reenvían órdenes y se conserva el contador estimado de 15 minutos.

## v0.8.4rc1 — primera candidata pública de arranque remoto

- La exclusión de arranque/cancelación es compartida por VIN entre clientes y entradas durante la vida del proceso. Recargar la entrada o cancelar la espera no libera una orden cuyo hilo sigue enviando o consultando el resultado; otros VIN permanecen independientes.
- Regresión offline con unload/setup, transporte falso y cancelación de la espera/future durante POST y consulta de historial. La exclusión en memoria no persiste entre reinicios; el journal durable conserva los intentos pendientes. Arranque y cancelación comprobados físicamente por el propietario en Argentina el 9 de diciembre de 2026.

## 0.8.3-diego.1 — base histórica

- Presión medida por rueda (4 sensores, kPa; HA los muestra en PSI).
- Diagnóstico avanzado: sensor general, binary sensor de problema general y uno por sistema (6).
- Sensor con la fecha del último cambio de aceite.
- Botón de solo lectura "Volcar diagnóstico" (deshabilitado por defecto).
- Tests nuevos para lo anterior.

## 0.8.3

- Los botones solicitan reautenticación si el inicio de sesión es rechazado, sin repetir comandos.
- Una configuración de cliente inválida al iniciar muestra un error permanente en lugar de reintentarse.
- Prueba del formulario y actualización de credenciales con Home Assistant 2026.10.0.

- Los rechazos de autenticación detienen los reintentos y solicitan ingresar nuevamente la contraseña.
- Reautenticación desde Home Assistant sin perder el vehículo ni los ajustes guardados.
- Los problemas de conexión conservan sus reintentos y los vehículos ausentes muestran un error de configuración.
- Pruebas de regresión para autenticación, inicio y actualización de datos.

## 0.8.2

- Icono con emblema de Chevrolet en tamaños estándar y alta resolución.
- Validación Hassfest junto a las comprobaciones de HACS y pruebas automáticas.
- Actualización de las acciones de validación de GitHub.
- Intervalo predeterminado de 30 minutos para nuevas instalaciones; los ajustes existentes se conservan.
- Documentación de demoras, límites de solicitudes y desinstalación.

## 0.8.1

- Espera de confirmación de controles ampliada a 180 segundos para respuestas lentas de OnStar.
- Consulta del resultado cada 5 segundos, sin reenviar la orden física.

## 0.8.0

- Primera publicación de la integración para el servidor de OnStar Uruguay.
- Diagnósticos, ubicación, actualización y controles de puertas, luces y bocina.
- Configuración avanzada del cliente móvil validada antes de guardar.
- Icono local y diagnósticos sin credenciales ni datos de vehículo.
