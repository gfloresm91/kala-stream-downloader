from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from unittest.mock import patch


MODULE_PATH = Path(__file__).with_name("vk-vod-manual.py")
SPEC = importlib.util.spec_from_file_location("vk_vod_manual", MODULE_PATH)
assert SPEC and SPEC.loader
tool = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = tool
SPEC.loader.exec_module(tool)


def build_cfg(temp_dir: str, **overrides) -> dict:
    base = {
        "upload_dir": Path(temp_dir) / "Upload",
        "archive_path": Path(temp_dir) / "OneDrive",
        "compress_preset_file": str(Path(temp_dir) / "preset.json"),
        "compress_preset_name": "Fast 1080p60",
        "compress_min_size_bytes": 4 * (1024 ** 3),
        "piero_ssh_alias": "piero",
        "piero_remote_base_path": "/archive/drive",
        "piero_poster_script_path": "/home/piero/tools/generate-vod-posters.py",
        "piero_public_base_url": "https://drive.kala-vods.com",
        "piero_manifest_path": Path(temp_dir) / "manifest.json",
        "streamlink_binary": "streamlink",
        "ffmpeg_binary": "ffmpeg",
        "handbrake_binary": "HandBrakeCLI",
    }
    base.update(overrides)
    return base


class ValidateDisplayNameTests(unittest.TestCase):
    def test_strips_mp4_extension(self) -> None:
        self.assertEqual(
            tool.validate_display_name("20260917_Titulo (1)_vk.mp4"),
            "20260917_Titulo (1)_vk",
        )

    def test_rejects_path_traversal(self) -> None:
        for bad in ("../evil", "a/b", "..", "."):
            with self.assertRaises(tool.ManualToolError, msg=bad):
                tool.validate_display_name(bad)

    def test_requires_leading_date(self) -> None:
        with self.assertRaises(tool.ManualToolError):
            tool.validate_display_name("Titulo sin fecha (1)_vk")

    def test_accepts_valid_name(self) -> None:
        name = tool.validate_display_name("20260917_HAN ESCUCHADO HABLAR DEL ANIME (2)_vk")
        self.assertEqual(name, "20260917_HAN ESCUCHADO HABLAR DEL ANIME (2)_vk")


class DatedSubfolderTests(unittest.TestCase):
    def test_derives_year_month_from_prefix(self) -> None:
        self.assertEqual(
            tool.dated_subfolder("20260917_Algo (1)_vk"),
            Path("2026") / "09 - SEPTIEMBRE",
        )


