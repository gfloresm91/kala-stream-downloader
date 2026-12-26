## AGENTS.md

*   **D1 · [High] Unexplained deviation**: Reiniciar el servicio sí corta la grabación en curso.
    *   Design: AGENTS.md:106 afirma que reiniciar no mata directamente `streamlink` ni `HandBrakeCLI`.
    *   Code: kala-stream-download.py:1293 y 2191 lanzan `streamlink` en el mismo grupo de procesos. deploy/com.kala.stream-downloader.plist no define `AbandonProcessGroup`, y `launchd` cierra por defecto el grupo del servicio. Solo HandBrake se separa con `start_new_session=True` (línea 1494). Deducido del código y del manual de `launchd.plist`, sin caso observado en los logs.
    *   Priority: Quien confíe en la guía puede cortar un directo real.
    *   Proposed action: Design correction

*   **D2 · [High] Unexplained deviation**: Una parte válida en Piero puede sobrescribirse sin aviso.
    *   Design: AGENTS.md:150 prohíbe que una colisión de nombre sobrescriba en silencio. docs/vk-multiplatform-recording-plan.md:68 y 211 dicen lo mismo de todas las salidas.
    *   Code: vk-vod-manual.py:446-447 borra la clave del contador cuando la parte limpiada es la última, y la siguiente vuelve a ser (1) aunque las anteriores existan. Reproducido: tras limpiar (2), la siguiente parte es (1). kala-stream-download.py:1765-1773 ejecuta `rsync` sin comprobar si el destino existe. vk-vod-manual.py:228 también copia a OneDrive sin comprobarlo.
    *   Priority: Se puede perder un video publicado, por ejemplo al limpiar solo las partes (7) a (10) y conservar de la (1) a la (6).
    *   Proposed action: Code change

*   **D3 · [High] Unexplained deviation**: `cleanup` puede provocar que se vuelva a subir lo que borra.
    *   Design: AGENTS.md:18 y docs/vk-multiplatform-recording-plan.md:674 indican que `cleanup` cierra los procesos relacionados y elimina los artefactos.
    *   Code: Si cierra HandBrake, kala-stream-download.py:1549-1552 entrega el procesado sin comprimir a la subida. Si cierra `rsync`, las líneas 1753-1791 reintentan. vk-vod-manual.py:431-449 no toca la cola de pendientes pese a su nombre. El caso de HandBrake se reprodujo de forma simulada; el de `rsync` se deduce del código.
    *   Priority: Una parte descartada puede reaparecer publicada.
    *   Proposed action: Code change

*   **D4 · [Medium] Unexplained deviation**: `fetch` borra la descarga original aunque falle `ffmpeg`.
    *   Design: AGENTS.md:153 establece que el fallo de un paso no debe destruir el original.
    *   Code: vk-vod-manual.py:305-308 elimina `raw_path` dentro de un `finally`.
    *   Priority: Obliga a descargar de nuevo varios GB desde VK, si el VOD sigue disponible.
    *   Proposed action: Code change

*   **D5 · [Medium] Intentional deviation**: La guía dice que nadie retoma una subida pendiente tras reiniciar.
    *   Design: AGENTS.md:108 pide subir el archivo a mano.
    *   Code: kala-stream-download.py:2824 llama a `recover_pending_piero_uploads()` al arrancar, y la cola se define en la línea 110.
    *   Record: README.md:439 y docs/vk-multiplatform-recording-plan.md:409,583.
    *   Priority: Una subida manual además de la automática puede duplicar el video con otro número. Ver también D11.
    *   Proposed action: Design correction

*   **D6 · [Medium] Unexplained deviation**: Un JSON compartido dañado se trata como vacío, sin aviso.
    *   Design: AGENTS.md:155 exige proteger los dos JSON compartidos con `locked_json_file()`.
    *   Code: kala-stream-download.py:76-77 devuelve `{}` ante un JSON inválido. Las líneas 80-84 vacían el archivo antes de reescribirlo, por lo que un corte en ese instante puede dañarlo. Reproducido: con el contador dañado, la siguiente parte es (1).
    *   Priority: Es poco probable, pero reinicia la numeración o pierde subidas pendientes, y activa D2.
    *   Proposed action: Code change

