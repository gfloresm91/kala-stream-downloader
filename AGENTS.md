# AGENTS.md

Guía de orientación para cualquier IA (Claude, Codex, Cursor, etc.) que trabaje en este repo. Léela completa antes de tocar código. Para el detalle histórico de la feature VK/Piero (decisiones, riesgos, etapas), ver [docs/vk-multiplatform-recording-plan.md](docs/vk-multiplatform-recording-plan.md) — este archivo es la orientación general del proyecto, ese otro es el registro vivo de una feature específica.

## Qué es esto

Herramienta personal de un solo usuario (Gabriel) que corre 24/7 como servicio en su Mac: monitorea canales de **Twitch** y opcionalmente **VK Video Live**, graba los directos con `streamlink`, los repara/procesa con `ffmpeg`, opcionalmente los comprime con `HandBrakeCLI`, los archiva a OneDrive, y opcionalmente los sube automáticamente a un NAS propio ("Piero") con generación de portadas. Notifica todo por Telegram.

No es una librería ni un producto para terceros — es infraestructura personal en producción. Trátalo como tal: los cambios corren contra grabaciones reales de directos reales, no hay entorno de staging.

## Mapa del repo

| Archivo | Rol |
|---|---|
| `kala-stream-download.py` | Todo el downloader: `TwitchRecorder`, `VkRecorder(TwitchRecorder)`, config, CLI, notificaciones, subida a Piero. Un solo archivo grande, ~2900 líneas. |
| `cleanup-recorded.py` | Borra archivos viejos de `recorded/`/`processed/` (con soporte `--include-vk`). |
| `upload-lives.sh` | Herramienta **manual** de rsync+portadas a Piero (predecesora de la subida automática integrada). Se mantiene para backfill/reprocesos puntuales. |
| `vk-vod-manual.py` | Herramienta **manual** para recuperar un directo de VK grabado en varias partes (corte de streamlink/CDN): `cleanup` borra los artefactos de las partes malas (Upload, OneDrive, Piero y portadas; el contador de partes no baja) y `fetch <url-del-vod> <nombre>` descarga el VOD completo desde VK y repite el mismo pipeline (faststart, compresión condicional, OneDrive, Piero, portada). Ver incidente del 17-sep-2026 en el doc de VK. |
| `test_vk_support.py` | Suite de tests del downloader principal (unittest, sin red real, todo mockeado). |
| `test_vk_vod_manual.py` | Suite de tests de `vk-vod-manual.py` (mismo criterio: sin red/SSH real). |
| `telegram_templates/*.txt` | Textos de notificaciones, editables sin tocar código. Ver sección de templates más abajo. |
| `docs/vk-multiplatform-recording-plan.md` | Bitácora viva de la feature VK+Piero: decisiones, riesgos, etapas, evidencia de tests. Actualízalo cuando cierres una etapa o tomes una decisión de diseño no obvia. |
| `docs/designs/` | Diseños aprobados con EGM, con índice en su `README.md`. Ver sección EGM. |
| `.claude/settings.json` | Declara el plugin EGM para Claude Code. |
| `.env` / `.env_example` | Config real (con secretos, nunca se versiona) / plantilla pública. |
| `Fast 1080p60.json` | Preset de HandBrake usado para compresión. |

## Arquitectura en una imagen

```
main()
├── thread principal: TwitchRecorder.run()   (obligatorio, siempre corre)
│   loopcheck() → handle_live_stream() → _process_recording()
│                                          ├── run_ffmpeg_fix()         (faststart SIEMPRE, con o sin compresión)
│                                          ├── compress_processed_file(on_ready=...)  (condicional por TWITCH_COMPRESS_MIN_SIZE_GB)
│                                          ├── archive_processed_file()  (OneDrive, opcional TWITCH_ARCHIVE_GROUP_BY_DATE)
│                                          ├── upload_to_piero()         (opcional, PIERO_UPLOAD_ENABLED)
│                                          └── start_post_stream_tasks() (chat/VOD, solo Twitch)
└── thread daemon: VkRecorder.run()          (opcional, VK_ENABLED)
    loopcheck() PROPIO; handle_live_stream() y el resto, heredados de TwitchRecorder
```

