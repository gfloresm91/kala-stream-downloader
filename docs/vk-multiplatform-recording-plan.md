# Plan de continuidad: grabación simultánea de Twitch y VK

## Propósito

Este documento permite que otra IA o desarrollador continúe, valide y despliegue el soporte multiplataforma de `kala-stream-downloader` sin depender del historial de conversación.

El objetivo es que el proceso existente pueda:

1. seguir monitoreando y grabando Twitch como hasta ahora;
2. monitorear opcionalmente un canal de VK Video Live en paralelo;
3. grabar Twitch y VK simultáneamente cuando ambos estén en directo;
4. procesar, comprimir y archivar ambas fuentes sin sobrescribir archivos;
5. mantener aislados los archivos y errores de cada plataforma;
6. conservar el comportamiento anterior cuando VK esté desactivado.

## Ubicación y estado actual

Repositorio:

```text
/Users/gabriel/Developer/kala-apps/kala-stream-downloader
```

Estado observado el 7 de septiembre de 2026:

- rama: `main`;
- último commit: `b63d04d` (`v1.4.0`, notificaciones configurables de Telegram);
- el soporte VK existe en el working tree, pero **todavía no está commiteado**;
- no existe una migración de datos ni cambios de base de datos;
- el `.env` real contiene secretos y nunca debe imprimirse ni versionarse;
- el plan original no quedó guardado como documento independiente; este archivo reconstruye las decisiones desde el código, pruebas, README y acuerdos confirmados.

Actualización del 7 de septiembre de 2026 (Etapa 1 en progreso):

- entorno verificado: Python 3.10.15, Streamlink 8.1.0 (con plugin `vkvideolive`), FFmpeg 8.1;
- `test_vk_support.py` ampliado de 7 a 25 casos; `python3 -m unittest -v test_vk_support.py` pasa completo y `python3 -m py_compile kala-stream-download.py cleanup-recorded.py test_vk_support.py` es limpio;
- sigue sin commit; el commit dedicado de la Etapa 0 lo ejecuta el usuario.

Actualización del 11 de septiembre de 2026 (Etapa 2 completada):

- entorno reconfirmado: Python 3.10.15, Streamlink 8.1.0, FFmpeg 8.1, `HandBrakeCLI` presente en PATH (arranca correctamente; no expone un `--version` de una línea en este build, se registra por presencia y por una compresión real ejecutada minutos antes de esta sesión);
- `test_vk_support.py` ampliado de 25 a 31 casos con tres clases nuevas: `ConcurrentIntegrationTests`, `ProcessingResilienceTests`, `MainWiringTests`;
- suite completa verde, ejecutada 5 veces seguidas sin flakiness (las pruebas de concurrencia usan threads reales, no solo mocks síncronos);
- sigue sin commit.

Cambios locales asociados:

```text
M  .env_example
M  README.md
M  cleanup-recorded.py
M  kala-stream-download.py
M  telegram_templates/README.md
?? test_vk_support.py
?? upload-lives.sh
```

`upload-lives.sh` forma parte del flujo posterior de publicación al NAS y generación de portadas. No es necesario para detectar ni grabar Twitch/VK, por lo que conviene revisarlo y commitearlo separadamente si se quiere mantener commits atómicos.

## Decisiones funcionales confirmadas

- Twitch y VK deben poder estar activos al mismo tiempo.
- VK es opcional y está desactivado por defecto mediante `VK_ENABLED=false`.
- El canal VK puede tener un nombre distinto al canal Twitch.
- Si `VK_CHANNEL_NAME` queda vacío, se deriva desde el último segmento de `VK_STREAM_URL`.
- Las rutas de VK se aíslan bajo `recorded/vk/<canal>/` y `processed/vk/<canal>/`.
- Los nombres finales de VK reciben el prefijo `vk_` para evitar colisiones con una emisión Twitch de igual fecha o título.
- Si aun así existe el destino, se conserva el archivo y se crea `archivo (1).mp4`, `archivo (2).mp4`, etc.; nunca se sobrescribe silenciosamente.
- Twitch conserva su flujo de chat y descarga de VOD. Esas tareas no aplican a VK.
- VK reutiliza el procesamiento FFmpeg, la compresión HandBrake y el archivado configurables del flujo base.
- Las notificaciones VK son independientes y permanecen desactivadas por defecto con `VK_NOTIFICATIONS_ENABLED=false`.
- Un fallo del monitor VK no debe detener permanentemente el monitor Twitch.
- La publicación al NAS debe operar sobre el nombre final completo, incluidos prefijos de plataforma y sufijos de duplicado.

## Arquitectura implementada

### Proceso principal

`main()` carga `.env`, construye una configuración compartida y:

1. si `VK_ENABLED=true`, crea `VkRecorder` y lo inicia en un thread daemon llamado `vk-monitor-<canal>`;
2. ejecuta `TwitchRecorder.run()` en el thread principal;
3. Twitch y VK mantienen ciclos de detección independientes;
4. cada grabación terminada lanza su procesamiento en background.

Flujo resumido:

```text
Proceso Python
├── thread principal: TwitchRecorder
│   ├── Twitch API: estado y metadata
│   ├── streamlink: grabación Twitch
│   ├── ffmpeg: reparación/faststart del procesado
│   └── tareas Twitch: chat, VOD, compresión y archivado
└── thread daemon: VkRecorder
    ├── streamlink --json: estado y metadata VK
    ├── streamlink: grabación VK
    ├── ffmpeg: reparación/faststart del procesado
    └── tareas compartidas: compresión y archivado
```

### `VkRecorder`

`VkRecorder` hereda de `TwitchRecorder` para reutilizar:

- saneamiento y límites de nombres/rutas;
- generación de destinos únicos;
- procesamiento mediante FFmpeg;
- compresión mediante HandBrake;
- archivado adicional;
- plantillas y envío de notificaciones;
- manejo de errores del procesamiento en background.

Sobrescribe o ajusta:

- `platform = "vk"`;
- URL, canal, calidad, refresh, timeout y segmentos HLS propios;
- detección del directo mediante `streamlink --json`;
- comando de grabación contra la URL VK, sin token ni cookies Twitch;
- reintentos de inicio y apertura de HLS;
- raíces `recorded/vk/...` y `processed/vk/...`;
- nombres con prefijo `vk_`;
- descarga de chat y VOD desactivadas;
- política de conservar la grabación original (`delete_recorded_mode=1`).

Hosts VK aceptados actualmente:

```text
live.vkvideo.ru
live.vkplay.ru
vkplay.live
```

La URL debe usar HTTPS.

### Detección y reintentos de VK

La detección ejecuta:

```bash
streamlink --json "$VK_STREAM_URL"
```

Se considera que el canal está en directo cuando la respuesta JSON contiene streams. La metadata disponible se transforma al contrato interno `id`, `title`, `game_name`, `author` y `started_at`.

Política actual:

- un timeout de detección lanza `VkCheckTimeout` y reintenta inmediatamente;
- otros errores esperan `VK_REFRESH` antes de reintentar;
- al detectar directo se inicia Streamlink con `--retry-streams`, `--retry-max`, `--retry-open`, segmentos paralelos y `--hls-live-restart`;
- al terminar o fallar una grabación, el monitor vuelve a consultar el canal.

## Configuración

Las variables públicas de ejemplo deben permanecer en `.env_example`; los valores reales solo en `.env`.

```env
VK_ENABLED=false
VK_STREAM_URL=https://live.vkvideo.ru/nombre-del-canal
VK_CHANNEL_NAME=nombre-estable
VK_QUALITY=best
VK_REFRESH=5
VK_REQUEST_TIMEOUT=10
VK_HLS_SEGMENTS_LIVE=3
VK_START_RETRY_DELAY=2
VK_START_RETRY_MAX=5
VK_OPEN_RETRY_ATTEMPTS=5
VK_NOTIFICATIONS_ENABLED=false
```

Significado:

| Variable | Función |
|---|---|
| `VK_ENABLED` | Activa el segundo monitor sin cambiar el flujo Twitch cuando está en `false`. |
| `VK_STREAM_URL` | URL permanente HTTPS del canal VK Video Live. |
| `VK_CHANNEL_NAME` | Nombre seguro y estable para rutas; si falta, se deriva de la URL. |
| `VK_QUALITY` | Calidad solicitada a Streamlink, por ejemplo `best` o `1080p`. |
| `VK_REFRESH` | Intervalo normal entre consultas offline o errores generales. |
| `VK_REQUEST_TIMEOUT` | Timeout exclusivo para la consulta de estado VK. |
| `VK_HLS_SEGMENTS_LIVE` | Segmentos HLS descargados en paralelo. |
| `VK_START_RETRY_DELAY` | Espera usada por `--retry-streams`. |
| `VK_START_RETRY_MAX` | Máximo de reintentos para encontrar el stream. |
| `VK_OPEN_RETRY_ATTEMPTS` | Reintentos al abrir el CDN/HLS. |
| `VK_NOTIFICATIONS_ENABLED` | Habilita eventos VK solo si Telegram global también está activo. |

No copiar valores secretos al README, tests, logs o commits. `TWITCH_CLIENT_SECRET`, `TWITCH_OAUTH_PRIVATE` y `TELEGRAM_BOT_TOKEN` deben mantenerse privados.

## Estructura de archivos

Con `TWITCH_ROOT_PATH=/ruta/base`:

```text
/ruta/base/
├── recorded/
│   ├── <canal-twitch>/
│   │   └── <grabaciones Twitch>.mp4
│   └── vk/
│       └── <canal-vk>/
│           └── vk_<grabaciones VK>.mp4
└── processed/
    ├── <canal-twitch>/
    │   └── <procesados Twitch>.mp4
    └── vk/
        └── <canal-vk>/
            └── vk_<procesados VK>.mp4
```