*   **D7 · [Medium] Unexplained deviation**: El log principal crece sin límite.
    *   Design: AGENTS.md:98 lo describe como el registro de todo el downloader y no menciona tamaño ni rotación.
    *   Code: Sin resultados para `RotatingFile` o `newsyslog` en scripts y deploy/. El plist escribe directamente en el archivo. Pesa 130 MB, y el 99,6 % de sus líneas son avisos de "offline" (kala-stream-download.py:878 y 2138).
    *   Priority: Dificulta encontrar errores y ocupa disco de forma indefinida.
    *   Proposed action: Code change

*   **D8 · [Low] Unexplained deviation**: `fetch` no sigue exactamente el mismo pipeline.
    *   Design: AGENTS.md:18 dice que repite el mismo pipeline. README.md:284 define el umbral `0` como "siempre comprime".
    *   Code: vk-vod-manual.py:189 no comprime nunca con umbral `0`. El script tampoco consulta `TWITCH_COMPRESS_PROCESSED_ENABLED`, `TWITCH_ARCHIVE_PROCESSED_ENABLED` ni `TWITCH_ARCHIVE_GROUP_BY_DATE` (búsqueda sin resultados).
    *   Priority: Solo afecta si cambian esas variables.
    *   Proposed action: Code change

*   **D9 · [Low] Intentional deviation**: Hay comportamientos nuevos activos por defecto, aunque la regla no admite excepciones.
    *   Design: AGENTS.md:49 y 154.
    *   Code: kala-stream-download.py:2414 (continuación de 10 minutos), 2424 (3 intentos) y 2604 (aviso multi-parte activo).
    *   Record: docs/vk-multiplatform-recording-plan.md:649, 681 y 710. La línea 597 registra además que la parte 1 siempre se numera.
    *   Priority: La regla absoluta no refleja las decisiones tomadas.
    *   Proposed action: Design correction

*   **D10 · [Low] Unexplained deviation**: Hay datos desactualizados en el mapa y la arquitectura.
    *   Design: AGENTS.md:15 indica unas 2200 líneas. AGENTS.md:40 dice que VK hereda `loopcheck()`. AGENTS.md:97-100 no incluye la cola de pendientes.
    *   Code: El archivo tiene 2845 líneas. `VkRecorder` define su propio `loopcheck()` en kala-stream-download.py:2124. La cola está en `logs/piero-pending-uploads.json` (línea 2408).
    *   Priority: Un cambio en el ciclo de Twitch no llega a VK, contra lo que sugiere el diagrama.
    *   Proposed action: Design correction

## README.md

*   **D11 · [High] Unexplained deviation**: La recuperación puede subir un comprimido a medias.
    *   Design: README.md:439 promete usar el comprimido "si ya terminó" y, si no, el procesado. docs/vk-multiplatform-recording-plan.md:583 da por cubierto el reinicio durante la compresión.
    *   Code: kala-stream-download.py:2758 solo comprueba que el archivo exista, y HandBrake escribe directamente en la ruta final. Reproducido con archivos simulados. test_vk_support.py:2823 cubre un comprimido completo, no uno parcial.
    *   Priority: Puede publicar un video incompleto, avisar que está listo y retirarlo de la cola.
    *   Proposed action: Code change

*   **D12 · [Medium] Missing implementation**: No hay limpieza automática en el entorno real ni control de espacio libre.
    *   Design: README.md:19 y 341 recomiendan un timer de producción. README.md:587-625 solo lo explica para `systemd`.
    *   Code: deploy/ y `~/Library/LaunchAgents` solo contienen el servicio principal. Sin resultados para `disk_usage`. El 25-dic quedaban unos 45,7 GB libres, y el directo del 23-dic ocupó unos 49 GB sumando sus cuatro copias locales.
    *   Priority: Un directo similar puede llenar el disco durante la noche.
    *   Proposed action: Code change

*   **D13 · [Medium] Unexplained deviation**: Twitch espera un directo sin límite de intentos y no está documentado.
    *   Design: README.md:385-387 documenta el límite de reintentos de VK y no dice nada del caso de Twitch.
    *   Code: kala-stream-download.py:1283 usa `--retry-streams` sin `--retry-max`, que en Streamlink significa sin límite. El título, la fecha y el nombre se fijan antes de esperar (líneas 908-945).
    *   Priority: Podría grabar el siguiente directo con título y fecha anteriores. No hay rastro de que haya ocurrido en el log.
    *   Proposed action: Code change