`VkRecorder` hereda casi todo de `TwitchRecorder` y sobreescribe: el ciclo `loopcheck()` (un cambio en el de Twitch no llega a VK: hay que hacerlo en ambos), detección (`streamlink --json` en vez de Twitch API), comando de grabación, rutas (`recorded/vk/<canal>/`), nombres (prefijo `vk_`), y desactiva chat/VOD. Comparte compresión, archivado y subida a Piero con Twitch — si tocas esos métodos, siempre verifica el impacto en ambas plataformas.

## Config y `.env` — reglas estrictas

- **Nunca imprimas ni pegues el contenido de `.env` en la conversación.** Contiene tokens reales (Twitch, Telegram). Si necesitas verificar algo, lee el archivo con la herramienta de lectura para tu propio análisis, pero no lo repitas al usuario salvo que pregunte por una variable puntual no sensible.
- **Nunca edites `.env` sin que el usuario lo pida explícitamente.** Sí puedes (y debes) decirle exactamente qué variables cambiar.
- Todo feature nuevo se agrega **opt-in con default que preserva el comportamiento anterior** (`_ENABLED=false`, umbral en `0` = desactivado, etc.). Es el patrón de cada feature de este repo (VK, agrupado por fecha, umbral de compresión, subida a Piero). Las únicas excepciones son tres ajustes que ya vienen activos y están registrados en la bitácora de VK: `PIERO_PART_CONTINUATION_MINUTES=10`, `PIERO_UPLOAD_RETRY_MAX=3` y `TELEGRAM_NOTIFY_VK_MULTIPART=true`. También están siempre activas, por decisión del usuario del 25-dic-2026, las protecciones de [docs/designs/recuperacion-tras-caidas.md](docs/designs/recuperacion-tras-caidas.md) (salvo `RECORDING_RECOVERY_ENABLED`, de una fase pendiente). Una excepción nueva requiere el visto bueno del usuario y quedar registrada.
- `.env` se carga una sola vez al arrancar (`load_dotenv()` en `main()`). **Cualquier cambio en `.env` requiere reiniciar el proceso** para tomar efecto — ver sección de despliegue.

## Cómo correr y probar

```bash
cd /Users/gabriel/Developer/kala-apps/kala-stream-downloader
source .venv/bin/activate   # opcional, el venv ya existe
python3 -m py_compile kala-stream-download.py cleanup-recorded.py vk-vod-manual.py test_vk_support.py test_vk_vod_manual.py
python3 -m unittest -v test_vk_support.py test_vk_vod_manual.py
```

154 tests al momento de escribir esto (127 del downloader + 27 de `vk-vod-manual.py`), cero red real, cero SSH real — todo con `unittest.mock`. Si agregas una feature, agrégale tests en el mismo estilo antes de darla por terminada.

**Gotcha de test nuevo (25-sep-2026)**: si simulas un fallo de `subprocess.run` para el rsync a Piero, la subida ahora reintenta con `time.sleep()` real de por medio (backoff exponencial) — sin `patch.object(downloader.time, "sleep")` el test sigue pasando pero tarda ~45s de más por caso. Revisa `PieroUploadRetryTests` como referencia.

**Subidas simuladas**: después del `rsync`, la subida ejecuta `stat` en Piero y compara tamaño y fecha con el archivo local. Usa `FakePiero` en `test_vk_support.py`, que ya responde a esa consulta; un `subprocess.run` simulado sin esa respuesta cuenta como fallo y entra en los reintentos.

**Gotcha de test recurrente** (lo cometí dos veces en este proyecto): con `with TemporaryDirectory() as temp_dir:`, cualquier aserción que lea archivos (`.is_file()`, `.read_bytes()`, `.read_text()`) debe quedar **dentro** del bloque `with`. Fuera de él, el directorio ya se borró y la aserción falla con `FileNotFoundError` aunque la lógica de producción esté bien. Revisa la indentación con cuidado.

Patrones ya establecidos en `test_vk_support.py` que conviene reutilizar:
- `build_test_config(root_path, *extra_args)` — helper de módulo para construir un `Config` de test sin repetir boilerplate.
- `_SyncThread` — reemplaza `threading.Thread` para correr el target sincrónicamente y de forma determinista cuando el código bajo test lanza threads en background (compresión, subida a Piero).
- Mockear siempre `subprocess.run`/`subprocess.Popen`, nunca dejar que un test dispare `streamlink`/`ffmpeg`/`ssh`/`rsync` reales.

