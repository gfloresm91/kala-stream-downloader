# Recuperación tras una caída y protección de lo publicado

*   **Autor:** Gabriel Flores
*   **Estado:** Aprobado por el autor el 26-dic-2026. Fase 1 implementada; fases 2 a 4 pendientes.
*   **Fecha:** 2026-12-25

--------------------------------------------------------------------------------

## Visión general

Al arrancar, el downloader terminará las compresiones, las copias a OneDrive y las subidas a Piero (el NAS donde se publican los videos) que una caída dejó a medias. Con `RECORDING_RECOVERY_ENABLED=true` también procesará las grabaciones cortadas; por defecto, solo avisará de ellas. Las subidas automáticas y `fetch` no reemplazarán un video distinto, salvo que el usuario indique `fetch --force`.

## El problema

El downloader graba directos de Twitch y VK las 24 horas en una Mac. Cada grabación pasa por cinco pasos: grabar con `streamlink`, reparar con `ffmpeg`, comprimir con HandBrake, copiar a OneDrive y subir a Piero con `rsync`. Los pasos posteriores a la grabación corren en hilos que desaparecen si el programa se cae. Un servicio de macOS (LaunchAgent) lo vuelve a iniciar, pero hoy ocurre lo siguiente:

| Hallazgo | Qué pasa hoy |
|---|---|
| D21 | Una grabación cortada queda en `recorded/`. Nadie la procesa ni avisa. |
| D11 | Tras una caída durante la compresión, puede publicarse un video incompleto: solo se comprueba que el archivo exista. |
| Sin número | Una caída durante la copia a OneDrive puede dejar un archivo parcial con su nombre definitivo. |
| D2 | `vk-vod-manual.py cleanup`, que borra partes mal grabadas, puede reiniciar el contador de partes. La siguiente parte repite un nombre y `rsync` reemplaza el video publicado. |
| D3 | Si `cleanup` cierra HandBrake o `rsync`, el downloader lo toma como un fallo y vuelve a subir lo que se quería borrar. |
| D6 | Un JSON de estado dañado se trata como vacío, sin aviso. |

Los hallazgos están detallados en el [informe de desviaciones](../../2026-12-25_DRIFT_REPORT.md).

### Archivos y nombres

| Archivo | Lo produce | Carpeta | Destino |
|---|---|---|---|
| Grabación | `streamlink` | `recorded/` | Ninguno |
| Procesado | `ffmpeg`, sin recomprimir | `processed/` | OneDrive. También Piero, si no hubo compresión |
| Comprimido | HandBrake, si el procesado supera un tamaño mínimo | Carpeta de compresión (`TWITCH_COMPRESS_PROCESSED_PATH`) | Piero |

Cada vez que un directo se corta y vuelve, la nueva grabación es otra **parte**. El contador asigna el número por fecha, título y plataforma. Ejemplo de nombre de publicación: `20261223_Titulo del directo (1).mp4`, o `20261223_Titulo del directo (1)_vk.mp4` en VK. En la configuración actual (`TWITCH_CLEAN_ARTIFACT_NAMES=true`), el archivo lleva ese mismo nombre en la carpeta de compresión, en OneDrive y en Piero.

Hay dos scripts manuales. `vk-vod-manual.py` tiene dos comandos: `cleanup` borra partes por nombre y `fetch` descarga el VOD completo de VK y lo publica. `cleanup-recorded.py` borra archivos antiguos de `recorded/` y `processed/`.

Los avisos de Telegram tienen dos audiencias: pública, para quienes ven los videos, y técnica, para el autor.

## Objetivos

1. Publicar lo grabado antes de una caída como una parte propia, con su número en orden.
2. No publicar un archivo que `ffmpeg`, HandBrake o una copia no terminó de escribir. Una grabación cortada y reparada sí se publica, como parte propia.
3. No reemplazar un video distinto en Piero ni en OneDrive, salvo con `fetch --force`.
4. No volver a publicar lo que `cleanup` borró.
5. Conservar y avisar de un archivo de estado dañado.
6. Avisar por Telegram, en el canal técnico, de lo recuperado y de lo que no se pudo recuperar.
7. No cambiar la grabación normal si no hubo caída.
8. Mantener cada parte como un video separado. El streamer a veces corta a propósito, y el downloader no puede distinguirlo de un corte accidental.

## Fuera de alcance

- Unir las partes en un solo video o recuperar los segundos que no se grabaron.
- Cambiar qué pasa cuando se corta internet o el streamer vuelve a empezar. El downloader sigue vivo y ya procesa cada parte.
- Que la grabación sobreviva a un reinicio del downloader.
- Reintentar periódicamente las subidas fallidas. Como hoy, esperan al siguiente arranque.
- Retomar las descargas de chat y VOD de Twitch que se hacen al terminar un directo (`start_post_stream_tasks`).
- El modo `TWITCH_ARCHIVE_PROCESSED_MODE=move`, que mueve el procesado a OneDrive en vez de copiarlo y no se usa. Una copia interrumpida solo se retoma en modo `copy`.
- La carpeta de una parte que continúa tras el cambio de mes (D15): usa el mes nuevo, aunque el nombre lleve la fecha anterior, y `cleanup` no la encuentra.
- `upload-lives.sh`, la herramienta manual para resubir videos. Seguirá reemplazando, porque se usa para reprocesos. Solo omitirá los temporales de compresión.
- Limpieza automática y espacio en disco (D12), espera de Twitch (D13) y fallos de VK que parecen offline (D22).

## Recorridos críticos

### 1. Caída durante un directo

