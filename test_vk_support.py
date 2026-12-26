from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch


MODULE_PATH = Path(__file__).with_name("kala-stream-download.py")
SPEC = importlib.util.spec_from_file_location("kala_stream_download", MODULE_PATH)
assert SPEC and SPEC.loader
downloader = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = downloader
SPEC.loader.exec_module(downloader)


CLEANUP_PATH = Path(__file__).with_name("cleanup-recorded.py")
CLEANUP_SPEC = importlib.util.spec_from_file_location("cleanup_recorded", CLEANUP_PATH)
assert CLEANUP_SPEC and CLEANUP_SPEC.loader
cleanup = importlib.util.module_from_spec(CLEANUP_SPEC)
sys.modules[CLEANUP_SPEC.name] = cleanup
CLEANUP_SPEC.loader.exec_module(cleanup)


def build_test_config(root_path: str, *extra_args: str):
    parser = downloader.build_parser()
    args = parser.parse_args(
        [
            "--username",
            "twitch-name",
            "--client-id",
            "client-id",
            "--client-secret",
            "client-secret",
            "--root-path",
            root_path,
            # Nunca los logs/ reales: extra_args puede reemplazarlos.
            "--piero-manifest-path",
            str(Path(root_path) / "manifest.json"),
            "--piero-pending-queue-path",
            str(Path(root_path) / "pending.json"),
            "--piero-upload-log-path",
            str(Path(root_path) / "piero.log"),
            *extra_args,
        ]
    )
    return downloader.build_config(args)


class FakePiero:
    """Simula `subprocess.run` contra Piero: tras un rsync, el `stat` remoto
    describe el archivo subido, salvo que `existing` indique otro video.
    `fail(cmd)` puede lanzar un error antes de responder."""

    def __init__(self, fail=None, existing=None) -> None:
        self.fail = fail
        self.existing = existing
        self.uploaded = None
        self.calls: list[list[str]] = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(cmd)
        if self.fail:
            self.fail(cmd)
        if cmd[0] == "rsync":
            self.uploaded = Path(cmd[-2])
        stdout = ""
        if cmd[0] == "ssh" and cmd[2].startswith("stat "):
            stdout = self.existing
            if stdout is None:
                info = self.uploaded.stat()
                stdout = f"{info.st_size} {int(info.st_mtime)}\n"
        return CompletedProcess(cmd, 0, stdout=stdout)