## Despliegue: es un LaunchAgent, no un script suelto

El downloader corre 24/7 vía macOS LaunchAgent:

```bash
launchctl kickstart -k gui/$(id -u)/com.kala.stream-downloader
```

Ese es el único comando correcto para reiniciar — nunca matar el proceso a mano y relanzarlo manualmente. El plist (`~/Library/LaunchAgents/com.kala.stream-downloader.plist`) tiene `KeepAlive=true` y `RunAtLoad=true`, así que también se autorecupera ante un crash.

**El plist versionado vive en [deploy/com.kala.stream-downloader.plist](deploy/com.kala.stream-downloader.plist)** — es la fuente de verdad. Si hay que recrear el LaunchAgent (reinstalar, otra Mac), instálalo desde ahí:

```bash
cp deploy/com.kala.stream-downloader.plist ~/Library/LaunchAgents/com.kala.stream-downloader.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.kala.stream-downloader.plist
```

**Gotcha real encontrado el 13-sep-2026, ya corregido en este archivo — no lo pierdas si editas el plist:** `ssh piero` usa un `ProxyCommand cloudflared access ssh --hostname %h` (`~/.ssh/config`), y `cloudflared` vive en `/opt/homebrew/bin` (Homebrew). El `PATH` por defecto de un LaunchAgent es el mínimo del sistema (`/usr/bin:/bin:/usr/sbin:/sbin`), que **no incluye Homebrew**. Sin el bloque `EnvironmentVariables` con ese `PATH`, cualquier `ssh`/`rsync` que lance el downloader (o sea, toda la subida a Piero) falla con `exec: cloudflared: not found` y `exit status 255` — un error silencioso: el downloader sigue grabando y procesando normal, solo la subida a Piero falla, y sin revisar `logs/piero-upload.log` no se nota. Si el plist se recrea a mano sin copiar el bloque `EnvironmentVariables`, este bug vuelve exactamente igual.

Una edición de plist **no** se aplica con `kickstart`, hace falta recargarlo completo:
```bash
launchctl bootout gui/$(id -u)/com.kala.stream-downloader
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.kala.stream-downloader.plist
```

Logs:
- `logs/kala-stream-downloader.log` — todo el downloader (detección, grabación, procesado). El estado offline se anota al empezar y luego cada 15 minutos (`OFFLINE_LOG_INTERVAL_SECONDS`), no en cada consulta. No tiene rotación: lo escribe `launchd` desde la salida del proceso.
- `logs/piero-upload.log` — dedicado solo a la subida a Piero, separado a propósito para no mezclar.
- `logs/piero-upload-manifest.json` — contador de partes por fecha+título+plataforma, no es un log legible.
- `logs/piero-pending-uploads.json` — cola de subidas a Piero pendientes, que se retoman al arrancar. Tampoco es un log.

Los logs y los mensajes de Telegram pasan por `redact_secrets()`, que reemplaza por `***` los secretos registrados en `build_config()`. Si agregas una credencial nueva, súmala a esa llamada de `register_secrets()`.

Antes de reiniciar en medio de una sesión, comprueba que no haya nada en vuelo:
```bash
ps aux | grep -iE "streamlink|handbrakecli" | grep -v grep
```
Si hay un `streamlink` grabando o un `HandBrakeCLI` comprimiendo, espera a que termine. **Reiniciar corta la grabación en curso**: `streamlink` corre en el mismo grupo de procesos que el servicio, y `launchd` cierra ese grupo completo (el plist no define `AbandonProcessGroup`). Solo `HandBrakeCLI` sobrevive, porque se lanza con `start_new_session=True`. Una grabación cortada así conserva su archivo en `recorded/`, pero nadie la procesa después.

