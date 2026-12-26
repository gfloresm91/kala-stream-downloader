#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Herramienta manual para recuperar directos de VK grabados mal (cortes de
streamlink/CDN, o cortes del propio streamer) descargando el VOD completo
directamente desde VK.

Uso (con el Python del venv del proyecto, no el del sistema):
    .venv/bin/python3 vk-vod-manual.py fetch <url-del-vod> "<nombre-final-sin-.mp4>"
    .venv/bin/python3 vk-vod-manual.py cleanup "<nombre1>" ["<nombre2>" ...]

El "nombre final" sigue la misma convención que usa kala-stream-download.py
para Piero/OneDrive: `YYYYMMDD_Titulo (N)_vk` (sin extensión). De ahí se
deduce la carpeta AÑO/MES tanto en OneDrive como en Piero.

No depende de nada nuevo: reutiliza el streamlink/ffmpeg/HandBrakeCLI ya
instalados y la misma configuración de .env que usa el downloader
automático (PIERO_*, TWITCH_ARCHIVE_PROCESSED_PATH, TWITCH_COMPRESS_*).
"""

from __future__ import annotations

import argparse
import importlib.util
import logging
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import Optional

try:
    from dotenv import load_dotenv
except ModuleNotFoundError:
    _venv_python = Path(__file__).resolve().parent / ".venv" / "bin" / "python3"
    sys.stderr.write(
        "Error: falta 'python-dotenv' en este interprete de Python.\n"
        "Este script necesita el venv del proyecto, no el 'python3' del sistema. Usa:\n\n"
        f"    {_venv_python} {' '.join(sys.argv)}\n"
    )
    sys.exit(1)


SCRIPT_DIR = Path(__file__).resolve().parent

_SPEC = importlib.util.spec_from_file_location(
    "kala_stream_download", SCRIPT_DIR / "kala-stream-download.py"
)
assert _SPEC and _SPEC.loader
downloader = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = downloader
_SPEC.loader.exec_module(downloader)


NAME_PATTERN = re.compile(r"^(?P<date>\d{8})_(?P<rest>.+)$")
PART_SUFFIX_PATTERN = re.compile(r"^(?P<title>.+) \((?P<part>\d+)\)(?P<vk>_vk)?$")

RELATED_PROCESS_MARKERS = ("HandBrakeCLI", "rsync", "ssh")


class ManualToolError(RuntimeError):
    """Error esperado del flujo manual — se imprime y termina con código 1."""


def configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    return float(value) if value else default


def load_runtime_config() -> dict:
    upload_dir = os.getenv("TWITCH_COMPRESS_PROCESSED_PATH", "").strip()
    archive_path = os.getenv("TWITCH_ARCHIVE_PROCESSED_PATH", "").strip()
    compress_preset_file = os.getenv("TWITCH_COMPRESS_PROCESSED_PRESET_FILE", "").strip()

    return {
        "upload_dir": Path(upload_dir).expanduser() if upload_dir else None,
        "archive_path": Path(archive_path).expanduser() if archive_path else None,
        "compress_preset_file": compress_preset_file or None,
        "compress_preset_name": os.getenv(
            "TWITCH_COMPRESS_PROCESSED_PRESET_NAME", "Fast 1080p60"
        ),
        "compress_min_size_bytes": int(env_float("TWITCH_COMPRESS_MIN_SIZE_GB", 0.0) * (1024 ** 3)),
        "piero_ssh_alias": os.getenv("PIERO_SSH_ALIAS", "piero"),
        "piero_remote_base_path": os.getenv("PIERO_REMOTE_BASE_PATH", "/archive/drive").rstrip("/"),
        "piero_poster_script_path": os.getenv(
            "PIERO_POSTER_SCRIPT_PATH", "/home/piero/tools/generate-vod-posters.py"
        ),
        "piero_public_base_url": os.getenv("PIERO_PUBLIC_BASE_URL", "").rstrip("/"),
        "piero_manifest_path": downloader.resolve_project_path(
            os.getenv("PIERO_MANIFEST_PATH", "logs/piero-upload-manifest.json")
        ),
        "streamlink_binary": os.getenv("STREAMLINK_BINARY", "streamlink"),
        "ffmpeg_binary": os.getenv("FFMPEG_BINARY", "ffmpeg"),
        "handbrake_binary": os.getenv("HANDBRAKE_BINARY", "HandBrakeCLI"),
    }


def validate_display_name(raw_name: str) -> str:
    name = raw_name.strip()
    if name.lower().endswith(".mp4"):
        name = name[: -len(".mp4")]

    if not name or Path(name).name != name or name in {".", ".."}:
        raise ManualToolError(f"Nombre inseguro o vacío: {raw_name!r}")

    if not NAME_PATTERN.match(name):
        raise ManualToolError(
            f"El nombre debe empezar con 'YYYYMMDD_' (ej: 20260917_Titulo (1)_vk): {raw_name!r}"
        )

    return name


def dated_subfolder(name: str) -> Path:
    date_prefix = NAME_PATTERN.match(name)["date"]
    return downloader.dated_archive_subfolder(date_prefix)


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    logging.debug("CMD: %s", " ".join(shlex.quote(c) for c in cmd))
    return subprocess.run(cmd, **kwargs)


def run_ssh(cfg: dict, remote_cmd: str, **kwargs) -> subprocess.CompletedProcess:
    return run(["ssh", cfg["piero_ssh_alias"], remote_cmd], **kwargs)


def confirm(prompt: str, *, assume_yes: bool) -> bool:
    if assume_yes:
        return True
    try:
        answer = input(prompt)
    except EOFError:
        return False
    return answer.strip().lower() in {"y", "yes", "s", "si", "sí"}


# --- fetch --------------------------------------------------------------


def download_vod(cfg: dict, vod_url: str, raw_path: Path) -> None:
    logging.info("Descargando VOD de VK: %s", vod_url)
    result = run([cfg["streamlink_binary"], vod_url, "best", "-o", str(raw_path)])
    if result.returncode != 0 or not raw_path.is_file() or raw_path.stat().st_size == 0:
        raise ManualToolError(
            f"streamlink terminó con código {result.returncode} o no generó un archivo válido."
        )


def apply_faststart_remux(cfg: dict, raw_path: Path, fixed_path: Path) -> None:
    logging.info("Aplicando remux/faststart con ffmpeg...")
    cmd = [
        cfg["ffmpeg_binary"],
        "-y",
        "-i",
        str(raw_path),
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
        str(fixed_path),
    ]
    run(cmd, check=True)


def compress_if_needed(cfg: dict, fixed_path: Path, final_path: Path) -> None:
    size = fixed_path.stat().st_size
    threshold = cfg["compress_min_size_bytes"]

    if threshold <= 0 or size <= threshold or not cfg["compress_preset_file"]:
        fixed_path.rename(final_path)
        return

    logging.info(
        "Comprimiendo con HandBrake (%.2f GB > %.2f GB)...",
        size / (1024 ** 3),
        threshold / (1024 ** 3),
    )
    cmd = [
        cfg["handbrake_binary"],
        "--preset-import-file",
        str(cfg["compress_preset_file"]),
        "--preset",
        cfg["compress_preset_name"],
        "-i",
        str(fixed_path),
        "-o",
        str(final_path),
    ]
    result = run(cmd)
    if result.returncode != 0 or not final_path.is_file():
        logging.warning(
            "HandBrake terminó con código %s; se usa el archivo sin comprimir.",
            result.returncode,
        )
        fixed_path.rename(final_path)
    else:
        fixed_path.unlink(missing_ok=True)


def onedrive_video_path(cfg: dict, name: str) -> Path:
    return cfg["archive_path"] / dated_subfolder(name) / f"{name}.mp4"


def remote_video_path(cfg: dict, name: str) -> str:
    return f"{cfg['piero_remote_base_path']}/{dated_subfolder(name).as_posix()}/{name}.mp4"


def copy_to_onedrive(cfg: dict, final_path: Path, name: str) -> Optional[Path]:
    if not cfg["archive_path"]:
        logging.warning("TWITCH_ARCHIVE_PROCESSED_PATH no está configurado; se omite OneDrive.")
        return None

    target = onedrive_video_path(cfg, name)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(final_path, target)
    logging.info("Copiado a OneDrive: %s", target)
    return target


def upload_to_piero(cfg: dict, final_path: Path, name: str, *, force: bool = False) -> str:
    remote_video = remote_video_path(cfg, name)
    remote_dir = remote_video.rpartition("/")[0]
    run_ssh(cfg, f"mkdir -p {shlex.quote(remote_dir)}", check=True)

    rsync_cmd = [
        "rsync",
        "-avhs",
        "--partial",
        "--partial-dir=.rsync-partial",
        *([] if force else ["--ignore-existing"]),
        str(final_path),
        f"{cfg['piero_ssh_alias']}:{remote_dir}/",
    ]
    run(rsync_cmd, check=True)

    if not force:
        # --ignore-existing también termina sin error si no copió nada.
        result = run_ssh(
            cfg,
            downloader.remote_stat_command(remote_video),
            check=True,
            capture_output=True,
            text=True,
        )
        try:
            is_same_video = downloader.matches_remote_stat(final_path, result.stdout)
        except ValueError as exc:
            raise ManualToolError(
                f"No se pudo comprobar la subida a Piero de {remote_video}: {exc}"
            ) from exc
        if not is_same_video:
            raise ManualToolError(
                f"En Piero ya existe otro video con ese nombre: {remote_video}. "
                f"No se reemplazó. El nuevo quedó en {final_path}."
            )

    logging.info("Subido a Piero: %s", remote_video)
    return remote_video


def generate_poster(cfg: dict, remote_video: str) -> None:
    poster_cmd = (
        f"nice -n 15 ionice -c3 python3 {shlex.quote(cfg['piero_poster_script_path'])} "
        f"{shlex.quote(remote_video)} --missing-only --min-age-seconds 0"
    )
    result = run_ssh(cfg, poster_cmd)
    if result.returncode != 0:
        logging.warning(
            "No se pudo generar la portada (código %s). El video ya quedó subido igual.",
            result.returncode,
        )


def register_in_manifest(cfg: dict, name: str) -> None:
    match = PART_SUFFIX_PATTERN.match(NAME_PATTERN.match(name)["rest"])
    if not match or not match["vk"]:
        logging.warning(
            "No se pudo interpretar '%s' como '<titulo> (N)_vk'; no se registra en el manifiesto.",
            name,
        )
        return

    date_prefix = NAME_PATTERN.match(name)["date"]
    title = match["title"]
    part_number = int(match["part"])
    sanitized_title = downloader.sanitize_name(title)
    key = f"{date_prefix}|{sanitized_title}|vk"

    manifest = downloader.PieroUploadManifest(cfg["piero_manifest_path"])
    logging.info(
        "Manifiesto actualizado: %s -> %s", key, manifest.register_part(key, part_number)
    )


def cmd_fetch(args: argparse.Namespace, cfg: dict) -> None:
    if not cfg["upload_dir"]:
        raise ManualToolError("TWITCH_COMPRESS_PROCESSED_PATH no está configurado en .env")

    name = validate_display_name(args.display_name)
    cfg["upload_dir"].mkdir(parents=True, exist_ok=True)

    raw_path = cfg["upload_dir"] / f"{name}.raw.mp4"
    fixed_path = cfg["upload_dir"] / f"{name}.fixed.mp4"
    final_path = cfg["upload_dir"] / f"{name}.mp4"

    if final_path.exists() and not args.force:
        raise ManualToolError(f"Ya existe {final_path}. Usa --force para sobreescribir.")
    if not args.force:
        if cfg["archive_path"] and onedrive_video_path(cfg, name).exists():
            raise ManualToolError(
                f"Ya existe en OneDrive: {onedrive_video_path(cfg, name)}. "
                "Usa --force para reemplazarlo."
            )
        if remote_path_exists(cfg, remote_video_path(cfg, name)):
            raise ManualToolError(
                f"Ya existe en Piero: {remote_video_path(cfg, name)}. "
                "Usa --force para reemplazarlo."
            )

    # raw_path solo existe si una descarga anterior terminó completa: mientras
    # baja se llama .part, así un corte nunca se confunde con un VOD entero.
    if raw_path.exists() and not args.force:
        logging.info(
            "Reutilizando la descarga completa anterior: %s "
            "(usa --force si era otro VOD y quieres descargar de nuevo)",
            raw_path,
        )
    else:
        part_path = cfg["upload_dir"] / f"{name}.part.mp4"
        part_path.unlink(missing_ok=True)
        download_vod(cfg, args.vod_url, part_path)
        part_path.replace(raw_path)

    try:
        apply_faststart_remux(cfg, raw_path, fixed_path)
    except (subprocess.CalledProcessError, OSError) as exc:
        fixed_path.unlink(missing_ok=True)
        raise ManualToolError(
            f"ffmpeg falló ({exc}). La descarga se conserva en {raw_path}; "
            "repite el mismo comando para reintentar sin descargar de nuevo."
        ) from exc
    raw_path.unlink(missing_ok=True)

    compress_if_needed(cfg, fixed_path, final_path)

    copy_to_onedrive(cfg, final_path, name)
    remote_video = upload_to_piero(cfg, final_path, name, force=args.force)
    generate_poster(cfg, remote_video)

    if args.register_manifest:
        register_in_manifest(cfg, name)

    if cfg["piero_public_base_url"]:
        public_url = downloader.piero_public_url(
            cfg["piero_public_base_url"], name[:8], f"{name}.mp4"
        )
        print(f"\nListo. URL publica de Piero:\n{public_url}")
    else:
        print(f"\nListo. Subido a Piero como: {name}.mp4")


# --- cleanup --------------------------------------------------------------


def find_related_processes(names: list[str]) -> list[tuple[int, str]]:
    result = run(["ps", "-axo", "pid,command"], capture_output=True, text=True, check=True)
    matches = []
    for line in result.stdout.splitlines()[1:]:
        line = line.strip()
        if not line:
            continue
        pid_str, _, cmd = line.partition(" ")
        if not any(marker in cmd for marker in RELATED_PROCESS_MARKERS):
            continue
        if any(name in cmd for name in names):
            try:
                matches.append((int(pid_str), cmd))
            except ValueError:
                continue
    return matches


def kill_processes(matches: list[tuple[int, str]]) -> None:
    for pid, cmd in matches:
        try:
            os.kill(pid, signal.SIGTERM)
            logging.info("Enviado SIGTERM a %s: %s", pid, cmd[:100])
        except ProcessLookupError:
            pass


def remote_path_exists(cfg: dict, remote_path: str) -> bool:
    result = run_ssh(cfg, f"test -e {shlex.quote(remote_path)}")
    if result.returncode not in (0, 1):
        # `test` solo devuelve 0 o 1; otro código es un fallo de SSH, no un
        # "no existe".
        raise ManualToolError(
            f"No se pudo consultar Piero (código {result.returncode}). No se cambió nada en Piero."
        )
    return result.returncode == 0


def cmd_cleanup(args: argparse.Namespace, cfg: dict) -> None:
    names = [validate_display_name(n) for n in args.display_names]

    running = find_related_processes(names)
    if running:
        print("Procesos activos relacionados encontrados:")
        for pid, cmd in running:
            print(f"  [{pid}] {cmd}")
        if not confirm("Matarlos antes de continuar? [y/N] ", assume_yes=args.yes):
            raise ManualToolError("Cancelado por el usuario (procesos activos).")
        kill_processes(running)

    local_targets: list[Path] = []
    remote_videos: list[str] = []
    remote_poster_prefixes: list[str] = []

    print("Se va a borrar:")
    for name in names:
        subfolder = dated_subfolder(name)

        upload_mp4 = cfg["upload_dir"] / f"{name}.mp4" if cfg["upload_dir"] else None
        upload_log = cfg["upload_dir"] / f"{name}.handbrake.log" if cfg["upload_dir"] else None
        onedrive_mp4 = (
            onedrive_video_path(cfg, name) if cfg["archive_path"] else None
        )
        remote_video = remote_video_path(cfg, name)
        remote_poster_prefix = f"{cfg['piero_remote_base_path']}/posters/{subfolder.as_posix()}/{name}"

        for candidate in (upload_mp4, upload_log, onedrive_mp4):
            if candidate and candidate.exists():
                print(f"  [local] {candidate}")
                local_targets.append(candidate)

        if remote_path_exists(cfg, remote_video):
            print(f"  [piero] {remote_video}")
            remote_videos.append(remote_video)
        remote_poster_prefixes.append(remote_poster_prefix)

    if not local_targets and not remote_videos:
        print("No se encontró nada para borrar con esos nombres.")
        return

    if not confirm("Confirmas el borrado? [y/N] ", assume_yes=args.yes):
        raise ManualToolError("Cancelado por el usuario.")

    for path in local_targets:
        path.unlink(missing_ok=True)
        logging.info("Borrado local: %s", path)

    remote_cmd_parts = []
    for remote_video in remote_videos:
        remote_cmd_parts.append(f"rm -fv {shlex.quote(remote_video)}")
    for remote_poster_prefix in remote_poster_prefixes:
        # Se cita el prefijo literal (puede tener espacios/parentesis) y se
        # deja el "*" final sin comillas para que el shell remoto lo expanda
        # como glob — quedan pegados en una sola palabra, sin split raro.
        remote_cmd_parts.append(f"rm -fv {shlex.quote(remote_poster_prefix)}.*")
    if remote_cmd_parts:
        run_ssh(cfg, " ; ".join(remote_cmd_parts))

    print(
        "\nListo. Revisa tambien el catalogo web (resubidos.lolweapon.com) por si "
        "ya habia indexado alguno de estos archivos — eso no lo maneja este script."
    )


# --- CLI --------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Recupera manualmente un directo de VK descargando su VOD completo."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    fetch_parser = subparsers.add_parser(
        "fetch", help="Descarga un VOD de VK y lo sube a OneDrive + Piero."
    )
    fetch_parser.add_argument("vod_url", help="URL del VOD, ej: https://live.vkvideo.ru/<canal>/record/<id>")
    fetch_parser.add_argument(
        "display_name", help="Nombre final sin extension, ej: 20260917_Titulo (1)_vk"
    )
    fetch_parser.add_argument("--force", action="store_true", help="Sobreescribe si ya existe.")
    fetch_parser.add_argument(
        "--register-manifest",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Registra la parte en piero-upload-manifest.json (default: si).",
    )

    cleanup_parser = subparsers.add_parser(
        "cleanup", help="Borra los artefactos de una o mas partes mal grabadas."
    )
    cleanup_parser.add_argument("display_names", nargs="+", help="Uno o mas nombres a borrar.")
    cleanup_parser.add_argument(
        "--yes", action="store_true", help="No pedir confirmacion antes de borrar/matar procesos."
    )

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    load_dotenv()
    configure_logging()
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = load_runtime_config()

    try:
        if args.command == "fetch":
            cmd_fetch(args, cfg)
        else:
            cmd_cleanup(args, cfg)
        return 0
    except ManualToolError as exc:
        logging.error(str(exc))
        return 1
    except downloader.StateFileDamaged as exc:
        logging.error(
            "%s. Reinicia el servicio cuando no haya nada en curso para que lo repare, "
            "y repite el comando.",
            exc,
        )
        return 1
    except subprocess.CalledProcessError as exc:
        logging.error("Comando externo fallo: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
