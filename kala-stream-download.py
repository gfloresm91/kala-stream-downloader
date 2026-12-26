#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import os
import shlex
import shutil
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import quote, urlparse

import requests
from dotenv import load_dotenv
from zoneinfo import ZoneInfo


INVALID_FS_CHARS = '<>:"/\\|?*'
MAX_PATH_LEN = 240
# Sufijo temporal más largo que se agrega a un nombre de publicación.
TEMP_SUFFIX_RESERVE = len(".compressing")
SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_TELEGRAM_TEMPLATES_PATH = SCRIPT_DIR / "telegram_templates"
SPANISH_MONTHS = (
    "ENERO", "FEBRERO", "MARZO", "ABRIL", "MAYO", "JUNIO",
    "JULIO", "AGOSTO", "SEPTIEMBRE", "OCTUBRE", "NOVIEMBRE", "DICIEMBRE",
)


# El log principal es la salida estándar del LaunchAgent, sin rotación: anotar
# cada consulta offline llegó a ser el 99,6 % de un log de 130 MB.
OFFLINE_LOG_INTERVAL_SECONDS = 15 * 60
MIN_SECRET_LENGTH = 8
_known_secrets: set[str] = set()


def register_secrets(*values: str) -> None:
    for value in values:
        # Un valor muy corto taparía texto normal en cualquier mensaje.
        if value and len(value) >= MIN_SECRET_LENGTH:
            _known_secrets.update({value, quote(value, safe="")})


def redact_secrets(text: str) -> str:
    for secret in sorted(_known_secrets, key=len, reverse=True):
        text = text.replace(secret, "***")
    return text


class RedactingFormatter(logging.Formatter):
    """Oculta secretos en el texto final, traceback incluido: los errores de
    `requests` llevan la URL completa, y la de Telegram contiene el token."""

    def format(self, record: logging.LogRecord) -> str:
        return redact_secrets(super().format(record))


def dated_archive_subfolder(present_date: str) -> Path:
    """AÑO/MM - MES a partir de un present_date con formato YYYYMMDD.

    Mismo criterio que usa upload-lives.sh para organizar el NAS de Piero,
    para que ambos destinos (OneDrive y Piero) queden consistentes.
    """
    year = present_date[:4]
    month = int(present_date[4:6])
    return Path(year) / f"{present_date[4:6]} - {SPANISH_MONTHS[month - 1]}"


class StateFileDamaged(RuntimeError):
    """Un JSON de estado existe pero no se puede interpretar. Nunca equivale a
    vacío: tratarlo así reiniciaba en silencio la numeración de partes."""

    def __init__(self, path: Path, reason: object) -> None:
        super().__init__(f"Archivo de estado dañado: {path} ({reason})")
        self.path = path


def _read_state_file(path: Path) -> dict:
    try:
        content = path.read_bytes()
    except FileNotFoundError:
        return {}
    try:
        data = json.loads(content)
    except ValueError as exc:
        raise StateFileDamaged(path, exc) from exc
    if not isinstance(data, dict):
        raise StateFileDamaged(path, "no contiene un objeto JSON")
    return data


class LockedJson:
    """Contenido de un JSON de estado mientras se tiene su bloqueo."""

    def __init__(self, path: Path, backup: bool) -> None:
        self.path = path
        self._backup = backup
        self.data: dict = {}

    def save(self) -> None:
        # Archivo completo aparte y cambio en un solo paso: un corte deja el
        # contenido viejo o el nuevo, nunca uno parcial.
        temp_path = Path(f"{self.path}.tmp")
        with temp_path.open("w", encoding="utf-8") as handle:
            handle.write(json.dumps(self.data, indent=2, sort_keys=True))
            handle.flush()
            os.fsync(handle.fileno())
        if self._backup and self.path.exists():
            shutil.copy2(self.path, f"{self.path}.bak")
        os.replace(temp_path, self.path)


