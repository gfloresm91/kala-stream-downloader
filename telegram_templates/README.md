# Telegram templates

Cada archivo `.txt` en esta carpeta controla el texto de una notificación de Telegram.

Todos los eventos admiten `{platform}` (`twitch` o `vk`). Las notificaciones VK se controlan con `VK_NOTIFICATIONS_ENABLED` y están desactivadas por defecto. Hay tres excepciones: `vk_multipart_detected.txt`, que solo depende de `TELEGRAM_NOTIFY_VK_MULTIPART`, y `publish_name_conflict.txt` y `state_file_damaged.txt`, que solo dependen de `TELEGRAM_NOTIFY_ERRORS`.

## Público vs técnico (18-sep-2026)

Cada notificación se manda con una "audiencia": `archive_moved`/`archive_copied` y `piero_upload_done` son **públicas** (le interesan a quien ve los directos) y siempre van al topic de `TELEGRAM_MESSAGE_THREAD_ID`. Todo el resto —errores, `post_tasks`, `multipart_detected`, y `startup`/`live`/`recording_*`/`processed` si algún día los activas— es **técnico** y va a `TELEGRAM_TECH_MESSAGE_THREAD_ID` si lo configuraste (si no, cae en el mismo topic de siempre). Esto no se controla desde estos archivos `.txt`, es un parámetro fijo por evento en el código (`kala-stream-download.py`).

## Templates específicos por plataforma

Cada evento tiene un template genérico (por ejemplo `live.txt`) que usan tanto Twitch como VK. Si quieres un texto distinto para VK sin tocar el de Twitch, crea un archivo con prefijo `vk_` (por ejemplo `vk_live.txt`): el script lo usa automáticamente en vez del genérico para ese evento, solo para VK. Si no existe el archivo `vk_*.txt`, sigue usando el genérico — no hace falta duplicar todos los templates, solo los que quieras personalizar.

Esta carpeta ya trae un `vk_*.txt` por cada evento que VK puede disparar (editable de forma independiente a su versión Twitch), salvo `publish_name_conflict` y `state_file_damaged`, cuyo texto ya indica la plataforma. No se generaron para eventos exclusivos de Twitch (descarga de chat/VOD, `fatal_error`), porque VK nunca los dispara.

Los placeholders disponibles dependen de cada template. Se escriben entre llaves, por ejemplo:

```text
Canal: {channel}
Archivo: {processed_file}
```

Si usas un placeholder que no existe para ese evento, el script lo deja tal cual en el mensaje. Por ejemplo, `{foo}` se enviaría como `{foo}`.

Si necesitas escribir llaves literales en un mensaje, escápalas duplicándolas: `{{` para `{` y `}}` para `}`.

## Templates disponibles