*   **Dado** un directo de cinco horas y `RECORDING_RECOVERY_ENABLED=true`.
*   **Cuando** el downloader se cae a las dos horas y vuelve a arrancar.
*   **Entonces** publica las dos primeras horas como parte (1) y graba el resto como parte (2).

Con la opción desactivada, llega un aviso con la ruta de la grabación cortada y no se procesa.

### 2. Reinicio del servicio durante una compresión

*   **Dado** HandBrake comprimiendo un video. Corre en su propia sesión, así que sobrevive al reinicio.
*   **Cuando** el downloader vuelve.
*   **Entonces** espera a que HandBrake termine y sube el comprimido. No inicia otra compresión.

### 3. Apagón durante una compresión

*   **Dado** un comprimido a medias y ningún HandBrake en marcha.
*   **Cuando** el downloader vuelve.
*   **Entonces** borra el archivo a medias y comprime de nuevo. Si HandBrake falla, sube el procesado sin comprimir, como hoy.

### 4. El nombre ya existe en Piero

*   **Dado** un video distinto con el mismo nombre en Piero.
*   **Cuando** se intenta subir otro.
*   **Entonces** el existente queda intacto, el nuevo no se sube y llega un aviso con la ruta local y la de Piero. El nuevo sigue en la Mac y en OneDrive.

### 5. Limpieza de una parte en proceso

*   **Dado** un video de VK que se está reparando, comprimiendo, copiando o subiendo.
*   **Cuando** el usuario ejecuta `cleanup` con su nombre.
*   **Entonces** se detiene, se borra y no vuelve a publicarse, ni siquiera tras reiniciar.

### 6. La Mac arranca antes que internet

*   **Dado** trabajo pendiente y un downloader que falla al iniciar porque no puede contactar a Twitch.
*   **Cuando** el servicio se reinicia varias veces.
*   **Entonces** nada se descarta por la cantidad de arranques.

## Plan técnico

### Una cola de trabajo por grabación

La cola actual, `logs/piero-pending-uploads.json`, solo anota subidas a Piero pendientes. Se amplía, en el mismo archivo y con la misma variable `PIERO_PENDING_QUEUE_PATH`, para cubrir la grabación completa:

| Campo | Contenido |
|---|---|
| `id` | Identificador aleatorio, clave de la entrada. |
| `platform`, `stream_title`, `game`, `present_date`, `present_datetime`, `started_at` | Datos para procesar y nombrar. `started_at` es el inicio de la grabación, no del directo. |
| `publish_title`, `source_title` | Título usado al publicar y título propio de la plataforma. Difieren cuando VK toma prestado el de Twitch, dato que hoy solo está en memoria. |
| `numbering_date`, `part_names` | Fecha y partes anteriores, si continúa un directo cortado. |
| `recorded_file`, `processed_file`, `display_name` | Rutas y nombre de publicación, que incluye el número de parte reservado. |
| `stage` | `recording`, `recorded` o `processed`. |
| `outputs` | Estado de `compression`, `onedrive` y `piero`: `pending`, `done`, `failed` o `skipped`, con la ruta de cada archivo. |
| `failures` | Fallos confirmados de `ffmpeg` y de la copia a OneDrive, y la hora del último. |

```text
grabar ──> recording ──> recorded ──> processed ──┬─> comprimir ─> Piero ─┐
            (streamlink)    (ffmpeg)              └─> OneDrive ───────────┴─> se retira la entrada
```

La entrada se crea siempre antes de iniciar `streamlink` y se retira cuando ninguna salida sigue `pending`. Mientras existe, es el permiso para publicar. `cleanup` la retira para revocarlo. La recuperación también la retira en los casos descritos en "Recuperación al arrancar".

Si no se puede crear la entrada, se anota el error, se graba y se publica igual. Esa grabación no se recupera tras una caída y `cleanup` no puede revocar su publicación.

Si falla la actualización de una entrada existente, el trabajo no avanza a la etapa siguiente. Los archivos se conservan, llega un aviso y el próximo arranque lo retoma según "Recuperación al arrancar". Con la opción desactivada, una grabación en ese estado requiere procesarse a mano. Avanzar sin anotarlo podría publicar el mismo video dos veces.

Las entradas con el formato anterior no indican si su comprimido está completo. Por eso cada actualización exige la cola vacía. Si aun así aparece una entrada sin `stage`, no se procesa: se avisa y se deja para revisión manual.

### Reserva del número

El contador avanza hasta encontrar un nombre que no exista en la carpeta de compresión, en la de OneDrive ni en la cola. Es una comprobación local, sin red. Así, un contador atrasado no repite el nombre de una parte que sigue en la Mac o en OneDrive, y el video conserva el mismo nombre en todos los destinos.

### Recuperación al arrancar

Corre antes de que empiece la detección de Twitch o VK y no necesita internet. Primero reserva los números, en orden de inicio, y después lanza el trabajo pesado en segundo plano. Así la parte cortada recibe su número antes que la siguiente, y la detección no espera.

| Etapa encontrada | Acción |
|---|---|
| `recording` | Si el archivo tiene contenido, reserva el número y lo procesa. Si está vacío o falta, avisa y retira la entrada. |
| `recorded` | Repite `ffmpeg` desde la grabación, con el número ya reservado. |
| `processed`, compresión `pending` | Aplica las reglas de "Archivos completos". |
| `processed`, OneDrive `pending` | Borra el temporal y repite la copia. |
| `processed`, Piero `pending` | Sube el archivo cuando la compresión se resuelve. |

`RECORDING_RECOVERY_ENABLED` controla solo las dos primeras filas. Si está en `false`, el valor por defecto, se retira la entrada y, si la grabación tiene contenido, antes se avisa con la ruta. La grabación queda en `recorded/`. Queda sujeta a la limpieza normal, incluido el borrado opcional al arrancar (`TWITCH_DELETE_RECORDED_MODE`).