Si se activan carpetas por stream, se conservan dentro de la raíz correspondiente a cada plataforma.

La función existente de destino único protege todas las salidas:

```text
archivo.mp4
archivo (1).mp4
archivo (2).mp4
```

No eliminar el prefijo `vk_`: es una defensa adicional necesaria cuando ambas plataformas emiten el mismo contenido.

## Procesamiento posterior

Después de que Streamlink cierra el archivo:

1. se valida que la grabación exista;
2. se corrige el nombre definitivo y se evita cualquier colisión;
3. FFmpeg crea el archivo procesado sin sobrescribir destinos existentes;
4. se pueden iniciar compresión y archivado;
5. Twitch puede iniciar además descarga de chat/VOD;
6. VK omite explícitamente chat y VOD de Twitch.

Antes de producción hay que confirmar en `run_ffmpeg_fix()` que la salida mantiene el faststart esperado y probar un archivo real de cada plataforma con `ffprobe`.

## Notificaciones

Todas las plantillas admiten:

```text
{platform}
```

Los valores esperados son `twitch` o `vk`. Las notificaciones VK requieren simultáneamente:

```env
TELEGRAM_NOTIFICATIONS_ENABLED=true
VK_NOTIFICATIONS_ENABLED=true
```

Esto evita duplicar avisos durante el piloto. Los fallos de Telegram no deben bloquear la grabación.

## Limpieza

`cleanup-recorded.py` incorpora:

```bash
--include-vk
--no-include-vk
--vk-channel-name <canal>
```

Cuando VK está habilitado, la limpieza puede incluir:

```text
recorded/vk/<canal-vk>/
processed/vk/<canal-vk>/
```

Antes de activar una limpieza real:

1. ejecutar con `--dry-run`;
2. comprobar la raíz y el canal calculados;
3. confirmar la antigüedad configurada;
4. verificar que nunca apunta a `recorded/vk/` o `processed/vk/` sin un canal válido;
5. probar con Twitch y VK simultáneamente.

## Archivado a OneDrive con subcarpeta por fecha (11 sep 2026)

Hallazgo durante la Etapa 3: el archivado a OneDrive **ya lo hacía el downloader** (`TWITCH_ARCHIVE_PROCESSED_ENABLED=true` + `TWITCH_ARCHIVE_PROCESSED_PATH` apuntando a una carpeta sincronizada), pero de forma plana. El usuario organizaba a mano el resultado en `AÑO/MM - MES/` (ej. `2026/09 - SEPTIEMBRE/`) y renombraba manualmente las copias VK con sufijo `_vk` (convención propia del usuario para su archivo, **no** relacionada con el prefijo interno `vk_` que usa el código para evitar colisiones — son dos cosas distintas y no se automatizó el renombrado, solo la carpeta por fecha).

Se agregó `TWITCH_ARCHIVE_GROUP_BY_DATE` (default `false`, no rompe el comportamiento existente):

- si es `true`, `archive_processed_file()` calcula `dated_archive_subfolder(present_date)` = `AÑO/MM - MES` (mismo criterio de nombres de mes en español que `upload-lives.sh`) y lo antepone a `TWITCH_ARCHIVE_PROCESSED_PATH`;
- aplica igual a Twitch y VK, porque ambos comparten `archive_processed_file()` heredado;
- si es `false`, el archivo cae plano como antes.

Tests agregados en `test_vk_support.py` (31 → 34 casos): agrupación activada, agrupación desactivada (comportamiento anterior intacto), y la función `dated_archive_subfolder()` para ENERO/SEPTIEMBRE/DICIEMBRE.

**Resuelto (13-sep-2026):** con `TWITCH_CLEAN_ARTIFACT_NAMES=true` activo, el propio pipeline ya genera el nombre limpio con sufijo `_vk` en Piero/OneDrive/comprimido — el renombrado manual del usuario dejó de ser necesario para directos nuevos.

## Faststart garantizado y compresión condicionada por tamaño (11 sep 2026)

Durante el piloto (Etapa 3), al revisar la publicación a Piero surgieron dos gaps reales, corregidos de inmediato por ser de bajo riesgo:

1. **Faststart no garantizado sin compresión**: `run_ffmpeg_fix()` solo hacía `-c:v copy -c:a copy -start_at_zero -copyts`, sin `-movflags +faststart`. El faststart solo llegaba vía HandBrake (`Mp4HttpOptimize: true` en `Fast 1080p60.json`). Si algún día no se comprime, el procesado no tendría faststart garantizado. Se agregó `-movflags +faststart` a `run_ffmpeg_fix()`, aplica siempre, con o sin compresión, Twitch y VK.
2. **`TWITCH_COMPRESS_MIN_SIZE_GB`** (nueva env var, default `0` = siempre comprime, sin cambio de comportamiento): si es mayor a `0`, `compress_processed_file()` omite HandBrake cuando el procesado pesa menos que el umbral. Aplica igual a Twitch y VK porque comparten el método heredado.

Tests agregados (34 → 38 casos): faststart siempre presente en el comando ffmpeg; compresión omitida bajo el umbral; compresión procede en/por-sobre el umbral; comportamiento por defecto (umbral `0`) sin cambios.

## Flujo separado: subida al NAS y portadas

`upload-lives.sh` toma MP4 ya terminados desde `/Users/gabriel/Lives/Upload`, deduce `AÑO/MM - MES` desde el prefijo `YYYYMMDD`, realiza un rsync reanudable a Piero y luego genera posters/previews remotos.

Ejemplo:

```bash
./upload-lives.sh 20260904
```

Este script:

- conserva el nombre final Twitch/VK y sus sufijos;
- usa `--partial-dir=.rsync-partial`;
- genera derivados solo después de completar rsync;
- llama a `/home/piero/tools/generate-vod-posters.py` con prioridad baja;
- no debe ejecutarse contra archivos que Streamlink o HandBrake todavía estén escribiendo.

El diseño completo de posters vive en el repositorio web:

```text
/Users/gabriel/Developer/kala-apps/lolweapon-resubidos-web/docs/operations/vod-posters-plan.md
```

**Resuelto (11 sep 2026):** la Etapa 5 implementó la subida automática dentro del downloader (`PIERO_UPLOAD_ENABLED`, ver sección siguiente). `upload-lives.sh` se mantiene como herramienta manual para backfill de fechas viejas o reprocesos puntuales. Si `PIERO_UPLOAD_ENABLED=true`, no correr `upload-lives.sh` sobre los mismos directos para no duplicar la subida.

## Etapa 5 implementada: subida automática a Piero (11 sep 2026)

Decisiones confirmadas con el usuario antes de implementar:

1. **Artefacto a subir**: depende del tamaño — si la compresión corrió y tuvo éxito, se sube el comprimido; si se omitió (deshabilitada, o bajo `TWITCH_COMPRESS_MIN_SIZE_GB`) o HandBrake falló, se sube el procesado sin comprimir.
2. **Disparador**: dentro del downloader, automático, apenas se resuelve el artefacto final de cada directo — no un cron/script aparte.
3. **Multi-parte**: solo se automatiza el contador `(N)` correlativo; el formato `(N-M)` con el total requiere un ajuste manual del usuario, porque el downloader no puede saber cuántas partes tendrá un directo hasta que termina.

### Arquitectura

- `PieroUploadManifest` (JSON en `PIERO_MANIFEST_PATH`, con lock de proceso): asigna el número de parte por clave `fecha|título saneado|plataforma`. Primera subida del día para esa clave → ` (1)`; repeticiones → ` (2)`, ` (3)`, etc. (la versión inicial dejaba la primera sin sufijo). Nunca renombra una subida anterior.
- `piero_display_name()`: arma `YYYYMMDD_Título.mp4` / `..._vk.mp4` / `...(N).mp4` / `...(N)_vk.mp4`, reutilizando `sanitize_name()`.
- `compress_processed_file()` ahora acepta un callback `on_ready(Path)` que se dispara con el artefacto final correcto: inmediato si no hubo compresión, con el comprimido si HandBrake tuvo éxito, o con el procesado sin comprimir como respaldo si HandBrake falla (ya tiene faststart).
- `upload_to_piero()` / `run_piero_upload()` / `_upload_to_piero()`: corren en un thread daemon aparte por subida. Hacen `ssh mkdir -p` en la carpeta `AÑO/MM - MES` (mismo criterio que `dated_archive_subfolder()`, reutilizado), `rsync -avh --partial --partial-dir=.rsync-partial`, y luego `ssh ... generate-vod-posters.py --missing-only --min-age-seconds 0` (la segunda opción se agregó el 25-dic-2026: sin ella el generador rechazaba archivos recientes y faltaban portadas). Un fallo de portada se loguea como warning pero **no** se trata como fallo de subida (el archivo ya está en Piero); un fallo de `rsync`/`ssh` sí dispara `piero_upload_error` y no se llega a notificar éxito.
- `get_piero_logger()`: logger dedicado (`PIERO_UPLOAD_LOG_PATH`, por defecto `logs/piero-upload.log`) con su propio `FileHandler` y `propagate=False`, para no mezclarse con `logs/kala-stream-downloader.log`. Responde al punto 1 planteado por el usuario ("no tengo dónde ver el progreso de la subida").
- Todo el mecanismo aplica igual a Twitch y VK porque comparten `compress_processed_file()`/`_process_recording()`; el manifiesto los distingue por la clave de plataforma.

### Config nueva

```env
PIERO_UPLOAD_ENABLED=false
PIERO_SSH_ALIAS=piero
PIERO_REMOTE_BASE_PATH=/archive/drive
PIERO_POSTER_SCRIPT_PATH=/home/piero/tools/generate-vod-posters.py
PIERO_UPLOAD_LOG_PATH=logs/piero-upload.log
PIERO_MANIFEST_PATH=logs/piero-upload-manifest.json
```