**Riesgo confirmado (13-sep-2026):** si reinicias el servicio mientras `HandBrakeCLI` está comprimiendo, la compresión sigue viva (queda detached, `start_new_session=True`), pero el hilo que la esperaba para disparar la subida a Piero muere con el proceso viejo — nadie sube ese archivo automáticamente cuando termine. Desde entonces existe la cola `logs/piero-pending-uploads.json`: al arrancar, `recover_pending_piero_uploads()` retoma lo pendiente. **No lo subas también a mano sin revisar antes `logs/piero-upload.log`**, o quedará duplicado con otro número de parte. **Defecto conocido (25-dic-2026):** esa recuperación solo comprueba que el comprimido exista, no que esté terminado, así que reiniciar durante una compresión puede publicar un video incompleto. Ver D11 en `2026-12-25_DRIFT_REPORT.md`.

## Subida manual a Piero (cuando la automática no corrió)

Si tienes un archivo que debería haberse subido a Piero pero no lo hizo (reinicio a mitad de compresión, o un directo grabado/descargado fuera del pipeline normal), usa el código real del proyecto en vez de reinventar la lógica de nombres/manifiesto:

```python
import importlib.util, sys
from pathlib import Path

REPO = Path("/Users/gabriel/Developer/kala-apps/kala-stream-downloader")
spec = importlib.util.spec_from_file_location("kala_stream_download", REPO / "kala-stream-download.py")
downloader = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = downloader
spec.loader.exec_module(downloader)

downloader.load_dotenv(REPO / ".env")
cfg = downloader.build_config(downloader.build_parser().parse_args([]))

recorder = downloader.TwitchRecorder(cfg)   # usa VkRecorder(cfg) si el contenido es de VK, no TwitchRecorder — el platform decide el sufijo _vk y la clave del manifiesto
recorder.run_piero_upload(Path("/ruta/al/archivo.mp4"), "YYYYMMDD", "Título del stream")
```

**Si llegó el aviso `publish_name_conflict`**, en Piero ya hay otro video con ese nombre y el nuevo no se subió. Comprueba qué nombres hay en la carpeta de Piero y súbelo con uno libre, indicándolo completo (con `_vk` si es de VK):

```python
recorder.run_piero_upload(
    Path("/ruta/al/archivo.mp4"), "YYYYMMDD", "Título del stream",
    display_name="YYYYMMDD_Título del stream (3).mp4",
)
```

Renombra igual la copia de OneDrive, para que los nombres coincidan. No uses `cleanup` con el nombre en conflicto: borraría el video ya publicado.

**Cuidado real ya cometido**: usar `TwitchRecorder` para subir contenido de VK (o viceversa) no falla — sube igual, pero con la plataforma equivocada: sin sufijo `_vk`, y further, puede chocar con el contador de partes de la OTRA plataforma en el manifiesto si coinciden fecha+título (pasó el 13-sep-2026, terminó subiendo como `(2)` en vez de `_vk`). Verifica siempre qué clase corresponde antes de correrlo, y revisa `logs/piero-upload.log` después para confirmar el nombre final.

Si compilar antes es necesario (archivo > `TWITCH_COMPRESS_MIN_SIZE_GB`), corre `HandBrakeCLI` a mano con el mismo preset (`Fast 1080p60.json`) antes del paso anterior, o encadénalo en el mismo script — el comprimido ya sale con faststart por el preset, no hace falta un paso extra para eso.

Para saber si un cambio de `.env` ya fue tomado por el proceso corriendo: compara `stat -f "%m" .env` contra el `STARTED` del proceso en `ps aux`. Si `.env` es más reciente, hace falta reiniciar.

## Sistemas externos