**Fallos de `ffmpeg`:** con la opción activa, se reintenta en cada arranque. Al tercer fallo confirmado se avisa con la ruta y se retira la entrada. Con la opción desactivada, se avisa y se retira al primero, como hoy.

**Fallos de las salidas:** la copia a OneDrive se reintenta en cada arranque, hasta tres fallos confirmados. Después pasa a `failed`, llega un aviso con la ruta y las demás salidas continúan. Una compresión fallida no se reintenta: se sube el procesado. Una subida a Piero sin conexión queda pendiente sin límite, porque el NAS puede estar apagado varios días.

**Qué cuenta como fallo:** que el proceso o la copia termine con error. Se cuenta como máximo uno por hora, para que un bucle de reinicios con el disco lleno no agote los intentos. Al apagarse la Mac, `ffmpeg` o HandBrake pueden cerrarse antes que el downloader y parecer un fallo. Sus códigos de salida no permiten distinguirlo. Por eso, ante un código distinto de cero, el downloader espera 60 segundos antes de decidir. Si era un apagado, él también muere y el trabajo queda pendiente. Si sigue vivo, fue un fallo.

**Continuidad:** la grabación recuperada queda como última sesión conocida. Si el directo vuelve dentro de `PIERO_PART_CONTINUATION_MINUTES` (10 minutos por defecto) con el mismo título, la nueva parte conserva la fecha y continúa la numeración, incluso si cruzó la medianoche.

**Título de VK:** VK suele informar un título genérico y toma prestado el de Twitch si Twitch está grabando. Tras un reinicio, el downloader puede detectar el directo en VK antes que en Twitch. En ese caso, si el `source_title` de VK coincide con el de la sesión recuperada y no venció la ventana de continuación, la parte usa el `publish_title` de esa sesión.

### Archivos completos

Un archivo recibe su nombre definitivo solo cuando está completo. Se aplica a las compresiones y a las copias a OneDrive, también en `vk-vod-manual.py fetch`.

- **Compresión:** HandBrake escribe en `<nombre>.compressing.mp4`. Un comando intermedio lo renombra solo si HandBrake termina bien y el destino está libre. Ese comando corre en la misma sesión que HandBrake, así que el renombrado ocurre aunque el downloader haya muerto. Antes de renombrar pide escribir los datos a disco, lo que reduce el riesgo ante un corte de energía.
- **OneDrive:** la copia usa `<nombre>.mp4.tmp` en la carpeta de destino y se renombra al terminar, con la misma precaución. Si el nombre está ocupado, OneDrive pasa a `failed` y llega el aviso de conflicto. Con `TWITCH_CLEAN_ARTIFACT_NAMES=false` se agrega un número, como hoy, porque esos nombres internos no los usa `cleanup`.

Al recuperar una compresión se comprueba en este orden:

1. **HandBrake sigue en marcha con ese temporal:** se espera y se vuelve a evaluar.
2. **Existe el definitivo:** se usa. Pertenece a este video: la ruta estaba libre cuando se anotó en la cola, y solo el comando intermedio crea un archivo en ella. `fetch` rechaza los nombres que figuran en la cola para no romper esa garantía.
3. **Ninguno de los dos:** se borra el temporal y se comprime de nuevo.

### Subida sin reemplazos

`rsync` usará `--ignore-existing`: si el nombre ya existe en Piero, no lo toca. Como en ese caso también termina sin error, después se comparan tamaño y fecha de modificación del archivo remoto con el local. `rsync -a`, que ya se usa, conserva la fecha.

- **Coinciden:** la subida está completa. Cubre también una caída entre el final de `rsync` y la actualización de la cola.
- **No coinciden:** el nombre es de otro video. Piero pasa a `failed` y llega un aviso con la ruta local y la de Piero. El aviso advierte que `cleanup` con ese nombre borraría el video ya publicado. No se elige otro nombre: si Piero y OneDrive tuvieran nombres distintos, `cleanup` podría borrar el video equivocado.

Para publicarlo, el usuario lo sube con otro nombre. [AGENTS.md](../../AGENTS.md) tiene un ejemplo en "Subida manual a Piero"; este cambio le agregará cómo indicar otro nombre.

`vk-vod-manual.py fetch` comprobará que el nombre esté libre en OneDrive y Piero antes de descargar. Si está ocupado, se detiene. `--force` mantiene el reemplazo intencional.

### Limpieza

`cleanup` sigue este orden:

1. Muestra los procesos y archivos relacionados, y pide una confirmación.
2. Retira las entradas de la cola. Desde aquí, el downloader ya no tiene permiso para publicar.
3. Espera dos segundos, busca otra vez los procesos y los cierra. Así incluye una subida que haya empezado durante la confirmación.
4. Cuando terminaron, busca otra vez los archivos locales y remotos, y los borra, incluidos los temporales.

El downloader comprueba el permiso después de `ffmpeg`, justo antes de cada `rsync`, antes de dar el nombre definitivo a la copia de OneDrive, al fallar HandBrake y antes del aviso público. Si no lo tiene, borra su temporal y se detiene sin avisar de error. Al terminar una subida, el orden es comprobar el permiso, avisar y marcar `done`.

`cleanup` dejará de reducir el contador de partes. Puede quedar un salto en la numeración, pero `cleanup` ya no hará que un número se repita.

`cleanup-recorded.py` y el borrado opcional al arrancar omitirán los archivos de la cola que todavía hacen falta: la grabación hasta que `ffmpeg` termine, y después el procesado y las salidas. Si `cleanup-recorded.py` no puede leer la cola, no borra nada.