Default `PIERO_UPLOAD_ENABLED=false`: no cambia nada del comportamiento existente hasta que se active explícitamente.

### Notificaciones nuevas

`piero_upload_done.txt` / `piero_upload_error.txt`, con placeholders `{platform}`, `{piero_file_name}`, `{piero_remote_dir}`, `{artifact_name}`, `{details}`. Documentadas en `telegram_templates/README.md`.

### Tests agregados (38 → 57 casos)

Cinco clases nuevas: `PieroNamingTests` (nomenclatura y manifiesto), `CompressionOnReadyTests` (el callback dispara con el artefacto correcto en los 4 escenarios: deshabilitada, bajo umbral, éxito, fallo de HandBrake), `PieroUploadTests` (ssh/rsync/poster mockeados, log dedicado, manejo de errores, artefacto faltante, aislamiento Twitch/VK del manifiesto), `PieroUploadIntegrationTests` (confirma que `_process_recording` elige el artefacto correcto extremo a extremo). Ningún test toca red real ni SSH real.

### Pendiente antes de producción — resuelto (12 sep 2026)

- [x] `ssh piero` real probado (no mockeado): conexión sin password (batch mode), usuario `piero`, `generate-vod-posters.py` existe.
- [x] Confirmado el formato de argumento: `input` es posicional (archivo o directorio) y `DEFAULT_SOURCE_ROOT = /archive/drive`, igual al default de `PIERO_REMOTE_BASE_PATH`. La ruta completa que arma `_upload_to_piero()` es compatible tal cual, mismo patrón que `upload-lives.sh`.
- [x] Confirmado con el usuario: **no** se agrega notificación de "compresión omitida por tamaño" (queda solo en el log principal).
- **Confirmado (13-sep-2026):** permisos de escritura bajo el LaunchAgent verificados con múltiples subidas reales exitosas (directo del 12-13 sep y el del 13 sep con 3 partes).

### Ajustes tras feedback del usuario (12 sep 2026)

1. **Nomenclatura (puntos 5.1/5.2 del usuario)**: confirmado — el nombre en Piero usa el título **saneado**, y se arma siempre desde `fecha+título` (nunca desde el nombre del archivo local), así que es idéntico suba el comprimido o el procesado sin comprimir: nunca lleva `_compressed` ni sufijos de ese estilo. Ya estaba implementado así; se agregó `test_display_name_never_leaks_the_compression_suffix` para dejarlo verificado explícitamente.
2. **Notificación dedicada (punto 6)**: se agregó `TELEGRAM_NOTIFY_PIERO_UPLOAD` (default `true`), independiente de `TELEGRAM_NOTIFY_POST_TASKS`, para poder activar/desactivar solo el aviso de subida a Piero sin afectar chat/VOD/compresión/archivado — mismo patrón granular que ya usan `TELEGRAM_NOTIFY_LIVE`, `TELEGRAM_NOTIFY_PROCESSED`, etc. El error (`piero_upload_error`) sigue compartiendo `TELEGRAM_NOTIFY_ERRORS`, igual que el resto de errores de post-procesamiento (ninguno tiene toggle individual).

Tests: 57 → 59 casos.

### Link público directo al archivo (12 sep 2026)

El usuario pidió reemplazar `{piero_remote_dir}` por una URL clickeable en `piero_upload_done.txt`. Se investigó antes de implementar, porque `upload-lives.sh` imprime `https://drive.kala-vods.com/posters/AÑO/MM - MES/` (galería de portadas del mes, hardcodeado en el script, no algo que el generador de portadas calcule y devuelva) y el usuario esperaba en realidad un link directo al archivo o carpeta del directo.

Verificación real (no asumida):

- El Caddy de Piero (revisado por archivo Y por su API de admin en `localhost:2019`, que muestra la config realmente cargada) **no sirve `drive.kala-vods.com`** — solo un file server genérico en :80. Ese dominio se sirve por otra vía (Cloudflare de por medio, `server: cloudflare` en las respuestas).
- Navegando `https://drive.kala-vods.com/` en vivo se confirmó que expone **de solo lectura el árbol completo de `/archive/drive`**, no solo `/posters/`. Se ve `2019/` a `2026/`, `posters/`, `subs/`, con archivos reales navegables por HTTP, sin autenticación.
- Esto confirmó también, con datos reales de producción, la nomenclatura ya vigente: sufijo `_vk` (no prefijo) y partes `(1-2)`/`(2-2)` — coincide exactamente con `piero_display_name()`.

Implementación:

- `piero_public_url(base_url, present_date, display_name)`: arma `BASE/AÑO/MM - MES/Archivo.mp4` reutilizando `dated_archive_subfolder()`, con `urllib.parse.quote()` para espacios y paréntesis. Sin llamadas de red adicionales.
- Nueva config `PIERO_PUBLIC_BASE_URL` (default `https://drive.kala-vods.com`).
- `piero_upload_done.txt` ahora muestra `Link: {piero_public_url}` en vez de `Carpeta: {piero_remote_dir}`. `{piero_remote_dir}` se sigue pasando a `notify_template()` por si se quiere usar en un template personalizado, solo que el default ya no lo muestra.

Tests: 59 → 61 casos (`piero_public_url()` con espacios/paréntesis, y contra el patrón real verificado en vivo; el test de subida completa ahora también valida el kwarg `piero_public_url`).

### Templates específicos por plataforma (12 sep 2026)

El usuario notó que no existía ningún template propio de VK: todos los eventos renderizaban desde el mismo archivo genérico compartido con Twitch (`live.txt`, `recording_started.txt`, etc.), diferenciados solo por `{platform}` dentro del mismo texto — así que no se podía editar el mensaje de VK sin afectar también el de Twitch.

Se agregó un mecanismo de override por prefijo: `TelegramTemplateRenderer.load_template()` ahora busca primero `<platform>_<evento>.txt` (ej. `vk_live.txt`) y si no existe cae al genérico `<evento>.txt`, y si tampoco existe usa el default embebido en el código. `notify_template()` pasa `platform=self.platform` al renderer para esto. Cero cambio de comportamiento para quien no cree archivos `vk_*.txt`.

Se generaron los 17 templates `vk_*.txt` para los eventos que VK realmente puede disparar (mismo contenido que su versión Twitch por ahora, listos para editarse por separado): `startup`, `live`, `recording_started`, `recording_missing_file`, `streamlink_error`, `recording_done`, `stream_processing_error`, `background_processing_error`, `ffmpeg_error`, `processed`, `compression_started`, `compression_done`, `compression_error`, `archive_moved`, `archive_copied`, `piero_upload_done`, `piero_upload_error`. No se generaron para los eventos de chat/VOD ni `fatal_error`, porque el código de VK nunca los dispara (VK fuerza `chat_download=False`/`download_vod=False`, y `fatal_error` solo lo usa el manejador de excepción de Twitch en `main()`).

Bug propio detectado y corregido en el camino: al cablear `platform` como parámetro explícito de `render()`, `notify_template()` seguía además metiendo `"platform"` dentro de `**values`, lo que producía `TypeError: multiple values for keyword argument 'platform'`. Se corrigió moviendo el `setdefault` de `platform` para las sustituciones dentro del propio `render()`, cubierto por los tests de este cambio y por los 61 casos preexistentes que siguieron pasando.

Tests: 61 → 64 casos (override con y sin archivo `vk_*.txt` presente, y que los 17 archivos reales existen en el repo).

### Chequeo de conectividad y cola persistente de Piero (13 sep 2026)

Nacieron directo del incidente real documentado más abajo. `check_piero_connectivity()` corre una vez al iniciar (`TwitchRecorder.run()`) si `PIERO_UPLOAD_ENABLED=true`; si el `ssh` de prueba falla, notifica `piero_connectivity_error` sin bloquear el arranque. `PieroPendingUploadQueue` (JSON en `PIERO_PENDING_QUEUE_PATH`) registra cada subida antes de comprimir y la borra solo al confirmar éxito; `recover_pending_piero_uploads()` corre una vez en `main()`, antes de arrancar el monitoreo, y retoma cualquier pendiente usando el recorder de la plataforma correcta (evita el bug de mezclar `TwitchRecorder`/`VkRecorder` que se cometió a mano esa noche).

Tests: 64 → 76 casos (`PieroConnectivityCheckTests`, `PieroPendingUploadQueueTests`, `PieroRecoveryTests`, más dos tests nuevos en `PieroUploadIntegrationTests` para el ciclo alta/baja de la cola). En el camino se encontraron y corrigieron 2 bugs de aislamiento en tests propios que escribían sobre los archivos reales `logs/piero-pending-uploads.json`/manifiesto en vez de usar rutas temporales — quedaron limpios antes de cerrar.

## Pruebas existentes

Registro histórico; el total vigente está en `AGENTS.md`. En ese momento, `test_vk_support.py` cubría 76 casos en nueve clases (`VkSupportTests`, `CleanupVkTests`, `ConcurrentIntegrationTests`, `ProcessingResilienceTests`, `MainWiringTests`, `PieroNamingTests`, `CompressionOnReadyTests`, `PieroUploadTests`, `PieroUploadIntegrationTests`). Los primeros 38 casos están detallados arriba; los 21 restantes cubren la Etapa 5 (nomenclatura y manifiesto de Piero, el callback `on_ready` de compresión en sus 4 escenarios, ssh/rsync/poster mockeados con manejo de errores, el toggle dedicado de notificación, y la elección de artefacto extremo a extremo) — ver el detalle en la sección "Etapa 5 implementada" más arriba.