- **Piero** (NAS propio): alias SSH `piero`, ya configurado sin password (`ssh piero` funciona en batch mode). Ruta base `/archive/drive`, estructura `AÑO/MM - MES/`. Generador de portadas en `/home/piero/tools/generate-vod-posters.py` (acepta ruta absoluta como argumento posicional). Público de solo lectura en `https://drive.kala-vods.com/` (todo el árbol de `/archive/drive`, sin autenticación) — verificado en vivo, no asumido.
- **OneDrive**: la carpeta de archivado (`TWITCH_ARCHIVE_PROCESSED_PATH`) está sincronizada por el cliente nativo de OneDrive. El downloader solo copia el archivo local; la subida a la nube la hace OneDrive por su cuenta, fuera de nuestro control.
- **Telegram**: notificaciones opcionales, granulares por tipo de evento (`TELEGRAM_NOTIFY_*`) y ahora también por plataforma (ver templates). Desde el 18-sep-2026, también por audiencia: cada `notify_template(...)` lleva `audience="public"` (solo `archive_moved`/`archive_copied`/`piero_upload_done` — lo que le sirve a la audiencia) o el default `"technical"` (todo el resto). Lo técnico va a `TELEGRAM_TECH_MESSAGE_THREAD_ID` si está configurado; si no, cae en el mismo topic de siempre. `kala-bot` (repo separado, mismo bot/chat/topic) tiene el mismo mecanismo (`TELEGRAM_TECH_THREAD_ID`, opción `audience` en `sendMessage`) para `sendLifecycle`/`sendError`.
- **`VkRecorder._multipart_alert_notifier`** (5-oct-2026): notifier aparte, construido con el `cfg` ORIGINAL (antes del `replace()` que hace `telegram_notifications_enabled = telegram_notifications_enabled AND vk_notifications_enabled`). Solo lo usa `multipart_detected` — `notify_template(..., notifier=self._multipart_alert_notifier)` — para que ese aviso llegue aunque `VK_NOTIFICATIONS_ENABLED=false` silencie el resto de notificaciones VK. Causa real: ese flag estuvo apagado semanas en producción y nadie se enteró de varios cortes multi-parte reales porque el aviso se enviaba "exitosamente" a un notifier que internamente nunca manda nada (`TelegramNotifier.enabled` en `False`, sin error ni log). Si agregas OTRO aviso que deba ignorar `VK_NOTIFICATIONS_ENABLED`, reusa el mismo patrón — no asumas que todo lo "técnico" debe bypassearlo, es explícito por evento.

## Templates de Telegram

Cada evento tiene un `.txt` genérico (ej. `live.txt`) compartido por Twitch y VK. Si existe `vk_<evento>.txt`, se usa ese en vez del genérico **solo para VK** (mismo mecanismo funcionaría con `twitch_<evento>.txt` si algún día hace falta). No dupliques todos los templates a la fuerza — solo crea el override si el texto debe diferir. La lógica de fallback vive en `TelegramTemplateRenderer.load_template()`.

## Convenciones de diseño ya establecidas (no las rompas sin razón)

1. **Aislamiento VK/Twitch**: rutas separadas (`recorded/vk/<canal>/`), prefijo `vk_` en nombres. Nunca mezclar ni permitir que una colisión de nombre sobreescriba silenciosamente (usar los helpers `make_safe_unique_file`/`make_unique_file` ya existentes).
2. **Nomenclatura interna vs. nomenclatura de publicación son cosas distintas**: el nombre en `processed/` lleva timestamp para garantizar unicidad; el nombre "limpio" (`piero_display_name()`, `fecha_título (N)[_vk].mp4`, **siempre numerado, incluida la parte 1**) se arma solo desde fecha+título, nunca desde el nombre del artefacto local. Se reserva **una sola vez por directo, en `handle_live_stream()`** (thread secuencial de detección, sin competencia entre segmentos) y se pasa ya resuelto (`clean_name`) a través de `start_recording_processing` → `process_recording` → `_process_recording`. **Nunca lo vuelvas a pedir dentro de `_process_recording()` o de la subida a Piero** — eso fue exactamente el bug real del 13-sep-2026: pedirlo en el thread de background per-segmento hace que el orden dependa de qué segmento termina de procesarse primero (uno chico puede adelantar a uno grande que empezó antes), no de cuándo se grabó cada uno.
3. **Multi-parte**: el código no puede saber cuántas partes tendrá un directo cortado/reconectado. Solo automatiza `(N)` correlativo; el formato `(N-M)` con el total es ajuste manual del usuario.
4. **Fallos de un paso no deben destruir el original**: compresión, archivado y subida a Piero solo *copian* — nunca mueven ni borran el `recorded_file`/`processed_file` salvo éxito explícito en modo `move`. Un fallo de portada en Piero no es un fallo de subida.
5. **Todo feature nuevo, opt-in con default = comportamiento anterior** (excepciones registradas en "Config y `.env`").
6. **JSON compartido entre procesos (`piero-upload-manifest.json`, `piero-pending-uploads.json`) siempre con `locked_json_file()`** (usa `fcntl.flock`, no solo `threading.Lock`) — el servicio automático y un script manual pueden tocarlo a la vez, como pasó el 13-sep-2026. El bloqueo va en `<archivo>.lock` y `save()` reemplaza el archivo en un solo paso: nunca los escribas directamente. Un JSON dañado o vacío no equivale a `{}`: se conserva como `<archivo>.damaged-<fecha>` y llega el aviso `state_file_damaged`. El contador se restaura desde `.bak`; la cola empieza vacía.
7. **Nunca reemplazar un video publicado**: la subida usa `rsync --ignore-existing` y después compara tamaño y fecha con el remoto. Si es otro video, no sube, avisa y no elige otro nombre. Solo reemplazan `vk-vod-manual.py fetch --force` y `upload-lives.sh`.