### Archivos de estado

Son dos: la cola y el contador de partes (`logs/piero-upload-manifest.json`).

- **Escritura:** se escribe un archivo temporal completo y se cambia por el anterior en un solo paso. Un corte deja el contenido viejo o el nuevo, nunca uno parcial.
- **Bloqueo:** pasa a un archivo `.lock` aparte, porque ese cambio sustituye el archivo que hoy se bloquea.
- **Daño en el contador:** se conserva el archivo dañado con otro nombre, se restaura la copia anterior (`.bak`) y se avisa. La copia puede ir una parte atrás. En ese caso, protegen "Reserva del número" y "Subida sin reemplazos".
- **Daño en la cola:** se conserva el archivo dañado, se empieza una cola vacía y se avisa. No se restaura una copia, porque podría devolver una entrada que `cleanup` ya retiró. El trabajo que estaba en curso pierde el permiso y se detiene con sus archivos en disco. El aviso pide revisarlo a mano.

Solo el downloader repara la cola, al arrancar o al usarla. `cleanup` y `cleanup-recorded.py` se detienen si la encuentran dañada e indican reiniciar el servicio cuando no haya nada en curso.

### Avisos

| Plantilla | Cuándo se envía |
|---|---|
| `recording_interrupted.txt` | Hay una grabación cortada y la recuperación está desactivada. |
| `recovery_done.txt` | Terminó el trabajo de una entrada recuperada. |
| `recovery_failed.txt` | Se agotaron los fallos, faltan los archivos o la entrada tiene el formato anterior. También si la grabación está vacía y la recuperación está activa. |
| `publish_name_conflict.txt` | El nombre pertenece a otro video en Piero u OneDrive. |
| `state_file_damaged.txt` | Se dañó la cola o el contador. |

Son técnicas. Para VK se enviarán aunque `VK_NOTIFICATIONS_ENABLED=false`, igual que el aviso de varias partes. De otro modo, un problema pasaría inadvertido.

Cuando corresponde enviar `recording_interrupted` o `recovery_failed` y retirar la entrada, se retira solo si Telegram aceptó el aviso o si las notificaciones están desactivadas. Sin internet, la entrada queda y el aviso se repite en el siguiente arranque.

## Alternativas consideradas

### A. Un archivo de registro nuevo que reemplace la cola

*   **A favor:** un nombre más fiel a su contenido.
*   **En contra:** exige importar las entradas anteriores y mantener dos variables de configuración.
*   **Motivo de descarte:** descartado por el autor. Ampliar la cola actual logra lo mismo con menos cambios.

### B. Una cola aparte para las grabaciones

*   **A favor:** no toca la cola actual.
*   **En contra:** `cleanup` tendría que retirar la misma parte de varios archivos, y una caída entre dos escrituras los dejaría en desacuerdo.
*   **Motivo de descarte:** descartado por el autor. Un solo archivo evita que dos estados se contradigan.

### C. Subir con el siguiente número libre si el nombre está ocupado

*   **A favor:** el video se publica sin intervención.
*   **En contra:** los nombres de Piero y OneDrive dejarían de coincidir, y `cleanup` podría borrar un video ajeno.
*   **Motivo de descarte:** descartado por el autor. Con el contador que ya no baja, un choque será raro.

### D. Comprobar el comprimido con `ffprobe` en vez de renombrarlo

*   **A favor:** no necesita un comando intermedio.
*   **En contra:** HandBrake interrumpido con SIGINT deja un video cortado que se abre sin errores.
*   **Motivo de descarte:** la comprobación no distingue un video completo de uno cortado.

### E. Subir el procesado sin comprimir tras un apagón

*   **A favor:** evita repetir la compresión.
*   **En contra:** ocupa más en Piero y tarda más en subir.
*   **Motivo de descarte:** descartado por el autor. Es un caso raro y prefiere el resultado habitual.

### F. Grabar en una sesión propia, como HandBrake

*   **A favor:** un reinicio del servicio no cortaría el directo.
*   **En contra:** detener el servicio ya no detendría la grabación, y podría quedar una sin control. No cubre un apagón.
*   **Motivo de descarte:** descartado por el autor. No reemplaza la recuperación, que haría falta igual tras un apagón.

### G. Unir las partes automáticamente

*   **A favor:** quedaría un solo video.
*   **En contra:** juntaría directos que el streamer separó a propósito. También añade una espera, porque no se sabe si llegará otra parte.
*   **Motivo de descarte:** descartado por el autor. Los cortes pueden ser intencionales, y entonces deben quedar separados.

### H. Solo avisar, sin recuperar

*   **A favor:** es el cambio más pequeño.
*   **En contra:** deja el trabajo manual y el riesgo de duplicar subidas.
*   **Motivo de descarte:** descartado por el autor como solución única. Es lo que ocurre con la opción desactivada.

## Riesgos y mitigaciones

| Riesgo | Mitigación |
|---|---|
| Un título externo llega a un comando de shell o a un borrado remoto. | Las rutas van siempre como argumentos o con `shlex.quote`, y `cleanup` valida el nombre como hoy. No se agregan credenciales ni permisos. |
| La cola se daña y se pierde trabajo pendiente. | Escritura en un solo paso, aviso y archivo dañado conservado. Los videos siguen en disco. |
| Una caída entre el aviso público y el cierre de la entrada repite el aviso. | Se acepta. Es preferible a perderlo. |
| No se pudo crear la entrada, y `cleanup` no puede revocar esa publicación. | Se acepta. Perder la grabación sería peor. El error queda en el log. |
| La comparación de fecha marca como conflicto una subida correcta. | Se prueba contra Piero antes de desplegar la fase 1. |
| OneDrive sincroniza los `.tmp`. | Se prueba en la fase 2. Si ocurre, la fase se detiene y se consulta al autor. |

