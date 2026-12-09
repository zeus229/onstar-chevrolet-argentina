# Mantenimiento de upstream en OnStar

Publicar el derivado MIT saneado, no un fork de la red original. Un fork tradicional sólo es viable si Github puede crearlo desde una línea publicada por upstream cuyos ancestros estén saneados y que no vuelva a exponer la clave a través de esa red. Quitar el archivo de la punta o crear una rama sobre un ancestro que ya lo tenía no alcanza. La autenticación local sigue fuera del código publicado.

| Remoto HTTPS | Base en origen | Equivalente en la línea saneada |
| --- | --- | --- |
| `upstream` — `dgg006/onstar-chevrolet-uruguay` | `v0.8.3` · `c4be8efe99b5518f43f4535171d91499976622b1` | `6a02173da90b4628da247c31b259089bec9eb108` |
| `diego` — `dcupaiolo/onstar-chevrolet-uruguay` | `v0.8.3-diego.1` · `4da32cbe929c9af75ece405454b6bc1133855598` | `548847cc9dabc4f6f5438bad65dab1fa66a4ef0d` |

Los remotos de esta tabla sirven sólo para lectura; `origin` corresponde a `https://github.com/zeus229/onstar-chevrolet-argentina.git`. En un clon nuevo:

```sh
git remote add --no-tags upstream https://github.com/dgg006/onstar-chevrolet-uruguay.git
git remote add --no-tags diego https://github.com/dcupaiolo/onstar-chevrolet-uruguay.git
git remote set-url --push upstream disabled://upstream
git remote set-url --push diego disabled://diego
git config push.default nothing
```

1. Hacé `git fetch --no-tags upstream` o `git fetch --no-tags diego` y enumerá cambios posteriores al último SHA **de origen** integrado (inicialmente, la base de la tabla). Revisá los cambios y dependencias de cada corrección; si Diego ya incorporó una corrección del original, portala una sola vez. Si el upstream cambió su historial, no presupongas continuidad: compará desde la última base conocida.
2. En una rama derivada de nuestra línea limpia, aplicá sólo la corrección elegida. Para un commit simple y limpio, `git cherry-pick -x <SHA>` conserva la atribución sin añadir sus ancestros. Si toca archivos de firma, credenciales o material privado, portá a mano sólo los cambios pertinentes e indicá el SHA fuente en el commit. Nunca copies valores privados, ni siquiera a un commit que pensás borrar después.
3. Antes de publicar una futura actualización, auditá las refs nuevas y sus ancestros. Publicá explícitamente sólo ramas/tags del derivado saneado. No hagas `merge` ni `rebase` sobre las ramas sin sanear y no uses `push --mirror`, `--all` ni `--tags`. Descargar objetos para comparar no los convierte en ancestros del derivado ni los publica. Anotá el SHA de origen de cada corrección para retomar desde ahí.