1. VK desactivado por defecto;
2. derivación del nombre del canal y aislamiento de rutas;
3. timeout VK independiente del timeout Twitch;
4. reintento inmediato ante timeout;
5. transformación de metadata de `streamlink --json`;
6. comando VK sin autenticación Twitch y con reintentos;
7. prefijo `vk_` en grabaciones y procesados;
8. rechazo de esquema no-HTTPS y de host no permitido;
9. exige nombre de canal resoluble (URL sin segmento → error);
10. `VK_CHANNEL_NAME` malicioso saneado; `recorded_root`/`processed_root` no escapan de `recorded/vk` ni `processed/vk`;
11. canal derivado desde cada host soportado (`live.vkvideo.ru`, `live.vkplay.ru`, `vkplay.live`);
12. detección devuelve `None` en offline, JSON inválido, sin `streams` y sin metadata;
13. `subprocess.TimeoutExpired` en detección eleva `VkCheckTimeout`;
14. nombres VK aislados de una grabación Twitch homónima y colisiones sucesivas `(1)`, `(2)`;
15. `start_post_stream_tasks` de VK no lanza thread aunque `--chat-download`/`--download-vod` estén activos (VK los fuerza a `false`);
16. compresión HandBrake heredada usa el archivo `vk_` y escribe en la raíz de compresión;
17. archivado heredado (`copy`) conserva el nombre `vk_` y no borra el procesado;
18. `notifier.enabled` es `false` con solo Telegram global y `true` solo con `VK_NOTIFICATIONS_ENABLED` + token + chat;
19. `notify_template` inyecta `{platform}` = `vk`/`twitch` según el recorder;
20. `run_vk_monitor` captura una excepción inesperada, duerme `refresh` y reintenta;
21. `cleanup-recorded.py --include-vk` con canal explícito limpia `recorded/vk/<canal>` y `processed/vk/<canal>` en `--dry-run`;
22. `--include-vk` deriva el canal desde `VK_STREAM_URL`;
23. `--no-include-vk` no toca ninguna ruta `vk/`;
24. canal VK inseguro (`../evil`) aborta con código 1;
25. `--include-vk` sin canal ni URL aborta con código 1;
26. Twitch y VK grabando el mismo título concurrentemente (threads reales) terminan sin colisión, Twitch primero;
27. lo mismo, VK terminando primero;
28. un fallo de `run_ffmpeg_fix` preserva intacta la grabación original renombrada;
29. una excepción no controlada en `_process_recording` se reporta por `background_processing_error` y no se propaga;
30. `main()` con `VK_ENABLED=false` no crea ningún thread VK;
31. `main()` con `VK_ENABLED=true` crea exactamente un thread daemon `vk-monitor-<canal>` además del flujo Twitch;
32. `TWITCH_ARCHIVE_GROUP_BY_DATE=true` organiza el archivado en `AÑO/MM - MES` según la fecha del directo;
33. `TWITCH_ARCHIVE_GROUP_BY_DATE=false` mantiene el archivado plano (comportamiento anterior);
34. `dated_archive_subfolder()` calcula la carpeta correcta para ENERO, SEPTIEMBRE y DICIEMBRE.

Ejecución:

```bash
cd /Users/gabriel/Developer/kala-apps/kala-stream-downloader
python3 -m unittest -v test_vk_support.py
python3 -m py_compile kala-stream-download.py cleanup-recorded.py test_vk_support.py
```

## Pruebas que faltan antes de producción

### Unitarias

Todas las unitarias prioritarias de la Etapa 1 están cubiertas (ver lista de 25 casos arriba), incluidas las dos opcionales pendientes: ✅ (13 sep 2026)

- recorte de rutas largas (`ensure_path_length`) con títulos VK extensos — cubierto por `test_vk_truncates_long_titles_and_stays_within_max_path_len`.
- `cleanup-recorded.py`: el canal derivado de URL ahora pasa por `sanitize_channel_name` (mismo criterio que `sanitize_name` en el downloader) antes del guard `Path(name).name != name`; cubierto por `test_cleanup_sanitizes_channel_derived_from_stream_url`. El nombre de canal explícito (`--vk-channel-name`) se deja sin sanear a propósito: sanear ahí quitaría caracteres como `/` antes del guard anti path-traversal y lo neutralizaría (ver `test_cleanup_rejects_unsafe_vk_channel_name`).

### Integración local controlada  ✅ (11 sep 2026, vía `test_vk_support.py`)

- [x] `MainWiringTests`: con `--no-vk-enabled` no se crea ningún thread VK y `TwitchRecorder.run()` corre igual que antes; con `--vk-enabled` se crea exactamente un thread daemon `vk-monitor-<canal>` con `target=run_vk_monitor` además del flujo Twitch normal. Esto ejercita el cableado real de `main()`, no solo `VkRecorder` aislado.
- [x] `ConcurrentIntegrationTests`: Twitch y VK graban el **mismo título/fecha** en threads reales simultáneos (streamlink/ffmpeg sustituidos por escritura de bytes instantánea, sin red). Se probaron ambos órdenes de finalización (Twitch primero y VK primero) en `test_twitch_finishing_first_does_not_collide_with_vk` / `test_vk_finishing_first_does_not_collide_with_twitch`.
- [x] Confirmado sin colisión: 1 grabado + 1 procesado por plataforma, rutas aisladas (`processed/twitch-name/` vs `processed/vk/redbreake/`), prefijo `vk_` presente solo en VK, y el contenido de cada archivo corresponde a su propia plataforma (se verificó el contenido de bytes, no solo el nombre).
- [x] `ProcessingResilienceTests`: un fallo de `run_ffmpeg_fix` no borra ni corrompe la grabación original (`recorded_file` renombrado permanece intacto, no se genera procesado); una excepción no controlada en `_process_recording` queda contenida por `process_recording` y se reporta vía `notify_template("background_processing_error", ...)` sin propagarse ni tumbar el thread que la invocó.
- [x] **Resuelto con evidencia real (13-sep-2026)**, no solo simulado: el servicio se reinició de verdad (`launchctl bootout`/`bootstrap`) varias veces con compresión/subida en curso — incluida al menos una vez por accidente durante el incidente del PATH. `PieroPendingUploadQueue` retomó las subidas pendientes automáticamente al volver a arrancar, sin intervención manual. Ver "Incidente real del 12-13 de septiembre" más abajo.
- [x] Nombres con espacios y títulos iguales ya cubiertos (el título de prueba `"Misma Emision"` incluye espacio; ver también los tests de la Etapa 1 con tildes/paréntesis en `test_vk_names_isolate_from_twitch_and_resolve_collisions`).

### Piloto real

- ejecutar una emisión solo Twitch;
- ejecutar una emisión solo VK mientras Twitch permanece offline;
- ejecutar una emisión simultánea Twitch + VK;
- provocar o simular un timeout VK y comprobar que Twitch continúa;
- verificar audio, duración y decodificación con `ffprobe`;
- verificar el resultado procesado y comprimido;
- verificar archivado/OneDrive si está habilitado;
- comprobar consumo de CPU, disco y red;
- mantener el piloto con notificaciones VK desactivadas al inicio.

## Riesgos conocidos y decisiones por revisar

### 1. Ciclo de vida dependiente de Twitch

VK corre como thread daemon y Twitch ocupa el thread principal. Si Twitch termina por un error fatal, el proceso completo puede salir y detener VK. Para el primer piloto puede aceptarse si el supervisor reinicia el servicio, pero la solución más robusta sería ejecutar ambos monitores bajo un coordinador común o como procesos supervisados independientes.

No refactorizar esto antes del piloto sin una prueba que demuestre el problema: aumentaría el alcance y el riesgo sobre Twitch.

### 2. Credenciales Twitch siguen siendo necesarias

Aunque el usuario quiera grabar solo VK en una ocasión, el programa inicia también Twitch. La configuración y credenciales Twitch continúan siendo obligatorias. El sistema soporta “VK en directo mientras Twitch está offline”, pero todavía no un modo de proceso exclusivamente VK sin configuración Twitch.

### 3. Threads daemon y tareas en background

El monitor VK y los procesamientos son daemon. Un cierre del proceso puede dejarlos incompletos. La grabación original debería permanecer recuperable, pero hay que comprobar reanudación operativa y supervisión.

### 4. Detección VK depende de Streamlink

No se usa una API oficial propia de VK. Cambios del plugin `vkvideolive`, de la página o del CDN pueden romper la detección/grabación. Registrar la versión de Streamlink probada y no asumir compatibilidad indefinida.

### 5. Metadata desigual

VK puede entregar menos metadata o valores diferentes a Twitch. El código usa fallbacks, pero los títulos/categorías deben revisarse con directos reales.

### 6. Recursos simultáneos

Dos grabaciones, dos reparaciones FFmpeg o dos compresiones HandBrake pueden competir por CPU, disco y red. Medir antes de habilitar compresión simultánea en producción y limitar concurrencia si fuera necesario.

### 7. Publicación automática (resuelto en la Etapa 5)

Riesgo original, conservado como registro: la subida automática ya está integrada en el downloader.

`upload-lives.sh` resuelve el flujo manual de rsync + posters, pero no está conectado automáticamente al final del downloader. Antes de hacerlo hay que decidir cuál archivo se publica: procesado normal, comprimido o copia de OneDrive, y asegurar ejecución exactamente una vez.

## Plan de ejecución por etapas

### Etapa 0 — preservar el estado actual

- revisar `git status` y `git diff`;
- no descartar cambios locales;
- ejecutar pruebas actuales;
- crear un commit exclusivo para soporte VK;
- decidir si `upload-lives.sh` va en un segundo commit.

Criterio de salida: implementación recuperable desde Git y working tree limpio o con cambios restantes identificados.

### Etapa 1 — completar cobertura automatizada  ✅ (7 sep 2026)