## Despliegue

- **Activación:** `RECORDING_RECOVERY_ENABLED` empieza en `false`. Las demás correcciones y los avisos quedan activos al reiniciar. El autor aprobó esa excepción a la regla de que todo cambio nuevo empiece desactivado.
- **Cambio de versión, en ambos sentidos:** reiniciar sin grabaciones, compresiones, copias ni subidas en curso, con `logs/piero-pending-uploads.json` en `{}` y con un JSON válido en `logs/piero-upload-manifest.json`. Entre la actualización y el reinicio no se debe usar `vk-vod-manual.py`, porque el bloqueo cambia de archivo.

## Verificado y por verificar

Verificado:

- `ffmpeg` repara un video MPEG-TS de prueba cortado y conserva lo grabado. `logs/kala-stream-downloader.log` muestra ese formato en las grabaciones reales de Twitch.
- HandBrake interrumpido no devuelve cero: `-15` con SIGTERM y `1` con SIGINT. Con SIGINT deja un video cortado que se abre sin errores.
- `rsync --ignore-existing` junto con `--partial-dir` termina sin error y no reemplaza el archivo, en una copia local.
- El renombrado ocurre aunque muera el proceso que lanzó el comando intermedio, y no ocurre si se cierra el programa que escribe el temporal.
- `stat -c '%s %Y'` funciona en Piero, y su disco usa un sistema de archivos ext, que guarda los segundos.
- Sin configuración de idioma, `ps` no muestra bien una ruta con acentos. Con `LC_ALL=en_US.UTF-8` y `-ww` la muestra completa.

Por verificar durante la implementación:

- Que `rsync` se comporte igual contra Piero y que la fecha remota coincida con la local, en segundos enteros.
- Que OneDrive no sincronice archivos `.tmp` y sí suba el archivo después de renombrarlo.
- El formato de las grabaciones reales de VK.

--------------------------------------------------------------------------------

## Plan de implementación detallado

El trabajo va en cuatro fases, en orden. Cada una deja la suite completa en verde y puede desplegarse sin la siguiente, con las condiciones de "Despliegue". Cada fase incluye sus tests, plantillas y documentación. No se agregan dependencias.

### Fase 1. Archivos de estado y subida sin reemplazos (D2, D6)

#### `kala-stream-download.py` (modificar)

*   **`locked_json_file(path, backup=False)`**: bloquea `<path>.lock` y entrega un objeto con `data` (dict) y `save()`. Reemplaza a `_read_locked` y `_write_locked`, que se eliminan. `save()` escribe `<path>.tmp`, hace `fsync` y ejecuta `os.replace`. Con `backup=True`, copia antes la versión actual a `<path>.bak`; solo lo usa el contador.
*   **Lectura**: un archivo inexistente equivale a `{}`, y leer no lo crea. Uno vacío, con JSON inválido o que no sea un objeto está dañado y lanza `StateFileDamaged`.
*   **Reparación**: renombra el archivo a `<path>.damaged-<YYYYMMDD-HHMMSS>`, lo registra con `logging.error` y llama a `on_damaged`, que `TwitchRecorder` conecta con la plantilla `state_file_damaged`.
    *   `PieroUploadManifest` repara siempre: restaura el `.bak` y, si tampoco sirve, empieza en `{}`.
    *   `PieroPendingUploadQueue` recibe `repair=True`. Los scripts manuales usan `repair=False`, y entonces propaga el error sin tocar el archivo. Al reparar, empieza en `{}` y deja `was_damaged=True` durante ese proceso.
*   **`PieroUploadManifest.register_part(key, numero)`** (nuevo): guarda el máximo entre el valor actual y `numero`.
*   **`build_piero_display_name`**: pide números hasta que el nombre esté libre, según "Reserva del número". Recibe `present_date` para ubicar la carpeta de OneDrive y omite las salidas desactivadas. Recorta el título, nunca el número, para que la ruta completa quepa en el límite de `ensure_simple_path_length` incluso con los sufijos temporales de la fase 2.
*   **`_rsync_to_piero_with_retry`**: agrega `--ignore-existing`. Tras un `rsync` correcto ejecuta por SSH `stat -c '%s %Y' <destino>` y lo compara con el tamaño y la fecha del archivo local, en segundos enteros. Si difieren, lanza `PublishNameConflict`, que no se reintenta. Un fallo de SSH en esa comprobación cuenta como intento fallido.
*   **`run_piero_upload`**: ante `PublishNameConflict`, envía `publish_name_conflict`, no genera portada y retira la entrada de la cola.

#### `vk-vod-manual.py` (modificar)

*   **`remove_pending_and_manifest_entries`**: se elimina junto con su llamada, porque hoy solo reduce el contador. La fase 2 agrega el retiro de la cola.
*   **`register_in_manifest`**: usa `register_part`.
*   **`main`**: convierte `StateFileDamaged` en un error con instrucciones, igual que `ManualToolError`.
*   **`remote_path_exists`**: distingue "no existe" (código 1) de un fallo de SSH (cualquier otro), que detiene el comando.
*   **`cmd_fetch`**: antes de descargar, falla si el nombre existe en OneDrive o Piero y no se indicó `--force`.
*   **`upload_to_piero`**: sin `--force`, agrega `--ignore-existing` y hace la misma comparación. Si difieren, falla.

### Fase 2. Archivos completos y `cleanup` seguro (D3, D11 y OneDrive)