| Template | Cuándo se envía | Placeholders disponibles |
| --- | --- | --- |
| `startup.txt` | Cuando inicia el downloader. | `{channel}`, `{root_path}` |
| `live.txt` | Cuando detecta que el canal está en vivo. | `{channel}`, `{stream_title}`, `{game_name}`, `{quality}` |
| `recording_started.txt` | Cuando empieza la grabación con `streamlink`. | `{channel}`, `{quality}`, `{recorded_file}`, `{recorded_file_name}` |
| `recording_missing_file.txt` | Cuando termina la grabación pero no existe el archivo esperado. | `{channel}`, `{recorded_file}`, `{recorded_file_name}` |
| `streamlink_error.txt` | Cuando `streamlink` termina con error, pero dejó un archivo grabado. | `{channel}`, `{returncode}`, `{recorded_file}`, `{recorded_file_name}` |
| `recording_done.txt` | Cuando termina la grabación base. | `{channel}`, `{recorded_file}`, `{recorded_file_name}` |
| `stream_processing_error.txt` | Cuando falla el flujo que procesa un stream detectado. | `{channel}`, `{details}` |
| `background_processing_error.txt` | Cuando falla el procesamiento en background. | `{channel}`, `{recorded_file}`, `{recorded_file_name}`, `{details}` |
| `ffmpeg_error.txt` | Cuando `ffmpeg` no puede procesar el video. | `{channel}`, `{recorded_file}`, `{recorded_file_name}`, `{details}` |
| `processed.txt` | Cuando el video queda procesado correctamente. | `{channel}`, `{processed_file}`, `{processed_file_name}` |
| `chat_download_error.txt` | Cuando falla la descarga del chat. | `{vod_id}`, `{details}` |
| `chat_downloaded.txt` | Cuando el chat se descarga correctamente. | `{vod_id}`, `{chat_dir}`, `{chat_dir_name}` |
| `vod_download_error.txt` | Cuando falla la descarga del VOD. | `{vod_id}`, `{returncode}` |
| `vod_downloaded.txt` | Cuando el VOD se descarga correctamente. | `{vod_id}`, `{vod_target}`, `{vod_target_name}` |
| `compression_started.txt` | Cuando empieza la compresión con HandBrake. | `{processed_file}`, `{processed_file_name}`, `{compressed_target}`, `{compressed_target_name}` |
| `compression_done.txt` | Cuando termina correctamente la compresión. | `{compressed_target}`, `{compressed_target_name}` |
| `compression_error.txt` | Cuando la compresión termina con error. | `{returncode}`, `{log_file}`, `{log_file_name}` |
| `archive_moved.txt` | Cuando el archivo procesado se mueve al destino de archivo. | `{channel}`, `{processed_file}`, `{processed_file_name}`, `{archive_target}`, `{archive_target_name}`, `{archive_public_url}` |
| `archive_copied.txt` | Cuando el archivo procesado se copia al destino de archivo. | `{channel}`, `{processed_file}`, `{processed_file_name}`, `{archive_target}`, `{archive_target_name}`, `{archive_public_url}` |
| `post_stream_vod_error.txt` | Cuando no se puede obtener el VOD para tareas post-stream. | `{details}` |
| `post_stream_vod_not_found.txt` | Cuando no se encuentra VOD para tareas post-stream. | Sin placeholders |
| `post_stream_vod_missing_id.txt` | Cuando el VOD obtenido no trae ID. | Sin placeholders |
| `fatal_error.txt` | Cuando ocurre un error fatal del script. | `{channel}`, `{details}` |
| `piero_upload_done.txt` | Cuando la subida a Piero (rsync) termina correctamente. | `{platform}`, `{piero_file_name}`, `{piero_remote_dir}`, `{piero_public_url}` |
| `piero_upload_error.txt` | Cuando falla la subida a Piero (no cuando solo falla la portada). | `{platform}`, `{artifact_name}`, `{details}` |
| `publish_name_conflict.txt` | Cuando en Piero ya existe otro video con ese nombre. El nuevo no se sube y el existente no se toca. | `{platform}`, `{destination}`, `{artifact_path}`, `{target_path}` |
| `state_file_damaged.txt` | Cuando se daña el contador de partes o la cola de subidas. | `{platform}`, `{state_file}`, `{damaged_file}`, `{result}` |
| `piero_connectivity_error.txt` | Al iniciar, si `PIERO_UPLOAD_ENABLED=true` y el `ssh` de prueba a Piero falla. | `{details}` |
| `vk_multipart_detected.txt` | Solo VK: cuando un directo quedó grabado en más de una parte (probable corte de streamlink/CDN) y no llegó una parte más dentro de la ventana de continuación. Requiere `PIERO_UPLOAD_ENABLED=true`. | `{channel}`, `{stream_title}`, `{parts_count}`, `{cleanup_command}`, `{fetch_command}` |

## Placeholders usados actualmente

Esta tabla muestra los placeholders que están presentes hoy en los archivos `.txt` de esta carpeta. Puedes usar otros placeholders de la tabla anterior siempre que estén disponibles para ese mismo template.

| Template | Placeholders usados en el texto actual |
| --- | --- |
| `startup.txt` | `{channel}`, `{root_path}` |
| `live.txt` | `{channel}`, `{stream_title}`, `{game_name}`, `{quality}` |
| `recording_started.txt` | `{channel}`, `{quality}`, `{recorded_file}` |
| `recording_missing_file.txt` | `{channel}`, `{recorded_file}` |
| `streamlink_error.txt` | `{channel}`, `{returncode}`, `{recorded_file}` |
| `recording_done.txt` | `{channel}`, `{recorded_file}` |
| `stream_processing_error.txt` | `{channel}`, `{details}` |
| `background_processing_error.txt` | `{channel}`, `{recorded_file}`, `{details}` |
| `ffmpeg_error.txt` | `{channel}`, `{recorded_file}`, `{details}` |
| `processed.txt` | `{channel}`, `{processed_file}` |
| `chat_download_error.txt` | `{vod_id}`, `{details}` |
| `chat_downloaded.txt` | `{vod_id}`, `{chat_dir}` |
| `vod_download_error.txt` | `{vod_id}`, `{returncode}` |
| `vod_downloaded.txt` | `{vod_id}`, `{vod_target}` |
| `compression_started.txt` | `{processed_file_name}` |
| `compression_done.txt` | `{compressed_target_name}` |
| `compression_error.txt` | `{returncode}`, `{log_file}` |
| `archive_moved.txt` | `{archive_target}` |
| `archive_copied.txt` | `{archive_public_url}`, `{archive_target_name}` |
| `post_stream_vod_error.txt` | `{details}` |
| `post_stream_vod_not_found.txt` | Sin placeholders |
| `post_stream_vod_missing_id.txt` | Sin placeholders |
| `fatal_error.txt` | `{channel}`, `{details}` |
| `piero_upload_done.txt` | `{platform}`, `{piero_file_name}`, `{piero_public_url}` |
| `piero_upload_error.txt` | `{platform}`, `{artifact_name}`, `{details}` |
| `publish_name_conflict.txt` | `{platform}`, `{destination}`, `{artifact_path}`, `{target_path}` |
| `state_file_damaged.txt` | `{state_file}`, `{damaged_file}`, `{result}` |
| `piero_connectivity_error.txt` | `{details}` |
| `vk_multipart_detected.txt` | `{stream_title}`, `{parts_count}`, `{cleanup_command}`, `{fetch_command}` |