*   **D14 · [Medium] Unexplained deviation**: El modo `move` puede retirar el archivo antes de que se suba a Piero.
    *   Design: README.md:583 solo prohíbe combinar `move` con la compresión.
    *   Code: Sin compresión, kala-stream-download.py:1443 lanza la subida en otro hilo y la línea 1573 mueve el mismo archivo. La validación de la línea 595 no contempla Piero.
    *   Priority: La subida puede fallar y no recuperarse. No afecta a la configuración actual, que usa `copy`.
    *   Proposed action: Code change

*   **D15 · [Low] Unexplained deviation**: Una parte que continúa tras el cambio de mes queda en la carpeta del mes nuevo con la fecha del anterior.
    *   Design: README.md:407 y 423 organizan por fecha del directo y conservan la fecha de la primera parte.
    *   Code: kala-stream-download.py:1014 aplica esa fecha al nombre. Las líneas 1565 y 1810 calculan la carpeta con la fecha de la parte nueva. vk-vod-manual.py:125 busca la carpeta según el nombre, así que `cleanup` no encontraría esa parte.
    *   Priority: Solo ocurre en cortes que cruzan la medianoche del último día del mes.
    *   Proposed action: Code change

*   **D16 · [Low] Intentional deviation**: Se afirma que ningún evento de VK genera mensajes por defecto.
    *   Design: README.md:391 y telegram_templates/README.md:5.
    *   Code: kala-stream-download.py:2036 crea un notificador aparte para el aviso multi-parte.
    *   Record: README.md:515 y commit 564d8bf.
    *   Priority: El README se contradice a sí mismo.
    *   Proposed action: Design correction

*   **D17 · [Low] Intentional deviation**: El nombre indicado para el comprimido no siempre se cumple.
    *   Design: README.md:564-566 indica el patrón terminado en `_compressed.mp4`.
    *   Code: Con `TWITCH_CLEAN_ARTIFACT_NAMES=true`, el nombre limpio lo reemplaza (kala-stream-download.py:1210).
    *   Record: README.md:307.
    *   Priority: Es solo una descripción incompleta.
    *   Proposed action: Design correction

*   **D18 · [Low] Unexplained deviation**: El README no describe el despliegue real en macOS, y su ejemplo de `.env` omite seis variables.
    *   Design: README.md:68-151 y 587-625.
    *   Code: deploy/com.kala.stream-downloader.plist es el despliegue vigente, y el README no lo menciona. El ejemplo omite `PIERO_PART_CONTINUATION_MINUTES`, `PIERO_UPLOAD_RETRY_MAX`, `PIERO_UPLOAD_RETRY_DELAY_SECONDS`, `TELEGRAM_TECH_MESSAGE_THREAD_ID`, `TELEGRAM_NOTIFY_ARCHIVE` y `TELEGRAM_NOTIFY_VK_MULTIPART`, que sí están en .env_example.
    *   Priority: AGENTS.md y .env_example ya cubren ambos temas.
    *   Proposed action: Design correction

## docs/vk-multiplatform-recording-plan.md

*   **D19 · [High] Unexplained deviation**: Los mensajes de error pueden incluir secretos.
    *   Design: docs/vk-multiplatform-recording-plan.md:187 prohíbe copiar secretos a los logs.
    *   Code: kala-stream-download.py:708-716 envía `client_secret` en la URL, y un error HTTP la incluye en su texto. Ese texto llega al log y a Telegram (líneas 1884 y 2832-2838). La línea 510 puede registrar el token del bot. Con `LOG_LEVEL=DEBUG`, las líneas 1292, 1340 y 1395 registran comandos con credenciales. Los dos primeros casos se reprodujeron con valores falsos.
    *   Priority: Una caída breve de Twitch al arrancar basta para enviar el secreto al chat. En el log actual no hay ninguno.
    *   Proposed action: Code change

*   **D20 · [Medium] Unexplained deviation**: Faltan portadas de videos recién procesados.
    *   Design: docs/vk-multiplatform-recording-plan.md:580 da por resuelta la generación de portadas tras la subida.
    *   Code: kala-stream-download.py:1821-1824 no envía `--min-age-seconds 0`, a diferencia de upload-lives.sh:75 y vk-vod-manual.py:255. El log de Piero registra 8 fallos en 15 subidas, y no hay reintento.
    *   Priority: El video queda publicado sin portada hasta que alguien la genera a mano.
    *   Proposed action: Code change