- [x] agregar las pruebas unitarias faltantes prioritarias;
- [x] agregar tests de limpieza VK (`CleanupVkTests`);
- [x] probar colisiones de nombres Twitch/VK y sucesivas;
- [x] probar que las tareas exclusivas de Twitch no corren para VK;
- [x] tests sin red real ni secretos (todo con `unittest.mock`).

Criterio de salida: **cumplido**. `test_vk_support.py` (25 casos) verde y `py_compile` limpio. Regresiones de aislamiento de rutas y configuración detectables localmente.

### Etapa 2 — validación de integración  ✅ (11 sep 2026, salvedad cerrada el 13-sep)

- [x] fijar y registrar versiones de Python, Streamlink, FFmpeg y HandBrakeCLI;
- [x] ejecutar simulación Twitch/VK concurrente (threads reales, ambos órdenes de finalización);
- [x] validar nombres, rutas y procesamiento (incluye contenido de bytes, no solo nombres);
- [x] revisar comportamiento al apagar el proceso: cubierto a nivel de código, y **confirmado con reinicios reales del servicio con tareas en curso** (13-sep-2026) — `PieroPendingUploadQueue` retomó las subidas solo, sin intervención manual;
- [x] confirmar que `VK_ENABLED=false` preserva el flujo anterior (`MainWiringTests`).

Criterio de salida: **cumplido, sin salvedades pendientes**. Flujo completo validado tanto en simulación como en producción real.

### Etapa 3 — piloto real controlado  ✅ ocurrió el 12-13 sep 2026 (sin plan, en producción)

- [x] VK habilitado, con `redbreake` como canal real (no era canal de prueba, como se creyó en un momento);
- [x] `VK_NOTIFICATIONS_ENABLED` se mantuvo en `false` durante todo el incidente;
- [x] detección y grabación real observadas — con hallazgos (ver "Incidente real" más abajo);
- [x] MP4 original y procesado validados con faststart real (`ffprobe -v trace`, moov antes que mdat);
- [x] Twitch + VK simultáneos: ocurrió de hecho (mismo directo "hagamos algo loco" en ambas plataformas a la vez).

Criterio de salida: cumplido, aunque no como piloto controlado sino como incidente real en producción — ver detalle abajo. Ambas plataformas terminaron con archivos reproducibles; VK requirió intervención manual por los hallazgos que siguen.

### Etapa 4 — despliegue estable  ✅ con un gotcha real corregido

- [x] LaunchAgent (`com.kala.stream-downloader`) confirmado como el servicio/supervisor, con `KeepAlive=true`/`RunAtLoad=true` — reinicio automático ante fallo fatal ya cubierto de fábrica por macOS;
- [x] plist versionado en [deploy/com.kala.stream-downloader.plist](../deploy/com.kala.stream-downloader.plist) (antes solo vivía en `~/Library/LaunchAgents/`, sin respaldo en el repo);
- [x] rutas persistentes confirmadas (`/Users/gabriel/Lives/Records`, OneDrive, Piero);
- [ ] notificaciones VK: siguen en `false`, pendiente de decisión del usuario, no bloqueante;
- [x] **gotcha real encontrado y corregido (13-sep-2026)**: el `PATH` por defecto de un LaunchAgent no incluye Homebrew, y `ssh piero` depende de `cloudflared` (instalado por Homebrew) vía `ProxyCommand`. Sin el `PATH` correcto, todo `ssh`/`rsync` que lanza el downloader falla en silencio con `exit status 255` — la grabación y el procesado siguen funcionando normal, solo la subida a Piero falla, y no se nota sin revisar `logs/piero-upload.log`. Corregido agregando `EnvironmentVariables` con el `PATH` completo al plist. Ver `AGENTS.md` para el detalle y cómo reinstalar el LaunchAgent correctamente.

Criterio de salida: cumplido. El proceso es supervisado y recuperable; el punto débil (conectividad a Piero) ahora además se verifica al iniciar (ver Etapa 5).

### Etapa 5 — publicación automática al NAS  ✅ implementada y ya probada en producción real (13 sep 2026)

- [x] decidir el artefacto canónico a transferir (depende del tamaño: comprimido si corrió, procesado si no);
- [x] ejecutar rsync únicamente cuando el archivo esté cerrado y estable (se dispara desde `on_ready`, después de que ffmpeg/HandBrake terminan);
- [x] preservar nombre completo y sufijos (`piero_display_name()`, con `_vk` y `(N)`);
- [x] aplicar faststart antes de publicar si el archivo elegido aún no lo tiene (verificado con `ffprobe -v trace` en los dos archivos reales de esta noche — moov antes que mdat en ambos);
- [x] generar portadas remotas solo después de rsync exitoso;
- [x] no borrar el origen por un fallo de rsync o posters (nunca se toca `processed_file`/`compressed_target`, solo se copian);
- [x] log claro y dedicado (`PIERO_UPLOAD_LOG_PATH`);
- [x] **reintento tras reinicio (13-sep-2026)**: nueva `PieroPendingUploadQueue` (`PIERO_PENDING_QUEUE_PATH`) registra cada subida pendiente antes de comprimir y la borra recién al confirmar éxito. Al iniciar, el downloader retoma automáticamente cualquier pendiente — cubre tanto "se reinició a mitad de una compresión" como "la subida anterior falló y nunca se reintentó" (exactamente el caso real del 13-sep). Sigue sin haber reintento periódico *sin* reiniciar; se evaluó y se decidió no agregarlo por ahora (valor marginal bajo dado lo anterior + el chequeo de conectividad al iniciar);
- [x] **chequeo de conectividad al iniciar (13-sep-2026)**: si `PIERO_UPLOAD_ENABLED=true`, `check_piero_connectivity()` prueba `ssh` al arrancar y notifica (`piero_connectivity_error`) si falla, en vez de descubrirlo horas después revisando logs;
- [x] evitar que Twitch y VK intenten publicar el mismo destino (el manifiesto scopea por plataforma, y el sufijo `_vk` los distingue).

Criterio de salida: cumplido con evidencia real de producción, no solo tests — ver "Incidente real del 12-13 sep 2026" abajo.

**Corregido (13-sep-2026):** `piero-upload-manifest.json` y la cola de pendientes ahora usan `fcntl.flock` (helper `locked_json_file()`) además del `threading.Lock()` existente — el primero protege entre PROCESOS distintos (el servicio automático + un script manual corriendo en paralelo, como pasó esa misma noche), el segundo entre threads del mismo proceso. Validado con un test real de 4 procesos del sistema operativo incrementando el mismo contador en paralelo sin perder ninguno de los 60 incrementos esperados (`CrossProcessLockingTests`).

## Nombre limpio unificado — `TWITCH_CLEAN_ARTIFACT_NAMES` (13 sep 2026)

Nació de revisar el incidente real de abajo con el usuario: el nombre limpio (`piero_display_name()`) solo se calculaba una vez, dentro de `upload_to_piero()`, justo antes de subir — ni el comprimido en `Upload/` ni la copia en OneDrive lo usaban, cada uno se quedaba con el nombre interno (con timestamp/sufijo `_compressed`). Eso rompía dos cosas que el usuario quería: (a) que OneDrive tuviera el mismo nombre limpio, y (b) que el archivo que agarra a mano para subir a Telegram también saliera limpio sin renombrar.

Decisiones confirmadas:
1. Nueva variable `TWITCH_CLEAN_ARTIFACT_NAMES`, **apagada por defecto** (patrón del resto del repo: nada cambia hasta activarla a mano).
2. Siempre numerar, incluida la primera parte — `(1)`, `(2)`... sin caso especial. Cambio de `piero_display_name()` que aplica siempre, no solo con el flag activo (afecta también a quien ya tenía `PIERO_UPLOAD_ENABLED=true` sin este flag nuevo: sus subidas a Piero ahora también llevan `(1)` en vez de ir sin sufijo).

Implementación: `_process_recording()` calcula el nombre limpio **una sola vez** (si el flag está activo) llamando a `build_piero_display_name()` — esa misma llamada ya incrementa el manifiesto, así que no hay riesgo de que comprimido/OneDrive/Piero pidan números de parte distintos para el mismo directo. Ese nombre se pasa como `output_name` a `compress_processed_file()` y `archive_processed_file()` (parámetro nuevo en ambos, opcional, `None` = comportamiento anterior), y como `display_name` a través de toda la cadena de subida a Piero (`upload_to_piero` → `run_piero_upload` → `_upload_to_piero`, y también se guarda en `PieroPendingUploadQueue` para que una recuperación tras reinicio use el mismo nombre en vez de pedir uno nuevo).

Tests: 77 → 80 casos (`CleanArtifactNamesTests`: mismo nombre en los tres destinos, manifiesto incrementado una sola vez, comportamiento anterior intacto con el flag apagado).

## Incidente real del 12-13 de septiembre de 2026 (piloto no planeado)

`redbreake` salió en vivo en Twitch (`kalathraslolweapon`) y VK simultáneamente, mismo contenido ("hagamos algo loco"). Esto terminó siendo el piloto real de las Etapas 3 y 5, sin ventana planeada.

**Resultado Twitch**: perfecto, sin cortes, un solo archivo (~4h07m).

**Resultado VK**: se cortó en **13 segmentos** a lo largo de ~4 horas, con duraciones muy irregulares (3 minutos a más de 1 hora) y streamlink saliendo siempre con código 0 (salida "limpia", no un crash). Diagnóstico: muy probablemente inestabilidad de conexión/CDN del lado de VK, no un bug de este código — el monitor reaccionó correctamente cada vez, reiniciando la grabación apenas redetectó el directo. No se investiga más a fondo por decisión del usuario: prefiere volver a descargar manual desde VK cuando esto pase, en vez de automatizar una concatenación (los cortes dejan huecos reales de contenido, no son solo partición de archivo).