## Significado de placeholders

| Placeholder | Significado |
| --- | --- |
| `{archive_public_url}` | URL pública opcional configurada en `TWITCH_ARCHIVE_PUBLIC_URL`. |
| `{archive_target}` | Ruta completa del archivo copiado o movido al destino de archivo. |
| `{archive_target_name}` | Nombre del archivo copiado o movido al destino de archivo, sin ruta. |
| `{artifact_name}` | Nombre del artefacto (comprimido o procesado) que se intentó subir a Piero, sin ruta. |
| `{artifact_path}` | Ruta local del video que no se publicó. |
| `{channel}` | Canal de Twitch o VK asociado al evento. |
| `{cleanup_command}` | Comando `vk-vod-manual.py cleanup ...` ya armado con los nombres de todas las partes detectadas. |
| `{chat_dir}` | Ruta completa de la carpeta donde se guardó el chat. |
| `{chat_dir_name}` | Nombre de la carpeta donde se guardó el chat, sin ruta. |
| `{compressed_target}` | Ruta completa del archivo comprimido generado por HandBrake. |
| `{compressed_target_name}` | Nombre del archivo comprimido, sin ruta. |
| `{damaged_file}` | Ruta donde se conservó la copia dañada de un archivo de estado. |
| `{destination}` | Destino donde el nombre ya estaba ocupado, por ejemplo `Piero`. |
| `{details}` | Detalle textual del error o condición reportada. |
| `{fetch_command}` | Comando `vk-vod-manual.py fetch ...` ya armado con el nombre final deseado; falta pegar la URL del VOD. |
| `{game_name}` | Categoría o juego informado por Twitch para el stream. |
| `{log_file}` | Ruta completa del log generado por HandBrake. |
| `{log_file_name}` | Nombre del archivo de log, sin ruta. |
| `{piero_file_name}` | Nombre final con el que el archivo quedó subido a Piero. |
| `{piero_public_url}` | Link directo y público al archivo subido (`PIERO_PUBLIC_BASE_URL/AÑO/MM - MES/Archivo.mp4`, codificado para URL). |
| `{piero_remote_dir}` | Carpeta remota en Piero donde quedó el archivo (`{PIERO_REMOTE_BASE_PATH}/AÑO/MM - MES`). Disponible aunque el template por defecto ya no la muestre. |
| `{parts_count}` | Cantidad de partes en las que quedó dividida la grabación de un directo. |
| `{platform}` | Plataforma que originó el evento: `twitch` o `vk`. |
| `{processed_file}` | Ruta completa del video procesado por `ffmpeg`. |
| `{processed_file_name}` | Nombre del video procesado, sin ruta. |
| `{quality}` | Calidad configurada para `streamlink`, por ejemplo `best` o `1080p60`. |
| `{recorded_file}` | Ruta completa del archivo grabado base en `recorded/`. |
| `{recorded_file_name}` | Nombre del archivo grabado base, sin ruta. |
| `{result}` | Qué se hizo para reparar el archivo de estado. |
| `{returncode}` | Código de salida de un comando externo. |
| `{root_path}` | Ruta base configurada en `TWITCH_ROOT_PATH`. |
| `{state_file}` | Ruta del archivo de estado que se dañó. |
| `{stream_title}` | Título del stream informado por Twitch, sanitizado para uso local. |
| `{target_path}` | Ruta del video que ya usaba ese nombre. |
| `{vod_id}` | ID del VOD de Twitch. |
| `{vod_target}` | Ruta completa del VOD descargado. |
| `{vod_target_name}` | Nombre del VOD descargado, sin ruta. |

## Nota

Estos placeholders no están documentados en una web externa. Son propios de este script y salen de las llamadas internas a `notify_template(...)` en `kala-stream-download.py`.