class VkSupportTests(unittest.TestCase):
    def build_config(self, root_path: str, *extra_args: str):
        return build_test_config(root_path, *extra_args)

    def test_vk_is_optional_by_default(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = self.build_config(temp_dir)

        self.assertFalse(cfg.vk_enabled)

    def test_vk_channel_is_derived_and_paths_are_isolated(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = self.build_config(
                temp_dir,
                "--vk-enabled",
                "--vk-stream-url",
                "https://live.vkvideo.ru/redbreake",
            )
            recorder = downloader.VkRecorder(cfg)

            self.assertEqual(cfg.vk_channel_name, "redbreake")
            self.assertEqual(
                recorder.recorded_root,
                Path(temp_dir).resolve() / "recorded" / "vk" / "redbreake",
            )
            self.assertFalse(recorder.notifier.enabled)

    def test_vk_timeout_is_independent_from_twitch(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = self.build_config(
                temp_dir,
                "--request-timeout",
                "45",
                "--vk-enabled",
                "--vk-stream-url",
                "https://live.vkvideo.ru/redbreake",
                "--vk-request-timeout",
                "15",
            )
            recorder = downloader.VkRecorder(cfg)

        self.assertEqual(cfg.request_timeout, 45)
        self.assertEqual(recorder.cfg.request_timeout, 15)
        self.assertEqual(recorder.cfg.refresh, 5)

    def test_vk_timeout_retries_without_refresh_sleep(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = self.build_config(
                temp_dir,
                "--vk-enabled",
                "--vk-stream-url",
                "https://live.vkvideo.ru/redbreake",
            )
            recorder = downloader.VkRecorder(cfg)

            with patch.object(
                recorder,
                "get_live_stream_info",
                side_effect=[downloader.VkCheckTimeout("timeout"), KeyboardInterrupt()],
            ), patch.object(downloader.time, "sleep") as sleep:
                with self.assertRaises(KeyboardInterrupt):
                    recorder.loopcheck()

        sleep.assert_not_called()

    def test_vk_live_detection_maps_streamlink_metadata(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = self.build_config(
                temp_dir,
                "--vk-enabled",
                "--vk-stream-url",
                "https://live.vkvideo.ru/redbreake",
            )
            recorder = downloader.VkRecorder(cfg)
            response = {
                "plugin": "vkvideolive",
                "metadata": {
                    "id": "stream-id",
                    "author": "redbreake",
                    "category": "Just Chatting",
                    "title": "VK test",
                },
                "streams": {"1080p": {"type": "hls"}, "best": {"type": "hls"}},
            }

            with patch.object(
                downloader.subprocess,
                "run",
                return_value=CompletedProcess([], 0, json.dumps(response), ""),
            ):
                live_info = recorder.get_live_stream_info()

        self.assertIsNotNone(live_info)
        self.assertEqual(live_info["title"], "VK test")
        self.assertEqual(live_info["game_name"], "Just Chatting")

    def test_vk_recording_command_uses_vk_url_without_twitch_auth(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = self.build_config(
                temp_dir,
                "--oauth-private",
                "private-token",
                "--vk-enabled",
                "--vk-stream-url",
                "https://live.vkvideo.ru/redbreake",
                "--vk-quality",
                "1080p",
            )
            recorder = downloader.VkRecorder(cfg)

            with patch.object(
                downloader.subprocess,
                "run",
                return_value=CompletedProcess([], 0),
            ) as run:
                recorder.run_streamlink_live(Path(temp_dir) / "vk.mp4")

        command = run.call_args.args[0]
        self.assertIn("https://live.vkvideo.ru/redbreake", command)
        self.assertIn("1080p", command)
        self.assertFalse(any("twitch-api-header" in item for item in command))
        self.assertEqual(command[command.index("--retry-streams") + 1], "2.0")
        self.assertEqual(command[command.index("--retry-max") + 1], "5")
        self.assertEqual(command[command.index("--retry-open") + 1], "5")

    def test_vk_processed_names_are_platform_scoped(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = self.build_config(
                temp_dir,
                "--vk-enabled",
                "--vk-stream-url",
                "https://live.vkvideo.ru/redbreake",
            )
            recorder = downloader.VkRecorder(cfg)
            _, recorded_name, processed_name = recorder.build_targets(
                live_info={"game_name": "Gaming"},
                fallback_title="Same title",
                fallback_game="Gaming",
                present_date="20260809",
                present_datetime="20260809_12h00m00s",
            )

        self.assertTrue(recorded_name.startswith("vk_"))
        self.assertTrue(processed_name.startswith("vk_"))

    def test_vk_truncates_long_titles_and_stays_within_max_path_len(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = self.build_config(
                temp_dir,
                "--vk-enabled",
                "--vk-stream-url",
                "https://live.vkvideo.ru/redbreake",
            )
            recorder = downloader.VkRecorder(cfg)
            long_title = "Titulo extremadamente largo para el directo de VK " * 6
            processed_dir, recorded_name, processed_name = recorder.build_targets(
                live_info={"game_name": "Gaming"},
                fallback_title=long_title,
                fallback_game="Gaming",
                present_date="20260809",
                present_datetime="20260809_12h00m00s",
            )
            recorded_path = recorder.recorded_root / recorded_name
            processed_path = processed_dir / processed_name

        self.assertTrue(recorded_name.startswith("vk_"))
        self.assertTrue(processed_name.startswith("vk_"))
        self.assertLessEqual(len(str(recorded_path)), downloader.MAX_PATH_LEN)
        self.assertLessEqual(len(str(processed_path)), downloader.MAX_PATH_LEN)

    # --- Etapa 1: cobertura adicional -----------------------------------------

    def test_vk_rejects_non_https_scheme_and_unknown_host(self) -> None:
        bad_urls = (
            "http://live.vkvideo.ru/redbreake",
            "ftp://live.vkplay.ru/redbreake",
            "https://twitch.tv/redbreake",
            "https://evil.example.com/redbreake",
        )
        with TemporaryDirectory() as temp_dir:
            for bad_url in bad_urls:
                cfg = self.build_config(
                    temp_dir,
                    "--vk-enabled",
                    "--vk-stream-url",
                    bad_url,
                )
                recorder = downloader.VkRecorder(cfg)
                with self.assertRaises(ValueError, msg=bad_url):
                    recorder.validate_config()

    def test_vk_requires_a_resolvable_channel_name(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = self.build_config(
                temp_dir,
                "--vk-enabled",
                "--vk-stream-url",
                "https://live.vkvideo.ru/",
            )
            recorder = downloader.VkRecorder(cfg)

        self.assertEqual(cfg.vk_channel_name, "")
        with self.assertRaises(ValueError):
            recorder.validate_config()

    def test_vk_channel_name_cannot_escape_the_vk_root(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = self.build_config(
                temp_dir,
                "--vk-enabled",
                "--vk-stream-url",
                "https://live.vkvideo.ru/redbreake",
                "--vk-channel-name",
                "../../etc/passwd",
            )
            recorder = downloader.VkRecorder(cfg)

        vk_isolation_root = Path(temp_dir).resolve() / "recorded" / "vk"
        self.assertNotIn("/", cfg.vk_channel_name)
        self.assertNotIn("\\", cfg.vk_channel_name)
        self.assertEqual(recorder.recorded_root.resolve().parent, vk_isolation_root)
        self.assertEqual(recorder.processed_root.resolve().parent,
                         Path(temp_dir).resolve() / "processed" / "vk")

    def test_vk_channel_is_derived_from_every_supported_host(self) -> None:
        with TemporaryDirectory() as temp_dir:
            for host in sorted(downloader.VkRecorder.SUPPORTED_HOSTS):
                cfg = self.build_config(
                    temp_dir,
                    "--vk-enabled",
                    "--vk-stream-url",
                    f"https://{host}/redbreake",
                )
                recorder = downloader.VkRecorder(cfg)
                recorder.validate_config()

                self.assertEqual(cfg.vk_channel_name, "redbreake", msg=host)
                self.assertEqual(
                    recorder.recorded_root,
                    Path(temp_dir).resolve() / "recorded" / "vk" / "redbreake",
                )

    def test_vk_detection_returns_none_when_offline_or_unusable(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = self.build_config(
                temp_dir,
                "--vk-enabled",
                "--vk-stream-url",
                "https://live.vkvideo.ru/redbreake",
            )
            recorder = downloader.VkRecorder(cfg)

            cases = (
                CompletedProcess([], 1, "", "No playable streams found on this URL"),
                CompletedProcess([], 0, "not-json{", ""),
                CompletedProcess([], 0, json.dumps({"streams": {}}), ""),
                CompletedProcess([], 0, json.dumps({"metadata": {"title": "x"}}), ""),
            )
            for result in cases:
                with patch.object(downloader.subprocess, "run", return_value=result):
                    self.assertIsNone(recorder.get_live_stream_info(), msg=result)

    def test_vk_detection_timeout_raises_dedicated_error(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = self.build_config(
                temp_dir,
                "--vk-enabled",
                "--vk-stream-url",
                "https://live.vkvideo.ru/redbreake",
            )
            recorder = downloader.VkRecorder(cfg)

            with patch.object(
                downloader.subprocess,
                "run",
                side_effect=downloader.subprocess.TimeoutExpired(
                    cmd="streamlink", timeout=10
                ),
            ):
                with self.assertRaises(downloader.VkCheckTimeout):
                    recorder.get_live_stream_info()

    def test_vk_names_isolate_from_twitch_and_resolve_collisions(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = self.build_config(
                temp_dir,
                "--vk-enabled",
                "--vk-stream-url",
                "https://live.vkvideo.ru/redbreake",
            )
            recorder = downloader.VkRecorder(cfg)
            processed_dir, _, processed_name = recorder.build_targets(
                live_info={"game_name": "Gaming"},
                fallback_title="Same title",
                fallback_game="Gaming",
                present_date="20260809",
                present_datetime="20260809_12h00m00s",
            )
            processed_dir.mkdir(parents=True, exist_ok=True)

            # A Twitch recording with the same date/title lives under a
            # different root and must never influence the VK destination.
            twitch_root = Path(temp_dir).resolve() / "processed" / "twitch-name"
            twitch_root.mkdir(parents=True, exist_ok=True)
            (twitch_root / processed_name.removeprefix("vk_")).write_bytes(b"")

            first = recorder.make_safe_unique_file(processed_dir / processed_name)
            first.write_bytes(b"")
            second = recorder.make_safe_unique_file(processed_dir / processed_name)
            second.write_bytes(b"")
            third = recorder.make_safe_unique_file(processed_dir / processed_name)

        self.assertTrue(
            processed_dir.is_relative_to(Path(temp_dir).resolve() / "processed" / "vk")
        )
        self.assertTrue(first.name.startswith("vk_"))
        self.assertEqual(second.name, f"{first.stem} (1){first.suffix}")
        self.assertEqual(third.name, f"{first.stem} (2){first.suffix}")

    def test_vk_processing_never_launches_chat_or_vod_tasks(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = self.build_config(
                temp_dir,
                "--vk-enabled",
                "--vk-stream-url",
                "https://live.vkvideo.ru/redbreake",
                "--chat-download",
                "--download-vod",
            )
            recorder = downloader.VkRecorder(cfg)

            self.assertFalse(recorder.cfg.chat_download)
            self.assertFalse(recorder.cfg.download_vod)

            with patch.object(recorder, "run_post_stream_tasks") as run_tasks, patch.object(
                downloader.threading, "Thread"
            ) as thread:
                recorder.start_post_stream_tasks(
                    Path(temp_dir),
                    "vk_clip.mp4",
                    None,
                    downloader.datetime.now(downloader.timezone.utc),
                )

        run_tasks.assert_not_called()
        thread.assert_not_called()

    def test_vk_reuses_inherited_compression_with_vk_prefixed_names(self) -> None:
        with TemporaryDirectory() as temp_dir:
            compress_dir = Path(temp_dir) / "compressed"
            cfg = self.build_config(
                temp_dir,
                "--vk-enabled",
                "--vk-stream-url",
                "https://live.vkvideo.ru/redbreake",
                "--compress-processed-enabled",
                "--compress-processed-path",
                str(compress_dir),
                "--compress-processed-preset-file",
                str(Path(temp_dir) / "preset.json"),
                "--compress-processed-preset-name",
                "Fast 1080p60",
                "--no-telegram-notify-post-tasks",
                "--no-telegram-notify-errors",
            )
            recorder = downloader.VkRecorder(cfg)
            recorder.processed_root.mkdir(parents=True, exist_ok=True)
            processed_file = recorder.processed_root / "vk_20260809_clip.mp4"
            processed_file.write_bytes(b"")

            class _FakePopen:
                def __init__(self, *args, **kwargs):
                    self.args = args

                def wait(self):
                    return 0

            with patch.object(
                downloader.subprocess, "Popen", side_effect=_FakePopen
            ) as popen:
                recorder.compress_processed_file(processed_file)

        cmd = popen.call_args.args[0]
        self.assertEqual(cmd[cmd.index("-i") + 1], str(processed_file))
        out_path = Path(cmd[cmd.index("-o") + 1])
        self.assertTrue(out_path.name.startswith("vk_"))
        self.assertEqual(out_path.parent, compress_dir.resolve())

    def test_compression_is_skipped_below_the_configured_size_threshold(self) -> None:
        with TemporaryDirectory() as temp_dir:
            compress_dir = Path(temp_dir) / "compressed"
            cfg = self.build_config(
                temp_dir,
                "--compress-processed-enabled",
                "--compress-processed-path",
                str(compress_dir),
                "--compress-processed-preset-file",
                str(Path(temp_dir) / "preset.json"),
                "--compress-processed-preset-name",
                "Fast 1080p60",
                "--compress-min-size-gb",
                "4",
            )
            recorder = downloader.TwitchRecorder(cfg)
            recorder.processed_root.mkdir(parents=True, exist_ok=True)
            processed_file = recorder.processed_root / "20260809_clip.mp4"
            processed_file.write_bytes(b"tiny")

            with patch.object(downloader.subprocess, "Popen") as popen:
                recorder.compress_processed_file(processed_file)

        popen.assert_not_called()

    def test_compression_proceeds_at_or_above_the_configured_size_threshold(self) -> None:
        with TemporaryDirectory() as temp_dir:
            compress_dir = Path(temp_dir) / "compressed"
            cfg = self.build_config(
                temp_dir,
                "--compress-processed-enabled",
                "--compress-processed-path",
                str(compress_dir),
                "--compress-processed-preset-file",
                str(Path(temp_dir) / "preset.json"),
                "--compress-processed-preset-name",
                "Fast 1080p60",
                # umbral minusculo (~1 KB) para no tener que escribir GBs reales en el test
                "--compress-min-size-gb",
                str(1024 / (1024 ** 3)),
            )
            recorder = downloader.TwitchRecorder(cfg)
            recorder.processed_root.mkdir(parents=True, exist_ok=True)
            processed_file = recorder.processed_root / "20260809_clip.mp4"
            processed_file.write_bytes(b"x" * 2048)

            class _FakePopen:
                def __init__(self, *args, **kwargs):
                    pass

                def wait(self):
                    return 0

            with patch.object(downloader.subprocess, "Popen", side_effect=_FakePopen) as popen:
                recorder.compress_processed_file(processed_file)

        popen.assert_called_once()

    def test_compression_disabled_by_default_always_runs(self) -> None:
        with TemporaryDirectory() as temp_dir:
            compress_dir = Path(temp_dir) / "compressed"
            cfg = self.build_config(
                temp_dir,
                "--compress-processed-enabled",
                "--compress-processed-path",
                str(compress_dir),
                "--compress-processed-preset-file",
                str(Path(temp_dir) / "preset.json"),
                "--compress-processed-preset-name",
                "Fast 1080p60",
            )
            self.assertEqual(cfg.compress_min_size_bytes, 0)
            recorder = downloader.TwitchRecorder(cfg)
            recorder.processed_root.mkdir(parents=True, exist_ok=True)
            processed_file = recorder.processed_root / "20260809_clip.mp4"
            processed_file.write_bytes(b"")

            class _FakePopen:
                def __init__(self, *args, **kwargs):
                    pass

                def wait(self):
                    return 0

            with patch.object(downloader.subprocess, "Popen", side_effect=_FakePopen) as popen:
                recorder.compress_processed_file(processed_file)

        popen.assert_called_once()

    def test_run_ffmpeg_fix_always_applies_faststart(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = self.build_config(temp_dir)
            recorder = downloader.TwitchRecorder(cfg)

            with patch.object(downloader.subprocess, "run") as run:
                recorder.run_ffmpeg_fix(
                    Path(temp_dir) / "in.mp4", Path(temp_dir) / "out.mp4"
                )

        cmd = run.call_args.args[0]
        self.assertIn("-movflags", cmd)
        self.assertEqual(cmd[cmd.index("-movflags") + 1], "+faststart")

    def test_vk_reuses_inherited_archiving_with_vk_prefixed_names(self) -> None:
        with TemporaryDirectory() as temp_dir:
            archive_dir = Path(temp_dir) / "archive"
            cfg = self.build_config(
                temp_dir,
                "--vk-enabled",
                "--vk-stream-url",
                "https://live.vkvideo.ru/redbreake",
                "--archive-processed-enabled",
                "--archive-processed-path",
                str(archive_dir),
                "--archive-processed-mode",
                "copy",
                "--no-telegram-notify-post-tasks",
            )
            recorder = downloader.VkRecorder(cfg)
            recorder.processed_root.mkdir(parents=True, exist_ok=True)
            processed_file = recorder.processed_root / "vk_20260809_clip.mp4"
            processed_file.write_bytes(b"data")

            recorder.archive_processed_file(processed_file, "20260809")

            archived = archive_dir.resolve() / "vk_20260809_clip.mp4"
            self.assertTrue(archived.is_file())
            self.assertTrue(processed_file.is_file())

    def test_archive_groups_by_date_when_enabled(self) -> None:
        with TemporaryDirectory() as temp_dir:
            archive_dir = Path(temp_dir) / "onedrive"
            cfg = self.build_config(
                temp_dir,
                "--archive-processed-enabled",
                "--archive-processed-path",
                str(archive_dir),
                "--archive-processed-mode",
                "copy",
                "--archive-group-by-date",
                "--no-telegram-notify-post-tasks",
            )
            recorder = downloader.TwitchRecorder(cfg)
            recorder.processed_root.mkdir(parents=True, exist_ok=True)
            processed_file = recorder.processed_root / "20260904_clip.mp4"
            processed_file.write_bytes(b"data")

            recorder.archive_processed_file(processed_file, "20260904")

            archived = (
                archive_dir.resolve() / "2026" / "09 - SEPTIEMBRE" / "20260904_clip.mp4"
            )
            self.assertTrue(archived.is_file())

    def test_archive_stays_flat_when_group_by_date_is_disabled(self) -> None:
        with TemporaryDirectory() as temp_dir:
            archive_dir = Path(temp_dir) / "onedrive"
            cfg = self.build_config(
                temp_dir,
                "--archive-processed-enabled",
                "--archive-processed-path",
                str(archive_dir),
                "--archive-processed-mode",
                "copy",
                "--no-archive-group-by-date",
                "--no-telegram-notify-post-tasks",
            )
            recorder = downloader.TwitchRecorder(cfg)
            recorder.processed_root.mkdir(parents=True, exist_ok=True)
            processed_file = recorder.processed_root / "20260904_clip.mp4"
            processed_file.write_bytes(b"data")

            recorder.archive_processed_file(processed_file, "20260904")

            archived = archive_dir.resolve() / "20260904_clip.mp4"
            self.assertTrue(archived.is_file())
            self.assertFalse((archive_dir.resolve() / "2026").exists())

    def test_dated_archive_subfolder_matches_upload_lives_convention(self) -> None:
        cases = {
            "20260101": Path("2026") / "01 - ENERO",
            "20260904": Path("2026") / "09 - SEPTIEMBRE",
            "20261231": Path("2026") / "12 - DICIEMBRE",
        }
        for present_date, expected in cases.items():
            self.assertEqual(
                downloader.dated_archive_subfolder(present_date), expected, msg=present_date
            )

    def test_vk_notifications_stay_off_unless_both_flags_are_set(self) -> None:
        with TemporaryDirectory() as temp_dir:
            global_only = self.build_config(
                temp_dir,
                "--vk-enabled",
                "--vk-stream-url",
                "https://live.vkvideo.ru/redbreake",
                "--telegram-notifications-enabled",
                "--telegram-bot-token",
                "bot",
                "--telegram-chat-id",
                "chat",
            )
            self.assertFalse(downloader.VkRecorder(global_only).notifier.enabled)

            both = self.build_config(
                temp_dir,
                "--vk-enabled",
                "--vk-stream-url",
                "https://live.vkvideo.ru/redbreake",
                "--telegram-notifications-enabled",
                "--vk-notifications-enabled",
                "--telegram-bot-token",
                "bot",
                "--telegram-chat-id",
                "chat",
            )
            self.assertTrue(downloader.VkRecorder(both).notifier.enabled)

    def test_notify_template_tags_the_originating_platform(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = self.build_config(
                temp_dir,
                "--vk-enabled",
                "--vk-stream-url",
                "https://live.vkvideo.ru/redbreake",
            )
            vk_recorder = downloader.VkRecorder(cfg)
            twitch_recorder = downloader.TwitchRecorder(cfg)

            for recorder, expected in ((vk_recorder, "vk"), (twitch_recorder, "twitch")):
                with patch.object(
                    recorder.template_renderer, "render", return_value="msg"
                ) as render, patch.object(recorder, "notify") as notify:
                    recorder.notify_template("live", channel="redbreake")

                self.assertEqual(render.call_args.kwargs.get("platform"), expected)
                notify.assert_called_once()

    def test_platform_specific_template_overrides_the_generic_one(self) -> None:
        with TemporaryDirectory() as temp_dir:
            templates_dir = Path(temp_dir) / "templates"
            templates_dir.mkdir()
            (templates_dir / "live.txt").write_text("generico {channel}", encoding="utf-8")
            (templates_dir / "vk_live.txt").write_text("solo vk {channel}", encoding="utf-8")

            renderer = downloader.TelegramTemplateRenderer(templates_dir)

            self.assertEqual(
                renderer.render("live", platform="vk", channel="redbreake"),
                "solo vk redbreake",
            )
            self.assertEqual(
                renderer.render("live", platform="twitch", channel="redbreake"),
                "generico redbreake",
            )
            self.assertEqual(
                renderer.render("live", channel="redbreake"),
                "generico redbreake",
            )

    def test_platform_specific_template_falls_back_when_missing(self) -> None:
        with TemporaryDirectory() as temp_dir:
            templates_dir = Path(temp_dir) / "templates"
            templates_dir.mkdir()
            (templates_dir / "live.txt").write_text("generico {channel}", encoding="utf-8")

            renderer = downloader.TelegramTemplateRenderer(templates_dir)

            self.assertEqual(
                renderer.render("live", platform="vk", channel="redbreake"),
                "generico redbreake",
            )

    def test_repo_ships_a_vk_template_for_every_event_vk_can_trigger(self) -> None:
        templates_dir = downloader.SCRIPT_DIR / "telegram_templates"
        vk_relevant_events = [
            "startup",
            "live",
            "recording_started",
            "recording_missing_file",
            "streamlink_error",
            "recording_done",
            "stream_processing_error",
            "background_processing_error",
            "ffmpeg_error",
            "processed",
            "compression_started",
            "compression_done",
            "compression_error",
            "archive_moved",
            "archive_copied",
            "piero_upload_done",
            "piero_upload_error",
            "multipart_detected",
        ]
        for event in vk_relevant_events:
            self.assertTrue(
                (templates_dir / f"vk_{event}.txt").is_file(), msg=f"vk_{event}.txt"
            )

    def test_vk_monitor_wrapper_recovers_from_unexpected_exception(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = self.build_config(
                temp_dir,
                "--vk-enabled",
                "--vk-stream-url",
                "https://live.vkvideo.ru/redbreake",
            )
            recorder = downloader.VkRecorder(cfg)

            with patch.object(
                recorder,
                "run",
                side_effect=[RuntimeError("boom"), KeyboardInterrupt()],
            ), patch.object(downloader.time, "sleep") as sleep:
                with self.assertRaises(KeyboardInterrupt):
                    downloader.run_vk_monitor(recorder)

        sleep.assert_called_once_with(recorder.cfg.refresh)


class CleanupVkTests(unittest.TestCase):
    def run_cleanup(self, extra_args, env=None):
        calls = []

        def fake_cleanup(target_dir, min_age_hours, dry_run):
            calls.append((Path(target_dir), min_age_hours, dry_run))
            return 0

        base_env = {"VK_CHANNEL_NAME": "", "VK_STREAM_URL": ""}
        base_env.update(env or {})
        argv = [
            "cleanup-recorded.py",
            "--root-path",
            self.root,
            "--username",
            "twitch-name",
            "--min-age-hours",
            "24",
            "--targets",
            "recorded",
            "processed",
            *extra_args,
        ]

        with patch.object(cleanup, "load_dotenv", lambda *a, **k: None), patch.object(
            cleanup, "cleanup_directory", side_effect=fake_cleanup
        ), patch.dict(cleanup.os.environ, base_env, clear=False), patch.object(
            cleanup.sys, "argv", argv
        ):
            rc = cleanup.main()
        return rc, calls

    def setUp(self) -> None:
        self._temp = TemporaryDirectory()
        self.root = self._temp.name
        self.addCleanup(self._temp.cleanup)

    def test_cleanup_includes_vk_with_explicit_channel(self) -> None:
        rc, calls = self.run_cleanup(
            ["--include-vk", "--dry-run", "--vk-channel-name", "redbreake"]
        )
        targets = {path for path, _, _ in calls}
        root = Path(self.root).resolve()

        self.assertEqual(rc, 0)
        self.assertIn(root / "recorded" / "vk" / "redbreake", targets)
        self.assertIn(root / "processed" / "vk" / "redbreake", targets)
        self.assertTrue(all(dry_run for _, _, dry_run in calls))

    def test_cleanup_derives_vk_channel_from_stream_url(self) -> None:
        rc, calls = self.run_cleanup(
            ["--include-vk", "--dry-run"],
            env={"VK_STREAM_URL": "https://live.vkvideo.ru/redbreake"},
        )
        targets = {path for path, _, _ in calls}
        root = Path(self.root).resolve()

        self.assertEqual(rc, 0)
        self.assertIn(root / "recorded" / "vk" / "redbreake", targets)
        self.assertIn(root / "processed" / "vk" / "redbreake", targets)

    def test_cleanup_skips_vk_when_disabled(self) -> None:
        rc, calls = self.run_cleanup(
            ["--no-include-vk", "--dry-run", "--vk-channel-name", "redbreake"]
        )
        self.assertEqual(rc, 0)
        self.assertFalse(any("vk" in path.parts for path, _, _ in calls))

    def test_cleanup_rejects_unsafe_vk_channel_name(self) -> None:
        rc, _ = self.run_cleanup(
            ["--include-vk", "--dry-run", "--vk-channel-name", "../evil"]
        )
        self.assertEqual(rc, 1)

    def test_cleanup_requires_a_vk_channel_source(self) -> None:
        rc, _ = self.run_cleanup(["--include-vk", "--dry-run"])
        self.assertEqual(rc, 1)

    def test_cleanup_sanitizes_channel_derived_from_stream_url(self) -> None:
        rc, calls = self.run_cleanup(
            ["--include-vk", "--dry-run"],
            env={"VK_STREAM_URL": "https://live.vkvideo.ru/red*breake?"},
        )
        targets = {path for path, _, _ in calls}
        root = Path(self.root).resolve()

        self.assertEqual(rc, 0)
        self.assertIn(root / "recorded" / "vk" / "redbreake", targets)
        self.assertIn(root / "processed" / "vk" / "redbreake", targets)


class ConcurrentIntegrationTests(unittest.TestCase):
    """Etapa 2: simulación local de Twitch y VK grabando al mismo tiempo.

    No usa red ni binarios reales: streamlink y ffmpeg se sustituyen por
    escrituras de archivo instantáneas, pero Twitch y VK corren en threads
    reales para ejercitar la concurrencia real del proceso.
    """

    LIVE_INFO = {
        "id": "999",
        "title": "Misma Emision",
        "game_name": "Just Chatting",
        "started_at": "2026-09-11T20:00:00Z",
    }

    def run_concurrently(self, temp_dir: str, *, vk_delay: float, twitch_delay: float):
        cfg = build_test_config(
            temp_dir,
            "--vk-enabled",
            "--vk-stream-url",
            "https://live.vkvideo.ru/redbreake",
            "--no-telegram-notify-startup",
            "--no-telegram-notify-live",
            "--no-telegram-notify-recording-started",
            "--no-telegram-notify-recording-done",
            "--no-telegram-notify-processed",
        )
        twitch = downloader.TwitchRecorder(cfg)
        vk = downloader.VkRecorder(cfg)
        twitch.ensure_directories()
        vk.ensure_directories()

        delays = {"twitch": twitch_delay, "vk": vk_delay}

        def fake_streamlink(self_recorder, output_file):
            time.sleep(delays[self_recorder.platform])
            output_file.write_bytes(f"fake-{self_recorder.platform}-bytes".encode())
            return 0

        def fake_ffmpeg(self_recorder, input_file, output_file):
            output_file.write_bytes(input_file.read_bytes())

        errors: list[Exception] = []

        def run_one(recorder):
            try:
                with patch.object(
                    type(recorder), "run_streamlink_live", fake_streamlink
                ), patch.object(
                    type(recorder), "run_ffmpeg_fix", fake_ffmpeg
                ), patch.object(
                    recorder, "compress_processed_file"
                ), patch.object(
                    recorder, "archive_processed_file"
                ), patch.object(
                    recorder, "start_post_stream_tasks"
                ), patch.object(
                    recorder,
                    "start_recording_processing",
                    side_effect=lambda **kwargs: recorder.process_recording(**kwargs),
                ):
                    recorder.handle_live_stream(dict(self.LIVE_INFO))
            except Exception as exc:  # surfaced to the test thread below
                errors.append(exc)

        threads = [
            threading.Thread(target=run_one, args=(twitch,)),
            threading.Thread(target=run_one, args=(vk,)),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)
            self.assertFalse(t.is_alive(), "El thread no terminó a tiempo")

        return cfg, errors

    def assert_isolated_outputs(self, temp_dir: str, errors: list[Exception]) -> None:
        self.assertEqual(errors, [])

        root = Path(temp_dir).resolve()
        twitch_processed = list((root / "processed" / "twitch-name").glob("*.mp4"))
        vk_processed = list((root / "processed" / "vk" / "redbreake").glob("*.mp4"))
        twitch_recorded = list((root / "recorded" / "twitch-name").glob("*.mp4"))
        vk_recorded = list((root / "recorded" / "vk" / "redbreake").glob("*.mp4"))

        self.assertEqual(len(twitch_processed), 1)
        self.assertEqual(len(vk_processed), 1)
        self.assertEqual(len(twitch_recorded), 1)
        self.assertEqual(len(vk_recorded), 1)

        self.assertFalse(twitch_processed[0].name.startswith("vk_"))
        self.assertTrue(vk_processed[0].name.startswith("vk_"))
        self.assertFalse(twitch_recorded[0].name.startswith("vk_"))
        self.assertTrue(vk_recorded[0].name.startswith("vk_"))

        self.assertEqual(twitch_processed[0].read_bytes(), b"fake-twitch-bytes")
        self.assertEqual(vk_processed[0].read_bytes(), b"fake-vk-bytes")

    def test_twitch_finishing_first_does_not_collide_with_vk(self) -> None:
        with TemporaryDirectory() as temp_dir:
            _, errors = self.run_concurrently(temp_dir, twitch_delay=0.0, vk_delay=0.05)
            self.assert_isolated_outputs(temp_dir, errors)

    def test_vk_finishing_first_does_not_collide_with_twitch(self) -> None:
        with TemporaryDirectory() as temp_dir:
            _, errors = self.run_concurrently(temp_dir, twitch_delay=0.05, vk_delay=0.0)
            self.assert_isolated_outputs(temp_dir, errors)


class ProcessingResilienceTests(unittest.TestCase):
    """Etapa 2: comportamiento ante fallos durante el procesamiento en background,
    como referencia de qué esperar si el proceso se interrumpe a mitad de camino."""

    def test_ffmpeg_failure_preserves_the_original_recording(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(temp_dir)
            recorder = downloader.TwitchRecorder(cfg)
            recorder.ensure_directories()

            recorded_file = (
                recorder.recorded_root
                / "20260911_120000_Titulo_Juego_twitch-name.mp4"
            )
            recorded_file.write_bytes(b"original-bytes")

            with patch.object(
                recorder, "run_ffmpeg_fix", side_effect=RuntimeError("ffmpeg crashed")
            ), patch.object(recorder, "notify_template"):
                recorder._process_recording(
                    recorded_file=recorded_file,
                    live_info={"game_name": "Juego"},
                    stream_title="Titulo",
                    game_name="Juego",
                    present_date="20260911",
                    present_datetime="20260911_12h00m00s",
                    stream_started_at=None,
                    stream_finished_at=downloader.datetime.now(downloader.timezone.utc),
                )

            remaining = list(recorder.recorded_root.glob("*.mp4"))
            processed = list(recorder.processed_root.glob("*.mp4"))

            self.assertEqual(len(remaining), 1)
            self.assertEqual(remaining[0].read_bytes(), b"original-bytes")
            self.assertEqual(processed, [])

    def test_background_processing_exception_is_reported_and_not_raised(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(temp_dir)
            recorder = downloader.TwitchRecorder(cfg)
            recorder.ensure_directories()
            recorded_file = recorder.recorded_root / "20260911_clip.mp4"
            recorded_file.write_bytes(b"x")

            with patch.object(
                recorder, "_process_recording", side_effect=RuntimeError("boom")
            ), patch.object(recorder, "notify_template") as notify_template:
                recorder.process_recording(
                    recorded_file=recorded_file,
                    live_info={},
                    stream_title="t",
                    game_name="g",
                    present_date="20260911",
                    present_datetime="20260911_12h00m00s",
                    stream_started_at=None,
                    stream_finished_at=downloader.datetime.now(downloader.timezone.utc),
                )

        notify_template.assert_called_once()
        self.assertEqual(
            notify_template.call_args.args[0], "background_processing_error"
        )


class MainWiringTests(unittest.TestCase):
    """Etapa 2: ejercita el cableado real de main() (no solo VkRecorder aislado)
    para confirmar que VK_ENABLED controla exactamente el thread adicional."""

    class _FakeThread:
        def __init__(self, target=None, args=(), kwargs=None, daemon=None, name=None):
            self.target = target
            self.args = args
            self.kwargs = kwargs or {}
            self.daemon = daemon
            self.name = name

        def start(self) -> None:
            # Deliberadamente no ejecuta el target: en este test solo
            # interesa verificar CÓMO main() arma el thread, no correrlo.
            pass

    def setUp(self) -> None:
        self._temp = TemporaryDirectory()
        self.root = self._temp.name
        self.addCleanup(self._temp.cleanup)

    def run_main(self, extra_args):
        recorded: dict[str, object] = {}
        threads_created: list["MainWiringTests._FakeThread"] = []

        def fake_twitch_run(self_recorder):
            recorded["twitch_ran"] = True

        def spy_thread(*args, **kwargs):
            thread = self._FakeThread(*args, **kwargs)
            threads_created.append(thread)
            return thread

        argv = [
            "kala-stream-download.py",
            "--username",
            "twitch-name",
            "--client-id",
            "cid",
            "--client-secret",
            "csecret",
            "--root-path",
            self.root,
            "--no-telegram-notify-startup",
            *extra_args,
        ]

        with patch.object(
            downloader, "load_dotenv", lambda *a, **k: None
        ), patch.object(downloader.sys, "argv", argv), patch.object(
            downloader.TwitchRecorder, "run", fake_twitch_run
        ), patch.object(
            downloader.VkRecorder, "validate_config", lambda self: None
        ), patch.object(
            downloader.threading, "Thread", side_effect=spy_thread
        ):
            rc = downloader.main()

        return rc, threads_created, recorded

    def test_vk_disabled_keeps_the_twitch_only_flow_unchanged(self) -> None:
        rc, threads, recorded = self.run_main(["--no-vk-enabled"])

        self.assertEqual(rc, 0)
        self.assertEqual(threads, [])
        self.assertTrue(recorded.get("twitch_ran"))

    def test_vk_enabled_starts_exactly_one_daemon_monitor_alongside_twitch(self) -> None:
        rc, threads, recorded = self.run_main(
            [
                "--vk-enabled",
                "--vk-stream-url",
                "https://live.vkvideo.ru/redbreake",
            ]
        )

        self.assertEqual(rc, 0)
        self.assertEqual(len(threads), 1)
        vk_thread = threads[0]
        self.assertTrue(vk_thread.daemon)
        self.assertEqual(vk_thread.name, "vk-monitor-redbreake")
        self.assertIs(vk_thread.target, downloader.run_vk_monitor)
        vk_recorder = vk_thread.args[0]
        self.assertIsInstance(vk_recorder, downloader.VkRecorder)
        # El wiring hacia Twitch debe existir ANTES de arrancar el hilo de
        # VK, para poder tomar su título desde la primera detección:
        self.assertIsInstance(vk_recorder.twitch_recorder, downloader.TwitchRecorder)
        self.assertTrue(recorded.get("twitch_ran"))


class _SyncThread:
    """Reemplaza threading.Thread para correr el target de inmediato y
    determinista dentro del test, sin depender de timing real."""

    def __init__(self, target=None, args=(), kwargs=None, daemon=None, name=None):
        self.target = target
        self.args = args
        self.kwargs = kwargs or {}
        self.daemon = daemon
        self.name = name

    def start(self) -> None:
        self.target(*self.args, **self.kwargs)


class PieroNamingTests(unittest.TestCase):
    def test_single_part_twitch_still_gets_numbered_one(self) -> None:
        # Decisión confirmada el 13-sep-2026: se numera siempre, incluida la
        # primera parte, sin caso especial.
        self.assertEqual(
            downloader.piero_display_name(
                "20260902", "MUSHOKU AND MOTTO ANIMES", "twitch", 1
            ),
            "20260902_MUSHOKU AND MOTTO ANIMES (1).mp4",
        )

    def test_single_part_vk_gets_vk_suffix_after_the_number(self) -> None:
        self.assertEqual(
            downloader.piero_display_name(
                "20260902", "MUSHOKU AND MOTTO ANIMES", "vk", 1
            ),
            "20260902_MUSHOKU AND MOTTO ANIMES (1)_vk.mp4",
        )

    def test_multi_part_twitch_gets_parenthesized_number(self) -> None:
        self.assertEqual(
            downloader.piero_display_name("20260907", "Kala vs el boss", "twitch", 2),
            "20260907_Kala vs el boss (2).mp4",
        )

    def test_multi_part_vk_keeps_vk_suffix_after_the_number(self) -> None:
        self.assertEqual(
            downloader.piero_display_name("20260907", "Kala vs el boss", "vk", 2),
            "20260907_Kala vs el boss (2)_vk.mp4",
        )

    def test_public_url_encodes_spaces_and_parentheses(self) -> None:
        url = downloader.piero_public_url(
            "https://drive.kala-vods.com",
            "20260907",
            "20260907_Kala vs el boss (2).mp4",
        )
        self.assertEqual(
            url,
            "https://drive.kala-vods.com/2026/09%20-%20SEPTIEMBRE/"
            "20260907_Kala%20vs%20el%20boss%20%282%29.mp4",
        )

    def test_public_url_matches_the_verified_live_pattern(self) -> None:
        # Formato confirmado navegando https://drive.kala-vods.com/ el 11-sep-2026:
        # expone de solo lectura el árbol completo de /archive/drive.
        url = downloader.piero_public_url(
            "https://drive.kala-vods.com",
            "20260902",
            "20260902_MUSHOKU AND MOTTO ANIMES_vk.mp4",
        )
        self.assertEqual(
            url,
            "https://drive.kala-vods.com/2026/09%20-%20SEPTIEMBRE/"
            "20260902_MUSHOKU%20AND%20MOTTO%20ANIMES_vk.mp4",
        )

    def test_manifest_increments_per_key_and_persists_across_instances(self) -> None:
        with TemporaryDirectory() as temp_dir:
            manifest_path = Path(temp_dir) / "manifest.json"
            first = downloader.PieroUploadManifest(manifest_path)

            self.assertEqual(first.next_part_number("k1"), 1)
            self.assertEqual(first.next_part_number("k1"), 2)
            self.assertEqual(first.next_part_number("k2"), 1)

            second = downloader.PieroUploadManifest(manifest_path)
            self.assertEqual(second.next_part_number("k1"), 3)

    def test_build_piero_display_name_numbers_repeats_for_same_day_title_platform(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(
                temp_dir,
                "--piero-manifest-path",
                str(Path(temp_dir) / "manifest.json"),
            )
            recorder = downloader.TwitchRecorder(cfg)

            first = recorder.build_piero_display_name("20260902", "Mismo Titulo")
            second = recorder.build_piero_display_name("20260902", "Mismo Titulo")
            other_day = recorder.build_piero_display_name("20260903", "Mismo Titulo")

        self.assertEqual(first, "20260902_Mismo Titulo (1).mp4")
        self.assertEqual(second, "20260902_Mismo Titulo (2).mp4")
        self.assertEqual(other_day, "20260903_Mismo Titulo (1).mp4")


class CompressionOnReadyTests(unittest.TestCase):
    def test_fires_immediately_with_processed_file_when_compression_disabled(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(temp_dir)
            recorder = downloader.TwitchRecorder(cfg)
            processed_file = Path(temp_dir) / "processed.mp4"
            processed_file.write_bytes(b"x")

            received: list[Path] = []
            recorder.compress_processed_file(processed_file, on_ready=received.append)

        self.assertEqual(received, [processed_file])

    def test_fires_immediately_when_below_size_threshold(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(
                temp_dir,
                "--compress-processed-enabled",
                "--compress-processed-path",
                str(Path(temp_dir) / "compressed"),
                "--compress-processed-preset-file",
                str(Path(temp_dir) / "preset.json"),
                "--compress-processed-preset-name",
                "Fast 1080p60",
                "--compress-min-size-gb",
                "4",
            )
            recorder = downloader.TwitchRecorder(cfg)
            processed_file = Path(temp_dir) / "processed.mp4"
            processed_file.write_bytes(b"tiny")

            received: list[Path] = []
            with patch.object(downloader.subprocess, "Popen") as popen:
                recorder.compress_processed_file(processed_file, on_ready=received.append)

        popen.assert_not_called()
        self.assertEqual(received, [processed_file])

    def test_fires_with_compressed_target_when_handbrake_succeeds(self) -> None:
        with TemporaryDirectory() as temp_dir:
            compress_dir = Path(temp_dir) / "compressed"
            cfg = build_test_config(
                temp_dir,
                "--compress-processed-enabled",
                "--compress-processed-path",
                str(compress_dir),
                "--compress-processed-preset-file",
                str(Path(temp_dir) / "preset.json"),
                "--compress-processed-preset-name",
                "Fast 1080p60",
                "--no-telegram-notify-post-tasks",
                "--no-telegram-notify-errors",
            )
            recorder = downloader.TwitchRecorder(cfg)
            processed_file = Path(temp_dir) / "processed.mp4"
            processed_file.write_bytes(b"x")

            class _FakePopen:
                def __init__(self, *args, **kwargs):
                    pass

                def wait(self):
                    return 0

            received: list[Path] = []
            with patch.object(
                downloader.subprocess, "Popen", side_effect=_FakePopen
            ), patch.object(downloader.threading, "Thread", _SyncThread):
                recorder.compress_processed_file(processed_file, on_ready=received.append)

        self.assertEqual(len(received), 1)
        self.assertTrue(received[0].name.endswith("_compressed.mp4"))

    def test_falls_back_to_processed_file_when_handbrake_fails(self) -> None:
        with TemporaryDirectory() as temp_dir:
            compress_dir = Path(temp_dir) / "compressed"
            cfg = build_test_config(
                temp_dir,
                "--compress-processed-enabled",
                "--compress-processed-path",
                str(compress_dir),
                "--compress-processed-preset-file",
                str(Path(temp_dir) / "preset.json"),
                "--compress-processed-preset-name",
                "Fast 1080p60",
                "--no-telegram-notify-post-tasks",
                "--no-telegram-notify-errors",
            )
            recorder = downloader.TwitchRecorder(cfg)
            processed_file = Path(temp_dir) / "processed.mp4"
            processed_file.write_bytes(b"x")

            class _FakeFailingPopen:
                def __init__(self, *args, **kwargs):
                    pass

                def wait(self):
                    return 1

            received: list[Path] = []
            with patch.object(
                downloader.subprocess, "Popen", side_effect=_FakeFailingPopen
            ), patch.object(downloader.threading, "Thread", _SyncThread):
                recorder.compress_processed_file(processed_file, on_ready=received.append)

        self.assertEqual(received, [processed_file])


class PieroConnectivityCheckTests(unittest.TestCase):
    def test_skipped_when_piero_upload_disabled(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(temp_dir)
            recorder = downloader.TwitchRecorder(cfg)

            with patch.object(downloader.subprocess, "run") as run:
                recorder.check_piero_connectivity()

        run.assert_not_called()

    def test_success_is_only_logged_no_notification(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(temp_dir, "--piero-upload-enabled")
            recorder = downloader.TwitchRecorder(cfg)

            with patch.object(downloader.subprocess, "run") as run, patch.object(
                recorder, "notify_template"
            ) as notify_template:
                recorder.check_piero_connectivity()

        run.assert_called_once()
        self.assertEqual(run.call_args.args[0][0], "ssh")
        notify_template.assert_not_called()

    def test_failure_notifies_but_does_not_raise(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(temp_dir, "--piero-upload-enabled")
            recorder = downloader.TwitchRecorder(cfg)

            with patch.object(
                downloader.subprocess,
                "run",
                side_effect=downloader.subprocess.CalledProcessError(255, "ssh"),
            ), patch.object(recorder, "notify_template") as notify_template:
                recorder.check_piero_connectivity()  # no debe lanzar

        notify_template.assert_called_once()
        self.assertEqual(notify_template.call_args.args[0], "piero_connectivity_error")


class PieroUploadTests(unittest.TestCase):
    def test_noop_when_disabled(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(temp_dir)
            recorder = downloader.TwitchRecorder(cfg)

            with patch.object(downloader.threading, "Thread") as thread:
                recorder.upload_to_piero(Path(temp_dir) / "x.mp4", "20260902", "Titulo")

        thread.assert_not_called()

    def test_runs_mkdir_rsync_and_poster_then_notifies_done(self) -> None:
        with TemporaryDirectory() as temp_dir:
            log_path = Path(temp_dir) / "piero.log"
            cfg = build_test_config(
                temp_dir,
                "--piero-upload-enabled",
                "--piero-manifest-path",
                str(Path(temp_dir) / "manifest.json"),
                "--piero-upload-log-path",
                str(log_path),
            )
            recorder = downloader.TwitchRecorder(cfg)
            artifact = Path(temp_dir) / "artifact.mp4"
            artifact.write_bytes(b"data")

            with patch.object(
                downloader.subprocess, "run", side_effect=FakePiero()
            ) as run, patch.object(
                recorder, "notify_template"
            ) as notify_template:
                recorder.run_piero_upload(artifact, "20260902", "Mi Titulo")

            calls = run.call_args_list
            self.assertEqual(len(calls), 4)
            self.assertEqual(calls[0].args[0][0], "ssh")
            self.assertIn("mkdir -p", calls[0].args[0][2])
            self.assertEqual(calls[1].args[0][0], "rsync")
            self.assertIn(str(artifact), calls[1].args[0])
            self.assertIn("--ignore-existing", calls[1].args[0])
            self.assertIn("stat -c '%s %Y'", calls[2].args[0][2])
            self.assertEqual(calls[3].args[0][0], "ssh")
            self.assertIn("generate-vod-posters.py", calls[3].args[0][2])
            self.assertIn("--missing-only --min-age-seconds 0", calls[3].args[0][2])
            self.assertIn("2026/09 - SEPTIEMBRE", calls[3].args[0][2])

            notify_template.assert_called_once()
            self.assertEqual(notify_template.call_args.args[0], "piero_upload_done")
            self.assertEqual(
                notify_template.call_args.kwargs["piero_public_url"],
                "https://drive.kala-vods.com/2026/09%20-%20SEPTIEMBRE/"
                "20260902_Mi%20Titulo%20%281%29.mp4",
            )

            self.assertTrue(log_path.is_file())
            self.assertIn("Subida completa", log_path.read_text(encoding="utf-8"))

    def test_display_name_never_leaks_the_compression_suffix(self) -> None:
        """El nombre en Piero se arma desde fecha+título, nunca desde el
        nombre del artefacto local — así que aunque se suba el archivo
        `_compressed`, el nombre remoto se mantiene limpio (puntos 5.1/5.2
        confirmados por el usuario: sin 'compressed' ni similares)."""
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(
                temp_dir,
                "--piero-upload-enabled",
                "--piero-manifest-path",
                str(Path(temp_dir) / "manifest.json"),
                "--piero-upload-log-path",
                str(Path(temp_dir) / "piero.log"),
            )
            recorder = downloader.TwitchRecorder(cfg)
            compressed_artifact = Path(temp_dir) / "20260902_clip_compressed.mp4"
            compressed_artifact.write_bytes(b"data")

            with patch.object(
                downloader.subprocess, "run", side_effect=FakePiero()
            ), patch.object(
                recorder, "notify_template"
            ) as notify_template:
                recorder.run_piero_upload(compressed_artifact, "20260902", "Mi Titulo")

            done_call = notify_template.call_args
            display_name = done_call.kwargs["piero_file_name"]

        self.assertEqual(display_name, "20260902_Mi Titulo (1).mp4")
        self.assertNotIn("compress", display_name.lower())

    def test_notify_piero_upload_toggle_is_independent_from_post_tasks(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(
                temp_dir,
                "--piero-upload-enabled",
                "--piero-manifest-path",
                str(Path(temp_dir) / "manifest.json"),
                "--piero-upload-log-path",
                str(Path(temp_dir) / "piero.log"),
                "--no-telegram-notify-piero-upload",
                "--telegram-notify-post-tasks",
            )
            recorder = downloader.TwitchRecorder(cfg)
            artifact = Path(temp_dir) / "artifact.mp4"
            artifact.write_bytes(b"data")

            with patch.object(
                downloader.subprocess, "run", side_effect=FakePiero()
            ), patch.object(
                recorder, "notify_template"
            ) as notify_template:
                recorder.run_piero_upload(artifact, "20260902", "Mi Titulo")

        notify_template.assert_not_called()

    def test_poster_failure_does_not_block_the_done_notification(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(
                temp_dir,
                "--piero-upload-enabled",
                "--piero-manifest-path",
                str(Path(temp_dir) / "manifest.json"),
                "--piero-upload-log-path",
                str(Path(temp_dir) / "piero.log"),
            )
            recorder = downloader.TwitchRecorder(cfg)
            artifact = Path(temp_dir) / "artifact.mp4"
            artifact.write_bytes(b"data")

            def fail(cmd):
                if cmd[0] == "ssh" and "generate-vod-posters" in cmd[2]:
                    raise downloader.subprocess.CalledProcessError(1, cmd)

            with patch.object(
                downloader.subprocess, "run", side_effect=FakePiero(fail)
            ), patch.object(recorder, "notify_template") as notify_template:
                recorder.run_piero_upload(artifact, "20260902", "Mi Titulo")

        notify_template.assert_called_once()
        self.assertEqual(notify_template.call_args.args[0], "piero_upload_done")

    def test_rsync_failure_notifies_error_and_never_calls_done(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(
                temp_dir,
                "--piero-upload-enabled",
                "--piero-manifest-path",
                str(Path(temp_dir) / "manifest.json"),
                "--piero-upload-log-path",
                str(Path(temp_dir) / "piero.log"),
            )
            recorder = downloader.TwitchRecorder(cfg)
            artifact = Path(temp_dir) / "artifact.mp4"
            artifact.write_bytes(b"data")

            def fail(cmd):
                if cmd[0] == "rsync":
                    raise downloader.subprocess.CalledProcessError(1, cmd)

            with patch.object(
                downloader.subprocess, "run", side_effect=FakePiero(fail)
            ), patch.object(
                recorder, "notify_template"
            ) as notify_template, patch.object(downloader.time, "sleep") as sleep:
                recorder.run_piero_upload(artifact, "20260902", "Mi Titulo")

        notify_template.assert_called_once()
        self.assertEqual(notify_template.call_args.args[0], "piero_upload_error")
        # Reintenta con backoff (default 3 intentos) antes de rendirse:
        self.assertEqual(sleep.call_count, 2)

    def test_missing_artifact_notifies_error(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(
                temp_dir,
                "--piero-upload-enabled",
                "--piero-manifest-path",
                str(Path(temp_dir) / "manifest.json"),
                "--piero-upload-log-path",
                str(Path(temp_dir) / "piero.log"),
            )
            recorder = downloader.TwitchRecorder(cfg)
            missing_artifact = Path(temp_dir) / "does-not-exist.mp4"

            with patch.object(downloader.subprocess, "run") as run, patch.object(
                recorder, "notify_template"
            ) as notify_template:
                recorder.run_piero_upload(missing_artifact, "20260902", "Mi Titulo")

        run.assert_not_called()
        notify_template.assert_called_once()
        self.assertEqual(notify_template.call_args.args[0], "piero_upload_error")

    def test_dedicated_log_does_not_reach_the_root_logger(self) -> None:
        with TemporaryDirectory() as temp_dir:
            log_path = Path(temp_dir) / "piero.log"
            logger = downloader.get_piero_logger(log_path)

        self.assertFalse(logger.propagate)

    def test_vk_and_twitch_share_the_manifest_but_are_scoped_by_platform(self) -> None:
        with TemporaryDirectory() as temp_dir:
            manifest_path = Path(temp_dir) / "manifest.json"
            cfg = build_test_config(
                temp_dir,
                "--vk-enabled",
                "--vk-stream-url",
                "https://live.vkvideo.ru/redbreake",
                "--piero-manifest-path",
                str(manifest_path),
            )
            twitch = downloader.TwitchRecorder(cfg)
            vk = downloader.VkRecorder(cfg)

            twitch_name = twitch.build_piero_display_name("20260902", "Mismo Titulo")
            vk_name = vk.build_piero_display_name("20260902", "Mismo Titulo")

        self.assertEqual(twitch_name, "20260902_Mismo Titulo (1).mp4")
        self.assertEqual(vk_name, "20260902_Mismo Titulo (1)_vk.mp4")


class PieroUploadRetryTests(unittest.TestCase):
    """25-sep-2026: reintentos con backoff para el rsync a Piero — ver
    incidentes del 21 y 24-sep-2026 ("Connection ... closed by remote host"
    a mitad de una subida, por el tunel de Cloudflare reconectando)."""

    def test_succeeds_after_one_transient_failure(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(
                temp_dir,
                "--piero-upload-enabled",
                "--piero-manifest-path",
                str(Path(temp_dir) / "manifest.json"),
                "--piero-upload-log-path",
                str(Path(temp_dir) / "piero.log"),
            )
            recorder = downloader.TwitchRecorder(cfg)
            artifact = Path(temp_dir) / "artifact.mp4"
            artifact.write_bytes(b"data")

            rsync_calls = {"n": 0}

            def fail(cmd):
                if cmd[0] == "rsync":
                    rsync_calls["n"] += 1
                    if rsync_calls["n"] == 1:
                        raise downloader.subprocess.CalledProcessError(1, cmd)

            with patch.object(
                downloader.subprocess, "run", side_effect=FakePiero(fail)
            ), patch.object(
                recorder, "notify_template"
            ) as notify_template, patch.object(downloader.time, "sleep") as sleep:
                recorder.run_piero_upload(artifact, "20260902", "Mi Titulo")

        self.assertEqual(rsync_calls["n"], 2)
        sleep.assert_called_once()
        notify_template.assert_called_once()
        self.assertEqual(notify_template.call_args.args[0], "piero_upload_done")

    def test_backoff_is_exponential(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(
                temp_dir,
                "--piero-upload-enabled",
                "--piero-manifest-path",
                str(Path(temp_dir) / "manifest.json"),
                "--piero-upload-log-path",
                str(Path(temp_dir) / "piero.log"),
                "--piero-upload-retry-max",
                "4",
                "--piero-upload-retry-delay-seconds",
                "10",
            )
            recorder = downloader.TwitchRecorder(cfg)
            artifact = Path(temp_dir) / "artifact.mp4"
            artifact.write_bytes(b"data")

            def fail(cmd):
                if cmd[0] == "rsync":
                    raise downloader.subprocess.CalledProcessError(1, cmd)

            with patch.object(
                downloader.subprocess, "run", side_effect=FakePiero(fail)
            ), patch.object(recorder, "notify_template"), patch.object(
                downloader.time, "sleep"
            ) as sleep:
                recorder.run_piero_upload(artifact, "20260902", "Mi Titulo")

        self.assertEqual([c.args[0] for c in sleep.call_args_list], [10.0, 20.0, 40.0])

    def test_respects_configured_retry_max_of_one(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(
                temp_dir,
                "--piero-upload-enabled",
                "--piero-manifest-path",
                str(Path(temp_dir) / "manifest.json"),
                "--piero-upload-log-path",
                str(Path(temp_dir) / "piero.log"),
                "--piero-upload-retry-max",
                "1",
            )
            recorder = downloader.TwitchRecorder(cfg)
            artifact = Path(temp_dir) / "artifact.mp4"
            artifact.write_bytes(b"data")

            def fail(cmd):
                if cmd[0] == "rsync":
                    raise downloader.subprocess.CalledProcessError(1, cmd)

            with patch.object(
                downloader.subprocess, "run", side_effect=FakePiero(fail)
            ), patch.object(
                recorder, "notify_template"
            ) as notify_template, patch.object(downloader.time, "sleep") as sleep:
                recorder.run_piero_upload(artifact, "20260902", "Mi Titulo")

        sleep.assert_not_called()
        self.assertEqual(notify_template.call_args.args[0], "piero_upload_error")

    def test_pending_queue_entry_still_survives_once_retries_are_exhausted(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(
                temp_dir,
                "--piero-upload-enabled",
                "--piero-manifest-path",
                str(Path(temp_dir) / "manifest.json"),
                "--piero-pending-queue-path",
                str(Path(temp_dir) / "pending.json"),
                "--piero-upload-log-path",
                str(Path(temp_dir) / "piero.log"),
                "--piero-upload-retry-max",
                "1",
                "--no-telegram-notify-post-tasks",
                "--no-telegram-notify-errors",
            )
            recorder = downloader.TwitchRecorder(cfg)
            recorder.ensure_directories()
            recorded_file = recorder.recorded_root / "20260902_clip.mp4"
            recorded_file.write_bytes(b"raw")

            with patch.object(
                recorder, "run_ffmpeg_fix", side_effect=lambda i, o: o.write_bytes(b"fixed")
            ), patch.object(recorder, "archive_processed_file"), patch.object(
                recorder, "start_post_stream_tasks"
            ), patch.object(
                downloader.subprocess,
                "run",
                side_effect=downloader.subprocess.CalledProcessError(255, "ssh"),
            ), patch.object(
                downloader.threading, "Thread", _SyncThread
            ), patch.object(downloader.time, "sleep") as sleep:
                recorder._process_recording(
                    recorded_file=recorded_file,
                    live_info={"game_name": "Juego"},
                    stream_title="Titulo",
                    game_name="Juego",
                    present_date="20260902",
                    present_datetime="20260902_12h00m00s",
                    stream_started_at=None,
                    stream_finished_at=downloader.datetime.now(downloader.timezone.utc),
                )

            pending = json.loads(cfg.piero_pending_queue_path.read_text(encoding="utf-8"))

        sleep.assert_not_called()
        self.assertEqual(len(pending), 1)


class PieroUploadIntegrationTests(unittest.TestCase):
    """Confirma que _process_recording elige el artefacto correcto según si
    hubo compresión o no ('depende del tamaño', decisión confirmada)."""

    def run_process_recording(self, temp_dir: str, compress_enabled: bool):
        extra = [
            "--piero-upload-enabled",
            "--piero-manifest-path",
            str(Path(temp_dir) / "manifest.json"),
            "--piero-pending-queue-path",
            str(Path(temp_dir) / "pending.json"),
            "--piero-upload-log-path",
            str(Path(temp_dir) / "piero.log"),
            "--no-telegram-notify-post-tasks",
            "--no-telegram-notify-errors",
        ]
        if compress_enabled:
            extra += [
                "--compress-processed-enabled",
                "--compress-processed-path",
                str(Path(temp_dir) / "compressed"),
                "--compress-processed-preset-file",
                str(Path(temp_dir) / "preset.json"),
                "--compress-processed-preset-name",
                "Fast 1080p60",
            ]
        cfg = build_test_config(temp_dir, *extra)
        recorder = downloader.TwitchRecorder(cfg)
        recorder.ensure_directories()
        recorded_file = recorder.recorded_root / "20260902_clip.mp4"
        recorded_file.write_bytes(b"raw")

        uploaded: list[Path] = []

        class _FakePopen:
            def __init__(self, cmd, *args, **kwargs):
                Path(cmd[cmd.index("-o") + 1]).write_bytes(b"compressed")

            def wait(self):
                return 0

        with patch.object(
            recorder, "run_ffmpeg_fix", side_effect=lambda i, o: o.write_bytes(b"fixed")
        ), patch.object(
            recorder, "archive_processed_file"
        ), patch.object(
            recorder, "start_post_stream_tasks"
        ), patch.object(
            recorder, "upload_to_piero", side_effect=lambda path, *a, **k: uploaded.append(path)
        ), patch.object(
            downloader.subprocess, "Popen", side_effect=_FakePopen
        ), patch.object(
            downloader.threading, "Thread", _SyncThread
        ):
            recorder._process_recording(
                recorded_file=recorded_file,
                live_info={"game_name": "Juego"},
                stream_title="Titulo",
                game_name="Juego",
                present_date="20260902",
                present_datetime="20260902_12h00m00s",
                stream_started_at=None,
                stream_finished_at=downloader.datetime.now(downloader.timezone.utc),
            )

        return uploaded

    def test_uploads_the_uncompressed_processed_file_when_compression_is_disabled(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            uploaded = self.run_process_recording(temp_dir, compress_enabled=False)

        self.assertEqual(len(uploaded), 1)
        self.assertFalse(uploaded[0].name.endswith("_compressed.mp4"))

    def test_uploads_the_compressed_file_when_compression_succeeds(self) -> None:
        with TemporaryDirectory() as temp_dir:
            uploaded = self.run_process_recording(temp_dir, compress_enabled=True)

        self.assertEqual(len(uploaded), 1)
        self.assertTrue(uploaded[0].name.endswith("_compressed.mp4"))

    def test_registers_and_clears_the_pending_entry_on_successful_upload(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(
                temp_dir,
                "--piero-upload-enabled",
                "--piero-manifest-path",
                str(Path(temp_dir) / "manifest.json"),
                "--piero-pending-queue-path",
                str(Path(temp_dir) / "pending.json"),
                "--piero-upload-log-path",
                str(Path(temp_dir) / "piero.log"),
                "--no-telegram-notify-post-tasks",
                "--no-telegram-notify-errors",
            )
            recorder = downloader.TwitchRecorder(cfg)
            recorder.ensure_directories()
            recorded_file = recorder.recorded_root / "20260902_clip.mp4"
            recorded_file.write_bytes(b"raw")

            with patch.object(
                recorder, "run_ffmpeg_fix", side_effect=lambda i, o: o.write_bytes(b"fixed")
            ), patch.object(recorder, "archive_processed_file"), patch.object(
                recorder, "start_post_stream_tasks"
            ), patch.object(
                downloader.subprocess, "run", side_effect=FakePiero()
            ), patch.object(
                downloader.threading, "Thread", _SyncThread
            ):
                recorder._process_recording(
                    recorded_file=recorded_file,
                    live_info={"game_name": "Juego"},
                    stream_title="Titulo",
                    game_name="Juego",
                    present_date="20260902",
                    present_datetime="20260902_12h00m00s",
                    stream_started_at=None,
                    stream_finished_at=downloader.datetime.now(downloader.timezone.utc),
                )

            self.assertEqual(recorder.piero_pending_queue.all(), {})

    def test_pending_entry_survives_a_failed_upload(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(
                temp_dir,
                "--piero-upload-enabled",
                "--piero-manifest-path",
                str(Path(temp_dir) / "manifest.json"),
                "--piero-pending-queue-path",
                str(Path(temp_dir) / "pending.json"),
                "--piero-upload-log-path",
                str(Path(temp_dir) / "piero.log"),
                "--no-telegram-notify-post-tasks",
                "--no-telegram-notify-errors",
            )
            recorder = downloader.TwitchRecorder(cfg)
            recorder.ensure_directories()
            recorded_file = recorder.recorded_root / "20260902_clip.mp4"
            recorded_file.write_bytes(b"raw")

            with patch.object(
                recorder, "run_ffmpeg_fix", side_effect=lambda i, o: o.write_bytes(b"fixed")
            ), patch.object(recorder, "archive_processed_file"), patch.object(
                recorder, "start_post_stream_tasks"
            ), patch.object(
                downloader.subprocess,
                "run",
                side_effect=downloader.subprocess.CalledProcessError(255, "ssh"),
            ), patch.object(
                downloader.threading, "Thread", _SyncThread
            ), patch.object(downloader.time, "sleep"):
                recorder._process_recording(
                    recorded_file=recorded_file,
                    live_info={"game_name": "Juego"},
                    stream_title="Titulo",
                    game_name="Juego",
                    present_date="20260902",
                    present_datetime="20260902_12h00m00s",
                    stream_started_at=None,
                    stream_finished_at=downloader.datetime.now(downloader.timezone.utc),
                )

            self.assertEqual(len(recorder.piero_pending_queue.all()), 1)


class CleanArtifactNamesTests(unittest.TestCase):
    """TWITCH_CLEAN_ARTIFACT_NAMES (13-sep-2026): un solo nombre limpio,
    calculado una vez, reusado en comprimido/OneDrive/Piero — en vez de que
    cada destino calcule el suyo (y potencialmente pida un número de parte
    distinto para el mismo directo)."""

    def run_process_recording(self, temp_dir: str):
        compress_dir = Path(temp_dir) / "compressed"
        archive_dir = Path(temp_dir) / "onedrive"
        cfg = build_test_config(
            temp_dir,
            "--clean-artifact-names",
            "--piero-upload-enabled",
            "--piero-manifest-path",
            str(Path(temp_dir) / "manifest.json"),
            "--piero-pending-queue-path",
            str(Path(temp_dir) / "pending.json"),
            "--piero-upload-log-path",
            str(Path(temp_dir) / "piero.log"),
            "--compress-processed-enabled",
            "--compress-processed-path",
            str(compress_dir),
            "--compress-processed-preset-file",
            str(Path(temp_dir) / "preset.json"),
            "--compress-processed-preset-name",
            "Fast 1080p60",
            "--archive-processed-enabled",
            "--archive-processed-path",
            str(archive_dir),
            "--no-telegram-notify-post-tasks",
            "--no-telegram-notify-errors",
        )
        recorder = downloader.TwitchRecorder(cfg)
        recorder.ensure_directories()
        recorded_file = recorder.recorded_root / "20260902_clip.mp4"
        recorded_file.write_bytes(b"raw")

        uploaded: list[tuple] = []

        class _FakePopen:
            def __init__(self, cmd, *args, **kwargs):
                Path(cmd[cmd.index("-o") + 1]).write_bytes(b"compressed")

            def wait(self):
                return 0

        # handle_live_stream() reserva el nombre limpio antes de lanzar el
        # thread de background — se simula acá para no depender de él.
        clean_name = recorder.build_piero_display_name("20260902", "Titulo")

        with patch.object(
            recorder, "run_ffmpeg_fix", side_effect=lambda i, o: o.write_bytes(b"fixed")
        ), patch.object(
            recorder,
            "upload_to_piero",
            side_effect=lambda path, *a, **k: uploaded.append((path, k)),
        ), patch.object(
            downloader.subprocess, "Popen", side_effect=_FakePopen
        ), patch.object(
            downloader.threading, "Thread", _SyncThread
        ):
            recorder._process_recording(
                recorded_file=recorded_file,
                live_info={"game_name": "Juego"},
                stream_title="Titulo",
                game_name="Juego",
                present_date="20260902",
                present_datetime="20260902_12h00m00s",
                stream_started_at=None,
                stream_finished_at=downloader.datetime.now(downloader.timezone.utc),
                clean_name=clean_name,
            )

        compressed = list(compress_dir.glob("*.mp4"))
        archived = list(archive_dir.glob("*.mp4"))
        return compressed, archived, uploaded, recorder

    def test_compressed_onedrive_and_piero_share_the_exact_same_name(self) -> None:
        with TemporaryDirectory() as temp_dir:
            compressed, archived, uploaded, _ = self.run_process_recording(temp_dir)

        self.assertEqual(len(compressed), 1)
        self.assertEqual(len(archived), 1)
        self.assertEqual(len(uploaded), 1)

        expected = "20260902_Titulo (1).mp4"
        self.assertEqual(compressed[0].name, expected)
        self.assertEqual(archived[0].name, expected)
        upload_path, upload_kwargs = uploaded[0]
        self.assertEqual(upload_path.name, expected)
        self.assertEqual(upload_kwargs.get("display_name"), expected)

    def test_manifest_is_only_incremented_once_per_stream(self) -> None:
        with TemporaryDirectory() as temp_dir:
            _, _, _, recorder = self.run_process_recording(temp_dir)

            manifest_content = json.loads(
                recorder.cfg.piero_manifest_path.read_text(encoding="utf-8")
            )

        self.assertEqual(manifest_content, {"20260902|Titulo|twitch": 1})

    def test_disabled_by_default_keeps_the_old_internal_names(self) -> None:
        with TemporaryDirectory() as temp_dir:
            compress_dir = Path(temp_dir) / "compressed"
            archive_dir = Path(temp_dir) / "onedrive"
            cfg = build_test_config(
                temp_dir,
                # sin --clean-artifact-names: debe conservar el comportamiento anterior
                "--compress-processed-enabled",
                "--compress-processed-path",
                str(compress_dir),
                "--compress-processed-preset-file",
                str(Path(temp_dir) / "preset.json"),
                "--compress-processed-preset-name",
                "Fast 1080p60",
                "--archive-processed-enabled",
                "--archive-processed-path",
                str(archive_dir),
                "--no-telegram-notify-post-tasks",
                "--no-telegram-notify-errors",
            )
            recorder = downloader.TwitchRecorder(cfg)
            recorder.ensure_directories()
            recorded_file = recorder.recorded_root / "20260902_clip.mp4"
            recorded_file.write_bytes(b"raw")

            class _FakePopen:
                def __init__(self, cmd, *args, **kwargs):
                    Path(cmd[cmd.index("-o") + 1]).write_bytes(b"compressed")

                def wait(self):
                    return 0

            with patch.object(
                recorder, "run_ffmpeg_fix", side_effect=lambda i, o: o.write_bytes(b"fixed")
            ), patch.object(downloader.subprocess, "Popen", side_effect=_FakePopen), patch.object(
                downloader.threading, "Thread", _SyncThread
            ):
                recorder._process_recording(
                    recorded_file=recorded_file,
                    live_info={"game_name": "Juego"},
                    stream_title="Titulo",
                    game_name="Juego",
                    present_date="20260902",
                    present_datetime="20260902_12h00m00s",
                    stream_started_at=None,
                    stream_finished_at=downloader.datetime.now(downloader.timezone.utc),
                )

            compressed = list(compress_dir.glob("*.mp4"))
            archived = list(archive_dir.glob("*.mp4"))

        self.assertEqual(len(compressed), 1)
        self.assertEqual(len(archived), 1)
        # Nombre interno de siempre, no el limpio de Piero:
        self.assertTrue(compressed[0].name.endswith("_compressed.mp4"))
        self.assertNotEqual(archived[0].name, "20260902_Titulo (1).mp4")

    def test_part_number_reflects_recording_order_not_processing_completion_order(
        self,
    ) -> None:
        """Reproduce el incidente real del 13-sep-2026: un segmento chico
        grabado DESPUÉS de uno grande puede terminar de procesarse ANTES
        (su ffmpeg es casi instantáneo). El número de parte debe reflejar
        el orden de grabación (cuándo se llamó a build_piero_display_name,
        que ahora ocurre en handle_live_stream, secuencial) — no el orden en
        que cada _process_recording() en background llega a usarlo."""
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(
                temp_dir,
                "--piero-upload-enabled",
                "--piero-manifest-path",
                str(Path(temp_dir) / "manifest.json"),
                "--piero-pending-queue-path",
                str(Path(temp_dir) / "pending.json"),
                "--piero-upload-log-path",
                str(Path(temp_dir) / "piero.log"),
                "--no-telegram-notify-post-tasks",
                "--no-telegram-notify-errors",
            )
            recorder = downloader.TwitchRecorder(cfg)
            recorder.ensure_directories()

            # 1) Se graba el segmento GRANDE primero -> handle_live_stream
            #    reserva su nombre limpio de inmediato, antes de lanzar su
            #    procesamiento en background.
            clean_name_big = recorder.build_piero_display_name("20260913", "Titulo")

            # 2) Recién después se graba el segmento CHICO (llega en vivo más
            #    tarde) -> reserva su nombre DESPUÉS del grande.
            clean_name_small = recorder.build_piero_display_name("20260913", "Titulo")

            uploaded_names = []

            def fake_upload(artifact_path, present_date, stream_title, **kwargs):
                uploaded_names.append((artifact_path.name, kwargs.get("display_name")))

            recorded_small = recorder.recorded_root / "small.mp4"
            recorded_small.write_bytes(b"raw-small")
            recorded_big = recorder.recorded_root / "big.mp4"
            recorded_big.write_bytes(b"raw-big")

            with patch.object(
                recorder, "run_ffmpeg_fix", side_effect=lambda i, o: o.write_bytes(b"fixed")
            ), patch.object(
                recorder, "archive_processed_file"
            ), patch.object(
                recorder, "start_post_stream_tasks"
            ), patch.object(
                recorder, "upload_to_piero", side_effect=fake_upload
            ), patch.object(
                downloader.threading, "Thread", _SyncThread
            ):
                # 3) El procesamiento en background del CHICO termina PRIMERO
                #    (exactamente lo que pasó anoche), aunque se grabó después.
                recorder._process_recording(
                    recorded_file=recorded_small,
                    live_info={"game_name": "Juego"},
                    stream_title="Titulo",
                    game_name="Juego",
                    present_date="20260913",
                    present_datetime="20260913_23h00m00s",
                    stream_started_at=None,
                    stream_finished_at=downloader.datetime.now(downloader.timezone.utc),
                    clean_name=clean_name_small,
                )
                # 4) El procesamiento del GRANDE termina DESPUÉS, aunque se
                #    grabó primero.
                recorder._process_recording(
                    recorded_file=recorded_big,
                    live_info={"game_name": "Juego"},
                    stream_title="Titulo",
                    game_name="Juego",
                    present_date="20260913",
                    present_datetime="20260913_21h00m00s",
                    stream_started_at=None,
                    stream_finished_at=downloader.datetime.now(downloader.timezone.utc),
                    clean_name=clean_name_big,
                )

        self.assertEqual(clean_name_big, "20260913_Titulo (1).mp4")
        self.assertEqual(clean_name_small, "20260913_Titulo (2).mp4")
        # El orden en que terminaron de procesarse (chico, luego grande) no
        # afecta qué nombre le tocó a cada uno:
        self.assertEqual(uploaded_names[0][1], "20260913_Titulo (2).mp4")  # chico
        self.assertEqual(uploaded_names[1][1], "20260913_Titulo (1).mp4")  # grande


class PartContinuationAndTitleBorrowingTests(unittest.TestCase):
    """16-sep-2026: dos ajustes tras el incidente del corte de streamlink/CDN
    justo al cruzar medianoche (ver docs/vk-multiplatform-recording-plan.md).

    1) Si el mismo título vuelve a aparecer en vivo dentro de la ventana de
       continuación, se numera como parte correlativa del anterior en vez de
       reiniciar el contador por haber cambiado la fecha de calendario.
    2) VK suele reportar un título genérico ("test"); si Twitch está
       grabando en ese mismo momento, sus salidas "limpias" (comprimido /
       OneDrive / Piero) toman el título de Twitch en vez del propio de VK.
    """

    def make_recorder(self, temp_dir: str, *extra_args: str):
        cfg = build_test_config(
            temp_dir,
            "--vk-enabled",
            "--vk-stream-url",
            "https://live.vkvideo.ru/redbreake",
            "--piero-upload-enabled",
            "--piero-manifest-path",
            str(Path(temp_dir) / "manifest.json"),
            "--piero-pending-queue-path",
            str(Path(temp_dir) / "pending.json"),
            "--piero-upload-log-path",
            str(Path(temp_dir) / "piero.log"),
            "--no-telegram-notify-startup",
            "--no-telegram-notify-live",
            "--no-telegram-notify-recording-started",
            "--no-telegram-notify-recording-done",
            *extra_args,
        )
        recorder = downloader.VkRecorder(cfg)
        recorder.ensure_directories()
        return recorder

    def test_cross_midnight_reconnect_continues_the_part_sequence(self) -> None:
        with TemporaryDirectory() as temp_dir:
            recorder = self.make_recorder(temp_dir)
            tz = downloader.ZoneInfo(recorder.cfg.timezone_name)

            # Corte real -> reconexión ~4 minutos después, cruzando medianoche.
            detected_at_values = [
                downloader.datetime(2026, 9, 15, 23, 58, 0, tzinfo=tz),
                downloader.datetime(2026, 9, 16, 0, 2, 0, tzinfo=tz),
            ]
            # La grabación es instantánea en este fake, así que "termina" en
            # el mismo instante (convertido a UTC) en que se detectó en vivo.
            finished_at_values = [dt.astimezone(downloader.timezone.utc) for dt in detected_at_values]
            fake_datetime = MagicMock(wraps=downloader.datetime)
            fake_datetime.now.side_effect = finished_at_values

            def fake_streamlink(output_file):
                output_file.write_bytes(b"data")
                return 0

            captured: list[dict] = []

            def fake_start_processing(**kwargs):
                captured.append(kwargs)

            with patch.object(
                recorder, "run_streamlink_live", side_effect=fake_streamlink
            ), patch.object(
                recorder, "start_recording_processing", side_effect=fake_start_processing
            ), patch.object(
                recorder, "now_local", side_effect=detected_at_values
            ), patch.object(downloader, "datetime", fake_datetime):
                recorder.handle_live_stream({"title": "redbreake test", "game_name": "Otro"})
                recorder.handle_live_stream({"title": "redbreake test", "game_name": "Otro"})

        self.assertEqual(
            [entry["clean_name"] for entry in captured],
            [
                "20260915_redbreake test (1)_vk.mp4",
                "20260915_redbreake test (2)_vk.mp4",
            ],
        )

    def test_same_title_after_the_continuation_window_starts_a_new_sequence(self) -> None:
        with TemporaryDirectory() as temp_dir:
            recorder = self.make_recorder(temp_dir, "--piero-part-continuation-minutes", "10")
            tz = downloader.ZoneInfo(recorder.cfg.timezone_name)

            # Más de una hora entre partes -> fuera de la ventana de continuación.
            detected_at_values = [
                downloader.datetime(2026, 9, 15, 23, 58, 0, tzinfo=tz),
                downloader.datetime(2026, 9, 16, 1, 0, 0, tzinfo=tz),
            ]
            finished_at_values = [dt.astimezone(downloader.timezone.utc) for dt in detected_at_values]
            fake_datetime = MagicMock(wraps=downloader.datetime)
            fake_datetime.now.side_effect = finished_at_values

            def fake_streamlink(output_file):
                output_file.write_bytes(b"data")
                return 0

            captured: list[dict] = []

            def fake_start_processing(**kwargs):
                captured.append(kwargs)

            with patch.object(
                recorder, "run_streamlink_live", side_effect=fake_streamlink
            ), patch.object(
                recorder, "start_recording_processing", side_effect=fake_start_processing
            ), patch.object(
                recorder, "now_local", side_effect=detected_at_values
            ), patch.object(downloader, "datetime", fake_datetime):
                recorder.handle_live_stream({"title": "redbreake test", "game_name": "Otro"})
                recorder.handle_live_stream({"title": "redbreake test", "game_name": "Otro"})

        self.assertEqual(
            [entry["clean_name"] for entry in captured],
            [
                "20260915_redbreake test (1)_vk.mp4",
                "20260916_redbreake test (1)_vk.mp4",
            ],
        )

    def test_vk_borrows_twitch_title_when_twitch_is_currently_live(self) -> None:
        with TemporaryDirectory() as temp_dir:
            recorder = self.make_recorder(temp_dir)
            twitch = downloader.TwitchRecorder(recorder.cfg)
            recorder.twitch_recorder = twitch
            twitch.currently_recording_title = "THE MUSHOKU EXPERIENCE"

            def fake_streamlink(output_file):
                output_file.write_bytes(b"data")
                return 0

            captured: dict = {}

            def fake_start_processing(**kwargs):
                captured.update(kwargs)

            with patch.object(
                recorder, "run_streamlink_live", side_effect=fake_streamlink
            ), patch.object(
                recorder, "start_recording_processing", side_effect=fake_start_processing
            ):
                recorder.handle_live_stream({"title": "redbreake test", "game_name": "Otro"})

        expected_clean_name = downloader.piero_display_name(
            captured["present_date"], "THE MUSHOKU EXPERIENCE", "vk", 1
        )
        self.assertEqual(captured["clean_name"], expected_clean_name)
        # El nombre interno de la grabación/procesado de VK conserva su
        # propio título ("redbreake test"), no el prestado de Twitch:
        self.assertEqual(captured["stream_title"], "redbreake test")

    def test_vk_keeps_its_own_title_when_twitch_is_not_live(self) -> None:
        with TemporaryDirectory() as temp_dir:
            recorder = self.make_recorder(temp_dir)
            twitch = downloader.TwitchRecorder(recorder.cfg)
            recorder.twitch_recorder = twitch
            # Twitch no está grabando en este momento:
            twitch.currently_recording_title = None

            def fake_streamlink(output_file):
                output_file.write_bytes(b"data")
                return 0

            captured: dict = {}

            def fake_start_processing(**kwargs):
                captured.update(kwargs)

            with patch.object(
                recorder, "run_streamlink_live", side_effect=fake_streamlink
            ), patch.object(
                recorder, "start_recording_processing", side_effect=fake_start_processing
            ):
                recorder.handle_live_stream({"title": "redbreake test", "game_name": "Otro"})

        expected_clean_name = downloader.piero_display_name(
            captured["present_date"], "redbreake test", "vk", 1
        )
        self.assertEqual(captured["clean_name"], expected_clean_name)

    @staticmethod
    def _capturing_timer_factory(sink: list):
        class _CapturingTimer:
            def __init__(self, interval, function, args=None, kwargs=None):
                self.interval = interval
                self.function = function
                self.args = args or ()
                self.kwargs = kwargs or {}
                self.daemon = False

            def start(self) -> None:
                sink.append(self)

        return _CapturingTimer

    def run_two_parts(self, temp_dir: str, timers: list, *extra_args: str):
        recorder = self.make_recorder(temp_dir, *extra_args)

        def fake_streamlink(output_file):
            output_file.write_bytes(b"data")
            return 0

        with patch.object(
            recorder, "run_streamlink_live", side_effect=fake_streamlink
        ), patch.object(recorder, "start_recording_processing"), patch.object(
            downloader.threading, "Timer", self._capturing_timer_factory(timers)
        ):
            recorder.handle_live_stream({"title": "redbreake test", "game_name": "Otro"})
            recorder.handle_live_stream({"title": "redbreake test", "game_name": "Otro"})

        return recorder

    def test_single_part_schedules_a_check_that_does_not_notify(self) -> None:
        with TemporaryDirectory() as temp_dir:
            recorder = self.make_recorder(temp_dir)
            timers: list = []

            def fake_streamlink(output_file):
                output_file.write_bytes(b"data")
                return 0

            with patch.object(
                recorder, "run_streamlink_live", side_effect=fake_streamlink
            ), patch.object(
                recorder, "start_recording_processing"
            ), patch.object(
                downloader.threading, "Timer", self._capturing_timer_factory(timers)
            ), patch.object(recorder, "notify_template") as notify_template:
                recorder.handle_live_stream({"title": "redbreake test", "game_name": "Otro"})

                self.assertEqual(len(timers), 1)
                timers[0].function(*timers[0].args, **timers[0].kwargs)

        notify_template.assert_not_called()

    def test_multipart_session_notifies_once_with_all_part_names(self) -> None:
        with TemporaryDirectory() as temp_dir:
            timers: list = []
            recorder = self.run_two_parts(temp_dir, timers)
            date_prefix = recorder._last_recorded_session["date_prefix"]

            with patch.object(recorder, "notify_template") as notify_template:
                # Solo corre el último chequeo agendado (el de la parte 2):
                # es el que representa "no llegó una parte más".
                timers[-1].function(*timers[-1].args, **timers[-1].kwargs)

        notify_template.assert_called_once()
        args, kwargs = notify_template.call_args
        self.assertEqual(args[0], "multipart_detected")
        self.assertEqual(kwargs["parts_count"], 2)
        part_one = downloader.piero_display_name(
            date_prefix, "redbreake test", "vk", 1
        ).removesuffix(".mp4")
        part_two = downloader.piero_display_name(
            date_prefix, "redbreake test", "vk", 2
        ).removesuffix(".mp4")
        self.assertIn(
            f".venv/bin/python3 vk-vod-manual.py fetch '<PEGAR-LINK-DEL-VOD-AQUI>' '{part_one}'",
            kwargs["fetch_command"],
        )
        self.assertTrue(
            kwargs["cleanup_command"].startswith(".venv/bin/python3 vk-vod-manual.py cleanup ")
        )
        self.assertIn(part_one, kwargs["cleanup_command"])
        self.assertIn(part_two, kwargs["cleanup_command"])

    def test_second_session_same_title_lists_its_own_part_numbers(self) -> None:
        """13-dic-2026: tras un hueco mayor a la ventana de continuación, el
        aviso listaba (1)-(4) cuando las partes reales eran (7)-(10)."""
        with TemporaryDirectory() as temp_dir:
            timers: list = []
            recorder = self.run_two_parts(temp_dir, timers)
            recorder._last_recorded_session["ended_at"] -= downloader.timedelta(
                minutes=recorder.cfg.piero_part_continuation_minutes + 5
            )

            with patch.object(
                recorder,
                "run_streamlink_live",
                side_effect=lambda output_file: output_file.write_bytes(b"data") and 0,
            ), patch.object(recorder, "start_recording_processing"), patch.object(
                downloader.threading, "Timer", self._capturing_timer_factory(timers)
            ):
                recorder.handle_live_stream({"title": "redbreake test", "game_name": "Otro"})
                recorder.handle_live_stream({"title": "redbreake test", "game_name": "Otro"})

            with patch.object(recorder, "notify_template") as notify_template:
                timers[-1].function(*timers[-1].args, **timers[-1].kwargs)

        kwargs = notify_template.call_args.kwargs
        self.assertEqual(kwargs["parts_count"], 2)
        for number in (1, 2):
            self.assertNotIn(f"({number})_vk", kwargs["cleanup_command"])
        for number in (3, 4):
            self.assertIn(f"({number})_vk", kwargs["cleanup_command"])
        self.assertIn("(3)_vk", kwargs["fetch_command"])

    def test_stale_check_from_an_earlier_part_does_not_notify_once_superseded(self) -> None:
        with TemporaryDirectory() as temp_dir:
            timers: list = []
            recorder = self.run_two_parts(temp_dir, timers)
            self.assertEqual(len(timers), 2)

            with patch.object(recorder, "notify_template") as notify_template:
                # El chequeo agendado por la parte 1 llega tarde, después de
                # que ya existe la parte 2: no debe avisar (quedó superado).
                timers[0].function(*timers[0].args, **timers[0].kwargs)

        notify_template.assert_not_called()

    def test_multipart_notification_disabled_by_flag(self) -> None:
        with TemporaryDirectory() as temp_dir:
            timers: list = []
            self.run_two_parts(
                temp_dir, timers, "--no-telegram-notify-vk-multipart"
            )

        self.assertEqual(timers, [])

    def test_multipart_notification_requires_piero_upload_enabled(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(
                temp_dir,
                "--vk-enabled",
                "--vk-stream-url",
                "https://live.vkvideo.ru/redbreake",
                "--no-piero-upload-enabled",
                "--no-telegram-notify-startup",
                "--no-telegram-notify-live",
                "--no-telegram-notify-recording-started",
                "--no-telegram-notify-recording-done",
            )
            recorder = downloader.VkRecorder(cfg)
            recorder.ensure_directories()
            timers: list = []

            def fake_streamlink(output_file):
                output_file.write_bytes(b"data")
                return 0

            with patch.object(
                recorder, "run_streamlink_live", side_effect=fake_streamlink
            ), patch.object(
                recorder, "start_recording_processing"
            ), patch.object(
                downloader.threading, "Timer", self._capturing_timer_factory(timers)
            ):
                recorder.handle_live_stream({"title": "redbreake test", "game_name": "Otro"})

        self.assertEqual(timers, [])

    def test_twitch_never_schedules_a_multipart_check(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(
                temp_dir,
                "--piero-upload-enabled",
                "--piero-manifest-path",
                str(Path(temp_dir) / "manifest.json"),
                "--piero-pending-queue-path",
                str(Path(temp_dir) / "pending.json"),
                "--piero-upload-log-path",
                str(Path(temp_dir) / "piero.log"),
                "--no-telegram-notify-startup",
                "--no-telegram-notify-live",
                "--no-telegram-notify-recording-started",
                "--no-telegram-notify-recording-done",
            )
            recorder = downloader.TwitchRecorder(cfg)
            recorder.ensure_directories()
            timers: list = []

            def fake_streamlink(output_file):
                output_file.write_bytes(b"data")
                return 0

            with patch.object(
                recorder, "run_streamlink_live", side_effect=fake_streamlink
            ), patch.object(
                recorder, "start_recording_processing"
            ), patch.object(
                downloader.threading, "Timer", self._capturing_timer_factory(timers)
            ):
                recorder.handle_live_stream({"title": "Titulo", "game_name": "Otro"})

        self.assertEqual(timers, [])


class TelegramAudienceRoutingTests(unittest.TestCase):
    """18-sep-2026: separacion de notificaciones "publicas" (relevantes para
    la audiencia: OneDrive copiado, subida a Piero OK) de las "tecnicas"
    (todo el resto: errores, compresion, chat/VOD, aviso de VK multi-parte).
    Las tecnicas van a un topic de Telegram separado si esta configurado
    (TELEGRAM_TECH_MESSAGE_THREAD_ID); si no, caen en el mismo topic de
    siempre — cambio no disruptivo por default."""

    def build_notifier_cfg(self, temp_dir: str, *extra_args: str):
        return build_test_config(
            temp_dir,
            "--telegram-notifications-enabled",
            "--telegram-bot-token",
            "token123",
            "--telegram-chat-id",
            "chat123",
            "--telegram-message-thread-id",
            "10",
            *extra_args,
        )

    def test_multipart_alert_notifier_ignores_vk_notifications_disabled(self) -> None:
        # 5-oct-2026: VK_NOTIFICATIONS_ENABLED=false en produccion silenciaba
        # tambien el aviso de multi-parte (nadie se entero de varios cortes
        # reales). El aviso ahora usa un notifier aparte, basado en el cfg
        # ORIGINAL (sin el AND con vk_notifications_enabled), para que llegue
        # igual aunque el resto de notificaciones VK siga apagado.
        with TemporaryDirectory() as temp_dir:
            cfg = self.build_notifier_cfg(
                temp_dir,
                "--vk-enabled",
                "--vk-stream-url",
                "https://live.vkvideo.ru/redbreake",
                "--no-vk-notifications-enabled",
            )
            recorder = downloader.VkRecorder(cfg)

        self.assertFalse(recorder.notifier.enabled)
        self.assertTrue(recorder._multipart_alert_notifier.enabled)

    def test_multipart_alert_is_actually_sent_despite_vk_notifications_disabled(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = self.build_notifier_cfg(
                temp_dir,
                "--vk-enabled",
                "--vk-stream-url",
                "https://live.vkvideo.ru/redbreake",
                "--no-vk-notifications-enabled",
                "--piero-upload-enabled",
                "--piero-manifest-path",
                str(Path(temp_dir) / "manifest.json"),
            )
            recorder = downloader.VkRecorder(cfg)
            recorder._last_recorded_session = {
                "title": "Titulo",
                "date_prefix": "20261005",
                "ended_at": downloader.datetime.now(downloader.timezone.utc),
                "part_names": ["20261005_Titulo (1)_vk", "20261005_Titulo (2)_vk"],
            }
            session = recorder._last_recorded_session

            with patch.object(downloader.requests, "post") as post:
                recorder._notify_if_multipart_session_ended(
                    date_prefix=session["date_prefix"],
                    title=session["title"],
                    part_names=session["part_names"],
                    ended_at=session["ended_at"],
                )

        post.assert_called_once()

    def test_public_audience_always_uses_the_main_thread(self) -> None:
        cfg = self.build_notifier_cfg(
            "/tmp", "--telegram-tech-message-thread-id", "20"
        )
        notifier = downloader.TelegramNotifier(cfg)

        with patch.object(downloader.requests, "post") as post:
            notifier.send_sync("hola", audience="public")

        self.assertEqual(post.call_args.kwargs["data"]["message_thread_id"], 10)

    def test_technical_audience_uses_the_tech_thread_when_configured(self) -> None:
        cfg = self.build_notifier_cfg(
            "/tmp", "--telegram-tech-message-thread-id", "20"
        )
        notifier = downloader.TelegramNotifier(cfg)

        with patch.object(downloader.requests, "post") as post:
            notifier.send_sync("hola", audience="technical")

        self.assertEqual(post.call_args.kwargs["data"]["message_thread_id"], 20)

    def test_technical_audience_falls_back_to_the_main_thread_when_unconfigured(
        self,
    ) -> None:
        cfg = self.build_notifier_cfg("/tmp")
        notifier = downloader.TelegramNotifier(cfg)

        with patch.object(downloader.requests, "post") as post:
            notifier.send_sync("hola", audience="technical")

        self.assertEqual(post.call_args.kwargs["data"]["message_thread_id"], 10)

    def test_notify_defaults_to_technical_audience(self) -> None:
        cfg = self.build_notifier_cfg("/tmp", "--telegram-tech-message-thread-id", "20")
        recorder = downloader.TwitchRecorder(cfg)

        with patch.object(recorder, "notifier") as notifier:
            recorder.notify("hola")

        self.assertEqual(notifier.send.call_args.kwargs.get("audience"), "technical")

    def test_archive_copied_is_public_and_gated_by_its_own_flag(self) -> None:
        with TemporaryDirectory() as temp_dir:
            archive_dir = Path(temp_dir) / "onedrive"
            cfg = build_test_config(
                temp_dir,
                "--archive-processed-enabled",
                "--archive-processed-path",
                str(archive_dir),
                "--archive-processed-mode",
                "copy",
                "--no-telegram-notify-post-tasks",
                "--telegram-notify-archive",
            )
            recorder = downloader.TwitchRecorder(cfg)
            recorder.processed_root.mkdir(parents=True, exist_ok=True)
            processed_file = recorder.processed_root / "20260904_clip.mp4"
            processed_file.write_bytes(b"data")

            with patch.object(recorder, "notify_template") as notify_template:
                recorder.archive_processed_file(processed_file, "20260904")

        notify_template.assert_called_once()
        args, kwargs = notify_template.call_args
        self.assertEqual(args[0], "archive_copied")
        self.assertEqual(kwargs.get("audience"), "public")

    def test_archive_copied_is_skipped_when_its_own_flag_is_off(self) -> None:
        with TemporaryDirectory() as temp_dir:
            archive_dir = Path(temp_dir) / "onedrive"
            cfg = build_test_config(
                temp_dir,
                "--archive-processed-enabled",
                "--archive-processed-path",
                str(archive_dir),
                "--archive-processed-mode",
                "copy",
                "--telegram-notify-post-tasks",
                "--no-telegram-notify-archive",
            )
            recorder = downloader.TwitchRecorder(cfg)
            recorder.processed_root.mkdir(parents=True, exist_ok=True)
            processed_file = recorder.processed_root / "20260904_clip.mp4"
            processed_file.write_bytes(b"data")

            with patch.object(recorder, "notify_template") as notify_template:
                recorder.archive_processed_file(processed_file, "20260904")

        notify_template.assert_not_called()

    def test_piero_upload_done_is_public(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(
                temp_dir,
                "--piero-upload-enabled",
                "--piero-manifest-path",
                str(Path(temp_dir) / "manifest.json"),
            )
            recorder = downloader.TwitchRecorder(cfg)
            artifact = Path(temp_dir) / "video.mp4"
            artifact.write_bytes(b"data")

            with patch.object(
                downloader.subprocess, "run", side_effect=FakePiero()
            ), patch.object(
                recorder, "notify_template"
            ) as notify_template:
                recorder._upload_to_piero(
                    artifact, "20260904", "Titulo", downloader.logging.getLogger("test")
                )

        calls = [c for c in notify_template.call_args_list if c.args[0] == "piero_upload_done"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].kwargs.get("audience"), "public")


class SecretRedactionTests(unittest.TestCase):
    SECRETS = ("cliente/secreto+1", "oauth-privado-1", "123456:token-del-bot")

    def setUp(self) -> None:
        patcher = patch.object(downloader, "_known_secrets", set())
        patcher.start()
        self.addCleanup(patcher.stop)

    def build(self, temp_dir: str):
        client_secret, oauth, bot_token = self.SECRETS
        return build_test_config(
            temp_dir,
            "--client-secret", client_secret,
            "--oauth-private", oauth,
            "--telegram-notifications-enabled",
            "--telegram-bot-token", bot_token,
            "--telegram-chat-id", "1",
        )

    def test_formatter_hides_secrets_in_message_and_traceback(self) -> None:
        with TemporaryDirectory() as temp_dir:
            self.build(temp_dir)
        encoded = downloader.quote(self.SECRETS[0], safe="")
        try:
            raise RuntimeError(f"https://x/?s={encoded} {' '.join(self.SECRETS)}")
        except RuntimeError as exc:
            record = downloader.logging.LogRecord(
                "x", 40, "f", 1, "fallo: %s", (exc,), sys.exc_info()
            )
        text = downloader.RedactingFormatter("%(message)s").format(record)
        self.assertIn("Traceback", text)
        for secret in (*self.SECRETS, encoded):
            self.assertNotIn(secret, text)

    def test_telegram_message_never_carries_secrets(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = self.build(temp_dir)
        with patch.object(downloader.requests, "post") as post:
            downloader.TelegramNotifier(cfg).send_sync(f"Detalle: {self.SECRETS[0]}")
        self.assertEqual(post.call_args.kwargs["data"]["text"], "Detalle: ***")

    def test_twitch_secret_travels_in_the_body_not_in_the_url(self) -> None:
        with TemporaryDirectory() as temp_dir:
            recorder = downloader.TwitchRecorder(self.build(temp_dir))
        session = MagicMock()
        session.post.return_value.json.return_value = {"access_token": "abc"}
        self.assertEqual(recorder.get_app_oauth_token_for_session(session), "abc")
        kwargs = session.post.call_args.kwargs
        self.assertNotIn("params", kwargs)
        self.assertEqual(kwargs["data"]["client_secret"], self.SECRETS[0])


class OfflineLogTests(unittest.TestCase):
    def test_logs_first_check_then_only_after_the_interval(self) -> None:
        with TemporaryDirectory() as temp_dir:
            recorder = downloader.TwitchRecorder(build_test_config(temp_dir))
        interval = downloader.OFFLINE_LOG_INTERVAL_SECONDS
        with patch.object(
            downloader.time, "monotonic", side_effect=[10, 15, 10 + interval]
        ), patch.object(downloader.logging, "log") as log:
            for _ in range(3):
                recorder.log_offline("canal")
        info, debug = downloader.logging.INFO, downloader.logging.DEBUG
        self.assertEqual([c.args[0] for c in log.call_args_list], [info, debug, info])

    def test_going_live_resets_the_reminder_on_both_platforms(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(
                temp_dir, "--vk-stream-url", "https://live.vkvideo.ru/redbreake"
            )
            for recorder in (downloader.TwitchRecorder(cfg), downloader.VkRecorder(cfg)):
                with self.subTest(platform=recorder.platform), patch.object(
                    recorder, "get_live_stream_info",
                    side_effect=[None, None, {"title": "x"}, None, KeyboardInterrupt],
                ), patch.object(recorder, "handle_live_stream"), patch.object(
                    downloader.time, "sleep"
                ), patch.object(downloader.logging, "log") as log:
                    with self.assertRaises(KeyboardInterrupt):
                        recorder.loopcheck()
                    info, debug = downloader.logging.INFO, downloader.logging.DEBUG
                    self.assertEqual(
                        [c.args[0] for c in log.call_args_list], [info, debug, info]
                    )


class CrossProcessLockingTests(unittest.TestCase):
    """Concurrencia real entre PROCESOS del sistema operativo (no threads),
    para validar que el fcntl.flock agregado el 13-sep-2026 realmente evita
    perder incrementos cuando dos procesos escriben el mismo manifiesto a la
    vez — el escenario real que motivó el fix (servicio automático + script
    manual corriendo en paralelo)."""

    WORKER_SCRIPT = """
import importlib.util, sys
from pathlib import Path

spec = importlib.util.spec_from_file_location("kala_stream_download", sys.argv[1])
downloader = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = downloader
spec.loader.exec_module(downloader)

manifest = downloader.PieroUploadManifest(Path(sys.argv[2]))
for _ in range(int(sys.argv[3])):
    manifest.next_part_number("clave-compartida")
"""

    def test_next_part_number_survives_concurrent_processes_without_losing_increments(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            script_path = Path(temp_dir) / "worker.py"
            script_path.write_text(self.WORKER_SCRIPT, encoding="utf-8")
            manifest_path = Path(temp_dir) / "manifest.json"

            increments_per_process = 15
            process_count = 4

            processes = [
                subprocess.Popen(
                    [
                        sys.executable,
                        str(script_path),
                        str(MODULE_PATH),
                        str(manifest_path),
                        str(increments_per_process),
                    ]
                )
                for _ in range(process_count)
            ]

            for proc in processes:
                returncode = proc.wait(timeout=30)
                self.assertEqual(returncode, 0)

            manifest = downloader.PieroUploadManifest(manifest_path)
            final_count = json.loads(manifest_path.read_text(encoding="utf-8"))[
                "clave-compartida"
            ]

        self.assertEqual(final_count, increments_per_process * process_count)


class StateFileTests(unittest.TestCase):
    DAMAGED = (b"", b"{", b"[1]", b"\xff\xfe")

    def damaged_copies(self, path: Path) -> list[Path]:
        return list(path.parent.glob(f"{path.name}.damaged-*"))

    def test_damaged_counter_restores_the_backup_and_warns(self) -> None:
        for content in self.DAMAGED:
            with self.subTest(content=content), TemporaryDirectory() as temp_dir:
                path = Path(temp_dir) / "manifest.json"
                on_damaged = MagicMock()
                manifest = downloader.PieroUploadManifest(path, on_damaged=on_damaged)
                for _ in range(3):
                    manifest.next_part_number("k")
                path.write_bytes(content)

                # La copia va una parte atrás: guardaba 2, así que repite el 3.
                self.assertEqual(manifest.next_part_number("k"), 3)
                self.assertEqual(manifest.next_part_number("k"), 4)

                copies = self.damaged_copies(path)
                self.assertEqual([c.read_bytes() for c in copies], [content])
                on_damaged.assert_called_once()
                self.assertEqual(on_damaged.call_args.args[:2], (path, copies[0]))

    def test_damaged_counter_without_a_valid_backup_starts_empty(self) -> None:
        for backup in (None, b"{"):
            with self.subTest(backup=backup), TemporaryDirectory() as temp_dir:
                path = Path(temp_dir) / "manifest.json"
                path.write_bytes(b"{")
                if backup is not None:
                    Path(f"{path}.bak").write_bytes(backup)
                with patch.object(downloader.logging, "error"):
                    self.assertEqual(
                        downloader.PieroUploadManifest(path).next_part_number("k"), 1
                    )
                self.assertEqual(len(self.damaged_copies(path)), 1)

    def test_a_failing_warning_does_not_stop_the_numbering(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "manifest.json"
            path.write_bytes(b"{")
            manifest = downloader.PieroUploadManifest(
                path, on_damaged=MagicMock(side_effect=RuntimeError("sin red"))
            )
            self.assertEqual(manifest.next_part_number("k"), 1)

    def test_register_part_never_lowers_the_counter(self) -> None:
        with TemporaryDirectory() as temp_dir:
            manifest = downloader.PieroUploadManifest(Path(temp_dir) / "manifest.json")
            self.assertEqual(manifest.register_part("k", 4), 4)
            self.assertEqual(manifest.register_part("k", 2), 4)
            self.assertEqual(manifest.next_part_number("k"), 5)

    def test_damaged_queue_is_only_repaired_by_the_downloader(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "pending.json"
            path.write_bytes(b"{")

            with self.assertRaises(downloader.StateFileDamaged):
                downloader.PieroPendingUploadQueue(path).all()
            self.assertEqual(path.read_bytes(), b"{")

            queue = downloader.PieroPendingUploadQueue(path, repair=True)
            self.assertEqual(queue.all(), {})
            self.assertTrue(queue.was_damaged)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {})
            self.assertEqual(len(self.damaged_copies(path)), 1)

    def test_reading_a_missing_file_does_not_create_it(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "pending.json"
            self.assertEqual(downloader.PieroPendingUploadQueue(path).all(), {})
            self.assertFalse(path.exists())

    def test_an_interrupted_write_keeps_the_previous_content(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "manifest.json"
            manifest = downloader.PieroUploadManifest(path)
            manifest.next_part_number("k")
            for step in ("fsync", "replace"):
                with self.subTest(step=step), patch.object(
                    downloader.os, step, side_effect=OSError("disco lleno")
                ), self.assertRaises(OSError):
                    manifest.next_part_number("k")
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"k": 1})
            self.assertEqual(manifest.next_part_number("k"), 2)

    def test_vk_warns_even_with_its_notifications_disabled(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(
                temp_dir,
                "--telegram-notifications-enabled",
                "--telegram-bot-token",
                "token123",
                "--telegram-chat-id",
                "chat123",
                "--vk-enabled",
                "--vk-stream-url",
                "https://live.vkvideo.ru/redbreake",
                "--no-vk-notifications-enabled",
            )
            cfg.piero_pending_queue_path.write_bytes(b"{")
            recorder = downloader.VkRecorder(cfg)
            with patch.object(recorder._multipart_alert_notifier, "send") as send:
                recorder.piero_pending_queue.all()

        send.assert_called_once()
        self.assertIn("pending.json", send.call_args.args[0])
        self.assertNotIn("{", send.call_args.args[0])


class PublishNameReservationTests(unittest.TestCase):
    NAME = "20260930_Titulo (1).mp4"

    def build_recorder(self, temp_dir: str, *extra: str):
        return downloader.TwitchRecorder(
            build_test_config(
                temp_dir,
                "--compress-processed-enabled",
                "--compress-processed-path",
                str(Path(temp_dir) / "Upload"),
                "--archive-processed-enabled",
                "--archive-processed-path",
                str(Path(temp_dir) / "OneDrive"),
                "--archive-group-by-date",
                *extra,
            )
        )

    def test_skips_a_number_taken_in_any_local_place(self) -> None:
        # La carpeta de OneDrive usa la fecha real de la parte, no la de
        # numeración, cuando el directo cruza de mes.
        for place in ("Upload", "OneDrive/2026/10 - OCTUBRE", "cola"):
            with self.subTest(place=place), TemporaryDirectory() as temp_dir:
                recorder = self.build_recorder(temp_dir, "--clean-artifact-names")
                if place == "cola":
                    recorder.piero_pending_queue.add(
                        processed_file="x",
                        present_date="20260930",
                        stream_title="Titulo",
                        platform="twitch",
                        display_name=self.NAME,
                    )
                else:
                    folder = Path(temp_dir) / place
                    folder.mkdir(parents=True)
                    (folder / self.NAME).write_bytes(b"x")
                self.assertEqual(
                    recorder.build_piero_display_name(
                        "20260930", "Titulo", archive_date="20261001"
                    ),
                    "20260930_Titulo (2).mp4",
                )

    def test_ignores_folders_that_use_internal_names(self) -> None:
        with TemporaryDirectory() as temp_dir:
            recorder = self.build_recorder(temp_dir, "--no-clean-artifact-names")
            (Path(temp_dir) / "Upload").mkdir()
            (Path(temp_dir) / "Upload" / self.NAME).write_bytes(b"x")
            self.assertEqual(
                recorder.build_piero_display_name("20260930", "Titulo"), self.NAME
            )

    def test_an_unreadable_folder_does_not_block_the_recording(self) -> None:
        with TemporaryDirectory() as temp_dir:
            recorder = self.build_recorder(temp_dir, "--clean-artifact-names")
            with patch.object(downloader.Path, "exists", side_effect=PermissionError("no")), patch.object(
                recorder.piero_manifest, "next_part_number", return_value=1
            ):
                name = recorder.build_piero_display_name("20260930", "Titulo")
        self.assertEqual(name, self.NAME)

    def test_a_long_title_keeps_the_number_in_every_destination(self) -> None:
        with TemporaryDirectory() as temp_dir:
            recorder = self.build_recorder(temp_dir, "--clean-artifact-names")
            names = [
                recorder.build_piero_display_name("20260930", "T" * 300) for _ in range(2)
            ]
            for folder in recorder._clean_name_folders("20260930"):
                for number, name in enumerate(names, 1):
                    self.assertTrue(name.startswith("20260930_TT"))
                    self.assertTrue(name.endswith(f" ({number}).mp4"))
                    target = folder / name
                    self.assertEqual(recorder.make_safe_unique_file(target), target)
                    self.assertLess(
                        len(str(folder / f"{target.stem}.compressing.mp4")),
                        downloader.MAX_PATH_LEN,
                    )


class PublishConflictTests(unittest.TestCase):
    def upload(self, temp_dir: str, piero: FakePiero):
        cfg = build_test_config(temp_dir, "--piero-upload-enabled")
        recorder = downloader.TwitchRecorder(cfg)
        artifact = Path(temp_dir) / "artifact.mp4"
        artifact.write_bytes(b"data")
        pending_id = recorder.piero_pending_queue.add(
            processed_file=str(artifact),
            present_date="20260902",
            stream_title="Titulo",
            platform="twitch",
        )
        with patch.object(
            downloader.subprocess, "run", side_effect=piero
        ), patch.object(recorder, "notify_template") as notify, patch.object(
            downloader.time, "sleep"
        ) as sleep:
            recorder.run_piero_upload(
                artifact, "20260902", "Titulo", pending_id, "20260902_Titulo (1).mp4"
            )
        return recorder, notify, sleep

    def test_another_video_with_that_name_is_kept_and_reported(self) -> None:
        # Mismo tamaño y otra fecha: también es otro video.
        for existing in ("999 1\n", "4 1\n"):
            with self.subTest(existing=existing), TemporaryDirectory() as temp_dir:
                piero = FakePiero(existing=existing)
                recorder, notify, sleep = self.upload(temp_dir, piero)

                sleep.assert_not_called()
                notify.assert_called_once()
                self.assertEqual(notify.call_args.args[0], "publish_name_conflict")
                self.assertEqual(
                    notify.call_args.kwargs["target_path"],
                    "/archive/drive/2026/09 - SEPTIEMBRE/20260902_Titulo (1).mp4",
                )
                self.assertFalse(any("generate-vod-posters" in c[-1] for c in piero.calls))
                self.assertEqual(recorder.piero_pending_queue.all(), {})

    def test_a_failed_or_unreadable_check_counts_as_a_failed_attempt(self) -> None:
        def ssh_down(cmd):
            if cmd[-1].startswith("stat "):
                raise subprocess.CalledProcessError(255, cmd)

        for piero in (FakePiero(fail=ssh_down), FakePiero(existing="ruido")):
            with self.subTest(piero=piero), TemporaryDirectory() as temp_dir:
                recorder, notify, sleep = self.upload(temp_dir, piero)
                self.assertEqual(sleep.call_count, 2)
                notify.assert_called_once()
                self.assertEqual(notify.call_args.args[0], "piero_upload_error")
                self.assertEqual(len(recorder.piero_pending_queue.all()), 1)

    def test_new_templates_match_the_built_in_text(self) -> None:
        for name in ("publish_name_conflict", "state_file_damaged"):
            path = MODULE_PATH.parent / "telegram_templates" / f"{name}.txt"
            self.assertEqual(
                path.read_text(encoding="utf-8").strip(),
                downloader.DEFAULT_TELEGRAM_TEMPLATES[name],
            )


class PieroPendingUploadQueueTests(unittest.TestCase):
    def test_add_returns_id_and_remove_clears_it(self) -> None:
        with TemporaryDirectory() as temp_dir:
            queue = downloader.PieroPendingUploadQueue(Path(temp_dir) / "pending.json")

            entry_id = queue.add(
                processed_file="/tmp/x.mp4",
                present_date="20260902",
                stream_title="Titulo",
                platform="twitch",
            )
            self.assertEqual(len(queue.all()), 1)

            queue.remove(entry_id)
            self.assertEqual(queue.all(), {})

    def test_multiple_entries_and_persists_across_instances(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "pending.json"
            first = downloader.PieroPendingUploadQueue(path)
            id_a = first.add(
                processed_file="/tmp/a.mp4",
                present_date="20260902",
                stream_title="A",
                platform="twitch",
            )
            first.add(
                processed_file="/tmp/b.mp4",
                present_date="20260902",
                stream_title="B",
                platform="vk",
            )

            second = downloader.PieroPendingUploadQueue(path)
            self.assertEqual(len(second.all()), 2)

            second.remove(id_a)
            self.assertEqual(len(first.all()), 1)


class PieroRecoveryTests(unittest.TestCase):
    def test_recovers_using_compressed_file_when_it_exists(self) -> None:
        with TemporaryDirectory() as temp_dir:
            compress_dir = Path(temp_dir) / "compressed"
            cfg = build_test_config(
                temp_dir,
                "--piero-upload-enabled",
                "--piero-pending-queue-path",
                str(Path(temp_dir) / "pending.json"),
                "--compress-processed-enabled",
                "--compress-processed-path",
                str(compress_dir),
                "--compress-processed-preset-file",
                str(Path(temp_dir) / "preset.json"),
                "--compress-processed-preset-name",
                "Fast 1080p60",
            )
            recorder = downloader.TwitchRecorder(cfg)
            processed_file = Path(temp_dir) / "20260902_clip.mp4"
            processed_file.write_bytes(b"raw")
            compress_dir.mkdir(parents=True, exist_ok=True)
            compressed_file = compress_dir / "20260902_clip_compressed.mp4"
            compressed_file.write_bytes(b"compressed")

            entry_id = recorder.piero_pending_queue.add(
                processed_file=str(processed_file),
                present_date="20260902",
                stream_title="Titulo",
                platform="twitch",
            )

            uploaded = []
            with patch.object(
                recorder, "upload_to_piero", side_effect=lambda *a, **k: uploaded.append((a, k))
            ):
                downloader.recover_pending_piero_uploads({"twitch": recorder})

        self.assertEqual(len(uploaded), 1)
        args, kwargs = uploaded[0]
        self.assertEqual(args[0], compressed_file.resolve())
        self.assertEqual(kwargs.get("pending_id"), entry_id)

    def test_recovers_using_processed_file_when_no_compressed_output_exists(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(
                temp_dir,
                "--piero-upload-enabled",
                "--piero-pending-queue-path",
                str(Path(temp_dir) / "pending.json"),
            )
            recorder = downloader.TwitchRecorder(cfg)
            processed_file = Path(temp_dir) / "20260902_clip.mp4"
            processed_file.write_bytes(b"raw")

            recorder.piero_pending_queue.add(
                processed_file=str(processed_file),
                present_date="20260902",
                stream_title="Titulo",
                platform="twitch",
            )

            uploaded = []
            with patch.object(
                recorder, "upload_to_piero", side_effect=lambda *a, **k: uploaded.append(a[0])
            ):
                downloader.recover_pending_piero_uploads({"twitch": recorder})

        self.assertEqual(uploaded, [processed_file])

    def test_discards_entry_when_neither_file_exists(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(
                temp_dir,
                "--piero-upload-enabled",
                "--piero-pending-queue-path",
                str(Path(temp_dir) / "pending.json"),
            )
            recorder = downloader.TwitchRecorder(cfg)
            missing = Path(temp_dir) / "does-not-exist.mp4"

            recorder.piero_pending_queue.add(
                processed_file=str(missing),
                present_date="20260902",
                stream_title="Titulo",
                platform="twitch",
            )

            with patch.object(recorder, "upload_to_piero") as upload_to_piero:
                downloader.recover_pending_piero_uploads({"twitch": recorder})

            upload_to_piero.assert_not_called()
            self.assertEqual(recorder.piero_pending_queue.all(), {})

    def test_ignores_entries_belonging_to_a_different_platform(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(
                temp_dir,
                "--piero-upload-enabled",
                "--piero-pending-queue-path",
                str(Path(temp_dir) / "pending.json"),
                "--vk-enabled",
                "--vk-stream-url",
                "https://live.vkvideo.ru/redbreake",
            )
            twitch = downloader.TwitchRecorder(cfg)
            vk = downloader.VkRecorder(cfg)

            processed_file = Path(temp_dir) / "vk_20260902_clip.mp4"
            processed_file.write_bytes(b"raw")
            twitch.piero_pending_queue.add(
                processed_file=str(processed_file),
                present_date="20260902",
                stream_title="Titulo",
                platform="vk",
            )

            with patch.object(twitch, "upload_to_piero") as twitch_upload, patch.object(
                vk, "upload_to_piero", side_effect=lambda *a, **k: None
            ) as vk_upload:
                downloader.recover_pending_piero_uploads({"twitch": twitch, "vk": vk})

        twitch_upload.assert_not_called()
        vk_upload.assert_called_once()

    def test_skipped_entirely_when_piero_upload_disabled(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cfg = build_test_config(
                temp_dir,
                "--piero-pending-queue-path",
                str(Path(temp_dir) / "pending.json"),
            )
            recorder = downloader.TwitchRecorder(cfg)
            recorder.piero_pending_queue.add(
                processed_file=str(Path(temp_dir) / "x.mp4"),
                present_date="20260902",
                stream_title="Titulo",
                platform="twitch",
            )

            with patch.object(recorder, "upload_to_piero") as upload_to_piero:
                downloader.recover_pending_piero_uploads({"twitch": recorder})

            upload_to_piero.assert_not_called()
            # No estaba habilitado: la entrada se deja tal cual, no se descarta.
            self.assertEqual(len(recorder.piero_pending_queue.all()), 1)


if __name__ == "__main__":
    unittest.main()