**Bug encontrado — subidas a Piero rotas toda la noche**: las 13 subidas de VK fallaron (`ssh` exit 255) por el PATH del LaunchAgent sin Homebrew/`cloudflared` (ver Etapa 4). No se notó hasta revisar logs horas después — de ahí nace el chequeo de conectividad al iniciar (Etapa 5).

**Recuperación manual esa noche**:
- El usuario decidió descartar los 13 segmentos VK (no servían) y volver a descargar el directo completo directo desde VK.
- Se limpiaron los 13 archivos de `recorded/vk/redbreake/` y `processed/vk/redbreake/` (20,9 GB liberados), más sus copias en OneDrive (las borró el usuario) — nada había llegado a Piero.
- El archivo Twitch comprimido se subió a Piero manualmente (usando el código real vía un script `importlib`, no reinventando la lógica) porque el hilo automático que lo iba a disparar se perdió al reiniciar el servicio para aplicar el fix del PATH — exactamente el escenario que ahora cubre `PieroPendingUploadQueue`.
- El archivo VK completo (descargado a mano por el usuario, 11.4 GB, colocado en `Upload/`) se comprimió y subió igual a mano.
- **Bug propio cometido y corregido en el momento**: el primer intento de subir el VK usó `TwitchRecorder` en vez de `VkRecorder` — subió igual, pero sin sufijo `_vk` y chocando con el contador de partes de Twitch (terminó como `(2)` en vez de `_vk`). Se corrigió con un rename remoto en Piero (sin retransferir 4,5 GB), regenerando portadas, y ajustando a mano `piero-upload-manifest.json`. Queda documentado en `AGENTS.md` como advertencia para la próxima vez que se necesite una subida manual.
- Verificación final: `ffprobe -v trace` sobre ambos archivos en Piero confirmó faststart correcto (moov antes que mdat) en los dos.

**Hallazgo no relacionado, en otro repo**: la web de catálogo (`resubidos.lolweapon.com`) sirve el MP4 de Piero directo al navegador, y Cloudflare **no respeta Range requests para el archivo de 4.45 GB** (sí funciona para archivos chicos, confirmado comparando contra un poster de 98 KB) — límite conocido de Cloudflare para archivos grandes no cacheables. Explica por qué la reproducción tarda en arrancar. No es un bug de este repo; queda anotado, no se tocó.

**Auditoría de faststart, septiembre completo (13-sep-2026)**: se corrió `audit_faststart.py` sobre `/archive/drive/2026/09 - SEPTIEMBRE` completo (herramientas en `/archive/faststart-tools/`, documentadas para el usuario ese mismo día). Resultado: **13/13 archivos reales en `FASTSTART_OK`**, incluidos los dos subidos esta noche — nada requirió conversión. Único hallazgo: un resto huérfano de una transferencia rsync interrumpida (`.rsync-partial/20260910_NARUTO AND COMPANY_1.mp4`, 10.8 MB, `SIN_MOOV` porque es un fragmento parcial, no un video completo) — inofensivo, no es un archivo real del catálogo, se deja anotado por si se quiere limpiar en algún momento.

## Incidente real #2: orden de partes invertido (13-sep-2026, mismo directo)

El directo de esa misma noche tuvo un corte de internet real (26 segundos) que generó 3 segmentos en vez de 1. Piloto real perfecto para el multi-parte — y encontró un bug de verdad:

**Síntoma**: la parte subida como `(1)` era en realidad el segmento chico (grabado SEGUNDO); la parte `(2)` era el segmento largo (grabado PRIMERO). El orden quedó invertido en Piero, OneDrive y el comprimido local, en las tres fuentes por igual.

**Causa raíz**: el número de parte se pedía dentro de `_process_recording()`, que corre en un **thread de background por segmento**. El segmento chico (26s) tiene un `ffmpeg -c copy` casi instantáneo; el segmento largo (1h46m) tarda más en terminar su propio remux — aunque su thread arrancó primero (la grabación terminó antes), el thread del chico lo alcanzó y pidió su número antes. Confirmado con los timestamps exactos del log: ambos "Reparando video con ffmpeg..." corren en paralelo, y el "Video procesado" del chico sale 3 segundos antes que el del grande. **No es un bug del `flock` ni del manifiesto** (esos ya estaban corregidos y funcionando bien) — es un problema de *dónde* se pedía el número, no de cómo se guardaba.

**Corrección manual esa noche** (antes del fix de código, con las partes 1 y 2 ya subidas y la 3 aún comprimiendo, por pedido explícito del usuario de no tocar nada hasta que terminara): swap de nombres en las tres fuentes (Piero, OneDrive, `Upload/` local) + posters en Piero. Se verificó primero que no hubiera ya un registro en la base de datos de `resubidos.lolweapon.com` apuntando a las URLs viejas (no lo había — el streamer quedó partido en dos VODs de Twitch sin links de Piero cargados todavía). Bug propio en el camino: un primer intento de renombrar las portadas con expansión de parámetros de bash (`${f#*(2)}`) se comportó mal con los paréntesis del nombre real y dejó 7 archivos con nombres concatenados — se detectó al verificar y se corrigió con `mv` explícitos, sin trucos de shell.

**Corrección de fondo (después de que la parte 3 terminó)**: el número de parte ahora se reserva en `handle_live_stream()` — el único thread secuencial de detección por plataforma, sin competencia posible entre segmentos — y se pasa ya resuelto (`clean_name`) a través de toda la cadena (`start_recording_processing` → `process_recording` → `_process_recording`) en vez de pedirse dentro del thread de background. Aplica tanto si `PIERO_UPLOAD_ENABLED` como si `TWITCH_CLEAN_ARTIFACT_NAMES` lo necesitan (el bug también afectaba a la subida a Piero sin el nombre limpio activado, porque `_upload_to_piero()` siempre pedía su propio nombre si no se le pasaba uno). Test de regresión agregado que reproduce exactamente el incidente (segmento chico grabado después pero procesado antes) y confirma que el número queda igual asignado por orden de grabación.

Tests: 80 → 81 casos.

## Incidente real #3: corte de streamlink/CDN justo al cruzar medianoche (15-16 sep 2026)

VK (`redbreake`) grabó normalmente desde las 22:41:56 hasta que el CDN de VK (`vsd211.okcdn.ru`) empezó a devolver 404 al pedir varios segmentos HLS (URLs firmadas vencidas/inválidas del lado de VK). Streamlink agotó sus reintentos internos y salió con código 1 (`Read timeout, exiting`) a las 00:10:46 — ya cruzada la medianoche. El streamer en realidad seguía en vivo (fue solo un hipo del CDN); el monitor lo detectó de nuevo casi al instante (00:10:56) y arrancó una segunda grabación, que terminó de forma limpia (código 0) cuando el streamer sí cortó, a la 01:14.

**Síntoma visible**: ambas partes quedaron numeradas `(1)` en vez de `(1)` y `(2)`, porque el contador de partes usa como clave `fecha|título|plataforma` y la fecha cambió entre una parte y la otra al cruzar medianoche — cada fecha arrancó su propio contador desde cero.

**Recuperación manual esa noche**: se borraron ambos archivos erróneos en las 4 ubicaciones (recorded/vk, processed/vk, OneDrive, Piero) y sus entradas del manifiesto. El usuario descargó el directo completo a mano desde VK (duración ~2h32m, coincide con la suma de las dos partes) y se le aplicó el flujo manual ya establecido en el incidente del 12-13 sep (sin recomprimir porque quedó bajo el umbral): subida a Piero + generación de portada + copia a OneDrive + registro manual en el manifiesto, dejando la compresión activa de Twitch intacta en paralelo.

**Corrección de fondo (16-sep-2026), dos cambios en `handle_live_stream()`**:

1. **Continuidad de partes cruzando medianoche.** Cada recorder ahora recuerda `_last_recorded_session` (título, fecha usada para numerar, momento en que terminó esa parte). Si el mismo título vuelve a aparecer en vivo dentro de una ventana de continuación (`--piero-part-continuation-minutes`, default 10 min — la reconexión real tardó ~10 segundos), se reutiliza la fecha de la parte anterior para numerar en vez de la fecha real de esta parte, así la secuencia sigue `(1)`, `(2)`... en vez de reiniciar. Solo afecta el nombre "limpio" hacia Piero/OneDrive/comprimido — el nombre interno de la grabación/procesado sigue fechado con la fecha real en la que ocurrió cada segmento.
2. **VK toma el título de Twitch cuando Twitch está en vivo.** VK suele reportar un título genérico ("test"). Cada `TwitchRecorder` expone `currently_recording_title` (seteado mientras su streamlink está corriendo, `None` el resto del tiempo). `main()` ahora crea primero el recorder de Twitch y lo asigna a `vk_recorder.twitch_recorder` antes de arrancar el hilo de VK. Si VK detecta un directo mientras Twitch está grabando, usa el título de Twitch (+ sufijo `_vk`) para sus salidas limpias; si Twitch no está en vivo, VK conserva su propio título de siempre. Igual que el punto 1, no toca el nombre interno de la grabación/procesado de VK.

Tests: 83 → 87 casos.

## Incidente real #4 y herramienta de recuperación manual (17-sep-2026)

El mismo corte de CDN de VK (`vsd*.okcdn.ru`, 404 y timeouts en segmentos HLS) volvió a ocurrir la misma noche que se probaron los fixes del incidente #3 — esta vez **5 partes** en ~3 horas, en vez de 2. Sirvió como prueba de fuego en producción real:

- **Numeración**: las 5 partes quedaron `(1)` a `(5)` en secuencia correcta, sin resets.
- **Título heredado de Twitch**: las 5 salieron como `HAN ESCUCHADO HABLAR DEL ANIME (N)_vk.mp4` en vez del "redbreake test" genérico de VK.
- **Cero errores** en subida a Piero ni generación de portadas en las 5 partes.