## EGM (Elephant-Goldfish Model)

El agente con contexto (elefante) redacta el diseño. Revisores con contexto limpio (goldfish) lo examinan sin conocer la conversación. El usuario decide y aprueba.

**Cuándo usarlo:**

- Correcciones pequeñas, textos de templates y documentación: directo o con `egm-lite`.
- Cambios en el pipeline de procesamiento (`_process_recording`, compresión, archivado, subida a Piero), detección y reconexión, nombres o numeración de partes, manifiestos JSON compartidos, borrado de archivos, credenciales o LaunchAgent: usar EGM antes de escribir código.

**Cómo invocarlo:**

- Claude Code: `.claude/settings.json` declara el plugin. Usar `/egm:egm` o el skill específico, por ejemplo `/egm:egm-review design_draft.md`.
- Codex: seleccionar el skill EGM equivalente.

| Etapa | Skill | Resultado |
|---|---|---|
| Explorar una idea | `egm-brainstorm` | `concepts_brief.md` |
| Redactar | `egm-draft` | `design_draft.md` y, al aprobarse, `docs/designs/<tema>.md` |
| Revisar | `egm-review` | Informes `*_report.md` en la raíz |
| Resolver hallazgos | `egm-resolve` | Diseño corregido |
| Contrastar con el código | `egm-drift-report` | `YYYY-MM-DD_DRIFT_REPORT.md` |

Convenciones, iguales a las de `lolweapon-resubidos-web` y `kala-bot`:

- Versionar `docs/designs/`, `design_draft.md`, `discussion_summary.md` y los `DRIFT_REPORT`.
- No versionar los siete informes intermedios de revisión listados en `.gitignore`.
- Registrar cada diseño aprobado en `docs/designs/README.md`.
- No implementar un diseño hasta que el usuario lo apruebe.
- Una crítica hecha en la misma conversación no cuenta como revisión goldfish.
- Los diseños e informes nunca incluyen valores de `.env`.

`docs/vk-multiplatform-recording-plan.md` sigue siendo la bitácora de VK y Piero. Las features nuevas van en `docs/designs/`.

## Git

- El usuario hace `git add`/`commit`/`push` manualmente casi siempre; cuando pide "el paso a paso", dáselo con `git add <archivos explícitos>` (nunca `-A`/`.`), y confirma que `.env` no quede staged antes de comitear.
- El repo ya tiene remoto configurado (`origin` → GitHub, rama `main` con upstream). Un `git push` simple alcanza salvo que se indique lo contrario.
- Antes de cualquier operación destructiva (`reset --hard`, `checkout .`, etc.) corre `git status` primero — regla general, no específica de este repo.

## Si vas a tocar el pipeline de procesamiento

Antes de cambiar `_process_recording`, `compress_processed_file`, `archive_processed_file` o `upload_to_piero`, ten presente que:
- `compress_processed_file()` acepta un callback `on_ready(Path)` que recibe el artefacto final (comprimido si HandBrake corrió bien, el procesado sin comprimir si se omitió o si HandBrake falló). Es el punto de enganche para cualquier post-proceso nuevo que necesite "el archivo final, sea cual sea".
- El faststart (`-movflags +faststart`) se aplica en `run_ffmpeg_fix()`, incondicionalmente — no dependas de que la compresión lo aplique, puede estar desactivada.