*   **D21 · [Medium] Missing implementation**: No se retoman las grabaciones interrumpidas antes de procesarse.
    *   Design: docs/vk-multiplatform-recording-plan.md:504 pide comprobar la reanudación. README.md:581 advierte que el procesamiento puede quedar incompleto.
    *   Code: kala-stream-download.py:1185 añade el trabajo a la cola después de `ffmpeg`. No hay registro de una grabación en curso ni búsqueda de grabaciones pendientes al arrancar.
    *   Priority: El original se conserva, pero nadie lo procesa ni avisa, y la limpieza puede borrarlo a las 24 horas.
    *   Proposed action: Code change

*   **D22 · [Medium] Unexplained deviation**: Una avería de Streamlink en VK parece un canal offline.
    *   Design: docs/vk-multiplatform-recording-plan.md:149 distingue los errores del estado normal. La línea 508 advierte que el plugin puede dejar de funcionar.
    *   Code: kala-stream-download.py:2100-2103 trata cualquier código de error como offline y solo lo anota en `DEBUG`.
    *   Priority: VK podría dejar de grabarse durante días sin ningún aviso.
    *   Proposed action: Code change

*   **D23 · [Low] Intentional deviation**: Algunas secciones que se leen como vigentes están superadas.
    *   Design: docs/vk-multiplatform-recording-plan.md:518-520 dice que la publicación no está conectada. Las líneas 788 y 802 dicen que VK puede seguir sin commit. La línea 415 cuenta 76 tests.
    *   Code: La subida automática está en kala-stream-download.py:1692. VK está en Git, y hay 129 tests.
    *   Record: docs/vk-multiplatform-recording-plan.md:323 y 574-587.
    *   Priority: El prompt sugerido para otra IA parte de un estado falso.
    *   Proposed action: Design correction

*   **D24 · [Low] Unexplained deviation**: Hay tres referencias incorrectas.
    *   Design: docs/vk-multiplatform-recording-plan.md:335 dice que la primera parte no lleva número. La línea 672 dice que la herramienta manual reutiliza `piero_display_name`. La línea 567 enlaza a `deploy/` desde `docs/`.
    *   Code: La numeración siempre incluye (1), aunque el comentario de kala-stream-download.py:90-91 repite el error. `piero_display_name` no aparece en vk-vod-manual.py. `docs/deploy` no existe.
    *   Priority: Son errores de referencia sin efecto en la ejecución.
    *   Proposed action: Design correction

## telegram_templates/README.md

*   **D25 · [Low] Unexplained deviation**: El aviso público de OneDrive muestra un nombre distinto al publicado.
    *   Design: telegram_templates/README.md:84 y 100 ofrecen `{processed_file_name}` y `{archive_target_name}`. README.md:307 promete el mismo nombre limpio en todos los destinos.
    *   Code: archive_copied.txt y vk_archive_copied.txt usan `{processed_file_name}`, el nombre interno. El aviso sale al terminar la copia local (kala-stream-download.py:1588-1600), antes de que OneDrive suba el archivo.
    *   Priority: Quien busque ese nombre en OneDrive no lo encontrará.
    *   Proposed action: Code change

*   **D26 · [Low] Unexplained deviation**: Se documenta un template que no existe.
    *   Design: telegram_templates/README.md:58 y 92 listan `multipart_detected.txt`.
    *   Code: Solo existe `vk_multipart_detected.txt`. El texto genérico está en kala-stream-download.py:315.
    *   Priority: El aviso funciona, pero quien busque ese archivo para editarlo no lo encontrará.
    *   Proposed action: Design correction

## Resolución (25-dic-2026)

*   **Corregidos en el código, con tests:** D4, D7, D19, D20 y D25. En D7 se eliminó la causa del crecimiento, pero no hay rotación y el log existente no se tocó.
*   **Corregidos en la documentación:** D1, D5, D9, D10, D16, D17, D18, D23, D24 y D26.
*   **Corregidos el 26-dic-2026, con tests:** D2 y D6, en la fase 1 de [recuperacion-tras-caidas.md](docs/designs/recuperacion-tras-caidas.md).
*   **Diseño aprobado, sin implementar:** D3 y D11 (fase 2) y D21 (fase 4).
*   **Pendientes de decisión:** D12, D13 y D22.
*   **Para más adelante:** D8, D14 y D15.