Ambos fixes del incidente #3 funcionaron exactamente como se diseñaron, en producción real, bajo el peor caso visto hasta ahora.

**Hallazgo clave investigado esa noche**: VK Video Live sí expone los VOD de un canal para descarga directa. El plugin `vkvideolive` de streamlink (el mismo que ya usa este repo) soporta URLs `https://live.vkvideo.ru/<canal>/record/<id>` y las resuelve como stream HTTP progresivo (no HLS) — mucho más confiable que el directo en vivo. Probado con una URL real: descarga limpia, sin errores de CDN, y el archivo llega con el moov atom ya al inicio (faststart-friendly) aunque solo se haya bajado una porción parcial. La duración total del VOD coincidió casi exacto con la suma de las 5 partes + los huecos de reconexión — confirma que VK graba el directo completo de forma continua de su lado, independientemente de que nuestra captura se haya cortado 5 veces.

No se encontró (tras investigar la API pública `api.live.vkvideo.ru/v1` y el bundle JS del frontend) un endpoint para *listar* los VOD de un canal sin sesión autenticada — por eso la recuperación completa no se pudo automatizar de punta a punta: encontrar el VOD correcto sigue requiriendo que el usuario copie el link a mano desde el navegador. Automatizarlo del todo requeriría credenciales de VK, fuera del alcance que se decidió asumir.

**Decisión de diseño**: en vez de intentar recuperar/parchar las partes existentes, el flujo es *reemplazo completo* — se borran todas las partes mal grabadas y se descarga el VOD entero como reemplazo único.

### `vk-vod-manual.py` (nuevo)

Script standalone con dos subcomandos, reutiliza `.env` y helpers de `kala-stream-download.py` vía el mismo truco `importlib` que ya usan los tests (`sanitize_name`, `dated_archive_subfolder`, `piero_public_url`, `PieroUploadManifest`/`locked_json_file`) — cero cambios al downloader principal para que exista.

- **`cleanup <nombre1> [<nombre2> ...]`**: antes de borrar nada, busca en `ps aux` procesos (`HandBrakeCLI`/`rsync`/`ssh`) que mencionen alguno de los nombres — si hay, pide confirmación y los mata (`SIGTERM`) antes de tocar archivos, para no borrar algo que otro proceso está escribiendo/leyendo en ese momento. Luego busca y muestra qué existe en 4 ubicaciones (Upload local + `.handbrake.log`, OneDrive, video en Piero, portadas en Piero — que viven en un árbol espejo `/archive/drive/posters/<AÑO>/<MES>/`, NO junto al video) y pide confirmación antes de borrar. Si el nombre calza con el patrón `<título> (N)_vk`, también quita esa clave del manifiesto — pero solo si `N` coincide exactamente con el contador actual (si no, alguien más ya avanzó el contador y no corresponde tocarlo). Al final recuerda revisar el catálogo web (`resubidos.lolweapon.com`, otro repo/servidor) por si ya indexó el archivo — eso no se automatizó. **Cambio del 26-dic-2026:** ya no reduce el contador de partes, porque la parte siguiente podía repetir un nombre y reemplazar un video publicado. Ver [recuperacion-tras-caidas.md](designs/recuperacion-tras-caidas.md).
- **`fetch <url-del-vod> <nombre-final>`**: descarga con streamlink, remux+faststart con ffmpeg (mismos flags que `run_ffmpeg_fix`), comprime con HandBrake solo si supera `TWITCH_COMPRESS_MIN_SIZE_GB` (mismo preset), copia a OneDrive, sube a Piero (mismo patrón rsync que `upload-lives.sh`), genera portada, registra la parte en el manifiesto (opt-out con `--no-register-manifest`), y al final imprime la URL pública de Piero. El nombre final lo escribe el usuario a mano — VK reporta títulos genéricos ("test"), así que normalmente es el título de Twitch + `_vk`.

Tests: `test_vk_vod_manual.py`, 22 casos nuevos (nombres/rutas, registro de manifiesto, detección de procesos activos, `cleanup` y `fetch` de punta a punta con subprocess mockeado — cero red/SSH real).

### Aviso automático de multi-parte (`TELEGRAM_NOTIFY_VK_MULTIPART`)

Se evaluó automatizar el flujo completo (detectar el corte, buscar el VOD, reemplazar) pero el paso de "encontrar el VOD correcto sin intervención humana" no es viable sin la API de listado (ver hallazgo arriba). En su lugar, `handle_live_stream()` agenda un chequeo (`threading.Timer`, daemon) para `piero_part_continuation_minutes + 5s` después de cada parte de VK: si para entonces no llegó una parte más con el mismo título (es decir, la sesión ya cerró) y hubo más de una parte en total, notifica por Telegram **una sola vez** con los comandos de `vk-vod-manual.py` ya armados (`cleanup` con todas las partes, `fetch` con el nombre final listo) — al usuario solo le queda pegar la URL del VOD. Cada parte nueva agenda su propio chequeo y automáticamente vuelve obsoleto el anterior (compara contra `_last_recorded_session` al momento de disparar); solo el último chequeo agendado encuentra el estado sin cambios y llega a notificar, así que nunca se manda más de un aviso por sesión sin importar cuántas partes hubo. Requiere `PIERO_UPLOAD_ENABLED=true` (si no hay nada en Piero, no hay nada que limpiar) y respeta el flag `TELEGRAM_NOTIFY_VK_MULTIPART` (default `true`). Solo aplica a VK — Twitch nunca agenda este chequeo.

Tests: 87 → 93 casos (dentro de `test_vk_support.py`) + 22 en `test_vk_vod_manual.py` = 115 en total.

## Notificaciones públicas vs técnicas (18-sep-2026)

La gente que sigue los directos se quejó de "mucho spam" en el chat de Telegram. Investigando el problema completo (pedido explícito: listar TODO lo que llega a ese chat antes de tocar nada) salieron dos hallazgos:

1. **`kala-bot`** (repo separado, `/Users/gabriel/Developer/kala-apps/kala-bot`) manda al **mismo bot, chat y topic de Telegram** que este downloader — confirmado comparando `TELEGRAM_BOT_TOKEN`/`TELEGRAM_CHAT_ID`/thread de ambos `.env` sin imprimir los valores reales (solo comparación booleana). Manda "🔴 EN DIRECTO"/offline de Twitch (EventSub, una vez por stream real, sin relación con las partes de VK) y opcionalmente recordatorios de horario y avisos de YouTube.
2. **`VK_NOTIFICATIONS_ENABLED=false`** en el `.env` real apaga *todas* las notificaciones VK del downloader — incluida `multipart_detected` del incidente anterior, que nunca llegó a mandarse la noche del 17-sep aunque el mecanismo interno funcionó bien. No es un bug, es una consecuencia de ese flag; queda anotado por si algún día se quiere replantear.

**Decisión (con Gabriel) sobre qué es "público" (le sirve a la audiencia) vs "técnico" (solo a él)**: público = `archive_copied`/`archive_moved` (OneDrive), `piero_upload_done` (Piero), y del lado de `kala-bot`: en vivo/offline de Twitch, videos/Shorts de YouTube, recordatorio de horario. Todo el resto —absolutamente todos los errores incluidos— es técnico.

Se evaluó consolidar los avisos técnicos en un solo mensaje por directo en vez de uno por sub-evento, pero se descartó: no hay un punto natural de "esto ya terminó" sin agregar un timeout (y si algo falla a mitad de camino, el mensaje consolidado nunca se manda), y como el canal técnico solo lo lee Gabriel, no hay audiencia a la que protegerle el ruido — el costo de la espera no se justifica.

**Implementación**: cada notificación ahora lleva una `audience` (`"public"` o default `"technical"`). Nuevo `TELEGRAM_TECH_MESSAGE_THREAD_ID` (opcional): si no se configura, lo técnico cae en el mismo topic de siempre — cambio no disruptivo por default, solo se activa si Gabriel crea el topic nuevo y configura el ID. `archive_copied`/`archive_moved` salieron de `TELEGRAM_NOTIFY_POST_TASKS` (que ahora es 100% técnico: chat/VOD descargado, compresión, `post_stream_vod_not_found`) a su propio flag `TELEGRAM_NOTIFY_ARCHIVE`, porque antes no había forma de activar uno sin el otro. `piero_upload_done` ya tenía flag propio, solo se le agregó `audience="public"`. `multipart_detected` queda técnico (trae comandos de terminal, no tiene sentido para la audiencia).

Mismo mecanismo espejado en `kala-bot`: `TelegramClient.sendMessage(text, { audience })` (default `"public"`, ya que ahí la mayoría de los llamados —live/offline/schedule/YouTube— son públicos), nueva `TELEGRAM_TECH_THREAD_ID`, y `sendLifecycle`/`sendError` pasan `audience: "technical"`. Ese repo no tiene suite de tests (solo `node --check`); se verificó el ruteo con un smoke test manual (mock de `fetch`) antes de commitear, no versionado.

Tests: 93 → 100 casos en `test_vk_support.py` (nueva clase `TelegramAudienceRoutingTests`, 7 casos: ruteo público/técnico con y sin topic técnico configurado, default de `notify()`, `archive_copied` con su flag propio, y que `piero_upload_done` sea público). 115 → 122 en total.

**Bug encontrado en el camino, no relacionado**: el bug de deploy quedó al aire un rato — `notifyLive` de `kala-bot` empezó a fallar en producción con `"Bad Request: message thread not found"` porque `TELEGRAM_THREAD_ID` en el `.env` del server tenía un ID viejo (`9011`) que ya no correspondía a ningún topic real, mientras `TELEGRAM_TECH_THREAD_ID` sí apuntaba bien al topic correcto (`7761`, el antiguo "notificaciones" renombrado a "spam tech"). Se diagnosticó por `ssh` comparando valores sin imprimirlos (booleanos: coincide/no coincide) y confirmando con `journalctl -u kala-bot.service` el error completo. Corregido a mano (`TELEGRAM_THREAD_ID=9009`, el topic nuevo de "notificaciones") en ambos `.env` — no requirió cambio de código, solo config.