@contextmanager
def locked_json_file(
    path: Path,
    backup: bool = False,
    repair: Optional[Callable[[LockedJson], None]] = None,
):
    """Entrega el contenido de `path` bloqueado con `fcntl.flock` (exclusivo)
    durante todo el ciclo lectura-modificación-escritura, para que dos PROCESOS
    distintos (el servicio automático + un script manual, por ejemplo) nunca se
    pisen escribiendo el mismo JSON a la vez. El `threading.Lock` de cada clase
    protege aparte a los threads de un mismo proceso.

    El bloqueo va en `<path>.lock` porque `save()` sustituye el propio `path`.
    Si está dañado, `repair` lo repara bajo el mismo bloqueo; sin `repair` se
    lanza `StateFileDamaged` y el archivo no se toca."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with Path(f"{path}.lock").open("a") as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
        try:
            state = LockedJson(path, backup)
            try:
                state.data = _read_state_file(path)
            except StateFileDamaged as exc:
                if repair is None:
                    raise
                logging.error("%s", exc)
                repair(state)
            yield state
        finally:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)


def _set_aside_damaged_file(path: Path) -> Path:
    base = f"{path}.damaged-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    target = Path(base)
    counter = 1
    while target.exists():
        target = Path(f"{base}-{counter}")
        counter += 1
    os.replace(path, target)
    return target


# (archivo de estado, copia dañada conservada, resultado de la reparación)
DamagedCallback = Callable[[Path, Path, str], None]


class _RepairableStateFile:
    """Base de los JSON de estado: avisa de una reparación después de soltar
    los bloqueos, para que un aviso lento o fallido no los retenga."""

    _lock: threading.Lock
    _backup = False

    def __init__(self, path: Path, on_damaged: Optional[DamagedCallback] = None) -> None:
        self.path = path
        self._on_damaged = on_damaged

    def _repair_state(self, state: LockedJson) -> str:
        raise NotImplementedError

    @contextmanager
    def _open(self, repair: bool = True):
        repaired: list[tuple[Path, str]] = []

        def do_repair(state: LockedJson) -> None:
            damaged_path = _set_aside_damaged_file(state.path)
            result = self._repair_state(state)
            state.save()
            logging.error("Copia dañada conservada en %s. %s", damaged_path, result)
            repaired.append((damaged_path, result))

        try:
            with self._lock, locked_json_file(
                self.path, backup=self._backup, repair=do_repair if repair else None
            ) as state:
                yield state
        finally:
            if self._on_damaged:
                for damaged_path, result in repaired:
                    try:
                        self._on_damaged(self.path, damaged_path, result)
                    except Exception as exc:
                        logging.exception("No se pudo avisar del archivo dañado: %s", exc)


class PieroUploadManifest(_RepairableStateFile):
    """Contador persistente de partes por (fecha, título, plataforma).

    Solo numera hacia adelante y siempre numera, incluida la primera parte:
    " (1)", " (2)"... No renombra subidas anteriores ya hechas a Piero — ver la sección de
    nomenclatura en docs/vk-multiplatform-recording-plan.md.

    Si se daña, se restaura `.bak`, que puede ir una parte atrás.
    """

    _lock = threading.Lock()
    _backup = True

    def _repair_state(self, state: LockedJson) -> str:
        backup_path = Path(f"{self.path}.bak")
        try:
            if backup_path.exists():
                state.data = _read_state_file(backup_path)
                return "Se restauró la copia anterior del contador de partes"
        except (StateFileDamaged, OSError) as exc:
            logging.error("La copia del contador tampoco sirve: %s", exc)
        state.data = {}
        return "No había una copia válida; el contador de partes empieza de cero"

    def next_part_number(self, key: str) -> int:
        with self._open() as state:
            count = state.data.get(key, 0) + 1
            state.data[key] = count
            state.save()
            return count

    def register_part(self, key: str, part_number: int) -> int:
        """Anota una parte numerada a mano, sin bajar nunca el contador."""
        with self._open() as state:
            count = max(state.data.get(key, 0), part_number)
            state.data[key] = count
            state.save()
            return count


class PieroPendingUploadQueue(_RepairableStateFile):
    """Registro de subidas a Piero en curso, para recuperarlas si el proceso
    se reinicia mientras una compresión (u otra tarea) todavía está corriendo
    y el hilo que iba a disparar la subida se pierde con el proceso viejo.

    Cada entrada se agrega justo antes de arrancar la compresión/espera, y se
    quita recién cuando la subida termina con éxito — así, si el proceso
    muere en el medio, la entrada queda y se retoma al reiniciar.

    Solo el downloader la repara (`repair=True`). No tiene `.bak`: restaurarlo
    podría devolver una entrada ya retirada.
    """

    _lock = threading.Lock()

    def __init__(
        self,
        path: Path,
        *,
        repair: bool = False,
        on_damaged: Optional[DamagedCallback] = None,
    ) -> None:
        super().__init__(path, on_damaged)
        self._repair = repair
        self.was_damaged = False

    def _repair_state(self, state: LockedJson) -> str:
        self.was_damaged = True
        state.data = {}
        return (
            "La cola de trabajo empieza vacía; revisa a mano si quedó "
            "algún video sin subir"
        )

    def add(
        self,
        *,
        processed_file: str,
        present_date: str,
        stream_title: str,
        platform: str,
        display_name: Optional[str] = None,
    ) -> str:
        entry_id = uuid.uuid4().hex
        with self._open(self._repair) as state:
            state.data[entry_id] = {
                "processed_file": processed_file,
                "present_date": present_date,
                "stream_title": stream_title,
                "platform": platform,
                "display_name": display_name,
            }
            state.save()
        return entry_id

    def remove(self, entry_id: str) -> None:
        with self._open(self._repair) as state:
            if state.data.pop(entry_id, None) is not None:
                state.save()

    def all(self) -> dict:
        with self._open(self._repair) as state:
            return state.data


class PublishNameConflict(RuntimeError):
    """El nombre de publicación ya pertenece a otro video."""

    def __init__(self, target_path: str) -> None:
        super().__init__(f"Ya existe otro video con ese nombre: {target_path}")
        self.target_path = target_path


def remote_stat_command(remote_path: str) -> str:
    return f"stat -c '%s %Y' {shlex.quote(remote_path)}"


def matches_remote_stat(local_path: Path, stat_output: str) -> bool:
    """Compara tamaño y fecha: `rsync --ignore-existing` termina sin error
    aunque no haya copiado nada, y `rsync -a` conserva la fecha."""
    remote_size, remote_mtime = (int(value) for value in stat_output.split())
    local = local_path.stat()
    return (local.st_size, int(local.st_mtime)) == (remote_size, remote_mtime)


def get_piero_logger(log_path: Path) -> logging.Logger:
    logger = logging.getLogger(f"piero_upload:{log_path}")
    if not logger.handlers:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(log_path)
        handler.setFormatter(
            RedactingFormatter("%(asctime)s | %(levelname)s | %(message)s", "%Y-%m-%d %H:%M:%S")
        )
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger


def piero_display_name(
    present_date: str,
    stream_title: str,
    platform: str,
    part_number: int,
    max_length: Optional[int] = None,
) -> str:
    base = sanitize_name(f"{present_date}_{stream_title}")
    # Siempre se numera, incluida la primera parte — decisión confirmada el
    # 13-sep-2026 para que el criterio sea uniforme sin caso especial.
    part_suffix = f" ({part_number})"
    platform_suffix = "_vk" if platform == "vk" else ""
    ending = f"{part_suffix}{platform_suffix}.mp4"
    if max_length is not None and len(base) + len(ending) > max_length:
        # Se recorta el título, nunca el número ni la fecha.
        keep = max(max_length - len(ending), len("YYYYMMDD_") + 1)
        base = base[:keep].rstrip(" ._-")
    return f"{base}{ending}"


def piero_public_url(base_url: str, present_date: str, display_name: str) -> str:
    """Link directo al archivo, ya que drive.kala-vods.com expone el árbol
    de /archive/drive completo de solo lectura (verificado el 11-sep-2026)."""
    relative_path = f"{dated_archive_subfolder(present_date).as_posix()}/{display_name}"
    return f"{base_url}/{quote(relative_path)}"


DEFAULT_TELEGRAM_TEMPLATES = {
    "startup": (
        "Kala Stream Downloader iniciado.\n"
        "Canal: {channel}\n"
        "Root: {root_path}"
    ),
    "live": (
        "Stream detectado en vivo.\n"
        "Canal: {channel}\n"
        "Titulo: {stream_title}\n"
        "Juego: {game_name}\n"
        "Calidad: {quality}"
    ),
    "recording_started": (
        "Grabación iniciada.\n"
        "Canal: {channel}\n"
        "Calidad: {quality}\n"
        "Archivo: {recorded_file}"
    ),
    "recording_missing_file": (
        "La grabación terminó, pero no se encontró el archivo generado.\n"
        "Canal: {channel}\n"
        "Archivo esperado: {recorded_file}"
    ),
    "streamlink_error": (
        "streamlink terminó con error, pero existe un archivo grabado.\n"
        "Canal: {channel}\n"
        "Codigo: {returncode}\n"
        "Archivo: {recorded_file}"
    ),
    "recording_done": (
        "Grabación terminada.\n"
        "Canal: {channel}\n"
        "Archivo: {recorded_file}"
    ),
    "stream_processing_error": (
        "Error procesando stream.\n"
        "Canal: {channel}\n"
        "Detalle: {details}"
    ),
    "background_processing_error": (
        "Error en procesamiento background.\n"
        "Canal: {channel}\n"
        "Archivo: {recorded_file}\n"
        "Detalle: {details}"
    ),
    "ffmpeg_error": (
        "No se pudo procesar video con ffmpeg.\n"
        "Canal: {channel}\n"
        "Archivo: {recorded_file}\n"
        "Detalle: {details}"
    ),
    "processed": (
        "Video procesado correctamente.\n"
        "Canal: {channel}\n"
        "Archivo: {processed_file}"
    ),
    "chat_download_error": (
        "No se pudo descargar el chat.\n"
        "VOD: {vod_id}\n"
        "Detalle: {details}"
    ),
    "chat_downloaded": (
        "Chat descargado correctamente.\n"
        "VOD: {vod_id}\n"
        "Carpeta: {chat_dir}"
    ),
    "vod_download_error": (
        "No se pudo descargar el VOD.\n"
        "VOD: {vod_id}\n"
        "Codigo: {returncode}"
    ),
    "vod_downloaded": (
        "VOD descargado correctamente.\n"
        "VOD: {vod_id}\n"
        "Archivo: {vod_target}"
    ),
    "compression_started": (
        "Compresión iniciada en background.\n"
        "Origen: {processed_file}\n"
        "Destino: {compressed_target}"
    ),
    "compression_done": (
        "Compresión terminada correctamente.\n"
        "Archivo: {compressed_target}"
    ),
    "compression_error": (
        "La compresión terminó con error.\n"
        "Codigo: {returncode}\n"
        "Log: {log_file}"
    ),
    "archive_moved": (
        "Archivo procesado movido.\n"
        "Destino: {archive_target}"
    ),
    "archive_copied": (
        "Archivo procesado copiado.\n"
        "Destino: {archive_target}"
    ),
    "post_stream_vod_error": (
        "No se pudo obtener el último VOD para tareas post-stream.\n"
        "Detalle: {details}"
    ),
    "post_stream_vod_not_found": "No se encontró VOD para tareas post-stream.",
    "post_stream_vod_missing_id": "El VOD obtenido no trae id. Se omiten tareas post-stream.",
    "fatal_error": (
        "Error fatal en Kala Stream Downloader.\n"
        "Canal: {channel}\n"
        "Detalle: {details}"
    ),
    "piero_upload_done": (
        "Subida a Piero completada.\n"
        "Archivo: {piero_file_name}\n"
        "Link: {piero_public_url}"
    ),
    "piero_upload_error": (
        "Error subiendo a Piero.\n"
        "Archivo: {artifact_name}\n"
        "Detalle: {details}"
    ),
    "publish_name_conflict": (
        "No se publicó un video de {platform}: en {destination} ya existe otro con ese nombre.\n"
        "Nuevo: {artifact_path}\n"
        "Existente: {target_path}\n"
        "No uses cleanup con ese nombre: borraría el existente."
    ),
    "state_file_damaged": (
        "Se dañó {state_file}.\n"
        "Copia conservada: {damaged_file}\n"
        "Resultado: {result}."
    ),
    "piero_connectivity_error": (
        "No se pudo conectar a Piero al iniciar.\n"
        "Las subidas van a fallar hasta que se resuelva.\n"
        "Detalle: {details}"
    ),
    "multipart_detected": (
        "VK grabo {parts_count} partes esta noche para \"{stream_title}\" "
        "(probable corte de streamlink/CDN, no un corte real del directo).\n\n"
        "Si tienes el VOD completo de VK, ejecuta:\n\n"
        "{cleanup_command}\n\n"
        "{fetch_command}"
    ),
}


class SafeTemplateValues(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


class VkCheckTimeout(RuntimeError):
    """La consulta de estado VK agotó su tiempo; se puede reintentar de inmediato."""


class TelegramTemplateRenderer:
    def __init__(self, templates_path: Path | None) -> None:
        self.templates_path = templates_path

    def render(self, name: str, *, platform: Optional[str] = None, **values: object) -> str:
        template = self.load_template(name, platform=platform)
        if platform is not None:
            values.setdefault("platform", platform)
        safe_values = SafeTemplateValues(
            {key: str(value) for key, value in values.items()}
        )

        try:
            return template.format_map(safe_values)
        except Exception as exc:
            logging.warning(
                "No se pudo renderizar template Telegram '%s': %s. Usando texto sin formato.",
                name,
                exc,
            )
            return template

    def load_template(self, name: str, *, platform: Optional[str] = None) -> str:
        if platform:
            override = self._read_template_file(f"{platform}_{name}")
            if override is not None:
                return override

        generic = self._read_template_file(name)
        if generic is not None:
            return generic

        return DEFAULT_TELEGRAM_TEMPLATES[name]

    def _read_template_file(self, name: str) -> Optional[str]:
        if not self.templates_path:
            return None

        template_file = self.templates_path / f"{name}.txt"
        if template_file.is_file():
            try:
                return template_file.read_text(encoding="utf-8").strip()
            except OSError as exc:
                logging.warning(
                    "No se pudo leer template Telegram '%s': %s",
                    template_file,
                    exc,
                )
        return None


@dataclass
class Config:
    client_id: str
    client_secret: str
    oauth_private: str
    username: str
    quality: str
    root_path: Path
    refresh: float
    timezone_name: str
    chat_download: bool
    download_vod: bool
    compress_processed_enabled: bool
    compress_processed_path: Path | None
    compress_processed_preset_file: Path | None
    compress_processed_preset_name: str
    compress_processed_suffix: str
    compress_min_size_bytes: int
    archive_processed_enabled: bool
    archive_processed_path: Path | None
    archive_processed_mode: str
    archive_group_by_date: bool
    clean_artifact_names: bool
    piero_upload_enabled: bool
    piero_ssh_alias: str
    piero_remote_base_path: str
    piero_poster_script_path: str
    piero_upload_log_path: Path
    piero_manifest_path: Path
    piero_pending_queue_path: Path
    piero_part_continuation_minutes: float
    piero_upload_retry_max: int
    piero_upload_retry_delay_seconds: float
    piero_public_base_url: str
    archive_public_url: str
    make_stream_folder: bool
    short_folder: bool
    hls_segments_live: int
    hls_segments_vod: int
    streamlink_debug: bool
    delete_recorded_mode: int  # 0=ask, 1=keep, 2=delete
    ffmpeg_binary: str
    handbrake_binary: str
    streamlink_binary: str
    tcd_binary: str
    request_timeout: int
    telegram_notifications_enabled: bool
    telegram_bot_token: str
    telegram_chat_id: str
    telegram_message_thread_id: int | None
    telegram_tech_message_thread_id: int | None
    telegram_notify_startup: bool
    telegram_notify_live: bool
    telegram_notify_recording_started: bool
    telegram_notify_recording_done: bool
    telegram_notify_processed: bool
    telegram_notify_post_tasks: bool
    telegram_notify_archive: bool
    telegram_notify_errors: bool
    telegram_notify_piero_upload: bool
    telegram_notify_vk_multipart: bool
    telegram_templates_path: Path | None
    vk_enabled: bool
    vk_stream_url: str
    vk_channel_name: str
    vk_quality: str
    vk_refresh: float
    vk_request_timeout: int
    vk_hls_segments_live: int
    vk_start_retry_delay: float
    vk_start_retry_max: int
    vk_open_retry_attempts: int
    vk_notifications_enabled: bool
    log_level: str


class TelegramNotifier:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg

    @property
    def enabled(self) -> bool:
        return (
            self.cfg.telegram_notifications_enabled
            and bool(self.cfg.telegram_bot_token)
            and bool(self.cfg.telegram_chat_id)
        )

    def send(self, message: str, *, audience: str = "technical") -> None:
        if not self.enabled:
            return

        worker = threading.Thread(
            target=self.send_sync,
            args=(message,),
            kwargs={"audience": audience},
            daemon=True,
            name="telegram-notifier",
        )
        worker.start()

    def send_sync(self, message: str, *, audience: str = "technical") -> None:
        if not self.enabled:
            return

        url = f"https://api.telegram.org/bot{self.cfg.telegram_bot_token}/sendMessage"
        # "technical" va al topic dedicado si esta configurado
        # (TELEGRAM_TECH_MESSAGE_THREAD_ID); si no, cae en el mismo topic de
        # siempre — asi el cambio no rompe nada para quien no lo configure.
        thread_id = self.cfg.telegram_message_thread_id
        if audience == "technical" and self.cfg.telegram_tech_message_thread_id is not None:
            thread_id = self.cfg.telegram_tech_message_thread_id

        payload = {
            "chat_id": self.cfg.telegram_chat_id,
            "text": redact_secrets(message),
            "disable_web_page_preview": True,
        }
        if thread_id is not None:
            payload["message_thread_id"] = thread_id

        try:
            resp = requests.post(url, data=payload, timeout=self.cfg.request_timeout)
            resp.raise_for_status()
        except Exception as exc:
            logging.warning("No se pudo enviar notificación Telegram: %s", exc)


class TwitchRecorder:
    TWITCH_TOKEN_URL = "https://id.twitch.tv/oauth2/token"
    TWITCH_USERS_URL = "https://api.twitch.tv/helix/users"
    TWITCH_STREAMS_URL = "https://api.twitch.tv/helix/streams"
    TWITCH_VIDEOS_URL = "https://api.twitch.tv/helix/videos"

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.platform = "twitch"
        self.session = requests.Session()
        self.notifier = TelegramNotifier(cfg)
        self.template_renderer = TelegramTemplateRenderer(cfg.telegram_templates_path)
        self.oauth_token: Optional[str] = None
        self.channel_id: Optional[str] = None

        self.recorded_root = self.cfg.root_path / "recorded" / self.cfg.username
        self.processed_root = self.cfg.root_path / "processed" / self.cfg.username
        self.piero_manifest = PieroUploadManifest(
            cfg.piero_manifest_path, on_damaged=self._notify_state_file_damaged
        )
        self.piero_pending_queue = PieroPendingUploadQueue(
            cfg.piero_pending_queue_path,
            repair=True,
            on_damaged=self._notify_state_file_damaged,
        )
        self._last_recorded_session: Optional[dict] = None
        self.currently_recording_title: Optional[str] = None
        self._last_offline_log_at: Optional[float] = None

    def run(self) -> None:
        self.validate_config()
        self.ensure_dependencies()
        self.ensure_directories()
        self.handle_old_recordings_policy()

        self.oauth_token = self.get_app_oauth_token()
        self.channel_id = self.get_channel_id(self.cfg.username)

        logging.info("Auto Stream Recording Twitch (KALAPLEX TOOLS)")
        logging.info("Canal: %s", self.cfg.username)
        logging.info("Root path: %s", self.cfg.root_path)
        logging.info("Timezone: %s", self.cfg.timezone_name)
        logging.info("Chat download: %s", self.cfg.chat_download)
        logging.info("VOD download: %s", self.cfg.download_vod)
        logging.info("Compress processed: %s", self.cfg.compress_processed_enabled)
        logging.info("Archive processed: %s", self.cfg.archive_processed_enabled)
        logging.info("Piero upload: %s", self.cfg.piero_upload_enabled)
        logging.info("Refresh: %.1f segundos", self.cfg.refresh)
        self.log_telegram_templates_path()
        self.check_piero_connectivity()

        if self.cfg.telegram_notify_startup:
            self.notify_template(
                "startup",
                channel=self.cfg.username,
                root_path=self.cfg.root_path,
            )

        self.loopcheck()

    def validate_config(self) -> None:
        if not self.cfg.client_id:
            raise ValueError("Falta client_id")
        if not self.cfg.client_secret:
            raise ValueError("Falta client_secret")
        if not self.cfg.username:
            raise ValueError("Falta username")
        if self.cfg.refresh < 1:
            logging.warning("Refresh < 1 no es válido. Se ajusta a 1.")
            self.cfg.refresh = 1
        if not (1 <= self.cfg.hls_segments_live <= 10):
            raise ValueError("hls_segments_live debe estar entre 1 y 10")
        if not (1 <= self.cfg.hls_segments_vod <= 10):
            raise ValueError("hls_segments_vod debe estar entre 1 y 10")
        if self.cfg.compress_processed_enabled and not self.cfg.compress_processed_path:
            raise ValueError(
                "Si compress_processed_enabled=true debes indicar compress_processed_path"
            )
        if self.cfg.compress_processed_enabled and not self.cfg.compress_processed_preset_file:
            raise ValueError(
                "Si compress_processed_enabled=true debes indicar compress_processed_preset_file"
            )
        if self.cfg.compress_processed_enabled and not self.cfg.compress_processed_preset_name:
            raise ValueError(
                "Si compress_processed_enabled=true debes indicar compress_processed_preset_name"
            )
        if (
            self.cfg.compress_processed_enabled
            and self.cfg.archive_processed_enabled
            and self.cfg.archive_processed_mode == "move"
        ):
            raise ValueError(
                "No se puede usar archive_processed_mode=move junto con la compresion en background"
            )
        if self.cfg.archive_processed_mode not in {"copy", "move"}:
            raise ValueError("archive_processed_mode debe ser 'copy' o 'move'")
        if self.cfg.archive_processed_enabled and not self.cfg.archive_processed_path:
            raise ValueError(
                "Si archive_processed_enabled=true debes indicar archive_processed_path"
            )
        if self.cfg.telegram_notifications_enabled:
            if not self.cfg.telegram_bot_token:
                raise ValueError(
                    "Si telegram_notifications_enabled=true debes indicar telegram_bot_token"
                )
            if not self.cfg.telegram_chat_id:
                raise ValueError(
                    "Si telegram_notifications_enabled=true debes indicar telegram_chat_id"
                )

        try:
            ZoneInfo(self.cfg.timezone_name)
        except Exception as exc:
            raise ValueError(f"Timezone inválida: {self.cfg.timezone_name}") from exc

    def notify(
        self,
        message: str,
        *,
        errors_only: bool = False,
        audience: str = "technical",
        notifier: Optional["TelegramNotifier"] = None,
    ) -> None:
        if errors_only and not self.cfg.telegram_notify_errors:
            return
        (notifier or self.notifier).send(message, audience=audience)

    def notify_template(
        self,
        template_name: str,
        *,
        errors_only: bool = False,
        audience: str = "technical",
        notifier: Optional["TelegramNotifier"] = None,
        **values: object,
    ) -> None:
        message = self.template_renderer.render(
            template_name, platform=self.platform, **values
        )
        self.notify(message, errors_only=errors_only, audience=audience, notifier=notifier)

    def notify_publishing_problem(self, template_name: str, **values: object) -> None:
        """Aviso técnico que llega aunque VK_NOTIFICATIONS_ENABLED=false: sin
        él, un video sin publicar pasaría inadvertido."""
        self.notify_template(
            template_name,
            errors_only=True,
            notifier=getattr(self, "_multipart_alert_notifier", None),
            **values,
        )

    def _notify_state_file_damaged(
        self, state_file: Path, damaged_file: Path, result: str
    ) -> None:
        self.notify_publishing_problem(
            "state_file_damaged",
            state_file=state_file,
            damaged_file=damaged_file,
            result=result,
        )

    def log_telegram_templates_path(self) -> None:
        if not self.cfg.telegram_templates_path:
            logging.info("Templates Telegram: defaults internos")
            return

        if self.cfg.telegram_templates_path.is_dir():
            logging.info("Templates Telegram: %s", self.cfg.telegram_templates_path)
            return

        logging.warning(
            "Carpeta de templates Telegram no encontrada: %s. Se usarán defaults internos.",
            self.cfg.telegram_templates_path,
        )

    def ensure_dependencies(self) -> None:
        required = [self.cfg.streamlink_binary, self.cfg.ffmpeg_binary]
        for binary in required:
            if shutil.which(binary) is None:
                raise RuntimeError(f"No se encontró '{binary}' en PATH")

        if self.cfg.compress_processed_enabled:
            if shutil.which(self.cfg.handbrake_binary) is None:
                raise RuntimeError(f"No se encontró '{self.cfg.handbrake_binary}' en PATH")
            if (
                not self.cfg.compress_processed_preset_file
                or not self.cfg.compress_processed_preset_file.is_file()
            ):
                raise RuntimeError(
                    f"No se encontró preset de HandBrake: {self.cfg.compress_processed_preset_file}"
                )

        if self.cfg.chat_download and shutil.which(self.cfg.tcd_binary) is None:
            raise RuntimeError(
                f"Se activó chat_download pero no se encontró '{self.cfg.tcd_binary}' en PATH"
            )

    def ensure_directories(self) -> None:
        self.recorded_root.mkdir(parents=True, exist_ok=True)
        self.processed_root.mkdir(parents=True, exist_ok=True)

    def handle_old_recordings_policy(self) -> None:
        if self.cfg.delete_recorded_mode == 0:
            answer = input(
                "¿Quieres borrar archivos previos de recorded? [y/N]: "
            ).strip().lower()
            should_delete = answer == "y"
        elif self.cfg.delete_recorded_mode == 2:
            should_delete = True
        else:
            should_delete = False

        if should_delete:
            for file in self.recorded_root.glob("*"):
                if file.is_file():
                    logging.info("Borrando archivo previo: %s", file)
                    file.unlink(missing_ok=True)

    def get_app_oauth_token(self) -> str:
        return self.get_app_oauth_token_for_session(self.session)

    def get_app_oauth_token_for_session(self, session: requests.Session) -> str:
        resp = session.post(
            self.TWITCH_TOKEN_URL,
            # En el cuerpo y no en la URL: los errores HTTP incluyen la URL.
            data={
                "client_id": self.cfg.client_id,
                "client_secret": self.cfg.client_secret,
                "grant_type": "client_credentials",
            },
            timeout=self.cfg.request_timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        token = data.get("access_token")
        if not token:
            raise RuntimeError("No se pudo obtener access_token")
        return token

    def get_api_headers(self) -> dict[str, str]:
        if not self.oauth_token:
            raise RuntimeError("OAuth token no inicializado")
        return {
            "Authorization": f"Bearer {self.oauth_token}",
            "Client-ID": self.cfg.client_id,
        }

    def get_channel_id(self, username: str) -> str:
        resp = self.session.get(
            self.TWITCH_USERS_URL,
            headers=self.get_api_headers(),
            params={"login": username},
            timeout=self.cfg.request_timeout,
        )
        resp.raise_for_status()
        data = resp.json().get("data", [])
        if not data:
            raise RuntimeError(f"Usuario de Twitch no encontrado: {username}")
        return data[0]["id"]

    def get_live_stream_info(self) -> Optional[dict]:
        resp = self.session.get(
            self.TWITCH_STREAMS_URL,
            headers=self.get_api_headers(),
            params={"user_id": self.channel_id},
            timeout=self.cfg.request_timeout,
        )

        if resp.status_code == 401:
            logging.warning("Token vencido o inválido. Renovando token.")
            self.oauth_token = self.get_app_oauth_token()
            resp = self.session.get(
                self.TWITCH_STREAMS_URL,
                headers=self.get_api_headers(),
                params={"user_id": self.channel_id},
                timeout=self.cfg.request_timeout,
            )

        resp.raise_for_status()
        data = resp.json().get("data", [])
        return data[0] if data else None

    def get_recent_vods_for_session(
        self,
        session: requests.Session,
        oauth_token: Optional[str],
        channel_id: Optional[str],
        first: int = 5,
    ) -> list[dict]:
        if not oauth_token:
            raise RuntimeError("OAuth token no inicializado")
        if not channel_id:
            raise RuntimeError("Channel id no inicializado")

        resp = session.get(
            self.TWITCH_VIDEOS_URL,
            headers={
                "Authorization": f"Bearer {oauth_token}",
                "Client-ID": self.cfg.client_id,
            },
            params={"user_id": channel_id, "type": "archive", "first": first},
            timeout=self.cfg.request_timeout,
        )
        resp.raise_for_status()
        return resp.json().get("data", [])

    def get_matching_vod_with_retry_for_session(
        self,
        session: requests.Session,
        oauth_token: Optional[str],
        channel_id: Optional[str],
        stream_started_at: Optional[datetime],
        stream_finished_at: datetime,
        attempts: int = 6,
        delay_seconds: float = 20.0,
    ) -> Optional[dict]:
        last_error: Optional[Exception] = None

        for attempt in range(1, attempts + 1):
            try:
                vods = self.get_recent_vods_for_session(
                    session,
                    oauth_token,
                    channel_id,
                    first=5,
                )
                if not stream_started_at:
                    if vods:
                        return vods[0]
                else:
                    match = self.find_matching_vod(
                        vods,
                        stream_started_at,
                        stream_finished_at,
                    )
                    if match:
                        return match

                logging.info(
                    "Aun no hay VOD compatible disponible en Twitch. Intento %s/%s.",
                    attempt,
                    attempts,
                )
            except Exception as exc:
                last_error = exc
                logging.warning(
                    "No se pudo obtener VOD compatible (intento %s/%s): %s",
                    attempt,
                    attempts,
                    exc,
                )

            if attempt < attempts:
                time.sleep(delay_seconds)

        if last_error:
            raise RuntimeError("No se pudo obtener VOD compatible tras varios intentos") from last_error

        return None

    def find_matching_vod(
        self,
        vods: list[dict],
        stream_started_at: datetime,
        stream_finished_at: datetime,
    ) -> Optional[dict]:
        window_start = stream_started_at - timedelta(minutes=15)
        window_end = stream_finished_at + timedelta(minutes=30)

        for vod in vods:
            created_at = parse_twitch_datetime(vod.get("created_at"))
            if not created_at:
                continue
            if window_start <= created_at <= window_end:
                return vod

        return None

    def log_offline(self, channel_label: str) -> None:
        """Anota el paso a offline y luego un recordatorio cada
        OFFLINE_LOG_INTERVAL_SECONDS; el resto de consultas va a DEBUG."""
        now = time.monotonic()
        due = (
            self._last_offline_log_at is None
            or now - self._last_offline_log_at >= OFFLINE_LOG_INTERVAL_SECONDS
        )
        if due:
            self._last_offline_log_at = now
        logging.log(
            logging.INFO if due else logging.DEBUG,
            "[%s] %s está offline. Consultando cada %.1fs",
            self.now_local().strftime("%H:%M:%S"),
            channel_label,
            self.cfg.refresh,
        )

    def loopcheck(self) -> None:
        while True:
            try:
                live_info = self.get_live_stream_info()
            except requests.RequestException as exc:
                logging.error("Error consultando Twitch API: %s", exc)
                time.sleep(self.cfg.refresh)
                continue
            except Exception as exc:
                logging.exception("Error inesperado consultando Twitch: %s", exc)
                time.sleep(self.cfg.refresh)
                continue

            if not live_info:
                self.log_offline(self.cfg.username)
                time.sleep(self.cfg.refresh)
                continue

            self._last_offline_log_at = None

            logging.info(
                "[%s] %s está EN VIVO - %s",
                self.now_local().strftime("%H:%M:%S"),
                self.cfg.username,
                live_info.get("title", ""),
            )

            try:
                self.handle_live_stream(live_info)
            except Exception as exc:
                logging.exception("Error procesando stream: %s", exc)
                self.notify_template(
                    "stream_processing_error",
                    channel=self.cfg.username,
                    details=exc,
                    errors_only=True,
                )

            logging.info("Volviendo a monitorear...")
            time.sleep(self.cfg.refresh)

    def handle_live_stream(self, live_info: dict) -> None:
        detected_at = self.now_local()
        present_date = detected_at.strftime("%Y%m%d")
        present_datetime = detected_at.strftime("%Y%m%d_%Hh%Mm%Ss")
        stream_started_at = parse_twitch_datetime(live_info.get("started_at"))

        stream_title = sanitize_name(live_info.get("title", "Untitled"))
        game_name = sanitize_name(live_info.get("game_name", "UnknownGame"))

        # VK suele reportar un título genérico (p. ej. "test"); si hay un
        # directo de Twitch en curso en este mismo momento, se usa su título
        # para nombrar las salidas de VK (comprimido/OneDrive/Piero) en vez
        # del propio de VK. El nombre interno de la grabación/procesado de
        # VK no cambia — solo el nombre "limpio" hacia afuera.
        piero_stream_title = stream_title
        if self.platform == "vk":
            twitch_recorder = getattr(self, "twitch_recorder", None)
            if twitch_recorder is not None and twitch_recorder.currently_recording_title:
                piero_stream_title = twitch_recorder.currently_recording_title

        if self.cfg.telegram_notify_live:
            self.notify_template(
                "live",
                channel=self.cfg.username,
                stream_title=stream_title,
                game_name=game_name,
                quality=self.cfg.quality,
            )

        initial_name = sanitize_name(
            f"{present_datetime}_{stream_title}_{game_name}_{self.cfg.username}.mp4"
        )

        recorded_file = self.make_safe_unique_file(self.recorded_root / initial_name)

        if self.cfg.telegram_notify_recording_started:
            self.notify_template(
                "recording_started",
                channel=self.cfg.username,
                quality=self.cfg.quality,
                recorded_file=recorded_file,
                recorded_file_name=recorded_file.name,
            )

        self.currently_recording_title = stream_title
        try:
            streamlink_returncode = self.run_streamlink_live(recorded_file)
        finally:
            self.currently_recording_title = None
        stream_finished_at = datetime.now(timezone.utc)

        if not recorded_file.exists():
            logging.warning("La grabación terminó pero no existe el archivo: %s", recorded_file)
            self.notify_template(
                "recording_missing_file",
                channel=self.cfg.username,
                recorded_file=recorded_file,
                recorded_file_name=recorded_file.name,
                errors_only=True,
            )
            return

        if streamlink_returncode != 0:
            logging.warning(
                "streamlink terminó con código %s. Se intentará procesar el archivo existente.",
                streamlink_returncode,
            )
            self.notify_template(
                "streamlink_error",
                channel=self.cfg.username,
                returncode=streamlink_returncode,
                recorded_file=recorded_file,
                recorded_file_name=recorded_file.name,
                errors_only=True,
            )

        if self.cfg.telegram_notify_recording_done:
            self.notify_template(
                "recording_done",
                channel=self.cfg.username,
                recorded_file=recorded_file,
                recorded_file_name=recorded_file.name,
            )

        # El número de parte se reserva ACÁ, en el thread único y secuencial de
        # detección — nunca dentro del procesamiento en background, que corre
        # en threads separados por segmento y puede terminar en cualquier
        # orden (un segmento chico puede "adelantar" a uno grande que empezó
        # antes). Reservarlo acá garantiza que el orden de los números
        # coincida con el orden real de grabación. Ver incidente del
        # 13-sep-2026 en docs/vk-multiplatform-recording-plan.md.
        #
        # Si un corte de streamlink/CDN nos hace "perder" el directo por unos
        # segundos y el mismo título vuelve a aparecer en vivo poco después
        # (ver incidente del 15-sep-2026, corte justo al cruzar medianoche),
        # esto NO es un directo nuevo: se numera como parte correlativa del
        # anterior, reutilizando su fecha de referencia en vez de reiniciar
        # el contador con la fecha actual.
        numbering_date = present_date
        is_continuation = False
        previous_session = self._last_recorded_session
        if (
            previous_session is not None
            and previous_session["title"] == piero_stream_title
            and (detected_at - previous_session["ended_at"]).total_seconds()
            <= self.cfg.piero_part_continuation_minutes * 60
        ):
            numbering_date = previous_session["date_prefix"]
            is_continuation = True

        clean_name = None
        if self.cfg.piero_upload_enabled or self.cfg.clean_artifact_names:
            clean_name = self.build_piero_display_name(
                numbering_date, piero_stream_title, archive_date=present_date
            )

        # Nombres realmente reservados, no un conteo: si el mismo título vuelve
        # el mismo día fuera de la ventana de continuación, la sesión nueva
        # arranca en (7), no en (1). Ver incidente del 13-dic-2026.
        part_names = list(previous_session["part_names"]) if is_continuation else []
        if clean_name:
            part_names.append(clean_name.removesuffix(".mp4"))

        self._last_recorded_session = {
            "title": piero_stream_title,
            "date_prefix": numbering_date,
            "ended_at": stream_finished_at,
            "part_names": part_names,
        }

        # Aviso de "posible corte, no directo multi-parte real": se agenda un
        # chequeo para dentro de la ventana de continuación + margen. Si para
        # entonces no llegó una parte más (self._last_recorded_session sigue
        # siendo exactamente esta), y hubo más de una parte en total, se
        # notifica una sola vez con los comandos ya armados para
        # vk-vod-manual.py. Ver incidente del 17-sep-2026.
        if self.platform == "vk" and self.cfg.piero_upload_enabled and self.cfg.telegram_notify_vk_multipart:
            self._schedule_multipart_check(
                date_prefix=numbering_date,
                title=piero_stream_title,
                part_names=part_names,
                ended_at=stream_finished_at,
            )

        self.start_recording_processing(
            recorded_file=recorded_file,
            live_info=live_info,
            stream_title=stream_title,
            game_name=game_name,
            present_date=present_date,
            present_datetime=present_datetime,
            stream_started_at=stream_started_at,
            stream_finished_at=stream_finished_at,
            clean_name=clean_name,
        )

    def start_recording_processing(
        self,
        recorded_file: Path,
        live_info: dict,
        stream_title: str,
        game_name: str,
        present_date: str,
        present_datetime: str,
        stream_started_at: Optional[datetime],
        stream_finished_at: datetime,
        clean_name: Optional[str] = None,
    ) -> None:
        worker = threading.Thread(
            target=self.process_recording,
            kwargs={
                "recorded_file": recorded_file,
                "live_info": live_info,
                "stream_title": stream_title,
                "game_name": game_name,
                "present_date": present_date,
                "present_datetime": present_datetime,
                "stream_started_at": stream_started_at,
                "stream_finished_at": stream_finished_at,
                "clean_name": clean_name,
            },
            daemon=True,
            name=f"process-recording-{self.cfg.username}",
        )
        worker.start()
        logging.info("Procesamiento de grabación lanzado en background.")

    def process_recording(
        self,
        recorded_file: Path,
        live_info: dict,
        stream_title: str,
        game_name: str,
        present_date: str,
        present_datetime: str,
        stream_started_at: Optional[datetime],
        stream_finished_at: datetime,
        clean_name: Optional[str] = None,
    ) -> None:
        try:
            self._process_recording(
                recorded_file=recorded_file,
                live_info=live_info,
                stream_title=stream_title,
                game_name=game_name,
                present_date=present_date,
                present_datetime=present_datetime,
                stream_started_at=stream_started_at,
                stream_finished_at=stream_finished_at,
                clean_name=clean_name,
            )
        except Exception as exc:
            logging.exception("Error en procesamiento background: %s", exc)
            self.notify_template(
                "background_processing_error",
                channel=self.cfg.username,
                recorded_file=recorded_file,
                recorded_file_name=recorded_file.name,
                details=exc,
                errors_only=True,
            )

    def _process_recording(
        self,
        recorded_file: Path,
        live_info: dict,
        stream_title: str,
        game_name: str,
        present_date: str,
        present_datetime: str,
        stream_started_at: Optional[datetime],
        stream_finished_at: datetime,
        clean_name: Optional[str] = None,
    ) -> None:
        processed_dir, recorded_name, processed_name = self.build_targets(
            live_info=live_info,
            fallback_title=stream_title,
            fallback_game=game_name,
            present_date=present_date,
            present_datetime=present_datetime,
        )

        processed_dir.mkdir(parents=True, exist_ok=True)

        new_recorded_file = self.make_safe_unique_file(self.recorded_root / recorded_name)
        if recorded_file != new_recorded_file:
            recorded_file.rename(new_recorded_file)
            recorded_file = new_recorded_file

        processed_file = self.make_safe_unique_file(processed_dir / processed_name)

        logging.info("Reparando video con ffmpeg...")
        try:
            self.run_ffmpeg_fix(recorded_file, processed_file)
        except Exception as exc:
            logging.exception("No se pudo procesar video con ffmpeg: %s", exc)
            self.notify_template(
                "ffmpeg_error",
                channel=self.cfg.username,
                recorded_file=recorded_file,
                recorded_file_name=recorded_file.name,
                details=exc,
                errors_only=True,
            )
            return

        logging.info("Video procesado: %s", processed_file)
        if self.cfg.telegram_notify_processed:
            self.notify_template(
                "processed",
                channel=self.cfg.username,
                processed_file=processed_file,
                processed_file_name=processed_file.name,
            )
        # clean_name ya viene reservado desde handle_live_stream() (thread
        # secuencial, sin competencia entre segmentos) — no se vuelve a pedir
        # acá. Reusar el mismo valor en los tres destinos (comprimido,
        # OneDrive, Piero) evita que cada uno pida un número distinto.
        piero_on_ready = None
        if self.cfg.piero_upload_enabled:
            pending_id = self.piero_pending_queue.add(
                processed_file=str(processed_file),
                present_date=present_date,
                stream_title=stream_title,
                platform=self.platform,
                display_name=clean_name,
            )

            def piero_on_ready(
                artifact_path: Path,
                _pending_id: str = pending_id,
                _clean_name: Optional[str] = clean_name,
            ) -> None:
                self.upload_to_piero(
                    artifact_path,
                    present_date,
                    stream_title,
                    pending_id=_pending_id,
                    display_name=_clean_name,
                )

        # El nombre limpio solo reemplaza el nombre interno del comprimido y
        # de OneDrive si TWITCH_CLEAN_ARTIFACT_NAMES está activo — si solo
        # PIERO_UPLOAD_ENABLED lo reservó, Piero lo usa igual (arriba) pero
        # estos dos destinos conservan su nombre interno de siempre.
        output_name = clean_name if self.cfg.clean_artifact_names else None
        self.compress_processed_file(processed_file, on_ready=piero_on_ready, output_name=output_name)
        self.archive_processed_file(processed_file, present_date, output_name=output_name)
        self.start_post_stream_tasks(
            processed_dir,
            processed_name,
            stream_started_at,
            stream_finished_at,
        )

    def build_targets(
        self,
        live_info: dict,
        fallback_title: str,
        fallback_game: str,
        present_date: str,
        present_datetime: str,
    ) -> tuple[Path, str, str]:
        game_name = sanitize_name(live_info.get("game_name", fallback_game))
        title = fallback_title
        date_prefix = present_date
        time_suffix = present_datetime.split("_", 1)[1]

        recorded_name = sanitize_name(
            f"{present_datetime}_{title}_{game_name}_{self.cfg.username}.mp4"
        )

        processed_name = sanitize_name(
            f"{present_date}_{fallback_title}_{time_suffix}.mp4"
        )

        if self.cfg.short_folder:
            folder_name = date_prefix
        else:
            folder_name = sanitize_name(
                f"{date_prefix}_{title}_{game_name}_{self.cfg.username}"
            )

        processed_dir = (
            self.processed_root / folder_name
            if self.cfg.make_stream_folder
            else self.processed_root
        )

        candidate = processed_dir / processed_name
        candidate = self.ensure_path_length(
            candidate,
            fallback_title,
            game_name,
            None,
            present_date,
            present_datetime,
        )

        return candidate.parent, recorded_name, candidate.name

    def run_streamlink_live(self, output_file: Path) -> int:
        cmd = [self.cfg.streamlink_binary]

        if self.cfg.streamlink_debug:
            cmd += ["--loglevel", "trace"]

        if self.cfg.oauth_private:
            cmd += [
                "--twitch-api-header=Authorization=OAuth " + self.cfg.oauth_private,
                "--http-cookie",
                f"auth-token={self.cfg.oauth_private}",
            ]

        cmd += [
            "--stream-segment-threads",
            str(self.cfg.hls_segments_live),
            "--hls-live-restart",
            "--retry-streams",
            str(int(self.cfg.refresh)),
            "https://twitch.tv/" + self.cfg.username,
            self.cfg.quality,
            "-o",
            str(output_file),
        ]

        logging.info("Iniciando streamlink live...")
        logging.debug("CMD: %s", " ".join(cmd))
        result = subprocess.run(cmd, check=False)
        return result.returncode

    def run_ffmpeg_fix(self, input_file: Path, output_file: Path) -> None:
        cmd = [
            self.cfg.ffmpeg_binary,
            "-y",
            "-i",
            str(input_file),
            "-analyzeduration",
            "2147483647",
            "-probesize",
            "2147483647",
            "-c:v",
            "copy",
            "-c:a",
            "copy",
            "-start_at_zero",
            "-copyts",
            "-movflags",
            "+faststart",
            str(output_file),
        ]
        logging.debug("CMD: %s", " ".join(cmd))
        subprocess.run(cmd, check=True)

    def download_chat(self, vod_id: str, processed_dir: Path, final_name: str) -> None:
        chat_base = processed_dir / f"{Path(final_name).stem}_chat"
        chat_dir = self.make_unique_dir(chat_base)
        chat_dir.mkdir(parents=True, exist_ok=True)

        cmd = [
            self.cfg.tcd_binary,
            "-v",
            vod_id,
            "--client-id",
            self.cfg.client_id,
            "--client-secret",
            self.cfg.client_secret,
            "--timezone",
            self.cfg.timezone_name,
            "-f",
            "irc,ssa,json",
            "-o",
            str(chat_dir),
        ]
        logging.info("Descargando chat del VOD %s...", vod_id)
        logging.debug("CMD: %s", " ".join(cmd))
        result = subprocess.run(
            cmd,
            check=False,
            capture_output=True,
            text=True,
        )

        if result.returncode != 0:
            stderr = (result.stderr or "").strip()
            stdout = (result.stdout or "").strip()
            details = stderr or stdout or f"codigo de salida {result.returncode}"
            logging.warning("No se pudo descargar el chat del VOD %s: %s", vod_id, details)
            self.notify_template(
                "chat_download_error",
                vod_id=vod_id,
                details=details,
                errors_only=True,
            )
            return

        logging.info("Chat descargado en: %s", chat_dir)
        if self.cfg.telegram_notify_post_tasks:
            self.notify_template(
                "chat_downloaded",
                vod_id=vod_id,
                chat_dir=chat_dir,
                chat_dir_name=chat_dir.name,
            )

    def download_vod(self, vod_id: str, final_name: str) -> None:
        vod_target = self.make_safe_unique_file(self.recorded_root / f"VOD_{final_name}")

        cmd = [self.cfg.streamlink_binary]

        if self.cfg.streamlink_debug:
            cmd += ["--loglevel", "trace"]

        if self.cfg.oauth_private:
            cmd += [
                "--twitch-api-header=Authorization=OAuth " + self.cfg.oauth_private,
                "--http-cookie",
                f"auth-token={self.cfg.oauth_private}",
            ]

        cmd += [
            "--stream-segment-threads",
            str(self.cfg.hls_segments_vod),
            "https://twitch.tv/videos/" + vod_id,
            self.cfg.quality,
            "-o",
            str(vod_target),
        ]

        logging.info("Descargando VOD %s...", vod_id)
        logging.debug("CMD: %s", " ".join(cmd))
        result = subprocess.run(cmd, check=False)
        if result.returncode != 0:
            logging.warning("No se pudo descargar el VOD %s. Codigo: %s", vod_id, result.returncode)
            self.notify_template(
                "vod_download_error",
                vod_id=vod_id,
                returncode=result.returncode,
                errors_only=True,
            )
            return

        if self.cfg.telegram_notify_post_tasks:
            self.notify_template(
                "vod_downloaded",
                vod_id=vod_id,
                vod_target=vod_target,
                vod_target_name=vod_target.name,
            )

    def now_local(self) -> datetime:
        return datetime.now(ZoneInfo(self.cfg.timezone_name))

    def compress_processed_file(
        self,
        processed_file: Path,
        on_ready: Optional[Callable[[Path], None]] = None,
        output_name: Optional[str] = None,
    ) -> None:
        """Comprime en background si corresponde.

        `on_ready`, si se indica, recibe el artefacto final apenas se sabe
        cuál es: el propio `processed_file` de inmediato si no hubo
        compresión (deshabilitada o bajo el umbral de tamaño), o el archivo
        comprimido una vez que HandBrake termina con éxito. Si HandBrake
        falla, se usa `processed_file` como respaldo (ya tiene faststart).

        `output_name`, si se indica, reemplaza el nombre interno
        `{stem}{sufijo}.mp4` por ese nombre completo (con extensión) — lo usa
        `TWITCH_CLEAN_ARTIFACT_NAMES` para que el comprimido salga con el
        mismo nombre limpio que se sube a Piero, sin recalcularlo dos veces.
        """
        if (
            not self.cfg.compress_processed_enabled
            or not self.cfg.compress_processed_path
            or not self.cfg.compress_processed_preset_file
        ):
            if on_ready:
                on_ready(processed_file)
            return

        if self.cfg.compress_min_size_bytes > 0:
            try:
                processed_size = processed_file.stat().st_size
            except OSError:
                processed_size = 0
            if processed_size < self.cfg.compress_min_size_bytes:
                logging.info(
                    "Compresion omitida: %s (%.2f GB) no supera el umbral de %.2f GB",
                    processed_file,
                    processed_size / (1024 ** 3),
                    self.cfg.compress_min_size_bytes / (1024 ** 3),
                )
                if on_ready:
                    on_ready(processed_file)
                return

        compress_root = self.cfg.compress_processed_path.expanduser().resolve()
        compress_root.mkdir(parents=True, exist_ok=True)

        compressed_target = self.make_safe_unique_file(
            compress_root
            / (
                output_name
                or f"{processed_file.stem}{self.cfg.compress_processed_suffix}{processed_file.suffix}"
            )
        )
        log_file = compressed_target.with_suffix(".handbrake.log")

        cmd = [
            self.cfg.handbrake_binary,
            "--preset-import-file",
            str(self.cfg.compress_processed_preset_file),
            "--preset",
            self.cfg.compress_processed_preset_name,
            "-i",
            str(processed_file),
            "-o",
            str(compressed_target),
        ]

        logging.info("Iniciando compresion en background: %s", compressed_target)
        logging.debug("CMD: %s", " ".join(cmd))

        with log_file.open("ab") as log_handle:
            process = subprocess.Popen(
                cmd,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )

        should_watch_compression = (
            self.cfg.telegram_notify_post_tasks
            or self.cfg.telegram_notify_errors
            or on_ready is not None
        )

        if self.cfg.telegram_notify_post_tasks:
            self.notify_template(
                "compression_started",
                processed_file=processed_file,
                processed_file_name=processed_file.name,
                compressed_target=compressed_target,
                compressed_target_name=compressed_target.name,
            )

        if should_watch_compression:
            worker = threading.Thread(
                target=self.watch_compression_process,
                args=(process, processed_file, compressed_target, log_file, on_ready),
                daemon=True,
                name=f"handbrake-{self.cfg.username}",
            )
            worker.start()

    def watch_compression_process(
        self,
        process: subprocess.Popen,
        processed_file: Path,
        compressed_target: Path,
        log_file: Path,
        on_ready: Optional[Callable[[Path], None]] = None,
    ) -> None:
        returncode = process.wait()
        if returncode == 0:
            if self.cfg.telegram_notify_post_tasks:
                self.notify_template(
                    "compression_done",
                    compressed_target=compressed_target,
                    compressed_target_name=compressed_target.name,
                )
            if on_ready:
                on_ready(compressed_target)
            return

        logging.warning("HandBrake terminó con código %s. Log: %s", returncode, log_file)
        self.notify_template(
            "compression_error",
            returncode=returncode,
            log_file=log_file,
            log_file_name=log_file.name,
            errors_only=True,
        )
        if on_ready:
            # HandBrake falló: el procesado sin comprimir ya tiene faststart,
            # sigue siendo un artefacto válido para publicar.
            on_ready(processed_file)

    def archive_processed_file(
        self,
        processed_file: Path,
        present_date: str,
        output_name: Optional[str] = None,
    ) -> None:
        if not self.cfg.archive_processed_enabled or not self.cfg.archive_processed_path:
            return

        archive_root = self.cfg.archive_processed_path.expanduser().resolve()
        if self.cfg.archive_group_by_date:
            archive_root = archive_root / dated_archive_subfolder(present_date)
        archive_root.mkdir(parents=True, exist_ok=True)

        archive_target = self.make_safe_unique_file(
            archive_root / (output_name or processed_file.name)
        )

        if self.cfg.archive_processed_mode == "move":
            shutil.move(str(processed_file), str(archive_target))
            logging.info("Archivo procesado movido a: %s", archive_target)
            if self.cfg.telegram_notify_archive:
                self.notify_template(
                    "archive_moved",
                    channel=self.cfg.username,
                    processed_file=processed_file,
                    processed_file_name=processed_file.name,
                    archive_target=archive_target,
                    archive_target_name=archive_target.name,
                    archive_public_url=self.cfg.archive_public_url,
                    audience="public",
                )
            return

        shutil.copy2(processed_file, archive_target)
        logging.info("Archivo procesado copiado a: %s", archive_target)
        if self.cfg.telegram_notify_archive:
            self.notify_template(
                "archive_copied",
                channel=self.cfg.username,
                processed_file=processed_file,
                processed_file_name=processed_file.name,
                archive_target=archive_target,
                archive_target_name=archive_target.name,
                archive_public_url=self.cfg.archive_public_url,
                audience="public",
            )

    def check_piero_connectivity(self) -> None:
        """Chequeo best-effort al iniciar: si PIERO_UPLOAD_ENABLED=true, confirma
        que el ssh a Piero funciona. No bloquea el arranque ni detiene el
        monitoreo si falla — solo deja evidencia clara en vez de que el
        primer indicio del problema sea, horas después, una racha de
        subidas fallidas en logs/piero-upload.log."""
        if not self.cfg.piero_upload_enabled:
            return

        try:
            subprocess.run(
                ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", self.cfg.piero_ssh_alias, "echo ok"],
                check=True,
                capture_output=True,
                timeout=15,
            )
            logging.info("Conectividad a Piero verificada correctamente.")
        except Exception as exc:
            logging.warning(
                "No se pudo verificar conectividad a Piero al iniciar (%s). "
                "Las subidas a Piero probablemente fallarán hasta que se resuelva.",
                exc,
            )
            self.notify_template(
                "piero_connectivity_error",
                details=exc,
                errors_only=True,
            )

    def _clean_name_folders(self, archive_date: str) -> list[Path]:
        """Carpetas locales donde se usa el nombre de publicación. Sin
        TWITCH_CLEAN_ARTIFACT_NAMES esas copias llevan un nombre interno."""
        if not self.cfg.clean_artifact_names:
            return []
        folders = []
        if self.cfg.compress_processed_enabled and self.cfg.compress_processed_path:
            folders.append(self.cfg.compress_processed_path.expanduser().resolve())
        if self.cfg.archive_processed_enabled and self.cfg.archive_processed_path:
            archive_root = self.cfg.archive_processed_path.expanduser().resolve()
            if self.cfg.archive_group_by_date:
                archive_root = archive_root / dated_archive_subfolder(archive_date)
            folders.append(archive_root)
        return folders

    def _is_publish_name_taken(self, display_name: str, folders: list[Path]) -> bool:
        try:
            return any((folder / display_name).exists() for folder in folders) or any(
                entry.get("display_name") == display_name
                for entry in self.piero_pending_queue.all().values()
            )
        except OSError as exc:
            # Perder la grabación sería peor: la subida no reemplaza videos.
            logging.warning("No se pudo comprobar si '%s' está libre: %s", display_name, exc)
            return False

    def build_piero_display_name(
        self, present_date: str, stream_title: str, archive_date: Optional[str] = None
    ) -> str:
        """Reserva el siguiente número cuyo nombre esté libre en la Mac, en
        OneDrive y en la cola. `archive_date` ubica la carpeta de OneDrive, que
        difiere de `present_date` si la parte continúa tras la medianoche."""
        sanitized_title = sanitize_name(stream_title)
        key = f"{present_date}|{sanitized_title}|{self.platform}"
        folders = self._clean_name_folders(archive_date or present_date)
        max_length = min(
            (MAX_PATH_LEN - 1 - TEMP_SUFFIX_RESERVE - len(f"{folder}/") for folder in folders),
            default=None,
        )
        while True:
            part_number = self.piero_manifest.next_part_number(key)
            display_name = piero_display_name(
                present_date, stream_title, self.platform, part_number, max_length
            )
            if not self._is_publish_name_taken(display_name, folders):
                return display_name
            logging.warning("El nombre '%s' ya está en uso; se prueba el siguiente.", display_name)

    def _schedule_multipart_check(
        self, *, date_prefix: str, title: str, part_names: list[str], ended_at: datetime
    ) -> None:
        delay_seconds = self.cfg.piero_part_continuation_minutes * 60 + 5
        timer = threading.Timer(
            delay_seconds,
            self._notify_if_multipart_session_ended,
            kwargs={
                "date_prefix": date_prefix,
                "title": title,
                "part_names": part_names,
                "ended_at": ended_at,
            },
        )
        timer.daemon = True
        timer.start()

    def _notify_if_multipart_session_ended(
        self, *, date_prefix: str, title: str, part_names: list[str], ended_at: datetime
    ) -> None:
        current = self._last_recorded_session
        if (
            current is None
            or current["title"] != title
            or current["date_prefix"] != date_prefix
            or current["ended_at"] != ended_at
        ):
            # Llegó una parte más después de agendar este chequeo (o cambió
            # de sesión): esta ya no es la última parte, no corresponde
            # avisar acá — lo hará el chequeo agendado por esa parte nueva.
            return

        if len(part_names) <= 1:
            return

        # shlex.quote (comillas simples) y no comillas dobles: en zsh, un título
        # con "!" dentro de comillas dobles dispara la expansión de historial.
        cleanup_args = " \\\n".join(f"  {shlex.quote(name)}" for name in part_names)
        cleanup_command = f".venv/bin/python3 vk-vod-manual.py cleanup \\\n{cleanup_args}"

        fetch_command = (
            ".venv/bin/python3 vk-vod-manual.py fetch '<PEGAR-LINK-DEL-VOD-AQUI>' "
            f"{shlex.quote(part_names[0])}"
        )

        self.notify_template(
            "multipart_detected",
            channel=self.cfg.username,
            stream_title=title,
            parts_count=len(part_names),
            cleanup_command=cleanup_command,
            fetch_command=fetch_command,
            notifier=self._multipart_alert_notifier,
        )

    def upload_to_piero(
        self,
        artifact_path: Path,
        present_date: str,
        stream_title: str,
        pending_id: Optional[str] = None,
        display_name: Optional[str] = None,
    ) -> None:
        if not self.cfg.piero_upload_enabled:
            return

        worker = threading.Thread(
            target=self.run_piero_upload,
            args=(artifact_path, present_date, stream_title, pending_id, display_name),
            daemon=True,
            name=f"piero-upload-{self.cfg.username}",
        )
        worker.start()

    def run_piero_upload(
        self,
        artifact_path: Path,
        present_date: str,
        stream_title: str,
        pending_id: Optional[str] = None,
        display_name: Optional[str] = None,
    ) -> None:
        logger = get_piero_logger(self.cfg.piero_upload_log_path)
        try:
            self._upload_to_piero(
                artifact_path, present_date, stream_title, logger, display_name=display_name
            )
            if pending_id is not None:
                self.piero_pending_queue.remove(pending_id)
        except PublishNameConflict as exc:
            logger.error("No se subió %s. %s", artifact_path, exc)
            self.notify_publishing_problem(
                "publish_name_conflict",
                destination="Piero",
                artifact_path=artifact_path,
                target_path=exc.target_path,
            )
            if pending_id is not None:
                self.piero_pending_queue.remove(pending_id)
        except Exception as exc:
            logger.exception("Error subiendo a Piero: %s", exc)
            self.notify_template(
                "piero_upload_error",
                artifact_name=artifact_path.name,
                details=exc,
                errors_only=True,
            )

    def _rsync_to_piero_with_retry(
        self,
        artifact_path: Path,
        remote_dir: str,
        display_name: str,
        logger: logging.Logger,
    ) -> None:
        """mkdir + rsync a Piero, con reintentos y backoff exponencial.

        `rsync --partial` deja lo ya transferido en el destino (o en
        `.rsync-partial`), así que un reintento retoma donde quedó en vez de
        volver a mandar todo — barato incluso para archivos grandes. Pensado
        para cortes transitorios del túnel/red hacia Piero (ver incidente del
        21 y 24-sep-2026: "Connection ... closed by remote host" / "Broken
        pipe" en medio de una subida, con el túnel reconectando solo segundos
        después).

        `--ignore-existing` no reemplaza un video ya publicado, pero también
        termina sin error al omitirlo: por eso se compara el remoto después.
        """
        remote_target = f"{remote_dir}/{display_name}"
        attempts = max(1, self.cfg.piero_upload_retry_max)
        last_exc: Optional[Exception] = None

        for attempt in range(1, attempts + 1):
            try:
                subprocess.run(
                    [
                        "ssh",
                        self.cfg.piero_ssh_alias,
                        f"mkdir -p {shlex.quote(remote_dir)}",
                    ],
                    check=True,
                )
                subprocess.run(
                    [
                        "rsync",
                        "-avh",
                        "--partial",
                        "--partial-dir=.rsync-partial",
                        "--ignore-existing",
                        str(artifact_path),
                        f"{self.cfg.piero_ssh_alias}:{remote_target}",
                    ],
                    check=True,
                )
                remote_stat = subprocess.run(
                    ["ssh", self.cfg.piero_ssh_alias, remote_stat_command(remote_target)],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                if not matches_remote_stat(artifact_path, remote_stat.stdout):
                    raise PublishNameConflict(remote_target)
                return
            except (subprocess.CalledProcessError, ValueError) as exc:
                last_exc = exc
                if attempt >= attempts:
                    break
                delay = self.cfg.piero_upload_retry_delay_seconds * (2 ** (attempt - 1))
                logger.warning(
                    "Intento %s/%s de subida a Piero falló (%s). Reintentando en %.0fs...",
                    attempt,
                    attempts,
                    exc,
                    delay,
                )
                time.sleep(delay)

        assert last_exc is not None
        raise last_exc

    def _upload_to_piero(
        self,
        artifact_path: Path,
        present_date: str,
        stream_title: str,
        logger: logging.Logger,
        display_name: Optional[str] = None,
    ) -> None:
        if not artifact_path.is_file():
            raise FileNotFoundError(f"No existe el artefacto a subir: {artifact_path}")

        # Si ya se calculó antes (TWITCH_CLEAN_ARTIFACT_NAMES), se reusa tal
        # cual — evita pedir un segundo número de parte para el mismo directo.
        display_name = display_name or self.build_piero_display_name(present_date, stream_title)
        remote_dir = (
            f"{self.cfg.piero_remote_base_path}/"
            f"{dated_archive_subfolder(present_date).as_posix()}"
        )
        remote_target = f"{remote_dir}/{display_name}"

        logger.info(
            "Subiendo %s -> %s:%s", artifact_path, self.cfg.piero_ssh_alias, remote_target
        )

        self._rsync_to_piero_with_retry(artifact_path, remote_dir, display_name, logger)
        logger.info("Subida completa: %s", remote_target)

        # --min-age-seconds 0: el generador rechaza archivos recién modificados
        # y rsync conserva la fecha original. Acá el rsync ya terminó.
        poster_cmd = (
            f"nice -n 15 ionice -c3 python3 {shlex.quote(self.cfg.piero_poster_script_path)} "
            f"{shlex.quote(remote_target)} --missing-only --min-age-seconds 0"
        )
        try:
            subprocess.run(["ssh", self.cfg.piero_ssh_alias, poster_cmd], check=True)
            logger.info("Portada generada para %s", display_name)
        except subprocess.CalledProcessError as exc:
            # La subida ya está hecha; un fallo de portada no es un fallo de subida.
            logger.warning("Subida OK pero fallo la generación de portada: %s", exc)

        if self.cfg.telegram_notify_piero_upload:
            self.notify_template(
                "piero_upload_done",
                piero_file_name=display_name,
                piero_remote_dir=remote_dir,
                piero_public_url=piero_public_url(
                    self.cfg.piero_public_base_url, present_date, display_name
                ),
                audience="public",
            )

    def start_post_stream_tasks(
        self,
        processed_dir: Path,
        processed_name: str,
        stream_started_at: Optional[datetime],
        stream_finished_at: datetime,
    ) -> None:
        if not (self.cfg.chat_download or self.cfg.download_vod):
            return

        worker = threading.Thread(
            target=self.run_post_stream_tasks,
            args=(processed_dir, processed_name, stream_started_at, stream_finished_at),
            daemon=True,
            name=f"post-stream-{self.cfg.username}",
        )
        worker.start()
        logging.info("Tareas de VOD/chat lanzadas en background.")

    def run_post_stream_tasks(
        self,
        processed_dir: Path,
        processed_name: str,
        stream_started_at: Optional[datetime],
        stream_finished_at: datetime,
    ) -> None:
        session = requests.Session()

        try:
            oauth_token = self.get_app_oauth_token_for_session(session)
            latest_vod = self.get_matching_vod_with_retry_for_session(
                session,
                oauth_token,
                self.channel_id,
                stream_started_at,
                stream_finished_at,
            )
        except Exception as exc:
            logging.warning("No se pudo obtener el ultimo VOD: %s", exc)
            self.notify_template(
                "post_stream_vod_error",
                details=exc,
                errors_only=True,
            )
            return

        if not latest_vod:
            logging.warning("No se encontro VOD para tareas post-stream.")
            if self.cfg.telegram_notify_post_tasks:
                self.notify_template("post_stream_vod_not_found")
            return

        vod_id = latest_vod.get("id")
        if not vod_id:
            logging.warning("El VOD obtenido no trae id. Se omiten tareas post-stream.")
            self.notify_template(
                "post_stream_vod_missing_id",
                errors_only=True,
            )
            return

        if self.cfg.chat_download:
            self.download_chat(vod_id, processed_dir, processed_name)

        if self.cfg.download_vod:
            self.download_vod(vod_id, processed_name)

    def make_unique_file(self, path: Path) -> Path:
        if not path.exists():
            return path

        counter = 1
        while True:
            candidate = path.with_name(f"{path.stem} ({counter}){path.suffix}")
            if not candidate.exists():
                return candidate
            counter += 1

    def make_unique_dir(self, path: Path) -> Path:
        if not path.exists():
            return path

        counter = 1
        while True:
            candidate = path.parent / f"{path.name} ({counter})"
            if not candidate.exists():
                return candidate
            counter += 1

    def make_safe_unique_file(self, path: Path) -> Path:
        safe_name = sanitize_name(path.name)
        candidate = path.with_name(safe_name)
        candidate = self.ensure_simple_path_length(candidate)
        return self.make_unique_file(candidate)

    def ensure_simple_path_length(self, path: Path) -> Path:
        if len(str(path)) < MAX_PATH_LEN:
            return path

        stem = path.stem
        suffix = path.suffix
        overflow = len(str(path)) - MAX_PATH_LEN
        trimmed = stem[:-overflow] if overflow < len(stem) else stem[:40]
        trimmed = trimmed.rstrip(" ._-")
        return path.with_name(f"{trimmed}{suffix}")

    def ensure_path_length(
        self,
        candidate: Path,
        title: str,
        game_name: str,
        vod_id: Optional[str],
        date_prefix: str,
        present_datetime: str,
    ) -> Path:
        if len(str(candidate)) < MAX_PATH_LEN:
            return candidate

        current_title = title
        time_suffix = present_datetime.split("_", 1)[1]

        for _ in range(12):
            if len(current_title) <= 12:
                break

            current_title = current_title[:-10].rstrip(" ._-")

            if vod_id:
                filename = sanitize_name(
                    f"{date_prefix}_({self.now_local().strftime('%H-%M')})_{vod_id}_{current_title}_{game_name}_{self.cfg.username}.mp4"
                )
            else:
                filename = sanitize_name(
                    f"{date_prefix}_{current_title}_{time_suffix}.mp4"
                )

            if self.cfg.short_folder:
                folder_name = date_prefix
            else:
                folder_name = sanitize_name(
                    f"{date_prefix}_{current_title}_{game_name}_{self.cfg.username}"
                )

            processed_dir = (
                self.processed_root / folder_name
                if self.cfg.make_stream_folder
                else self.processed_root
            )

            new_candidate = processed_dir / filename
            if len(str(new_candidate)) < MAX_PATH_LEN:
                logging.warning("Ruta demasiado larga. Se recortó el título.")
                return new_candidate

        logging.warning("No se pudo optimizar bien la ruta. Aplicando recorte simple.")
        return self.ensure_simple_path_length(candidate)


class VkRecorder(TwitchRecorder):
    SUPPORTED_HOSTS = {"live.vkvideo.ru", "live.vkplay.ru", "vkplay.live"}

    def __init__(self, cfg: Config) -> None:
        vk_cfg = replace(
            cfg,
            oauth_private="",
            username=cfg.vk_channel_name,
            quality=cfg.vk_quality,
            refresh=cfg.vk_refresh,
            request_timeout=cfg.vk_request_timeout,
            chat_download=False,
            download_vod=False,
            hls_segments_live=cfg.vk_hls_segments_live,
            delete_recorded_mode=1,
            telegram_notifications_enabled=(
                cfg.telegram_notifications_enabled
                and cfg.vk_notifications_enabled
            ),
        )
        super().__init__(vk_cfg)
        self.platform = "vk"
        self.stream_url = cfg.vk_stream_url
        self.recorded_root = self.cfg.root_path / "recorded" / "vk" / self.cfg.username
        self.processed_root = self.cfg.root_path / "processed" / "vk" / self.cfg.username
        # Se asigna desde main() una vez que existe la instancia de Twitch,
        # para poder tomar su título en curso al nombrar las salidas de VK.
        self.twitch_recorder: Optional["TwitchRecorder"] = None
        # El aviso de multi-parte usa este notifier aparte (basado en el cfg
        # ORIGINAL, sin el AND con vk_notifications_enabled) para que llegue
        # igual aunque VK_NOTIFICATIONS_ENABLED=false silencie el resto de
        # notificaciones de VK (en vivo, errores, piero_upload_done, etc.).
        # Decisión del 5-oct-2026: ese flag existe para no duplicar avisos
        # rutinarios, pero el aviso de multi-parte requiere acción manual,
        # no es ruido rutinario.
        self._multipart_alert_notifier = TelegramNotifier(cfg)

    def run(self) -> None:
        self.validate_config()
        self.ensure_dependencies()
        self.ensure_directories()

        logging.info("Monitor VK Video Live iniciado")
        logging.info("Canal VK: %s", self.cfg.username)
        logging.info("URL VK: %s", self.stream_url)
        logging.info("Calidad VK: %s", self.cfg.quality)
        logging.info("Notificaciones VK: %s", self.cfg.telegram_notifications_enabled)
        logging.info("Refresh VK: %.1f segundos", self.cfg.refresh)

        if self.cfg.telegram_notify_startup:
            self.notify_template(
                "startup",
                channel=self.cfg.username,
                root_path=self.cfg.root_path,
            )

        self.loopcheck()

    def validate_config(self) -> None:
        if not self.stream_url:
            raise ValueError("Si VK_ENABLED=true debes indicar VK_STREAM_URL")

        parsed_url = urlparse(self.stream_url)
        if parsed_url.scheme != "https" or parsed_url.hostname not in self.SUPPORTED_HOSTS:
            supported = ", ".join(sorted(self.SUPPORTED_HOSTS))
            raise ValueError(
                f"VK_STREAM_URL debe ser una URL HTTPS de VK Video Live ({supported})"
            )
        if self.cfg.request_timeout < 1:
            raise ValueError("VK_REQUEST_TIMEOUT debe ser mayor o igual a 1")
        if self.cfg.vk_start_retry_delay < 1:
            raise ValueError("VK_START_RETRY_DELAY debe ser mayor o igual a 1")
        if self.cfg.vk_start_retry_max < 1:
            raise ValueError("VK_START_RETRY_MAX debe ser mayor o igual a 1")
        if self.cfg.vk_open_retry_attempts < 1:
            raise ValueError("VK_OPEN_RETRY_ATTEMPTS debe ser mayor o igual a 1")
        super().validate_config()

    def get_live_stream_info(self) -> Optional[dict]:
        cmd = [
            self.cfg.streamlink_binary,
            "--json",
            self.stream_url,
        ]
        logging.debug("CMD VK detect: %s", " ".join(cmd))

        try:
            result = subprocess.run(
                cmd,
                check=False,
                capture_output=True,
                text=True,
                timeout=max(10, self.cfg.request_timeout),
            )
        except subprocess.TimeoutExpired:
            raise VkCheckTimeout(
                f"Timeout consultando el estado del canal VK {self.cfg.username}"
            )

        if result.returncode != 0:
            details = (result.stderr or result.stdout or "").strip()
            logging.debug("Canal VK sin stream disponible: %s", details)
            return None

        try:
            payload = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            logging.warning("Streamlink devolvió JSON inválido para VK: %s", exc)
            return None

        streams = payload.get("streams") or {}
        if not streams:
            return None

        metadata = payload.get("metadata") or {}
        return {
            "id": metadata.get("id"),
            "title": metadata.get("title") or "Untitled",
            "game_name": metadata.get("category") or "UnknownCategory",
            "author": metadata.get("author") or self.cfg.username,
            "started_at": datetime.now(timezone.utc).isoformat(),
        }

    def loopcheck(self) -> None:
        while True:
            try:
                live_info = self.get_live_stream_info()
            except VkCheckTimeout as exc:
                logging.warning("%s. Reintentando inmediatamente.", exc)
                continue
            except Exception as exc:
                logging.exception("Error inesperado consultando VK: %s", exc)
                time.sleep(self.cfg.refresh)
                continue

            if not live_info:
                self.log_offline(f"VK/{self.cfg.username}")
                time.sleep(self.cfg.refresh)
                continue

            self._last_offline_log_at = None

            logging.info(
                "[%s] VK/%s está EN VIVO - %s",
                self.now_local().strftime("%H:%M:%S"),
                self.cfg.username,
                live_info.get("title", ""),
            )

            try:
                self.handle_live_stream(live_info)
            except Exception as exc:
                logging.exception("Error procesando stream VK: %s", exc)
                self.notify_template(
                    "stream_processing_error",
                    channel=self.cfg.username,
                    details=exc,
                    errors_only=True,
                )

            logging.info("VK/%s vuelve a monitoreo...", self.cfg.username)
            time.sleep(self.cfg.refresh)

    def run_streamlink_live(self, output_file: Path) -> int:
        cmd = [self.cfg.streamlink_binary]

        if self.cfg.streamlink_debug:
            cmd += ["--loglevel", "trace"]

        cmd += [
            "--retry-streams",
            str(self.cfg.vk_start_retry_delay),
            "--retry-max",
            str(self.cfg.vk_start_retry_max),
            "--retry-open",
            str(self.cfg.vk_open_retry_attempts),
            "--stream-segment-threads",
            str(self.cfg.hls_segments_live),
            "--hls-live-restart",
            self.stream_url,
            self.cfg.quality,
            "-o",
            str(output_file),
        ]

        logging.info("Iniciando streamlink VK live...")
        logging.debug("CMD: %s", " ".join(cmd))
        result = subprocess.run(cmd, check=False)
        return result.returncode

    def build_targets(
        self,
        live_info: dict,
        fallback_title: str,
        fallback_game: str,
        present_date: str,
        present_datetime: str,
    ) -> tuple[Path, str, str]:
        processed_dir, recorded_name, processed_name = super().build_targets(
            live_info=live_info,
            fallback_title=fallback_title,
            fallback_game=fallback_game,
            present_date=present_date,
            present_datetime=present_datetime,
        )
        recorded_path = self.ensure_simple_path_length(
            self.recorded_root / f"vk_{recorded_name}"
        )
        processed_path = self.ensure_simple_path_length(
            processed_dir / f"vk_{processed_name}"
        )
        return processed_path.parent, recorded_path.name, processed_path.name


def sanitize_name(value: str) -> str:
    value = value.replace("\n", " ").replace("\r", " ").strip()

    cleaned = []
    for ch in value:
        if ch in INVALID_FS_CHARS:
            continue
        cleaned.append(ch)

    result = "".join(cleaned)
    result = " ".join(result.split())
    result = result.rstrip(" .")

    return result or "untitled"


def parse_twitch_datetime(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None

    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


def env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    return int(value) if value is not None else default


def env_optional_int(name: str) -> int | None:
    value = os.getenv(name)
    if value is None or not value.strip():
        return None
    return int(value)


def env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    return float(value) if value is not None else default


def resolve_project_path(value: str) -> Path:
    path = Path(value).expanduser()
    if path.is_absolute():
        return path.resolve()
    return (SCRIPT_DIR / path).resolve()


def channel_name_from_url(value: str) -> str:
    if not value:
        return ""
    path_parts = [part for part in urlparse(value).path.split("/") if part]
    return sanitize_name(path_parts[-1]) if path_parts else ""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Graba directos de Twitch y, opcionalmente, VK Video Live."
    )

    parser.add_argument(
        "--username",
        default=os.getenv("TWITCH_USERNAME"),
        required=os.getenv("TWITCH_USERNAME") is None,
        help="Nombre del canal de Twitch",
    )
    parser.add_argument("--quality", default=os.getenv("TWITCH_QUALITY", "best"))
    parser.add_argument(
        "--root-path",
        default=os.getenv("TWITCH_ROOT_PATH", str(Path.cwd() / "twitch_recordings")),
        help="Ruta base para recorded/ y processed/",
    )

    parser.add_argument("--client-id", default=os.getenv("TWITCH_CLIENT_ID", ""))
    parser.add_argument("--client-secret", default=os.getenv("TWITCH_CLIENT_SECRET", ""))
    parser.add_argument("--oauth-private", default=os.getenv("TWITCH_OAUTH_PRIVATE", ""))

    parser.add_argument("--refresh", type=float, default=env_float("TWITCH_REFRESH", 5.0))
    parser.add_argument("--timezone", default=os.getenv("TWITCH_TIMEZONE", "America/Santiago"))

    parser.add_argument(
        "--chat-download",
        action=argparse.BooleanOptionalAction,
        default=env_bool("TWITCH_CHAT_DOWNLOAD", False),
    )
    parser.add_argument(
        "--download-vod",
        action=argparse.BooleanOptionalAction,
        default=env_bool("TWITCH_DOWNLOAD_VOD", False),
    )
    parser.add_argument(
        "--compress-processed-enabled",
        action=argparse.BooleanOptionalAction,
        default=env_bool("TWITCH_COMPRESS_PROCESSED_ENABLED", False),
    )
    parser.add_argument(
        "--compress-processed-path",
        default=os.getenv("TWITCH_COMPRESS_PROCESSED_PATH", ""),
    )
    parser.add_argument(
        "--compress-processed-preset-file",
        default=os.getenv("TWITCH_COMPRESS_PROCESSED_PRESET_FILE", ""),
    )
    parser.add_argument(
        "--compress-processed-preset-name",
        default=os.getenv("TWITCH_COMPRESS_PROCESSED_PRESET_NAME", ""),
    )
    parser.add_argument(
        "--compress-processed-suffix",
        default=os.getenv("TWITCH_COMPRESS_PROCESSED_SUFFIX", "_compressed"),
    )
    parser.add_argument(
        "--compress-min-size-gb",
        type=float,
        default=env_float("TWITCH_COMPRESS_MIN_SIZE_GB", 0.0),
        help="Si es mayor a 0, omite la compresión cuando el procesado pesa menos que este umbral en GB.",
    )
    parser.add_argument(
        "--archive-processed-enabled",
        action=argparse.BooleanOptionalAction,
        default=env_bool("TWITCH_ARCHIVE_PROCESSED_ENABLED", False),
    )
    parser.add_argument(
        "--archive-processed-path",
        default=os.getenv("TWITCH_ARCHIVE_PROCESSED_PATH", ""),
    )
    parser.add_argument(
        "--archive-processed-mode",
        default=os.getenv("TWITCH_ARCHIVE_PROCESSED_MODE", "copy").strip().lower(),
        choices=["copy", "move"],
    )
    parser.add_argument(
        "--archive-group-by-date",
        action=argparse.BooleanOptionalAction,
        default=env_bool("TWITCH_ARCHIVE_GROUP_BY_DATE", False),
        help="Organiza el archivado en <archive-processed-path>/AÑO/MM - MES según la fecha del directo.",
    )
    parser.add_argument(
        "--clean-artifact-names",
        action=argparse.BooleanOptionalAction,
        default=env_bool("TWITCH_CLEAN_ARTIFACT_NAMES", False),
        help=(
            "Usa el mismo nombre limpio (fecha_titulo[_vk][ (N)].mp4) para el "
            "comprimido, el archivado (OneDrive) y la subida a Piero, calculado "
            "una sola vez por directo. Por defecto false: conserva los nombres "
            "internos existentes."
        ),
    )
    parser.add_argument(
        "--piero-upload-enabled",
        action=argparse.BooleanOptionalAction,
        default=env_bool("PIERO_UPLOAD_ENABLED", False),
        help="Sube automáticamente el artefacto final (comprimido o procesado) al NAS de Piero.",
    )
    parser.add_argument(
        "--piero-ssh-alias",
        default=os.getenv("PIERO_SSH_ALIAS", "piero"),
    )
    parser.add_argument(
        "--piero-remote-base-path",
        default=os.getenv("PIERO_REMOTE_BASE_PATH", "/archive/drive"),
    )
    parser.add_argument(
        "--piero-poster-script-path",
        default=os.getenv("PIERO_POSTER_SCRIPT_PATH", "/home/piero/tools/generate-vod-posters.py"),
    )
    parser.add_argument(
        "--piero-upload-log-path",
        default=os.getenv("PIERO_UPLOAD_LOG_PATH", "logs/piero-upload.log"),
        help="Log dedicado para la subida a Piero, separado del log principal del downloader.",
    )
    parser.add_argument(
        "--piero-manifest-path",
        default=os.getenv("PIERO_MANIFEST_PATH", "logs/piero-upload-manifest.json"),
        help="Registro persistente usado para nombrar partes correlativas y evitar resubidas.",
    )
    parser.add_argument(
        "--piero-pending-queue-path",
        default=os.getenv("PIERO_PENDING_QUEUE_PATH", "logs/piero-pending-uploads.json"),
        help="Registro de subidas a Piero en curso, para recuperarlas si el proceso se reinicia antes de que terminen.",
    )
    parser.add_argument(
        "--piero-part-continuation-minutes",
        type=float,
        default=env_float("PIERO_PART_CONTINUATION_MINUTES", 10.0),
        help=(
            "Si el mismo titulo vuelve a detectarse en vivo dentro de esta ventana "
            "(p. ej. tras un corte de streamlink/CDN), se numera como parte "
            "correlativa del directo anterior en vez de reiniciar el contador."
        ),
    )
    parser.add_argument(
        "--piero-upload-retry-max",
        type=int,
        default=env_int("PIERO_UPLOAD_RETRY_MAX", 3),
        help=(
            "Intentos totales de mkdir+rsync a Piero antes de darse por vencido "
            "(rsync --partial retoma donde quedo, no vuelve a mandar todo)."
        ),
    )
    parser.add_argument(
        "--piero-upload-retry-delay-seconds",
        type=float,
        default=env_float("PIERO_UPLOAD_RETRY_DELAY_SECONDS", 15.0),
        help="Espera base entre reintentos de subida a Piero (backoff exponencial).",
    )
    parser.add_argument(
        "--piero-public-base-url",
        default=os.getenv("PIERO_PUBLIC_BASE_URL", "https://drive.kala-vods.com"),
        help="Base pública para armar el link directo al archivo subido a Piero.",
    )
    parser.add_argument(
        "--archive-public-url",
        default=os.getenv("TWITCH_ARCHIVE_PUBLIC_URL", ""),
        help="URL pública opcional para usar en templates de archivado.",
    )
    parser.add_argument(
        "--make-stream-folder",
        action=argparse.BooleanOptionalAction,
        default=env_bool("TWITCH_MAKE_STREAM_FOLDER", False),
    )
    parser.add_argument(
        "--short-folder",
        action=argparse.BooleanOptionalAction,
        default=env_bool("TWITCH_SHORT_FOLDER", False),
    )
    parser.add_argument(
        "--streamlink-debug",
        action=argparse.BooleanOptionalAction,
        default=env_bool("TWITCH_STREAMLINK_DEBUG", False),
    )

    parser.add_argument("--hls-segments-live", type=int, default=env_int("TWITCH_HLS_SEGMENTS_LIVE", 3))
    parser.add_argument("--hls-segments-vod", type=int, default=env_int("TWITCH_HLS_SEGMENTS_VOD", 10))

    parser.add_argument(
        "--delete-recorded-mode",
        type=int,
        choices=[0, 1, 2],
        default=env_int("TWITCH_DELETE_RECORDED_MODE", 1),
        help="0=ask, 1=keep, 2=delete",
    )

    parser.add_argument("--ffmpeg-binary", default=os.getenv("FFMPEG_BINARY", "ffmpeg"))
    parser.add_argument("--handbrake-binary", default=os.getenv("HANDBRAKE_BINARY", "HandBrakeCLI"))
    parser.add_argument("--streamlink-binary", default=os.getenv("STREAMLINK_BINARY", "streamlink"))
    parser.add_argument("--tcd-binary", default=os.getenv("TCD_BINARY", "tcd"))

    parser.add_argument("--request-timeout", type=int, default=env_int("TWITCH_REQUEST_TIMEOUT", 15))
    parser.add_argument(
        "--vk-enabled",
        action=argparse.BooleanOptionalAction,
        default=env_bool("VK_ENABLED", False),
        help="Monitorea también el canal configurado de VK Video Live.",
    )
    parser.add_argument(
        "--vk-stream-url",
        default=os.getenv("VK_STREAM_URL", ""),
        help="URL permanente del canal en live.vkvideo.ru.",
    )
    parser.add_argument(
        "--vk-channel-name",
        default=os.getenv("VK_CHANNEL_NAME", ""),
        help="Nombre estable para las carpetas VK; por defecto se deriva de la URL.",
    )
    parser.add_argument("--vk-quality", default=os.getenv("VK_QUALITY", "best"))
    parser.add_argument(
        "--vk-refresh",
        type=float,
        default=env_float("VK_REFRESH", 5.0),
    )
    parser.add_argument(
        "--vk-request-timeout",
        type=int,
        default=env_int("VK_REQUEST_TIMEOUT", 10),
    )
    parser.add_argument(
        "--vk-hls-segments-live",
        type=int,
        default=env_int("VK_HLS_SEGMENTS_LIVE", 3),
    )
    parser.add_argument(
        "--vk-start-retry-delay",
        type=float,
        default=env_float("VK_START_RETRY_DELAY", 2.0),
    )
    parser.add_argument(
        "--vk-start-retry-max",
        type=int,
        default=env_int("VK_START_RETRY_MAX", 5),
    )
    parser.add_argument(
        "--vk-open-retry-attempts",
        type=int,
        default=env_int("VK_OPEN_RETRY_ATTEMPTS", 5),
    )
    parser.add_argument(
        "--vk-notifications-enabled",
        action=argparse.BooleanOptionalAction,
        default=env_bool("VK_NOTIFICATIONS_ENABLED", False),
        help="Permite notificaciones de eventos VK; desactivado por defecto.",
    )
    parser.add_argument(
        "--telegram-notifications-enabled",
        action=argparse.BooleanOptionalAction,
        default=env_bool("TELEGRAM_NOTIFICATIONS_ENABLED", False),
    )
    parser.add_argument("--telegram-bot-token", default=os.getenv("TELEGRAM_BOT_TOKEN", ""))
    parser.add_argument("--telegram-chat-id", default=os.getenv("TELEGRAM_CHAT_ID", ""))
    parser.add_argument(
        "--telegram-message-thread-id",
        type=int,
        default=env_optional_int("TELEGRAM_MESSAGE_THREAD_ID"),
    )
    parser.add_argument(
        "--telegram-tech-message-thread-id",
        type=int,
        default=env_optional_int("TELEGRAM_TECH_MESSAGE_THREAD_ID"),
        help=(
            "Topic separado para notificaciones tecnicas (compresion, errores, "
            "chat/VOD, aviso de VK multi-parte, etc). Si no se indica, usan el "
            "mismo topic que las notificaciones publicas."
        ),
    )
    parser.add_argument(
        "--telegram-notify-startup",
        action=argparse.BooleanOptionalAction,
        default=env_bool("TELEGRAM_NOTIFY_STARTUP", True),
    )
    parser.add_argument(
        "--telegram-notify-live",
        action=argparse.BooleanOptionalAction,
        default=env_bool("TELEGRAM_NOTIFY_LIVE", True),
    )
    parser.add_argument(
        "--telegram-notify-recording-done",
        action=argparse.BooleanOptionalAction,
        default=env_bool("TELEGRAM_NOTIFY_RECORDING_DONE", True),
    )
    parser.add_argument(
        "--telegram-notify-recording-started",
        action=argparse.BooleanOptionalAction,
        default=env_bool("TELEGRAM_NOTIFY_RECORDING_STARTED", True),
    )
    parser.add_argument(
        "--telegram-notify-processed",
        action=argparse.BooleanOptionalAction,
        default=env_bool("TELEGRAM_NOTIFY_PROCESSED", True),
    )
    parser.add_argument(
        "--telegram-notify-post-tasks",
        action=argparse.BooleanOptionalAction,
        default=env_bool("TELEGRAM_NOTIFY_POST_TASKS", True),
    )
    parser.add_argument(
        "--telegram-notify-archive",
        action=argparse.BooleanOptionalAction,
        default=env_bool("TELEGRAM_NOTIFY_ARCHIVE", True),
        help="Notifica cuando el archivo procesado se copia/mueve a OneDrive.",
    )
    parser.add_argument(
        "--telegram-notify-errors",
        action=argparse.BooleanOptionalAction,
        default=env_bool("TELEGRAM_NOTIFY_ERRORS", True),
    )
    parser.add_argument(
        "--telegram-notify-piero-upload",
        action=argparse.BooleanOptionalAction,
        default=env_bool("TELEGRAM_NOTIFY_PIERO_UPLOAD", True),
        help="Notifica cuando una subida a Piero termina correctamente.",
    )
    parser.add_argument(
        "--telegram-notify-vk-multipart",
        action=argparse.BooleanOptionalAction,
        default=env_bool("TELEGRAM_NOTIFY_VK_MULTIPART", True),
        help=(
            "Notifica, con los comandos ya armados, cuando un directo de VK "
            "quedo grabado en mas de una parte (probable corte de streamlink/"
            "CDN) — para recuperarlo manualmente con vk-vod-manual.py."
        ),
    )
    parser.add_argument(
        "--telegram-templates-path",
        default=os.getenv(
            "TELEGRAM_TEMPLATES_PATH",
            str(DEFAULT_TELEGRAM_TEMPLATES_PATH),
        ),
        help="Carpeta con templates .txt para mensajes de Telegram.",
    )
    parser.add_argument(
        "--log-level",
        default=os.getenv("LOG_LEVEL", "INFO"),
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
    )

    return parser


def build_config(args: argparse.Namespace) -> Config:
    register_secrets(args.client_secret, args.oauth_private, args.telegram_bot_token)
    vk_channel_name = args.vk_channel_name or channel_name_from_url(args.vk_stream_url)
    return Config(
        client_id=args.client_id,
        client_secret=args.client_secret,
        oauth_private=args.oauth_private,
        username=args.username,
        quality=args.quality,
        root_path=Path(args.root_path).expanduser().resolve(),
        refresh=args.refresh,
        timezone_name=args.timezone,
        chat_download=args.chat_download,
        download_vod=args.download_vod,
        compress_processed_enabled=args.compress_processed_enabled,
        compress_processed_path=(
            Path(args.compress_processed_path).expanduser().resolve()
            if args.compress_processed_path
            else None
        ),
        compress_processed_preset_file=(
            Path(args.compress_processed_preset_file).expanduser().resolve()
            if args.compress_processed_preset_file
            else None
        ),
        compress_processed_preset_name=args.compress_processed_preset_name,
        compress_processed_suffix=args.compress_processed_suffix,
        compress_min_size_bytes=int(args.compress_min_size_gb * (1024 ** 3)),
        archive_processed_enabled=args.archive_processed_enabled,
        archive_processed_path=(
            Path(args.archive_processed_path).expanduser().resolve()
            if args.archive_processed_path
            else None
        ),
        archive_processed_mode=args.archive_processed_mode,
        archive_group_by_date=args.archive_group_by_date,
        clean_artifact_names=args.clean_artifact_names,
        piero_upload_enabled=args.piero_upload_enabled,
        piero_ssh_alias=args.piero_ssh_alias,
        piero_remote_base_path=args.piero_remote_base_path.rstrip("/"),
        piero_poster_script_path=args.piero_poster_script_path,
        piero_upload_log_path=resolve_project_path(args.piero_upload_log_path),
        piero_manifest_path=resolve_project_path(args.piero_manifest_path),
        piero_pending_queue_path=resolve_project_path(args.piero_pending_queue_path),
        piero_part_continuation_minutes=args.piero_part_continuation_minutes,
        piero_upload_retry_max=args.piero_upload_retry_max,
        piero_upload_retry_delay_seconds=args.piero_upload_retry_delay_seconds,
        piero_public_base_url=args.piero_public_base_url.rstrip("/"),
        archive_public_url=args.archive_public_url,
        make_stream_folder=args.make_stream_folder,
        short_folder=args.short_folder,
        hls_segments_live=args.hls_segments_live,
        hls_segments_vod=args.hls_segments_vod,
        streamlink_debug=args.streamlink_debug,
        delete_recorded_mode=args.delete_recorded_mode,
        ffmpeg_binary=args.ffmpeg_binary,
        handbrake_binary=args.handbrake_binary,
        streamlink_binary=args.streamlink_binary,
        tcd_binary=args.tcd_binary,
        request_timeout=args.request_timeout,
        telegram_notifications_enabled=args.telegram_notifications_enabled,
        telegram_bot_token=args.telegram_bot_token,
        telegram_chat_id=args.telegram_chat_id,
        telegram_message_thread_id=args.telegram_message_thread_id,
        telegram_tech_message_thread_id=args.telegram_tech_message_thread_id,
        telegram_notify_startup=args.telegram_notify_startup,
        telegram_notify_live=args.telegram_notify_live,
        telegram_notify_recording_started=args.telegram_notify_recording_started,
        telegram_notify_recording_done=args.telegram_notify_recording_done,
        telegram_notify_processed=args.telegram_notify_processed,
        telegram_notify_post_tasks=args.telegram_notify_post_tasks,
        telegram_notify_archive=args.telegram_notify_archive,
        telegram_notify_errors=args.telegram_notify_errors,
        telegram_notify_piero_upload=args.telegram_notify_piero_upload,
        telegram_notify_vk_multipart=args.telegram_notify_vk_multipart,
        telegram_templates_path=(
            resolve_project_path(args.telegram_templates_path)
            if args.telegram_templates_path
            else None
        ),
        vk_enabled=args.vk_enabled,
        vk_stream_url=args.vk_stream_url.strip(),
        vk_channel_name=sanitize_name(vk_channel_name) if vk_channel_name else "",
        vk_quality=args.vk_quality,
        vk_refresh=args.vk_refresh,
        vk_request_timeout=args.vk_request_timeout,
        vk_hls_segments_live=args.vk_hls_segments_live,
        vk_start_retry_delay=args.vk_start_retry_delay,
        vk_start_retry_max=args.vk_start_retry_max,
        vk_open_retry_attempts=args.vk_open_retry_attempts,
        vk_notifications_enabled=args.vk_notifications_enabled,
        log_level=args.log_level,
    )


def configure_logging(level: str) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(
        RedactingFormatter("%(asctime)s | %(levelname)s | %(message)s", "%Y-%m-%d %H:%M:%S")
    )
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        handlers=[handler],
    )


def recover_pending_piero_uploads(recorders_by_platform: dict) -> None:
    """Retoma subidas a Piero que quedaron a mitad de camino en un reinicio
    anterior (ver PieroPendingUploadQueue). Se llama una vez al arrancar,
    antes de que arranque el monitoreo normal."""
    for recorder in recorders_by_platform.values():
        if not recorder.cfg.piero_upload_enabled:
            continue

        pending = recorder.piero_pending_queue.all()
        for entry_id, entry in pending.items():
            if entry.get("platform") != recorder.platform:
                continue

            processed_file = Path(entry["processed_file"])
            display_name = entry.get("display_name")
            artifact = processed_file

            if recorder.cfg.compress_processed_enabled and recorder.cfg.compress_processed_path:
                # Si se usó TWITCH_CLEAN_ARTIFACT_NAMES, el comprimido en disco
                # se llama display_name, no {stem}{sufijo} — hay que adivinar
                # el nombre real que se habría usado en ese momento.
                guessed_name = display_name or (
                    f"{processed_file.stem}{recorder.cfg.compress_processed_suffix}"
                    f"{processed_file.suffix}"
                )
                candidate = (
                    recorder.cfg.compress_processed_path.expanduser().resolve() / guessed_name
                )
                if candidate.is_file():
                    artifact = candidate

            if not artifact.is_file():
                logging.warning(
                    "Recuperación Piero: no se encontró ni comprimido ni procesado para "
                    "la subida pendiente %s (%s). Se descarta.",
                    entry_id,
                    entry,
                )
                recorder.piero_pending_queue.remove(entry_id)
                continue

            logging.info(
                "Recuperando subida a Piero pendiente tras reinicio: %s", artifact
            )
            recorder.upload_to_piero(
                artifact,
                entry["present_date"],
                entry["stream_title"],
                pending_id=entry_id,
                display_name=display_name,
            )


def run_vk_monitor(recorder: VkRecorder) -> None:
    while True:
        try:
            recorder.run()
        except Exception as exc:
            logging.exception(
                "El monitor VK terminó inesperadamente: %s. Reintentando en %.1fs",
                exc,
                recorder.cfg.refresh,
            )
            time.sleep(recorder.cfg.refresh)


def main() -> int:
    load_dotenv()
    parser = build_parser()
    args = parser.parse_args()
    configure_logging(args.log_level)
    cfg: Config | None = None

    try:
        cfg = build_config(args)
        recorder = TwitchRecorder(cfg)

        if cfg.vk_enabled:
            vk_recorder = VkRecorder(cfg)
            # Se asigna antes de arrancar el hilo de VK para que, desde la
            # primera detección, pueda tomar el título de Twitch en curso.
            vk_recorder.twitch_recorder = recorder
            vk_recorder.validate_config()
            vk_worker = threading.Thread(
                target=run_vk_monitor,
                args=(vk_recorder,),
                daemon=True,
                name=f"vk-monitor-{cfg.vk_channel_name}",
            )
            vk_worker.start()

        recorders_by_platform = {"twitch": recorder}
        if cfg.vk_enabled:
            recorders_by_platform["vk"] = vk_recorder
        recover_pending_piero_uploads(recorders_by_platform)

        recorder.run()
        return 0
    except KeyboardInterrupt:
        logging.info("Interrumpido por el usuario.")
        return 130
    except Exception as exc:
        logging.exception("Error fatal: %s", exc)
        if cfg and cfg.telegram_notify_errors:
            message = TelegramTemplateRenderer(cfg.telegram_templates_path).render(
                "fatal_error",
                platform="twitch",
                channel=cfg.username,
                details=exc,
            )
            TelegramNotifier(cfg).send_sync(message)
        return 1


if __name__ == "__main__":
    sys.exit(main())