class ManifestRegistrationTests(unittest.TestCase):
    def test_register_in_manifest_sets_max_of_existing_and_new(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_cfg(temp_dir)
            cfg["piero_manifest_path"].write_text(
                json.dumps({"20260917|HAN ESCUCHADO HABLAR DEL ANIME|vk": 3}),
                encoding="utf-8",
            )

            tool.register_in_manifest(
                cfg, "20260917_HAN ESCUCHADO HABLAR DEL ANIME (1)_vk"
            )

            data = json.loads(cfg["piero_manifest_path"].read_text(encoding="utf-8"))
        self.assertEqual(data["20260917|HAN ESCUCHADO HABLAR DEL ANIME|vk"], 3)

    def test_register_in_manifest_raises_when_new_part_is_higher(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_cfg(temp_dir)
            cfg["piero_manifest_path"].write_text("{}", encoding="utf-8")

            tool.register_in_manifest(
                cfg, "20260917_HAN ESCUCHADO HABLAR DEL ANIME (2)_vk"
            )

            data = json.loads(cfg["piero_manifest_path"].read_text(encoding="utf-8"))
        self.assertEqual(data["20260917|HAN ESCUCHADO HABLAR DEL ANIME|vk"], 2)

    def test_register_in_manifest_skips_names_without_vk_suffix(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_cfg(temp_dir)
            cfg["piero_manifest_path"].write_text("{}", encoding="utf-8")

            tool.register_in_manifest(cfg, "20260917_Titulo (1)")

            data = json.loads(cfg["piero_manifest_path"].read_text(encoding="utf-8"))
        self.assertEqual(data, {})


class DownloadVodTests(unittest.TestCase):
    def test_raises_when_streamlink_exits_nonzero(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_cfg(temp_dir)
            raw_path = Path(temp_dir) / "out.raw.mp4"
            with patch.object(tool, "run", return_value=CompletedProcess([], 1)):
                with self.assertRaises(tool.ManualToolError):
                    tool.download_vod(cfg, "https://live.vkvideo.ru/x/record/1", raw_path)

    def test_raises_when_output_file_is_missing_or_empty(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_cfg(temp_dir)
            raw_path = Path(temp_dir) / "out.raw.mp4"
            raw_path.write_bytes(b"")  # streamlink "succeeded" but wrote nothing
            with patch.object(tool, "run", return_value=CompletedProcess([], 0)):
                with self.assertRaises(tool.ManualToolError):
                    tool.download_vod(cfg, "https://live.vkvideo.ru/x/record/1", raw_path)


class CompressIfNeededTests(unittest.TestCase):
    def test_skips_handbrake_below_threshold(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_cfg(temp_dir, compress_min_size_bytes=1024)
            fixed_path = Path(temp_dir) / "x.fixed.mp4"
            fixed_path.write_bytes(b"0" * 100)
            final_path = Path(temp_dir) / "x.mp4"

            with patch.object(tool, "run") as run_mock:
                tool.compress_if_needed(cfg, fixed_path, final_path)

            run_mock.assert_not_called()
            self.assertTrue(final_path.is_file())
            self.assertFalse(fixed_path.exists())

    def test_runs_handbrake_above_threshold(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_cfg(temp_dir, compress_min_size_bytes=10)
            fixed_path = Path(temp_dir) / "x.fixed.mp4"
            fixed_path.write_bytes(b"0" * 100)
            final_path = Path(temp_dir) / "x.mp4"

            def fake_handbrake(cmd, **kwargs):
                final_path.write_bytes(b"compressed")
                return CompletedProcess(cmd, 0)

            with patch.object(tool, "run", side_effect=fake_handbrake) as run_mock:
                tool.compress_if_needed(cfg, fixed_path, final_path)

            self.assertEqual(run_mock.call_args.args[0][0], cfg["handbrake_binary"])
            self.assertEqual(final_path.read_bytes(), b"compressed")
            self.assertFalse(fixed_path.exists())

    def test_falls_back_to_uncompressed_when_handbrake_fails(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_cfg(temp_dir, compress_min_size_bytes=10)
            fixed_path = Path(temp_dir) / "x.fixed.mp4"
            fixed_path.write_bytes(b"0" * 100)
            final_path = Path(temp_dir) / "x.mp4"

            with patch.object(tool, "run", return_value=CompletedProcess([], 1)):
                tool.compress_if_needed(cfg, fixed_path, final_path)

            self.assertTrue(final_path.is_file())
            self.assertEqual(final_path.read_bytes(), b"0" * 100)


class FindRelatedProcessesTests(unittest.TestCase):
    def test_matches_only_relevant_binaries_mentioning_the_name(self) -> None:
        ps_output = "\n".join(
            [
                "  PID COMMAND",
                '1 HandBrakeCLI -i "x" -o "/Upload/20260917_Titulo (1)_vk.mp4"',
                '2 rsync -avhs "/x" piero:/archive/drive/2026/09/20260917_Titulo (1)_vk.mp4',
                "3 streamlink --json https://live.vkvideo.ru/redbreake",
                '4 HandBrakeCLI -i "otro archivo no relacionado.mp4"',
            ]
        )
        with patch.object(
            tool, "run", return_value=CompletedProcess([], 0, stdout=ps_output)
        ):
            matches = tool.find_related_processes(["20260917_Titulo (1)_vk"])

        pids = sorted(pid for pid, _ in matches)
        self.assertEqual(pids, [1, 2])


class CmdCleanupTests(unittest.TestCase):
    def test_dry_look_reports_nothing_to_delete_when_no_files_exist(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_cfg(temp_dir)
            cfg["upload_dir"].mkdir(parents=True, exist_ok=True)
            cfg["archive_path"].mkdir(parents=True, exist_ok=True)

            args = tool.build_parser().parse_args(
                ["cleanup", "20260917_Nada Que Borrar (1)_vk", "--yes"]
            )

            with patch.object(
                tool, "find_related_processes", return_value=[]
            ), patch.object(
                tool, "remote_path_exists", return_value=False
            ), patch.object(tool, "run_ssh") as run_ssh:
                tool.cmd_cleanup(args, cfg)

        run_ssh.assert_not_called()

    def test_deletes_local_files_and_remote_video_and_posters(self) -> None:
        # El comando remoto se ejecuta con un shell REAL (no solo se
        # inspecciona el string) para detectar bugs de quoting con nombres
        # que tienen espacios/parentesis — asi se encontro y se corrigio un
        # bug real donde el glob de portadas no se borraba (17-sep-2026).
        with TemporaryDirectory() as temp_dir:
            cfg = build_cfg(temp_dir, piero_remote_base_path=str(Path(temp_dir) / "piero_remote"))
            cfg["upload_dir"].mkdir(parents=True, exist_ok=True)
            name = "20260917_HAN ESCUCHADO HABLAR DEL ANIME (3)_vk"

            local_mp4 = cfg["upload_dir"] / f"{name}.mp4"
            local_mp4.write_bytes(b"x")
            onedrive_dir = cfg["archive_path"] / "2026" / "09 - SEPTIEMBRE"
            onedrive_dir.mkdir(parents=True, exist_ok=True)
            onedrive_mp4 = onedrive_dir / f"{name}.mp4"
            onedrive_mp4.write_bytes(b"x")

            remote_video_dir = Path(cfg["piero_remote_base_path"]) / "2026" / "09 - SEPTIEMBRE"
            remote_video_dir.mkdir(parents=True, exist_ok=True)
            remote_mp4 = remote_video_dir / f"{name}.mp4"
            remote_mp4.write_bytes(b"x")

            remote_poster_dir = Path(cfg["piero_remote_base_path"]) / "posters" / "2026" / "09 - SEPTIEMBRE"
            remote_poster_dir.mkdir(parents=True, exist_ok=True)
            poster_files = [
                remote_poster_dir / f"{name}.poster-320.webp",
                remote_poster_dir / f"{name}.poster.webp",
                remote_poster_dir / f"{name}.preview.webp",
            ]
            for poster_file in poster_files:
                poster_file.write_bytes(b"x")
            # No debe tocar las portadas de OTRA parte:
            unrelated_poster = remote_poster_dir / "20260917_HAN ESCUCHADO HABLAR DEL ANIME (4)_vk.poster.webp"
            unrelated_poster.write_bytes(b"x")

            cfg["piero_manifest_path"].write_text(
                json.dumps({"20260917|HAN ESCUCHADO HABLAR DEL ANIME|vk": 3}),
                encoding="utf-8",
            )

            args = tool.build_parser().parse_args(["cleanup", name, "--yes"])

            ssh_calls = []

            def fake_run_ssh(cfg_, remote_cmd, **kwargs):
                ssh_calls.append(remote_cmd)
                # Ejecuta el comando con un shell real, no un mock, para
                # validar que el quoting realmente aisla el nombre.
                return subprocess.run(["sh", "-c", remote_cmd])

            with patch.object(
                tool, "find_related_processes", return_value=[]
            ), patch.object(
                tool, "remote_path_exists", return_value=True
            ), patch.object(tool, "run_ssh", side_effect=fake_run_ssh):
                tool.cmd_cleanup(args, cfg)

            manifest = json.loads(cfg["piero_manifest_path"].read_text(encoding="utf-8"))

            self.assertFalse(local_mp4.exists())
            self.assertFalse(onedrive_mp4.exists())
            self.assertFalse(remote_mp4.exists())
            for poster_file in poster_files:
                self.assertFalse(poster_file.exists(), msg=str(poster_file))
            self.assertTrue(unrelated_poster.exists())
            self.assertEqual(len(ssh_calls), 1)
            # El contador no baja: la siguiente parte nunca repite el número.
            self.assertEqual(manifest, {"20260917|HAN ESCUCHADO HABLAR DEL ANIME|vk": 3})

    def test_asks_to_kill_related_processes_before_deleting(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_cfg(temp_dir)
            cfg["upload_dir"].mkdir(parents=True, exist_ok=True)
            name = "20260917_Titulo (1)_vk"

            args = tool.build_parser().parse_args(["cleanup", name])

            with patch.object(
                tool, "find_related_processes", return_value=[(999, "HandBrakeCLI ...")]
            ), patch.object(tool, "kill_processes") as kill_processes, patch.object(
                tool, "confirm", return_value=False
            ):
                with self.assertRaises(tool.ManualToolError):
                    tool.cmd_cleanup(args, cfg)

        kill_processes.assert_not_called()


class DamagedStateFileTests(unittest.TestCase):
    def test_main_explains_how_to_recover(self) -> None:
        error = tool.downloader.StateFileDamaged(Path("pending.json"), "vacío")
        with patch.object(tool, "load_dotenv"), patch.object(
            tool, "load_runtime_config"
        ), patch.object(tool, "cmd_cleanup", side_effect=error), self.assertLogs(
            level="ERROR"
        ) as logs:
            self.assertEqual(tool.main(["cleanup", "20260917_Titulo (1)_vk"]), 1)
        self.assertIn("Reinicia el servicio", logs.output[0])


class CmdFetchTests(unittest.TestCase):
    def run_fetch(
        self, temp_dir: str, *, size_bytes: int, extra_cfg: dict | None = None,
        extra_args: tuple = (), remote_stat: str | None = None, before=None,
    ):
        cfg = build_cfg(temp_dir, **(extra_cfg or {}))
        name = "20260917_HAN ESCUCHADO HABLAR DEL ANIME (1)_vk"
        args = tool.build_parser().parse_args(
            ["fetch", "https://live.vkvideo.ru/redbreake/record/abc", name, *extra_args]
        )
        if before:
            before(cfg, name)

        def fake_streamlink_download(cfg_, vod_url, raw_path):
            raw_path.parent.mkdir(parents=True, exist_ok=True)
            raw_path.write_bytes(b"0" * size_bytes)

        def fake_ffmpeg_remux(cfg_, raw_path, fixed_path):
            fixed_path.write_bytes(raw_path.read_bytes())

        ssh_calls = []

        def fake_run_ssh(cfg_, remote_cmd, **kwargs):
            ssh_calls.append(remote_cmd)
            if remote_cmd.startswith("test -e"):
                return CompletedProcess([], 1)
            stdout = ""
            if remote_cmd.startswith("stat "):
                info = (cfg["upload_dir"] / f"{name}.mp4").stat()
                stdout = remote_stat or f"{info.st_size} {int(info.st_mtime)}\n"
            return CompletedProcess([], 0, stdout=stdout)

        rsync_calls = []

        def fake_run(cmd, **kwargs):
            if cmd and cmd[0] == "rsync":
                rsync_calls.append(cmd)
            return CompletedProcess(cmd, 0)

        handbrake_calls = []

        def fake_compress(cfg_, fixed_path, final_path):
            handbrake_calls.append((fixed_path, final_path))
            final_path.write_bytes(fixed_path.read_bytes())
            fixed_path.unlink(missing_ok=True)

        with patch.object(
            tool, "download_vod", side_effect=fake_streamlink_download
        ), patch.object(
            tool, "apply_faststart_remux", side_effect=fake_ffmpeg_remux
        ), patch.object(
            tool, "compress_if_needed", side_effect=fake_compress
        ), patch.object(
            tool, "run_ssh", side_effect=fake_run_ssh
        ), patch.object(tool, "run", side_effect=fake_run):
            tool.cmd_fetch(args, cfg)

        return cfg, name, ssh_calls, rsync_calls, handbrake_calls

    def test_fetch_copies_to_onedrive_and_uploads_to_piero(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg, name, ssh_calls, rsync_calls, _ = self.run_fetch(temp_dir, size_bytes=100)

            onedrive_target = cfg["archive_path"] / "2026" / "09 - SEPTIEMBRE" / f"{name}.mp4"
            self.assertTrue(onedrive_target.is_file())

        self.assertEqual(len(rsync_calls), 1)
        self.assertIn(f"{name}.mp4", rsync_calls[0][-2])
        self.assertTrue(any("mkdir -p" in c for c in ssh_calls))
        self.assertTrue(any("generate-vod-posters.py" in c for c in ssh_calls))

    def test_fetch_only_replaces_in_piero_with_force(self) -> None:
        for extra_args, protected in (((), True), (("--force",), False)):
            with self.subTest(extra_args=extra_args), TemporaryDirectory() as temp_dir:
                *_, rsync_calls, _ = self.run_fetch(
                    temp_dir, size_bytes=100, extra_args=extra_args
                )
                self.assertEqual("--ignore-existing" in rsync_calls[0], protected)

    def test_fetch_fails_if_another_video_took_the_name_meanwhile(self) -> None:
        with TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(tool.ManualToolError, "ya existe otro video"):
                self.run_fetch(temp_dir, size_bytes=100, remote_stat="999 1")

    def test_fetch_checks_onedrive_before_downloading(self) -> None:
        def occupy(cfg, name):
            target = tool.onedrive_video_path(cfg, name)
            target.parent.mkdir(parents=True)
            target.write_bytes(b"otro")

        with TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(tool.ManualToolError, "Ya existe en OneDrive"):
                self.run_fetch(temp_dir, size_bytes=100, before=occupy)
        with TemporaryDirectory() as temp_dir:
            cfg, name, *_ = self.run_fetch(
                temp_dir, size_bytes=100, before=occupy, extra_args=("--force",)
            )
            self.assertEqual(
                tool.onedrive_video_path(cfg, name).read_bytes(), b"0" * 100
            )

    def test_fetch_checks_piero_before_downloading(self) -> None:
        for code, message in ((0, "Ya existe en Piero"), (255, "No se pudo consultar")):
            with self.subTest(code=code), TemporaryDirectory() as temp_dir:
                args = tool.build_parser().parse_args(
                    ["fetch", "https://example/record/1", "20260917_Titulo (1)_vk"]
                )
                with patch.object(
                    tool, "run_ssh", return_value=CompletedProcess([], code)
                ), patch.object(tool, "download_vod") as download:
                    with self.assertRaisesRegex(tool.ManualToolError, message):
                        tool.cmd_fetch(args, build_cfg(temp_dir))
                download.assert_not_called()

    def test_fetch_registers_manifest_by_default(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg, name, *_ = self.run_fetch(temp_dir, size_bytes=100)
            manifest = json.loads(cfg["piero_manifest_path"].read_text(encoding="utf-8"))

        self.assertEqual(manifest["20260917|HAN ESCUCHADO HABLAR DEL ANIME|vk"], 1)

    def test_fetch_keeps_the_download_when_ffmpeg_fails_and_reuses_it(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_cfg(temp_dir)
            name = "20260917_Titulo (1)_vk"
            args = tool.build_parser().parse_args(["fetch", "https://example/record/1", name])
            raw_path = cfg["upload_dir"] / f"{name}.raw.mp4"

            def fake_download(cfg_, url, path):
                path.write_bytes(b"vod completo")

            def failing_remux(cfg_, raw, fixed):
                fixed.write_bytes(b"a medias")
                raise subprocess.CalledProcessError(1, ["ffmpeg"])

            with patch.object(
                tool, "remote_path_exists", return_value=False
            ), patch.object(
                tool, "download_vod", side_effect=fake_download
            ) as download, patch.object(
                tool, "apply_faststart_remux", side_effect=failing_remux
            ):
                for _ in range(2):
                    with self.assertRaises(tool.ManualToolError):
                        tool.cmd_fetch(args, cfg)
                self.assertEqual(download.call_count, 1)

                args.force = True
                with self.assertRaises(tool.ManualToolError):
                    tool.cmd_fetch(args, cfg)
                self.assertEqual(download.call_count, 2)

            self.assertEqual(raw_path.read_bytes(), b"vod completo")
            self.assertEqual([p.name for p in cfg["upload_dir"].iterdir()], [raw_path.name])

    def test_fetch_never_reuses_an_interrupted_download(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_cfg(temp_dir)
            args = tool.build_parser().parse_args(
                ["fetch", "https://example/record/1", "20260917_Titulo (1)_vk"]
            )

            def interrupted(cfg_, url, path):
                path.write_bytes(b"parcial")
                raise tool.ManualToolError("corte")

            with patch.object(
                tool, "remote_path_exists", return_value=False
            ), patch.object(tool, "download_vod", side_effect=interrupted) as download:
                for _ in range(2):
                    with self.assertRaises(tool.ManualToolError):
                        tool.cmd_fetch(args, cfg)
            self.assertEqual(download.call_count, 2)

    def test_fetch_refuses_to_overwrite_without_force(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_cfg(temp_dir)
            cfg["upload_dir"].mkdir(parents=True, exist_ok=True)
            name = "20260917_HAN ESCUCHADO HABLAR DEL ANIME (1)_vk"
            (cfg["upload_dir"] / f"{name}.mp4").write_bytes(b"existing")

            args = tool.build_parser().parse_args(
                ["fetch", "https://live.vkvideo.ru/redbreake/record/abc", name]
            )

            with self.assertRaises(tool.ManualToolError):
                tool.cmd_fetch(args, cfg)


if __name__ == "__main__":
    unittest.main()