## Reintentos con backoff para la subida a Piero (25-sep-2026)

Dos incidentes reales en 3 días (21 y 24-sep-2026): el `rsync` a Piero se cortaba a mitad de una subida grande con `"Connection ... closed by remote host"` / `rsync: [sender] write error: Broken pipe (32)` / exit 255. Diagnosticado con `ssh piero` directo: 54 días de uptime (no fue un reinicio), sin `ClientAliveInterval` configurado (no es un timeout intencional de sshd), pero el log de sshd mostraba sesiones abriéndose/cerrándose muy rápido — consistente con el túnel de Cloudflare (decisión del dueño del server Piero) reconectando. Fuera del alcance de este repo arreglar la infraestructura de Piero; sí tiene sentido hacer la subida resiliente a estos cortes transitorios.

**Antes**: un fallo de `rsync` requería que Gabriel reiniciara el servicio a mano para que `recover_pending_piero_uploads()` (la recuperación pensada para crashes del proceso) lo reintentara.

**Ahora**: `_upload_to_piero()` delega el `mkdir`+`rsync` a `_rsync_to_piero_with_retry()`, que reintenta en el mismo proceso con backoff exponencial (`PIERO_UPLOAD_RETRY_DELAY_SECONDS × 2^(intento-1)`, default `15s` → 15s, 30s..., hasta `PIERO_UPLOAD_RETRY_MAX` intentos, default `3`) antes de propagar el error. Como `rsync` ya corre con `--partial`, cada reintento retoma la transferencia donde quedó en vez de reenviar el archivo entero — barato incluso para archivos de varios GB. Si se agotan los intentos, el comportamiento de siempre sigue intacto: se notifica `piero_upload_error` y la entrada queda en `piero-pending-uploads.json` para recuperarse en el próximo reinicio — el reintento en caliente es una capa extra, no un reemplazo de esa red de seguridad.

Tests: 100 → 104 en `test_vk_support.py` (nueva clase `PieroUploadRetryTests`: éxito tras un fallo transitorio, backoff exponencial exacto, respeta `--piero-upload-retry-max`, y la cola de pendientes sigue funcionando una vez agotados los reintentos). 122 → 126 en total. Gotcha real encontrado al escribirlos: los tests existentes que simulaban un fallo de `rsync` sin mockear `time.sleep` pasaron a tardar ~45s cada uno (reintentos reales) — hubo que agregarles `patch.object(downloader.time, "sleep")`.

## El aviso de multi-parte nunca llegaba: `VK_NOTIFICATIONS_ENABLED` lo silenciaba (5-oct-2026)

Incidente real: VK se cortó en 2 partes el 5-oct-2026 (y antes, el 19, 20, 21, 23, 24 y 30-sep — una racha de cortes sin que Gabriel se enterara de ninguno por Telegram). La numeración y la herencia del título de Twitch funcionaron perfecto en los 8 casos (confirmado en Piero: partes bien numeradas, título correcto) — el problema era que **`multipart_detected` nunca se mandaba**.

**Causa raíz**: `VkRecorder.__init__` arma `vk_cfg` con `telegram_notifications_enabled = cfg.telegram_notifications_enabled AND cfg.vk_notifications_enabled`. Con `VK_NOTIFICATIONS_ENABLED=false` en producción (flag viejo, de antes de esta feature, pensado para no duplicar el "VK está en vivo" ya cubierto por Twitch), `TelegramNotifier(vk_cfg).enabled` quedaba en `False` para **toda** notificación de VK — incluida `multipart_detected`, que sí requiere acción manual y no es ruido rutinario. Sin error, sin log: `notify()` simplemente no mandaba nada.

**Decisión con Gabriel**: en vez de prender `VK_NOTIFICATIONS_ENABLED` entero (lo que también destaparía `piero_upload_done`/`archive_copied` —ambos "públicos"— una vez por cada parte mala, ruido real en noches de varios cortes) o ensanchar la regla a "toda notificación técnica ignora el flag" (hubiera destapado errores VK y `post_tasks` también, que Gabriel no pidió), se acotó el bypass a una sola notificación: solo `multipart_detected` ignora `VK_NOTIFICATIONS_ENABLED`. Todo lo demás de VK sigue exactamente igual de apagado que antes.

**Implementación**: `VkRecorder.__init__` guarda `self._multipart_alert_notifier = TelegramNotifier(cfg)` — usando el `cfg` ORIGINAL, antes del `replace()` que reduce `telegram_notifications_enabled`. `notify()`/`notify_template()` ganaron un parámetro opcional `notifier` (si no se pasa, usan `self.notifier` como siempre); `_notify_if_multipart_session_ended()` pasa `notifier=self._multipart_alert_notifier`. Sigue respetando `TELEGRAM_NOTIFICATIONS_ENABLED` (el interruptor general) y `TELEGRAM_NOTIFY_VK_MULTIPART` — solo ignora específicamente `VK_NOTIFICATIONS_ENABLED`.

**Recuperación de esa noche**: limpiado con `vk-vod-manual.py cleanup` + `fetch` (procesos activos revisados primero — el único HandBrakeCLI corriendo era el de Twitch, sin sufijo `_vk`, no se tocó) usando el VOD real que Gabriel pasó. Quedó pendiente limpiar el corte de 5 partes del 30-sep-2026, todavía sin tocar al momento de escribir esto.

Tests: 126 → 128 en `test_vk_support.py` (2 casos nuevos en `TelegramAudienceRoutingTests`: `recorder.notifier.enabled` sigue en `False` pero `recorder._multipart_alert_notifier.enabled` da `True` con `VK_NOTIFICATIONS_ENABLED=false`; y un envío real end-to-end — `requests.post` sí se llama — pese a ese flag apagado).

## El aviso de multi-parte traía comandos incorrectos (13-dic-2026)

"redbreake test" se grabó en 10 partes, en dos sesiones separadas por ~15 min (más que la ventana de continuación). Llegaron dos avisos, con dos errores:

1. **Partes equivocadas**: el segundo listaba `(1)`-`(4)`, pero las reales eran `(7)`-`(10)`. Los nombres se rearmaban desde un conteo por sesión, mientras que el manifiesto sigue numerando por fecha+título. Ejecutarlo habría borrado partes de la primera sesión. Ahora `_last_recorded_session` guarda `part_names`, los nombres realmente reservados, y `fetch` sugiere el primero de esa sesión.
2. **Python equivocado**: decía `python3` (el del sistema, sin `python-dotenv`). Ahora usa `.venv/bin/python3`, relativo a la raíz del repo. Los nombres van con `shlex.quote`, porque en zsh un `!` entre comillas dobles dispara la expansión de historial.

## Estrategia de commit sugerida

Primero revisar que no haya cambios ajenos. Para el soporte VK:

```bash
git add \
  .env_example \
  README.md \
  cleanup-recorded.py \
  kala-stream-download.py \
  telegram_templates/README.md \
  test_vk_support.py \
  docs/vk-multiplatform-recording-plan.md

git diff --cached --check
git diff --cached --stat
git commit -m "feat: add optional VK live recording support"
```

Si se decide aislar publicación/portadas:

```bash
git add upload-lives.sh
git diff --cached --check
git commit -m "feat: automate VOD upload and poster generation"
```

El usuario ejecuta manualmente staging, commit, tags y push.

## Rollback

Rollback funcional inmediato, sin eliminar archivos:

```env
VK_ENABLED=false
VK_NOTIFICATIONS_ENABLED=false
```

Reiniciar el proceso con esa configuración devuelve el comportamiento a Twitch únicamente.

Rollback de código:

1. revertir mediante un commit nuevo el commit de soporte VK;
2. conservar grabaciones ya generadas;
3. no borrar recursivamente `recorded/vk/` ni `processed/vk/`;
4. revisar manualmente cualquier limpieza posterior.

Nunca usar `git reset --hard` para esta operación y nunca eliminar `.env`.

## Checklist para continuar con otra IA

1. Leer este documento completo.
2. Leer `README.md`, `.env_example`, `kala-stream-download.py`, `cleanup-recorded.py`, `test_vk_support.py` y `telegram_templates/README.md`.
3. Ejecutar `git status --short` antes de editar, por si hay cambios sin commit.
4. No imprimir ni modificar `.env` salvo petición explícita del usuario.
5. Confirmar si el objetivo actual es grabación VK, despliegue, limpieza o publicación al NAS; son etapas distintas.
6. Mantener `VK_ENABLED=false` como valor predeterminado.
7. No eliminar aislamiento de rutas ni el prefijo `vk_`.
8. No activar notificaciones VK sin confirmación.
9. Probar primero sin red mediante mocks.
10. Antes de un piloto real, acordar ventana, canal, espacio disponible y forma de detener/reiniciar el proceso.
11. Tras cada etapa, actualizar “Estado actual” y registrar evidencia de pruebas.

Prompt sugerido para continuar:

```text
Trabaja en /Users/gabriel/Developer/kala-apps/kala-stream-downloader.
Lee docs/vk-multiplatform-recording-plan.md completo y revisa el working tree antes de editar. El soporte VK y la subida a Piero están en producción. Lee también AGENTS.md. No imprimas .env ni secretos. Mantén Twitch compatible, VK opcional por defecto, rutas aisladas y nombres sin sobrescritura. Indica el estado real de la etapa solicitada, ejecuta las pruebas proporcionales y actualiza el plan con la evidencia.
```
