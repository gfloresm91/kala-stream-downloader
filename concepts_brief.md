# Recuperación tras una caída del downloader y protección de lo publicado

* **Autor:** Gabriel Flores
* **Fecha:** 2026-12-25
* **Estado:** aprobado por el autor. La revisión goldfish se hará sobre el diseño.
* **Origen:** hallazgos D2, D3, D6, D11 y D21 de `2026-12-25_DRIFT_REPORT.md`

## Resumen

Si el downloader se cae durante un directo, lo ya grabado queda en `recorded/` y nadie lo procesa ni avisa. Si se cae durante una compresión, al volver puede publicar un video incompleto. Además, hay casos en que se sobrescribe un video ya publicado o reaparece uno recién borrado.

La propuesta es que, al arrancar, el downloader termine lo que quedó a medias, y que ninguna subida reemplace un video existente.

## Qué caída cubre

Solo la del propio downloader: `kickstart`, apagón, reinicio de macOS o error del programa.

Un corte breve de internet y un streamer que corta y vuelve quedan fuera. En ambos casos el downloader sigue vivo, y cada parte ya se procesa por separado.

**Resultado esperado:** en un directo de cinco horas con una caída a las dos, quedan publicadas la parte (1), con las dos primeras horas, y la (2), con el resto. Solo se pierden los segundos sin grabar.

## Análisis

* **Una grabación cortada se puede aprovechar.** Las grabaciones reales son MPEG-TS. En una prueba con un video sintético cortado a la mitad, `ffmpeg` lo reparó y conservó todo lo grabado.
* **Un MP4 cortado no se puede abrir.** Es lo que cabe esperar de HandBrake a medias. En la misma prueba, `ffmpeg` lo rechazó por falta del índice.
* **HandBrake puede sobrevivir al reinicio.** Corre en una sesión propia, así que sigue tras un `kickstart`, pero no tras un apagón. Al volver puede estar trabajando todavía, y no basta con mirar si el archivo existe.
* **La numeración depende del orden.** La parte cortada debe reservar su número antes de que se vuelva a grabar. Hoy el monitor de VK arranca antes que la recuperación.
* **El nombre del archivo no alcanza para recuperar.** VK puede usar el título de Twitch, que solo está en memoria. Hay que anotar los datos al empezar a grabar.
* **OneDrive tampoco está cubierto.** La cola de pendientes solo contempla Piero. Una caída durante la copia puede dejar un archivo parcial con su nombre definitivo. Este punto no estaba en el informe.

## Alcance

**Incluye:**

1. Procesar al arrancar una grabación que quedó cortada (D21).
2. Dar al comprimido su nombre definitivo solo cuando está completo (D11).
3. Retomar una copia a OneDrive interrumpida, sin dejar archivos parciales con nombre definitivo.
4. No reemplazar un video distinto que ya exista en Piero u OneDrive, tampoco desde `fetch`, salvo con `--force` (D2).
5. Impedir que `cleanup` provoque la subida de lo que acaba de borrar (D3).
6. Detectar un JSON dañado, conservarlo aparte y avisar, en vez de tratarlo como vacío (D6).
7. Evitar que `cleanup-recorded.py` borre archivos con trabajo pendiente.
8. Enviar un aviso técnico por Telegram con lo recuperado, o con lo que falló y dónde está el archivo.

**No incluye:**

* Unir las partes en un solo video.
* Recuperar los segundos que no se grabaron.
* Cambiar la grabación ante cortes de internet o del streamer.
* Limpieza automática y espacio en disco (D12), espera de Twitch (D13) y fallos de VK que parecen offline (D22).

## Alternativas descartadas

* **Subir directamente el procesado sin comprimir tras un apagón:** ocupa más en Piero y tarda más en subir.
* **Unir las partes automáticamente:** agrega complejidad y riesgo para un caso raro. En VK ya se puede reemplazar todo por el VOD completo con `vk-vod-manual.py`.
* **Solo avisar, sin recuperar:** deja trabajo manual y el riesgo de duplicar subidas.
* **Dejarlo como está:** la grabación cortada puede borrarse a las 24 horas sin que nadie lo sepa.

## Decisiones

**Tomadas:**

* La recuperación de grabaciones es opt-in y viene desactivada.
* Las correcciones de defectos (puntos 2 a 7) van siempre activas.
* Si una compresión se interrumpió y HandBrake ya no está corriendo, se vuelve a comprimir. Si la segunda también falla, se sube el procesado sin comprimir, como hoy.

**Por validar en el diseño:**

* `cleanup` no reduce nunca el contador de partes. Puede dejar saltos en la numeración, pero no repite nombres.
* La entrada en la cola de pendientes funciona como permiso para subir. `cleanup` la retira primero, y la subida la comprueba antes de cada intento.

## Cómo saber que funciona

* Los tests simulan una caída en cada etapa: grabación, reparación, compresión, copia a OneDrive y subida.
* En ningún caso se publica un archivo incompleto, se repite un número ni se reemplaza un video distinto.
* Arrancar dos veces seguidas no duplica nada.
* Con la opción desactivada, el flujo normal no cambia.