#### `kala-stream-download.py` (modificar)

*   **Cola**: `PieroPendingUploadQueue` agrega `exists(id)`, `update(id, **campos)` y `remove_by_name(nombre)`. Este último compara `display_name` sin `.mp4` en ambos lados, porque la cola lo guarda con extensión y `cleanup` lo recibe sin ella.
*   **`find_processes(texto)`** (nuevo): busca en `ps -axww -o pid,command` con `LC_ALL=en_US.UTF-8`. Sin ese valor, `ps` no muestra bien los acentos cuando el servicio corre sin configuración de idioma. Lo usan el downloader y `vk-vod-manual.py`.
*   **`compress_processed_file`**: HandBrake escribe en `<stem>.compressing.mp4`, en la misma carpeta que el definitivo. El comando pasa a ser `/bin/sh -c <script>` con las rutas como argumentos, nunca insertadas en el texto. El script ejecuta HandBrake y sale con su código si falla. Si el definitivo ya existe, sale con 73. Si no, ejecuta `sync` y renombra. Antes de lanzarlo, anota en la entrada la ruta definitiva (`compressed_path`). El log conserva su nombre actual, `<stem>.handbrake.log`.
*   **`watch_compression_process`**: recibe el `id`. Ante un código distinto de cero, espera 60 segundos con `time.sleep` y consulta el permiso. Si sigue vigente, borra el temporal, envía `compression_error` y usa el procesado como respaldo. Si no, borra el temporal y termina. El código 73 hace lo mismo sin esperar. Una excepción en este hilo se registra y envía `background_processing_error`.
*   **`archive_processed_file`**: en modo `copy`, copia a `<nombre>.mp4.tmp`, hace `fsync` y renombra. Con nombre limpio y el destino ocupado:
    *   Si tamaño y fecha coinciden con el procesado, es la misma copia y está terminada.
    *   Si no, borra el temporal, envía `publish_name_conflict` y termina sin error.
    *   Sin nombre limpio, elige otro nombre con `make_safe_unique_file`, como hoy.
    *   Si la copia falla, borra el temporal y propaga el error.
*   **Permiso en la subida**: `run_piero_upload` pasa el `id` a `_upload_to_piero` y `_rsync_to_piero_with_retry`. Se consulta antes de cada `rsync`, tras el último intento fallido y antes del aviso público. Sin permiso se lanza `PublishRevoked`, que `run_piero_upload` anota en el log sin avisar.
*   **`recover_pending_piero_uploads`**: usa `compressed_path`, no un nombre supuesto. Busca primero un HandBrake con el temporal y lo espera en un hilo, consultando cada 15 segundos. Después busca el definitivo. Si no hay ninguno de los dos, borra el temporal y vuelve a comprimir.

#### `vk-vod-manual.py` (modificar)

*   **`compress_if_needed`** y **`copy_to_onedrive`**: reciben `force`, usan los mismos nombres temporales y renombran al terminar bien. Con `--force`, reemplazan el definitivo. Sin él, fallan si se ocupó mientras tanto.
*   **`load_runtime_config`**: agrega `piero_pending_queue_path`, desde `PIERO_PENDING_QUEUE_PATH`.
*   **`cmd_cleanup`**: sigue los cuatro pasos de "Limpieza" e incluye ambos temporales entre los archivos por borrar. Envía `SIGTERM` a todos los procesos y espera hasta 15 segundos en total; si alguno no termina, se detiene sin borrar archivos. Retira las entradas aunque no haya archivos. Con la cola dañada, se detiene antes del paso 1.

#### `upload-lives.sh` (modificar)

*   Excluye `*.compressing.mp4`, porque sube todos los `.mp4` de la carpeta que coincidan con el prefijo.

### Fase 3. Cola ampliada

#### `kala-stream-download.py` (modificar)

*   **Contrato de `PieroPendingUploadQueue`**, que conserva nombre y archivo:

```text
outputs  = {"compression": {"state", "path"}, "onedrive": {"state", "path"}, "piero": {"state", "path"}}
failures = {"ffmpeg": {"count", "last_at"}, "onedrive": {"count", "last_at"}}

add(**campos) -> id
update(id, **campos) -> bool                      # False si la entrada ya no existe
set_output(id, salida, state=None, path=None) -> bool
                                                  # cambia solo esa salida, bajo el bloqueo;
                                                  # True si con eso se retiró la entrada
add_failure(id, tipo) -> int                      # suma como máximo uno por hora; devuelve el total
exists(id) -> bool
remove(id)
remove_by_name(nombre) -> int
all() -> dict
```

*   **Reglas de la cola**:
    *   `update` y `set_output` retiran la entrada si la etapa es `processed` y ninguna salida queda `pending`. Así también se cierra cuando todas están desactivadas.
    *   Sin `id`, `exists` y `update` devuelven `True`, `set_output` devuelve `False`, y ninguna escribe.
    *   Un error de escritura lanza una excepción. No devuelve `False`.
