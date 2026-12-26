# Kala Stream Downloader

![Python](https://img.shields.io/badge/Python-3.10%2B-blue)
![License](https://img.shields.io/badge/License-MIT-green)
![Status](https://img.shields.io/badge/Status-Stable-success)

Script en Python para monitorear Twitch y, opcionalmente, VK Video Live, grabar los directos con `streamlink` y procesar los archivos finales con `ffmpeg`.

## Qué hace

- Detecta cuando un canal entra en vivo.
- Puede monitorear y grabar Twitch y VK simultáneamente, aunque los canales tengan nombres diferentes.
- Graba el stream en `recorded/<canal>/`.
- Repara/copia el archivo final con `ffmpeg` hacia `processed/<canal>/` en background.
- Puede descargar el chat del VOD con `tcd` cuando Twitch lo publica.
- Puede descargar el VOD completo al terminar el stream.
- Puede comprimir el archivo procesado con `HandBrakeCLI` usando un preset JSON.
- Opcionalmente copia o mueve el archivo procesado a una segunda carpeta.
- Puede limpiar automáticamente archivos antiguos de `recorded/` y `processed/` con un timer de producción.
- Puede enviar notificaciones a Telegram, incluyendo topics de supergrupos.
- Las tareas de procesamiento, chat/VOD, archivado y compresión corren en background para no bloquear el monitoreo.
- Evita sobrescribir archivos existentes generando nombres únicos como `archivo (1).mp4`.

## Requisitos

- Python 3.10 o superior
- `streamlink`
- `ffmpeg`
- `HandBrakeCLI` opcional, solo si vas a usar `TWITCH_COMPRESS_PROCESSED_ENABLED=true`
- `tcd` opcional, solo si vas a usar `TWITCH_CHAT_DOWNLOAD=true`
- Bot de Telegram opcional, solo si vas a usar `TELEGRAM_NOTIFICATIONS_ENABLED=true`

## Instalación

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

También necesitas tener `streamlink` y `ffmpeg` disponibles en tu `PATH`.

Una vez activado `.venv`, usa `python` y `pip` del entorno virtual para evitar diferencias entre versiones instaladas en el sistema.

En macOS, por ejemplo, puedes instalar las dependencias externas con Homebrew:

```bash
brew install streamlink ffmpeg
```

Si vas a comprimir videos, instala también `HandBrakeCLI`. Si vas a descargar chats, instala `tcd` y déjalo disponible en tu `PATH`.

## Credenciales de Twitch

El script usa la API de Twitch para saber si el canal está en vivo, obtener el ID del canal y buscar el VOD publicado al terminar el directo.

Para completar `TWITCH_CLIENT_ID` y `TWITCH_CLIENT_SECRET`:

1. Entra a <https://dev.twitch.tv/console/apps>.
2. Crea una aplicación.
3. Copia el Client ID.
4. Genera y copia el Client Secret.

`TWITCH_OAUTH_PRIVATE` es opcional. Sirve para pasar un token privado a `streamlink` cuando necesitas que la descarga use una sesión autenticada, por ejemplo para contenido con restricciones de acceso.

## Configuración

Crea un archivo `.env` en la raíz del proyecto. Un ejemplo mínimo:

```env
TWITCH_USERNAME=tu_canal

TWITCH_CLIENT_ID=tu_client_id
TWITCH_CLIENT_SECRET=tu_client_secret
TWITCH_OAUTH_PRIVATE=

TWITCH_QUALITY=best
TWITCH_ROOT_PATH=/ruta/a/tus/grabaciones
TWITCH_REFRESH=5
TWITCH_TIMEZONE=America/Santiago

TWITCH_CHAT_DOWNLOAD=false
TWITCH_DOWNLOAD_VOD=false

TWITCH_COMPRESS_PROCESSED_ENABLED=false
TWITCH_COMPRESS_PROCESSED_PATH=
TWITCH_COMPRESS_PROCESSED_PRESET_FILE=
TWITCH_COMPRESS_PROCESSED_PRESET_NAME=Fast 1080p60
TWITCH_COMPRESS_PROCESSED_SUFFIX=_compressed
TWITCH_COMPRESS_MIN_SIZE_GB=0

TWITCH_ARCHIVE_PROCESSED_ENABLED=false
TWITCH_ARCHIVE_PROCESSED_PATH=
TWITCH_ARCHIVE_PROCESSED_MODE=copy
TWITCH_ARCHIVE_GROUP_BY_DATE=false
TWITCH_CLEAN_ARTIFACT_NAMES=false
TWITCH_ARCHIVE_PUBLIC_URL=
TWITCH_MAKE_STREAM_FOLDER=false
TWITCH_SHORT_FOLDER=false
TWITCH_STREAMLINK_DEBUG=false

TWITCH_HLS_SEGMENTS_LIVE=3
TWITCH_HLS_SEGMENTS_VOD=10
TWITCH_DELETE_RECORDED_MODE=1
TWITCH_REQUEST_TIMEOUT=15

VK_ENABLED=false
VK_STREAM_URL=https://live.vkvideo.ru/redbreake
VK_CHANNEL_NAME=redbreake
VK_QUALITY=best
VK_REFRESH=5
VK_REQUEST_TIMEOUT=10
VK_HLS_SEGMENTS_LIVE=3
VK_START_RETRY_DELAY=2
VK_START_RETRY_MAX=5
VK_OPEN_RETRY_ATTEMPTS=5
VK_NOTIFICATIONS_ENABLED=false

PIERO_UPLOAD_ENABLED=false
PIERO_SSH_ALIAS=piero
PIERO_REMOTE_BASE_PATH=/archive/drive
PIERO_POSTER_SCRIPT_PATH=/home/piero/tools/generate-vod-posters.py
PIERO_UPLOAD_LOG_PATH=logs/piero-upload.log
PIERO_MANIFEST_PATH=logs/piero-upload-manifest.json
PIERO_PENDING_QUEUE_PATH=logs/piero-pending-uploads.json
PIERO_PUBLIC_BASE_URL=https://drive.kala-vods.com
PIERO_PART_CONTINUATION_MINUTES=10
PIERO_UPLOAD_RETRY_MAX=3
PIERO_UPLOAD_RETRY_DELAY_SECONDS=15

CLEANUP_STREAM_FILES_MIN_AGE_HOURS=24
CLEANUP_STREAM_FILES_TARGETS=recorded,processed

TELEGRAM_NOTIFICATIONS_ENABLED=false
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
TELEGRAM_MESSAGE_THREAD_ID=
TELEGRAM_TECH_MESSAGE_THREAD_ID=
TELEGRAM_NOTIFY_STARTUP=true
TELEGRAM_NOTIFY_LIVE=true
TELEGRAM_NOTIFY_RECORDING_STARTED=true
TELEGRAM_NOTIFY_RECORDING_DONE=true
TELEGRAM_NOTIFY_PROCESSED=true
TELEGRAM_NOTIFY_POST_TASKS=true
TELEGRAM_NOTIFY_ARCHIVE=true
TELEGRAM_NOTIFY_ERRORS=true
TELEGRAM_NOTIFY_PIERO_UPLOAD=true
TELEGRAM_NOTIFY_VK_MULTIPART=true
TELEGRAM_TEMPLATES_PATH=telegram_templates

FFMPEG_BINARY=ffmpeg
HANDBRAKE_BINARY=HandBrakeCLI
STREAMLINK_BINARY=streamlink
TCD_BINARY=tcd

LOG_LEVEL=INFO
```

Si quieres, puedes partir desde [.env_example](.env_example).

## Uso

Con el `.env` listo:

```bash
.venv/bin/python kala-stream-download.py
```

También puedes pasar opciones por CLI, por ejemplo:

```bash
.venv/bin/python kala-stream-download.py --username tu_canal --root-path /tmp/twitch-recordings
```

Puedes ver todas las opciones disponibles con:

```bash
.venv/bin/python kala-stream-download.py --help
```

Las opciones booleanas también se pueden desactivar por CLI usando `--no-*`, por ejemplo:

```bash
.venv/bin/python kala-stream-download.py --no-telegram-notify-live --no-download-vod
```

## Estructura de salida

```text
<root>/
├── recorded/
│   ├── <canal-twitch>/
│   │   └── archivos temporales y VODs descargados
│   └── vk/
│       └── <canal-vk>/
└── processed/
    ├── <canal-twitch>/
    │   └── videos finales y chats descargados
    └── vk/
        └── <canal-vk>/
```

Si `TWITCH_MAKE_STREAM_FOLDER=true`, cada stream se guarda dentro de su propia carpeta en `processed/<canal>/`.

Si además `TWITCH_SHORT_FOLDER=true`, esa carpeta usa solo la fecha como nombre:

```text
processed/<canal>/YYYYMMDD/
```

Si `TWITCH_SHORT_FOLDER=false`, la carpeta incluye fecha, título, juego y canal.

El archivo final procesado se genera con este formato:

```text
YYYYMMDD_<titulo_stream>_HHhMMmSSs.mp4
```

La grabación base dentro de `recorded/<canal>/` usa este formato:

```text
YYYYMMDD_HHhMMmSSs_<titulo_stream>_<juego>_<canal>.mp4
```

## Variables importantes

`TWITCH_USERNAME`

Canal que el script va a monitorear.

`TWITCH_ROOT_PATH`

Ruta base donde se crearán las carpetas `recorded/` y `processed/`.

Si no se define, usa `twitch_recordings/` dentro del directorio desde donde ejecutes el script.

`TWITCH_QUALITY`

Calidad que se pasa a `streamlink`, por ejemplo `best`, `1080p60`, `720p`, etc.

`TWITCH_REFRESH`

Cada cuántos segundos consulta si el canal está en vivo.

`TWITCH_TIMEZONE`

Zona horaria usada para nombres de archivos, carpetas y descarga de chat.

`TWITCH_OAUTH_PRIVATE`

Token privado opcional para que `streamlink` use una sesión autenticada al grabar streams o descargar VODs.

`TWITCH_CHAT_DOWNLOAD`

Si está en `true`, descarga el chat del VOD con `tcd`.

La descarga del chat depende de que Twitch ya haya generado el VOD. Al terminar el directo, el script reintenta durante un rato hasta obtener el `vod_id`.
Esos reintentos corren en background para que el script pueda volver a monitorear sin esperar las tareas posteriores.

El chat se descarga en formatos `irc`, `ssa` y `json`.

Para evitar confundir VODs cuando hay reconexiones rápidas, el script busca un VOD compatible con la ventana de tiempo del stream recién grabado.

`TWITCH_DOWNLOAD_VOD`

Si está en `true`, además intenta descargar el VOD completo cuando termina el directo.

`TWITCH_COMPRESS_PROCESSED_ENABLED`

Si está en `true`, lanza una compresión en background con `HandBrakeCLI` al terminar el procesamiento con `ffmpeg`.

`TWITCH_COMPRESS_PROCESSED_PATH`

Carpeta donde debe quedar el archivo comprimido.

`TWITCH_COMPRESS_PROCESSED_PRESET_FILE`

Ruta al archivo JSON del preset de HandBrake.

`TWITCH_COMPRESS_PROCESSED_PRESET_NAME`

Nombre del preset dentro del archivo JSON.

`TWITCH_COMPRESS_PROCESSED_SUFFIX`

Sufijo que se agrega al nombre del archivo comprimido. Por defecto: `_compressed`.

`TWITCH_COMPRESS_MIN_SIZE_GB`

Si es mayor a `0`, omite la compresión cuando el archivo procesado pesa menos que este umbral (en GB). Por defecto `0` (siempre comprime, comportamiento anterior). Aplica igual a grabaciones Twitch y VK. El archivo procesado ya sale con `faststart` aplicado (ver `run_ffmpeg_fix()`), así que aunque se omita la compresión, sigue siendo válido para publicar directamente.

`TWITCH_ARCHIVE_PROCESSED_ENABLED`

Si está en `true`, copia o mueve el archivo final procesado a una segunda carpeta.

`TWITCH_ARCHIVE_PROCESSED_PATH`

Ruta destino adicional para el archivo procesado. Puede estar fuera de `processed/`, por ejemplo en otra carpeta local, un disco externo o una carpeta sincronizada con OneDrive.

`TWITCH_ARCHIVE_PROCESSED_MODE`

Modo de traslado del archivo procesado:

- `copy`: recomendado, deja el archivo original en `processed/`
- `move`: mueve el archivo fuera de `processed/`

`TWITCH_ARCHIVE_GROUP_BY_DATE`

Si está en `true`, organiza el destino de archivado en subcarpetas `AÑO/MM - MES` según la fecha del directo (por ejemplo `2026/09 - SEPTIEMBRE/`), igual que el criterio que usa `upload-lives.sh` para el NAS de Piero. Si está en `false` (por defecto), el archivo cae directo en `TWITCH_ARCHIVE_PROCESSED_PATH` sin subcarpetas, que es el comportamiento anterior. Aplica tanto a grabaciones Twitch como VK; ambas comparten el mismo mes si coinciden en fecha.

`TWITCH_CLEAN_ARTIFACT_NAMES`

Si está en `true`, calcula **un solo nombre limpio** por directo (`fecha_título[_vk][ (N)].mp4`, siempre numerado, incluida la primera parte) y lo usa igual para el comprimido (en `TWITCH_COMPRESS_PROCESSED_PATH`), el archivado en OneDrive y la subida a Piero — así el archivo que agarras a mano para subir a Telegram ya sale con el nombre limpio, sin renombrar nada. El nombre se calcula una sola vez por directo (no uno distinto por destino), así que el número de parte nunca se desincroniza entre destinos. Por defecto `false`: cada destino conserva su nombre interno de siempre (con timestamp, sufijo `_compressed`, etc.), que es el comportamiento anterior.

`TWITCH_ARCHIVE_PUBLIC_URL`

URL pública opcional para usar en los templates de archivado, por ejemplo `{archive_public_url}` en `archive_copied.txt` o `archive_moved.txt`.

`TWITCH_MAKE_STREAM_FOLDER`

Si está en `true`, crea una carpeta por stream dentro de `processed/<canal>/`.

`TWITCH_SHORT_FOLDER`

Si está en `true`, la carpeta por stream usa solo la fecha `YYYYMMDD`. Solo tiene efecto cuando `TWITCH_MAKE_STREAM_FOLDER=true`.

`TWITCH_STREAMLINK_DEBUG`

Si está en `true`, ejecuta `streamlink` con logs detallados (`--loglevel trace`).

`TWITCH_HLS_SEGMENTS_LIVE`

Cantidad de segmentos HLS paralelos que usa `streamlink` al grabar un directo. Debe estar entre `1` y `10`.

`TWITCH_HLS_SEGMENTS_VOD`

Cantidad de segmentos HLS paralelos que usa `streamlink` al descargar un VOD. Debe estar entre `1` y `10`.

`TWITCH_DELETE_RECORDED_MODE`

Controla qué pasa con archivos previos dentro de `recorded/<canal>/` al iniciar:

- `0`: pregunta antes de borrar
- `1`: no borra nada
- `2`: borra automáticamente

Para producción, es preferible usar [cleanup-recorded.py](cleanup-recorded.py) con un timer externo en vez de borrar al iniciar el servicio principal.

```bash
.venv/bin/python cleanup-recorded.py --dry-run
.venv/bin/python cleanup-recorded.py
```

Por defecto borra archivos de `recorded/<canal>/` y `processed/<canal>/` con más de 24 horas de antigüedad, para evitar eliminar una grabación o procesamiento activo. También elimina subcarpetas vacías dentro de esas rutas. Puedes cambiar la antigüedad con `--min-age-hours` o con:

```env
CLEANUP_STREAM_FILES_MIN_AGE_HOURS=24
```

Cuando `VK_ENABLED=true`, la limpieza también incluye `recorded/vk/<canal-vk>/` y `processed/vk/<canal-vk>/`. Puedes controlarlo manualmente con `--include-vk` o `--no-include-vk`.

Si quieres limpiar solo una de las carpetas:

```bash
.venv/bin/python cleanup-recorded.py --targets recorded
.venv/bin/python cleanup-recorded.py --targets processed
```

`TWITCH_REQUEST_TIMEOUT`

Timeout en segundos para las llamadas HTTP a la API de Twitch.

## Soporte para VK Video Live

`VK_ENABLED`

Si está en `true`, inicia un monitor VK independiente del monitor Twitch. Ambos pueden grabar al mismo tiempo. Si está en `false`, no se valida ni consulta ninguna configuración VK.

`VK_STREAM_URL`

URL permanente del canal, por ejemplo `https://live.vkvideo.ru/redbreake`. También se aceptan `live.vkplay.ru` y `vkplay.live`.

`VK_CHANNEL_NAME`

Nombre usado en carpetas y archivos VK. Puede ser distinto de `TWITCH_USERNAME`. Si queda vacío, se deriva del último segmento de `VK_STREAM_URL`.

`VK_QUALITY`, `VK_REFRESH`, `VK_REQUEST_TIMEOUT`, `VK_HLS_SEGMENTS_LIVE`

Controlan la calidad, el intervalo de monitoreo, el tiempo máximo de cada consulta VK y la cantidad de segmentos HLS paralelos de VK. `VK_REQUEST_TIMEOUT` es independiente de `TWITCH_REQUEST_TIMEOUT`; si se agota, VK reintenta inmediatamente sin sumar la espera de `VK_REFRESH`.

`VK_START_RETRY_DELAY`, `VK_START_RETRY_MAX`, `VK_OPEN_RETRY_ATTEMPTS`

Controlan los reintentos internos de Streamlink al comenzar una grabación VK. Cubren tanto fallos al consultar la API de VK como errores temporales al abrir su CDN HLS, sin regresar prematuramente al ciclo general de monitoreo.

`VK_NOTIFICATIONS_ENABLED`

Permite notificaciones Telegram para eventos VK. Por defecto es `false`, por lo que los eventos y errores de VK no generan mensajes. La excepción es el aviso de directo grabado en varias partes, que se controla solo con `TELEGRAM_NOTIFY_VK_MULTIPART`. `TELEGRAM_NOTIFICATIONS_ENABLED` debe estar activo en ambos casos.

## Subida automática a Piero (NAS)

`PIERO_UPLOAD_ENABLED`

Si está en `true`, apenas termina de procesarse (y comprimirse, si aplica) un directo, el downloader sube automáticamente el artefacto final al NAS de Piero por `rsync` y dispara la generación de portadas en remoto. Por defecto es `false`: no cambia nada del comportamiento existente hasta que se active explícitamente.

Qué archivo se sube: si la compresión corrió y tuvo éxito, se sube el comprimido; si la compresión está deshabilitada, se omitió por `TWITCH_COMPRESS_MIN_SIZE_GB`, o HandBrake falló, se sube el procesado sin comprimir (ya tiene `faststart` aplicado, ver más abajo).

`PIERO_SSH_ALIAS`

Alias SSH configurado para el NAS (por defecto `piero`, mismo alias que usa `upload-lives.sh`).

`PIERO_REMOTE_BASE_PATH`

Ruta base remota donde vive el archivo (por defecto `/archive/drive`). El downloader crea automáticamente la subcarpeta `AÑO/MM - MES` según la fecha del directo, con el mismo criterio que `TWITCH_ARCHIVE_GROUP_BY_DATE` usa para OneDrive.

`PIERO_POSTER_SCRIPT_PATH`

Ruta remota del generador de portadas (por defecto `/home/piero/tools/generate-vod-posters.py`). Se invoca con `--missing-only` después de que el `rsync` termina con éxito. Si la generación de portada falla, no se considera un fallo de subida: el archivo ya quedó en Piero.

`PIERO_UPLOAD_LOG_PATH`

Log dedicado para esta subida (por defecto `logs/piero-upload.log`), separado del log principal del downloader (`logs/kala-stream-downloader.log`), para poder seguir el progreso de la publicación sin mezclarla con la detección/grabación.

`PIERO_MANIFEST_PATH`

Archivo JSON (por defecto `logs/piero-upload-manifest.json`) que numera partes correlativas por fecha+título+plataforma. Siempre se numera, incluida la primera parte (`20260902_Titulo (1).mp4` / `20260902_Titulo (1)_vk.mp4`); si el mismo título se repite el mismo día (por ejemplo, un corte y reconexión), la siguiente subida usa `(2)`, `(3)`, etc. antes del sufijo `_vk` si corresponde. El downloader no puede saber de antemano cuántas partes tendrá un directo, así que no genera el formato `(N-M)`; si lo quieres así, ajusta el nombre a mano una vez que sepas el total. Si el nombre ya está en uso en la carpeta de compresión, en OneDrive o en la cola de subidas, usa el número siguiente. Si el archivo se daña, se restaura la copia anterior (`.bak`) y llega el aviso `state_file_damaged`.

`PIERO_PART_CONTINUATION_MINUTES`

Ventana (en minutos, por defecto `10`) para considerar que un directo que reaparece en vivo con el mismo título es una reconexión del mismo corte (streamlink/CDN) en vez de un directo nuevo. Dentro de esa ventana, la parte nueva reutiliza la fecha de referencia de la parte anterior para numerar, así la secuencia sigue `(1)`, `(2)`... aunque el corte haya cruzado la medianoche — en vez de reiniciar el contador solo porque cambió la fecha de calendario. Solo afecta el nombre "limpio" hacia Piero/OneDrive/comprimido, no el nombre interno de la grabación.

Nota operativa: `upload-lives.sh` sigue existiendo como herramienta manual (útil para reprocesar fechas viejas o backfill). Si activas `PIERO_UPLOAD_ENABLED`, evita correr `upload-lives.sh` sobre los mismos directos para no subirlos dos veces.

`PIERO_UPLOAD_RETRY_MAX`

Intentos totales (por defecto `3`) de `mkdir`+`rsync` a Piero antes de darse por vencido y notificar `piero_upload_error`. Pensado para cortes transitorios de red/túnel hacia Piero (ver incidentes del 21 y 24-sep-2026: la conexión se cae a mitad de una subida grande y se reestablece sola segundos después). Como `rsync` corre con `--partial`, cada reintento retoma desde donde quedó en vez de volver a mandar el archivo entero. Si se agotan los intentos, la entrada sigue en `PIERO_PENDING_QUEUE_PATH` y se recupera igual que siempre en el próximo reinicio del servicio.

`PIERO_UPLOAD_RETRY_DELAY_SECONDS`

Espera base (en segundos, por defecto `15`) entre reintentos de subida a Piero. El backoff es exponencial (`delay × 2^(intento-1)`): con los valores por defecto, 15s, 30s, ... antes de cada nuevo intento.

Si un directo de VK queda grabado en varias partes por un corte de streamlink/CDN, [vk-vod-manual.py](vk-vod-manual.py) borra los artefactos de las partes malas y descarga el VOD completo directo desde VK como reemplazo (ver `TELEGRAM_NOTIFY_VK_MULTIPART` más abajo y el incidente del 17-sep-2026 en `docs/vk-multiplatform-recording-plan.md`).

`fetch` se detiene antes de descargar si el nombre ya existe en la Mac, en OneDrive o en Piero; `--force` lo reemplaza. `cleanup` no baja el contador de partes, así que puede quedar un salto en la numeración.

`PIERO_PENDING_QUEUE_PATH`

Archivo JSON (por defecto `logs/piero-pending-uploads.json`) donde se anota cada subida a Piero apenas empieza a comprimirse el archivo, y se borra recién cuando la subida termina con éxito. Si el proceso se reinicia mientras la compresión sigue corriendo (HandBrake queda vivo, pero el hilo que iba a disparar la subida muere con el proceso viejo), al arrancar de nuevo el downloader revisa este archivo y retoma automáticamente cualquier subida que haya quedado pendiente — usa el comprimido si ya terminó, o el procesado sin comprimir como respaldo si no.

`PIERO_PUBLIC_BASE_URL`

Base pública usada para armar el link directo al archivo subido (`{piero_public_url}` en `piero_upload_done.txt`). Por defecto `https://drive.kala-vods.com`, que expone de solo lectura el árbol completo de `/archive/drive` (verificado el 11-sep-2026): el link final queda `PIERO_PUBLIC_BASE_URL/AÑO/MM - MES/NombreArchivo.mp4` con los espacios y paréntesis codificados para URL. No se hace ninguna llamada de red adicional para construir este link, se arma con el mismo criterio de carpeta por fecha que ya usa la subida.

`CLEANUP_STREAM_FILES_MIN_AGE_HOURS`

Antigüedad mínima en horas para que [cleanup-recorded.py](cleanup-recorded.py) borre archivos de streams. Por defecto: `24`.

`CLEANUP_STREAM_FILES_TARGETS`

Lista de carpetas a limpiar bajo `TWITCH_ROOT_PATH`. Por defecto: `recorded,processed`.

`TELEGRAM_NOTIFICATIONS_ENABLED`

Si está en `true`, activa las notificaciones por Telegram.

`TELEGRAM_BOT_TOKEN`

Token del bot de Telegram. Lo entrega BotFather.

`TELEGRAM_CHAT_ID`

ID del chat, grupo o canal donde el bot debe enviar los mensajes.

`TELEGRAM_MESSAGE_THREAD_ID`

ID opcional del topic/thread dentro de un supergrupo de Telegram. Déjalo vacío si no usas topics.

Para enviar a un topic de Telegram necesitas `TELEGRAM_CHAT_ID` con el ID del grupo o supergrupo y `TELEGRAM_MESSAGE_THREAD_ID` con el ID del topic. Si envías a un chat, canal o grupo sin topics, deja `TELEGRAM_MESSAGE_THREAD_ID=` vacío.

`TELEGRAM_TECH_MESSAGE_THREAD_ID`

Topic separado y opcional (18-sep-2026) para notificaciones **técnicas**: todos los errores, `chat_downloaded`/`vod_downloaded`, `compression_started`/`compression_done`, `post_stream_vod_not_found`, `multipart_detected`, y (si algún día los activas) `startup`/`live`/`recording_started`/`recording_done`/`processed`. La idea es separar lo que le sirve a la audiencia (OneDrive copiado, subida a Piero OK, y lo que manda `kala-bot`: en vivo/offline/YouTube/schedule) de lo que es solo operativo para vos. Si lo dejas vacío, las notificaciones técnicas caen en `TELEGRAM_MESSAGE_THREAD_ID` igual que las públicas — no rompe nada si no lo configuras.

`TELEGRAM_NOTIFY_STARTUP`

Notifica cuando el script inicia y queda monitoreando.

`TELEGRAM_NOTIFY_LIVE`

Notifica cuando detecta que el canal está en vivo.

`TELEGRAM_NOTIFY_RECORDING_STARTED`

Notifica cuando el script lanza `streamlink` para empezar a grabar. Incluye canal, calidad y archivo destino.

`TELEGRAM_NOTIFY_RECORDING_DONE`

Notifica cuando termina la grabación base de `streamlink`.

`TELEGRAM_NOTIFY_PROCESSED`

Notifica cuando `ffmpeg` termina de generar el video procesado.

`TELEGRAM_NOTIFY_POST_TASKS`

Notifica tareas secundarias completadas: chat descargado, VOD descargado, compresión iniciada/terminada, y `post_stream_vod_not_found`. Siempre va al topic **técnico** (ver `TELEGRAM_TECH_MESSAGE_THREAD_ID`) — el archivado a OneDrive salió de este flag, tiene el suyo propio (`TELEGRAM_NOTIFY_ARCHIVE`) porque es información relevante para la audiencia, no solo para vos.

`TELEGRAM_NOTIFY_ARCHIVE`

Notifica cuando el archivo procesado se copia o mueve a OneDrive (`archive_copied`/`archive_moved`). A diferencia del resto de `TELEGRAM_NOTIFY_POST_TASKS`, este aviso va al topic **público** de siempre — es justamente el tipo de información que le interesa a la audiencia. Por defecto `true`.

`TELEGRAM_NOTIFY_ERRORS`

Notifica errores fatales o fallos relevantes, aunque el script pueda seguir monitoreando. Algunos errores de chat, VOD o compresión se notifican con este flag aunque `TELEGRAM_NOTIFY_POST_TASKS=false`. También controla `piero_upload_error` (un fallo de portada nunca dispara este error, solo un fallo real de `rsync`/`ssh`).

`TELEGRAM_NOTIFY_PIERO_UPLOAD`

Notifica cuando una subida a Piero termina correctamente (`piero_upload_done`). Es independiente de `TELEGRAM_NOTIFY_POST_TASKS`, para poder activar o desactivar solo este aviso sin afectar chat/VOD/compresión/archivado. Va al topic **público** — es la otra notificación, junto con `TELEGRAM_NOTIFY_ARCHIVE`, que le interesa a la audiencia. Por defecto `true`.

`TELEGRAM_NOTIFY_VK_MULTIPART`

Solo VK: notifica cuando un directo quedó grabado en más de una parte (probable corte de streamlink/CDN) y no llegó una parte más dentro de la ventana de continuación (`PIERO_PART_CONTINUATION_MINUTES`). El mensaje trae los comandos de [vk-vod-manual.py](vk-vod-manual.py) ya armados con los nombres de todas las partes — solo falta pegar la URL del VOD de VK. Requiere `PIERO_UPLOAD_ENABLED=true` (si no hay nada en Piero, no hay nada que limpiar). Va al topic **técnico** (trae comandos de terminal, no tiene sentido para la audiencia). Por defecto `true`.

**Ignora `VK_NOTIFICATIONS_ENABLED`** (decisión del 5-oct-2026): ese flag apaga el resto de notificaciones de VK (en vivo, errores, `piero_upload_done`, etc.) para no duplicar avisos rutinarios con Twitch, pero este aviso específico requiere acción manual tuya — no es ruido rutinario, así que llega igual aunque `VK_NOTIFICATIONS_ENABLED=false`. Sigue respetando `TELEGRAM_NOTIFICATIONS_ENABLED` (el interruptor general) y su propio flag.

`TELEGRAM_TEMPLATES_PATH`

Carpeta con archivos `.txt` para personalizar los textos enviados a Telegram. Por defecto usa `telegram_templates/` dentro de la carpeta del proyecto.

Si defines una ruta relativa, se resuelve desde la carpeta donde está `kala-stream-download.py`, no desde la carpeta desde donde ejecutes el comando.

Cada archivo se llama igual que el evento, por ejemplo:

- `startup.txt`
- `live.txt`
- `recording_started.txt`
- `recording_done.txt`
- `processed.txt`
- `chat_downloaded.txt`
- `vod_downloaded.txt`
- `compression_started.txt`
- `compression_done.txt`
- `fatal_error.txt`

Puedes editar esos archivos directamente. Los placeholders se escriben entre llaves, por ejemplo `{platform}`, `{channel}`, `{stream_title}`, `{game_name}`, `{quality}`, `{recorded_file}`, `{processed_file}`, `{vod_id}`, `{details}`. Si un archivo no existe, el script usa el texto por defecto incluido en el código.

El listado completo de templates y placeholders disponibles está en [telegram_templates/README.md](telegram_templates/README.md).

`STREAMLINK_BINARY`, `FFMPEG_BINARY`, `HANDBRAKE_BINARY`, `TCD_BINARY`

Permiten indicar el nombre o ruta del ejecutable que usará el script para cada herramienta externa.

`LOG_LEVEL`

Nivel de detalle de los logs. Valores disponibles: `DEBUG`, `INFO`, `WARNING` y `ERROR`.

- `INFO`: recomendado para uso normal.
- `DEBUG`: muestra comandos ejecutados y más detalle para diagnosticar problemas.
- `WARNING` o `ERROR`: reduce el ruido cuando solo quieres ver problemas.

## Cómo evita sobreescrituras

Cuando el script va a guardar una grabación, un VOD o un archivo procesado, revisa si el nombre ya existe. Si existe, crea uno nuevo con sufijos como:

- `video.mp4`
- `video (1).mp4`
- `video (2).mp4`

Eso aplica también a carpetas de chat descargado.

La misma lógica se usa si activas el archivado adicional del archivo procesado.

Si activas la compresión, el archivo comprimido se genera con este patrón:

- `YYYYMMDD_<titulo_stream>_HHhMMmSSs_compressed.mp4`

Con `TWITCH_CLEAN_ARTIFACT_NAMES=true` se usa en su lugar el nombre limpio, por ejemplo `YYYYMMDD_<titulo_stream> (1).mp4`.

## Notas

- `TWITCH_OAUTH_PRIVATE` es opcional.
- El script usa la API de Twitch, así que necesitas `TWITCH_CLIENT_ID` y `TWITCH_CLIENT_SECRET`.
- VK Video Live se consulta mediante Streamlink y no utiliza las credenciales de Twitch.
- Las tareas post-stream de chat y VOD siguen siendo exclusivas de Twitch.
- `streamlink` y `ffmpeg` se validan al iniciar.
- Si `TWITCH_COMPRESS_PROCESSED_ENABLED=true`, también se valida que `HandBrakeCLI` exista y que el archivo de preset JSON exista.
- Si `TWITCH_CHAT_DOWNLOAD=true`, también se valida que `tcd` exista en el sistema.
- El procesamiento con `ffmpeg` corre en background para no bloquear la detección de un nuevo directo.
- La descarga de chat/VOD corre en background para no bloquear la detección de un nuevo directo.
- El archivado adicional corre dentro del flujo de procesamiento en background.
- La compresión corre en background para no bloquear la detección de un nuevo directo.
- Si el proceso se detiene mientras hay tareas en background, la grabación original queda en `recorded/`, pero el procesamiento, archivado, compresión o descarga de chat/VOD podrían quedar incompletos.
- Si `streamlink` termina con error pero deja un archivo grabado, el script avisa el error e intenta procesar el archivo existente.
- No se puede combinar compresión en background con `TWITCH_ARCHIVE_PROCESSED_MODE=move`, porque movería el archivo antes de que HandBrake termine de leerlo.
- Las notificaciones de Telegram se envían en background y no bloquean la detección ni el inicio de grabación. Si Telegram no responde, el flujo principal continúa.
- Solo el aviso de error fatal intenta enviarse antes de que el proceso termine.

## Servicio en macOS

El despliegue vigente es un LaunchAgent. Su definición está en [deploy/com.kala.stream-downloader.plist](deploy/com.kala.stream-downloader.plist). Para instalarlo:

```bash
cp deploy/com.kala.stream-downloader.plist ~/Library/LaunchAgents/com.kala.stream-downloader.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.kala.stream-downloader.plist
```

Para reiniciarlo tras cambiar el código o `.env`:

```bash
launchctl kickstart -k gui/$(id -u)/com.kala.stream-downloader
```

Reiniciar corta la grabación en curso. Los detalles y precauciones están en [AGENTS.md](AGENTS.md).

## Limpieza automática en producción

El LaunchAgent no ejecuta la limpieza: en macOS, `cleanup-recorded.py` se corre a mano. Lo que sigue es para Linux.

En un servidor con `systemd`, crea un servicio one-shot para ejecutar la limpieza:

```ini
# /etc/systemd/system/kala-stream-downloader-cleanup.service
[Unit]
Description=Kala Stream Downloader cleanup

[Service]
Type=oneshot
User=kalaplex
WorkingDirectory=/home/kalaplex/kala-stream-downloader
ExecStart=/home/kalaplex/kala-stream-downloader/.venv/bin/python /home/kalaplex/kala-stream-downloader/cleanup-recorded.py
```

Y un timer diario:

```ini
# /etc/systemd/system/kala-stream-downloader-cleanup.timer
[Unit]
Description=Run Kala Stream Downloader cleanup daily

[Timer]
OnBootSec=15min
OnUnitActiveSec=24h
Persistent=true

[Install]
WantedBy=timers.target
```

Actívalo con:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now kala-stream-downloader-cleanup.timer
systemctl list-timers kala-stream-downloader-cleanup.timer
```