*   **`handle_live_stream`**: la decisión de si es una continuación pasa a tomarse antes de grabar, con los mismos datos y el mismo resultado. Crea la entrada `recording` antes de `streamlink`; `started_at` es la hora local de detección, no la del directo. Al terminar, reserva el número y pasa a `recorded`. Si no se generó archivo, también por una excepción, la retira.
*   **`_process_recording`**: conserva el nombre de la grabación si ya es el esperado; hoy le agrega un número. Si debe renombrarla, anota antes la ruta nueva. Anota `processed_file` antes de `ffmpeg` y pasa a `processed` al terminar, con las salidas desactivadas en `skipped`. Si `ffmpeg` falla, espera 60 segundos, envía `ffmpeg_error` y retira la entrada.
*   **`compress_processed_file`**: con `id`, crea siempre el hilo que vigila HandBrake; hoy depende de que haya avisos activos o subida. Una compresión omitida por tamaño queda `skipped`, y una fallida, `failed`. `compressed_path` pasa a `outputs.compression.path`.
*   **`archive_processed_file`**: anota la ruta antes de copiar y consulta el permiso antes de renombrar. Si la copia falla, llama a `add_failure`, sin esperar 60 segundos porque no es un proceso externo. La salida sigue `pending` hasta el tercer fallo; entonces pasa a `failed` y envía `recovery_failed`. Un conflicto de nombre pasa directamente a `failed`.
*   **`run_piero_upload`**: reemplaza el retiro de la entrada por `set_output(id, "piero", "done")`. Un conflicto pasa a `failed`. Un error de conexión la deja `pending`.
*   **`notify_template_sync(...) -> bool`** (nuevo): devuelve `True` si Telegram aceptó el mensaje o si ese aviso está desactivado. Para eso, `TelegramNotifier.send_sync` devuelve si lo entregó. Lo usan los avisos que preceden a un retiro: primero se envía y, solo si devuelve `True`, se retira la entrada.
*   **`recover_pending_work`** reemplaza a `recover_pending_piero_uploads`. `main` la ejecuta antes de iniciar el hilo de VK:
    *   Lee la cola una sola vez, al principio, para no confundir una grabación recién iniciada con una cortada.
    *   Un error en una entrada se registra, se avisa y no afecta a las demás. Un error general tampoco impide empezar a grabar.
    *   `recording` y `recorded`: si la grabación tiene contenido, envía `recording_interrupted`; si no, solo lo anota en el log. Después retira la entrada. La fase 4 agrega el procesamiento.
    *   Las entradas sin `stage` envían `recovery_failed` y se conservan sin tocar.
    *   Las entradas de una plataforma desactivada se conservan sin tocar.
    *   Una salida `pending` que ya no está activa en la configuración pasa a `skipped`.
    *   Si falta el procesado, usa el comprimido definitivo para Piero, y OneDrive pasa a `failed` si seguía `pending`. Si no queda ningún archivo, retira la entrada. En ambos casos envía `recovery_failed`.
    *   Guarda en memoria los `id` recuperados. Quien reciba `True` de `set_output` para uno de ellos envía `recovery_done`, salvo que alguna salida terminara en `failed`.
*   **Error al actualizar la cola**: detiene esa etapa. El aviso depende del hilo: `stream_processing_error` en `handle_live_stream`, `background_processing_error` en el procesamiento y la compresión, y `piero_upload_error` en la subida.
*   **`handle_old_recordings_policy`**: aplica el mismo criterio que `cleanup-recorded.py`. Si la cola se encontró dañada en este arranque, no borra nada.

#### `vk-vod-manual.py` (modificar)

*   **`cmd_fetch`**: falla si el nombre figura en la cola, también con `--force`, o si la cola está dañada.

#### `cleanup-recorded.py` (modificar)

*   Lee `PIERO_PENDING_QUEUE_PATH`, con el mismo valor por defecto que el downloader y resuelto desde la carpeta del script. No modifica la cola.
*   No borra `recorded_file` en las etapas `recording` y `recorded`, ni `processed_file` y las rutas de salida en ninguna etapa. `--dry-run` los muestra como omitidos.
*   Si la cola existe pero no se puede leer, termina con código 1 sin borrar nada.

### Fase 4. Recuperación de grabaciones (D21)

#### `kala-stream-download.py` (modificar)

*   **Configuración**: `RECORDING_RECOVERY_ENABLED`, por defecto `false`.
*   **`recover_pending_work`**, con la opción activa:
    *   Si la grabación falta o está vacía, envía `recovery_failed` y retira la entrada.
    *   Reserva los números en orden de `started_at` y los guarda antes de lanzar hilos. Si la entrada ya tiene `display_name`, lo reutiliza.
    *   Borra el procesado parcial anotado antes de repetir `ffmpeg`. No renombra la grabación.
    *   Actualiza `_last_recorded_session` con el título publicado, `source_title`, `numbering_date`, los nombres de las partes, la hora de fin y la marca `recovered`. La hora de fin es la fecha de modificación de la grabación, en UTC. Si hay varias, queda la más reciente de cada plataforma.
    *   Omite `start_post_stream_tasks`.
*   **`handle_live_stream`**: aplica la regla "Título de VK" solo si la última sesión tiene la marca `recovered`.
*   **Fallo de `ffmpeg`**: con la opción activa, tras la espera de 60 segundos llama a `add_failure` y conserva la entrada, también en una grabación normal. Al tercero envía `recovery_failed` y la retira. Con la opción desactivada sigue la regla de la fase 3.

### Plantillas

Se crean en `telegram_templates/`, con el mismo texto por defecto en el código. Basta la versión genérica, porque todas incluyen `{platform}`. En VK usan `_multipart_alert_notifier`, que solo existe en `VkRecorder`, así que el código compartido lo obtiene con `getattr`. `ffmpeg_error` usará el mismo canal en VK cuando la entrada se retire, para que esa pérdida no quede en silencio. Todas salvo `recovery_done` dependen de `TELEGRAM_NOTIFY_ERRORS`.

| Plantilla | Fase | Variables | Texto |
|---|---|---|---|
| `publish_name_conflict` | 1 | `platform`, `destination`, `artifact_path`, `target_path` | "No se publicó un video de {platform}: en {destination} ya existe otro con ese nombre. Nuevo: {artifact_path}. Existente: {target_path}. No uses cleanup con ese nombre: borraría el existente." |
| `state_file_damaged` | 1 | `platform`, `state_file`, `damaged_file`, `result` | "Se dañó {state_file}. Copia conservada: {damaged_file}. Resultado: {result}." |
| `recording_interrupted` | 3 | `platform`, `stream_title`, `recorded_file` | "Quedó una grabación de {platform} cortada y sin procesar: {stream_title}. Archivo: {recorded_file}." |
| `recovery_done` | 3 | `platform`, `file_name` | "Se completó el trabajo pendiente de {platform}: {file_name}." |
| `recovery_failed` | 3 | `platform`, `stream_title`, `path`, `details` | "No se pudo recuperar un video de {platform}: {stream_title}. Archivo: {path}. Detalle: {details}." |

### Documentación

| Archivo (modificar) | Fase y cambio |
|---|---|
| `AGENTS.md` | 1: escritura de los JSON compartidos, excepción a la regla opt-in y cómo subir a mano con otro nombre. 2: D11 resuelto y advertencia sobre reinicios. 3: cola ampliada. Cada fase: recuento de tests. |
| `README.md` | 1: `fetch`. 2: `cleanup`. 3: `PIERO_PENDING_QUEUE_PATH`. 4: `RECORDING_RECOVERY_ENABLED`. |
| `.env_example` | 4: `RECORDING_RECOVERY_ENABLED=false`. |
| `telegram_templates/README.md` | 1 y 3: plantillas y variables nuevas. |
| `docs/vk-multiplatform-recording-plan.md` | 2: enlace a este diseño donde describe `cleanup`. 3: lo mismo donde describe la cola. |
| `2026-12-25_DRIFT_REPORT.md` | Cada fase: marcar sus hallazgos como resueltos. |

### Tests

Se modifican `test_vk_support.py` y `test_vk_vod_manual.py`. Todo con `unittest.mock` y directorios temporales. `build_test_config` y `build_cfg` deben apuntar la cola y el contador a la carpeta temporal, para no escribir en `logs/`. Los tests que pasan por una espera deben simular `time.sleep`, y los de `fetch`, `run_ssh`, para no contactar a Piero.

| Fase | Casos nuevos | Clases que cambian |
|---|---|---|
| 1 | Contador y cola dañados o vacíos; contador con y sin `.bak`; escritura interrumpida; nombre ocupado; mismo video ya subido; contador atrasado con el nombre ocupado en cada carpeta; título largo que conserva el número; `fetch` con nombre ocupado y con `--force`; SSH caído no equivale a "no existe" | `CrossProcessLockingTests`, `PieroUploadTests`, `PieroUploadRetryTests`, `PieroUploadIntegrationTests`, `TelegramAudienceRoutingTests`, `CmdFetchTests`, `CmdCleanupTests`, `ManifestRegistrationTests`; se elimina `RemovePendingAndManifestEntriesTests` |
| 2 | Compresión con éxito, fallo tras la espera, permiso retirado durante la espera y destino ocupado; `cleanup` con el nombre sin `.mp4`, durante la compresión, la subida, el último reintento y la confirmación; rutas con comillas, espacios y acentos; copia interrumpida antes y después de renombrar; HandBrake en marcha al recuperar, con nombre limpio y sin él. El script se prueba con un comando inofensivo en lugar de HandBrake | `CompressionOnReadyTests`, `CleanArtifactNamesTests`, `PieroUploadIntegrationTests`, `PieroRecoveryTests`, `CompressIfNeededTests`, `FindRelatedProcessesTests`, `CmdCleanupTests` |
| 3 | Cada fila de `processed`; salidas todas desactivadas o desactivadas entre arranques; entrada sin `stage`; una entrada con error no detiene a las demás ni la grabación; error al actualizar la cola en cada hilo; tres copias fallidas en menos de una hora; dos arranques seguidos; `cleanup` durante `ffmpeg` y la copia; cola ilegible en ambos scripts; cola que no se puede escribir; cola dañada con borrado al arrancar; aviso sin internet; `fetch` con un nombre en la cola | `PieroPendingUploadQueueTests`, `PieroRecoveryTests` (cambia el caso de Piero desactivado), `PieroUploadIntegrationTests`, `ProcessingResilienceTests`, `CleanupVkTests`, `MainWiringTests` |
| 4 | Caída al grabar y al reparar; orden (1) y (2) con dos cortes del mismo directo; cruce de medianoche; VK detecta antes que Twitch; opción desactivada; cinco arranques sin internet; tercer fallo confirmado; partes siempre separadas | `PartContinuationAndTitleBorrowingTests`, `ProcessingResilienceTests` |

### Verificación

```bash
.venv/bin/python -m py_compile kala-stream-download.py cleanup-recorded.py vk-vod-manual.py test_vk_support.py test_vk_vod_manual.py
.venv/bin/python -m unittest test_vk_support test_vk_vod_manual
```

Pruebas manuales, con archivos sintéticos, antes de desplegar cada fase:

1.  Fase 1: subir dos veces a una carpeta de prueba en Piero, con el mismo archivo y con otro del mismo nombre, y comparar la fecha remota con la local.
2.  Fase 2: confirmar que OneDrive no sincroniza un archivo `.tmp` y que sí sube el archivo después de renombrarlo. Si no es así, detener la fase y volver al autor.
3.  Fase 4: comprobar con `ffprobe` el formato de una grabación real de VK antes de activar la opción.

Después de desplegar cada fase, esperar a que termine y se procese el siguiente directo. Entonces confirmar en `logs/piero-upload.log` que la subida terminó y que la cola quedó en `{}`.

--------------------------------------------------------------------------------

*Drafted with EGM*
