"""Unit tests for ZZZ_Roskellia_Desktop/@Resources/fairy_backend.py."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_PATH = REPO_ROOT / "ZZZ_Roskellia_Desktop" / "@Resources" / "fairy_backend.py"


def _load_backend():
    spec = importlib.util.spec_from_file_location("fairy_backend", BACKEND_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


backend = _load_backend()


class _FakeModels:
    def __init__(self, reply_text: str | None = None, exc: Exception | None = None):
        self.reply_text = reply_text
        self.exc = exc
        self.calls: list[dict] = []

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        if self.exc is not None:
            raise self.exc
        return SimpleNamespace(text=self.reply_text)


class _FakeClient:
    def __init__(self, reply_text: str | None = None, exc: Exception | None = None):
        self.models = _FakeModels(reply_text=reply_text, exc=exc)


class ParseCommandTagsTests(unittest.TestCase):
    def test_no_tags(self):
        cleaned, cmds = backend.parse_command_tags("绳匠，当前系统运行稳定。")
        self.assertEqual(cleaned, "绳匠，当前系统运行稳定。")
        self.assertEqual(cmds, [])

    def test_single_tag_stripped(self):
        cleaned, cmds = backend.parse_command_tags("已为您开启记事本。[CMD:notepad]")
        self.assertEqual(cleaned, "已为您开启记事本。")
        self.assertEqual(cmds, ["notepad"])

    def test_full_width_brackets_and_colon(self):
        cleaned, cmds = backend.parse_command_tags("正在检测硬件。【CMD：SYSINFO】")
        self.assertEqual(cleaned, "正在检测硬件。")
        self.assertEqual(cmds, ["SYSINFO"])

    def test_dedup_and_max_three_cap(self):
        text = (
            "执行指令 [CMD:notepad] [cmd:NOTEPAD] [CMD:calc] "
            "[CMD:explorer] [CMD:taskmgr]"
        )
        cleaned, cmds = backend.parse_command_tags(text)
        self.assertEqual(cleaned, "执行指令")
        self.assertEqual(cmds, ["notepad", "calc", "explorer"])


class ResolveAndExecuteTests(unittest.TestCase):
    def test_builtin_english_and_chinese_aliases(self):
        name, argv = backend.resolve_safe_app_command("notepad")
        self.assertEqual(name, "notepad")
        self.assertEqual(argv, ["notepad.exe"])

        name_cn, argv_cn = backend.resolve_safe_app_command("记事本")
        self.assertEqual(name_cn, "notepad")
        self.assertEqual(argv_cn, ["notepad.exe"])

        name_wechat, argv_wechat = backend.resolve_safe_app_command("微信")
        self.assertEqual(name_wechat, "wechat")
        self.assertTrue(len(argv_wechat) >= 1)

        name_vscode, _ = backend.resolve_safe_app_command("VS Code")
        self.assertEqual(name_vscode, "vscode")

    def test_custom_app_override(self):
        custom = {"zzz": [r"C:\Games\HoYoPlay\launcher.exe"]}
        name, argv = backend.resolve_safe_app_command("ZZZ", custom_apps=custom)
        self.assertEqual(name, "zzz")
        self.assertEqual(argv, [r"C:\Games\HoYoPlay\launcher.exe"])

    def test_load_custom_apps_filters_unsafe_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "fairy_apps.json"
            cfg.write_text(
                json.dumps(
                    {
                        "apps": {
                            "zzz": [r"C:\Games\HoYoPlay\launcher.exe"],
                            "bad_key;calc": ["calc.exe"],
                            "bad_val": "calc.exe && whoami",
                            "single_ok": "mytool.exe",
                            "empty_list": [],
                        }
                    }
                ),
                encoding="utf-8",
            )
            loaded = backend.load_custom_apps(cfg)
            self.assertEqual(
                loaded,
                {
                    "zzz": [r"C:\Games\HoYoPlay\launcher.exe"],
                    "single_ok": ["mytool.exe"],
                },
            )

    def test_rejects_shell_injection_and_arbitrary_paths(self):
        for bad in (
            "rm -rf /",
            "cmd /c calc",
            "notepad && calc",
            r"C:\evil.exe",
            "notepad; whoami",
            "calc | clip",
            "$(whoami)",
            "unknown_app_xyz",
        ):
            self.assertIsNone(backend.resolve_safe_app_command(bad), f"Should reject {bad!r}")

    def test_execute_command_uses_launcher_and_handles_errors(self):
        launched: list[list[str]] = []
        status = backend.execute_command("notepad", custom_apps={}, launcher=launched.append)
        self.assertEqual(status, "[EXEC] 已启动: notepad")
        self.assertEqual(launched, [["notepad.exe"]])

        def fail_launcher(_argv):
            raise FileNotFoundError("not found")

        warn = backend.execute_command("notepad", custom_apps={}, launcher=fail_launcher)
        self.assertTrue(warn.startswith("[WARN] 启动失败 (notepad):"))

        launched_denied: list[list[str]] = []
        denied = backend.execute_command(
            "notepad && calc",
            custom_apps={},
            launcher=launched_denied.append,
        )
        self.assertTrue(denied.startswith("[DENIED]"))
        self.assertEqual(launched_denied, [])

    def test_collect_hardware_metrics_kinds(self):
        for kind in ("SYSINFO", "CPU", "RAM", "DISK", "GPU", "BATTERY"):
            result = backend.collect_hardware_metrics(kind)
            self.assertTrue(result.startswith("[SYS]"), f"Unexpected {kind} output: {result!r}")
        sysinfo = backend.collect_hardware_metrics("SYSINFO")
        self.assertIn("CPU:", sysinfo)
        self.assertIn("RAM:", sysinfo)
        self.assertIn("DISK:", sysinfo)
        self.assertIn("UP:", sysinfo)


class AskFairyEndToEndTests(unittest.TestCase):
    def test_compute_speak_ticks_clamping(self):
        self.assertEqual(backend.compute_speak_ticks("短"), 180)
        self.assertEqual(backend.compute_speak_ticks("a" * 50), 300)
        self.assertEqual(backend.compute_speak_ticks("a" * 200), 540)

    def test_app_launch_writes_output_and_triggers_timed_speaking_when_tts_disabled(self):
        fake_client = _FakeClient(reply_text="了解，绳匠。正在打开记事本。[CMD:notepad]")
        launched: list[list[str]] = []

        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "fairy_output.txt"
            token_path = Path(tmp) / "speech.token"
            with mock.patch.object(backend, "send_rainmeter_bang", return_value=True) as mock_bang:
                result = backend.ask_fairy(
                    "帮我打开记事本",
                    output_path=out_path,
                    rainmeter_exe=r"C:\Program Files\Rainmeter\Rainmeter.exe",
                    ring_config=backend.DEFAULT_RING_CONFIG,
                    terminal_config=backend.DEFAULT_TERMINAL_CONFIG,
                    client=fake_client,
                    custom_apps={},
                    launcher=launched.append,
                    tts_enabled=False,
                    speech_token_path=token_path,
                )

            self.assertEqual(launched, [["notepad.exe"]])
            self.assertIn("了解，绳匠。正在打开记事本。", result)
            self.assertIn("[EXEC] 已启动: notepad", result)
            self.assertNotIn("[CMD:", result)
            self.assertEqual(out_path.read_text(encoding="utf-8"), result)

            expected_ticks = backend.compute_speak_ticks(result)
            self.assertGreater(expected_ticks, 0)
            exe = r"C:\Program Files\Rainmeter\Rainmeter.exe"
            self.assertEqual(
                mock_bang.call_args_list,
                [
                    mock.call(exe, "!CommandMeasure", "MeasureFairyReply", "Update", backend.DEFAULT_TERMINAL_CONFIG),
                    mock.call(exe, "!SetVariable", "SpeakTicks", str(expected_ticks), backend.DEFAULT_RING_CONFIG),
                    mock.call(exe, "!SetVariable", "IsThinking", "2", backend.DEFAULT_RING_CONFIG),
                    mock.call(exe, "!UpdateMeasure", "MeasureFairyState", backend.DEFAULT_RING_CONFIG),
                ],
            )

    def test_metrics_tag_appends_sys_line_and_triggers_speaking(self):
        fake_client = _FakeClient(reply_text="正在读取终端硬件状态。[CMD:SYSINFO]")
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "fairy_output.txt"
            token_path = Path(tmp) / "speech.token"
            with (
                mock.patch.object(backend, "notify_rainmeter_terminal") as mock_term,
                mock.patch.object(backend, "notify_rainmeter_ring") as mock_ring,
            ):
                result = backend.ask_fairy(
                    "查看系统状态",
                    output_path=out_path,
                    rainmeter_exe="Rainmeter.exe",
                    client=fake_client,
                    custom_apps={},
                    tts_enabled=False,
                    speech_token_path=token_path,
                )

            self.assertIn("正在读取终端硬件状态。", result)
            self.assertIn("[SYS] CPU:", result)
            self.assertNotIn("[CMD:", result)
            self.assertEqual(out_path.read_text(encoding="utf-8"), result)
            mock_term.assert_called_once()
            mock_ring.assert_called_once()
            self.assertEqual(mock_ring.call_args.kwargs["state"], 2)
            self.assertGreater(mock_ring.call_args.kwargs["speak_ticks"], 0)

    def test_missing_api_key_writes_warning_and_resets_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "fairy_output.txt"
            token_path = Path(tmp) / "speech.token"
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch.object(backend, "notify_rainmeter_terminal") as mock_term,
                mock.patch.object(backend, "notify_rainmeter_ring") as mock_ring,
            ):
                result = backend.ask_fairy(
                    "你好",
                    output_path=out_path,
                    rainmeter_exe="Rainmeter.exe",
                    speech_token_path=token_path,
                )

            self.assertTrue(result.startswith("[警告]"))
            self.assertIn("GEMINI_API_KEY", result)
            self.assertEqual(out_path.read_text(encoding="utf-8"), result)
            mock_term.assert_called_once()
            mock_ring.assert_called_once()
            self.assertEqual(mock_ring.call_args.kwargs["state"], 0)
            self.assertEqual(mock_ring.call_args.kwargs["speak_ticks"], 0)

    def test_gemini_exception_writes_warning_and_resets_state(self):
        fake_client = _FakeClient(exc=RuntimeError("network timeout"))
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "fairy_output.txt"
            token_path = Path(tmp) / "speech.token"
            with (
                mock.patch.object(backend, "notify_rainmeter_terminal") as mock_term,
                mock.patch.object(backend, "notify_rainmeter_ring") as mock_ring,
            ):
                result = backend.ask_fairy(
                    "报告状态",
                    output_path=out_path,
                    rainmeter_exe="Rainmeter.exe",
                    client=fake_client,
                    speech_token_path=token_path,
                )

            self.assertTrue(result.startswith("[警告]"))
            self.assertIn("network timeout", result)
            self.assertEqual(out_path.read_text(encoding="utf-8"), result)
            mock_term.assert_called_once()
            mock_ring.assert_called_once()
            self.assertEqual(mock_ring.call_args.kwargs["state"], 0)
            self.assertEqual(mock_ring.call_args.kwargs["speak_ticks"], 0)

    def test_empty_query_skips_gemini_and_resets_state(self):
        fake_client = _FakeClient(reply_text="should not run")
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "fairy_output.txt"
            token_path = Path(tmp) / "speech.token"
            with (
                mock.patch.object(backend, "notify_rainmeter_terminal") as mock_term,
                mock.patch.object(backend, "notify_rainmeter_ring") as mock_ring,
            ):
                result = backend.ask_fairy(
                    "   ",
                    output_path=out_path,
                    rainmeter_exe="Rainmeter.exe",
                    client=fake_client,
                    speech_token_path=token_path,
                )

            self.assertEqual(fake_client.models.calls, [])
            self.assertTrue(result.startswith("[警告]"))
            self.assertEqual(out_path.read_text(encoding="utf-8"), result)
            mock_term.assert_called_once()
            mock_ring.assert_called_once()
            self.assertEqual(mock_ring.call_args.kwargs["state"], 0)
            self.assertEqual(mock_ring.call_args.kwargs["speak_ticks"], 0)

    def test_notify_rainmeter_done_zero_ticks_resets_to_standby(self):
        with mock.patch.object(backend, "send_rainmeter_bang", return_value=True) as mock_bang:
            backend.notify_rainmeter_done(
                r"C:\Program Files\Rainmeter\Rainmeter.exe",
                backend.DEFAULT_RING_CONFIG,
                backend.DEFAULT_TERMINAL_CONFIG,
                speak_ticks=0,
            )
        exe = r"C:\Program Files\Rainmeter\Rainmeter.exe"
        self.assertEqual(
            mock_bang.call_args_list,
            [
                mock.call(exe, "!SetVariable", "SpeakTicks", "0", backend.DEFAULT_RING_CONFIG),
                mock.call(exe, "!SetVariable", "IsThinking", "0", backend.DEFAULT_RING_CONFIG),
                mock.call(exe, "!UpdateMeasure", "MeasureFairyState", backend.DEFAULT_RING_CONFIG),
                mock.call(exe, "!CommandMeasure", "MeasureFairyReply", "Update", backend.DEFAULT_TERMINAL_CONFIG),
            ],
        )

    def test_cli_check_metrics(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = backend.main(["--no-rainmeter", "--check-metrics", "SYSINFO"])
        self.assertEqual(rc, 0)
        self.assertTrue(buf.getvalue().startswith("[SYS]"))


class TTSTests(unittest.TestCase):
    def test_extract_speakable_text_strips_tags_status_and_markdown(self):
        raw = (
            "绳匠，**系统状态**已经确认。`OK` __done__ [CMD:SYSINFO]\n"
            "[SYS] CPU: 10% | RAM: 30%\n"
            "[EXEC] 已启动: notepad\n"
            "[WARN] something\n"
            "[DENIED] nope\n"
            "[警告] error\n"
            "[FAIRY // ONLINE] boot\n"
            "请尽快休息。"
        )
        self.assertEqual(
            backend.extract_speakable_text(raw),
            "绳匠，系统状态已经确认。OK done 请尽快休息。",
        )

    def test_is_tts_enabled_and_resolve_tts_config(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertTrue(backend.is_tts_enabled())
            self.assertFalse(backend.is_tts_enabled(no_tts=True))
            self.assertEqual(
                backend.resolve_tts_config(),
                (backend.DEFAULT_TTS_VOICE, backend.DEFAULT_TTS_RATE, backend.DEFAULT_TTS_PITCH),
            )

        for disabled in ("0", "false", "OFF", "no", "none", "disabled"):
            with mock.patch.dict(os.environ, {"FAIRY_TTS": disabled}, clear=True):
                self.assertFalse(backend.is_tts_enabled(), f"Expected disabled for FAIRY_TTS={disabled!r}")

        with mock.patch.dict(
            os.environ,
            {
                "FAIRY_TTS": "edge",
                "FAIRY_TTS_VOICE": "zh-CN-XiaoyiNeural",
                "FAIRY_TTS_RATE": "+10%",
                "FAIRY_TTS_PITCH": "+4Hz",
            },
            clear=True,
        ):
            self.assertTrue(backend.is_tts_enabled())
            self.assertEqual(
                backend.resolve_tts_config(),
                ("zh-CN-XiaoyiNeural", "+10%", "+4Hz"),
            )
            self.assertEqual(
                backend.resolve_tts_config(voice="en-US-AriaNeural"),
                ("en-US-AriaNeural", "+10%", "+4Hz"),
            )

    def test_ask_fairy_tts_syncs_speaking_and_standby_and_cleans_temp_mp3(self):
        fake_client = _FakeClient(reply_text="已启动记事本，绳匠。[CMD:notepad]")
        synth_calls: list[dict] = []
        played_paths: list[Path] = []

        def fake_synth(text, out_mp3, *, voice, rate, pitch):
            synth_calls.append(
                {"text": text, "out": Path(out_mp3), "voice": voice, "rate": rate, "pitch": pitch}
            )
            Path(out_mp3).write_bytes(b"ID3fake")
            return True

        def fake_player(audio_path, *, is_superseded=None):
            self.assertTrue(Path(audio_path).is_file())
            self.assertFalse(is_superseded())
            played_paths.append(Path(audio_path))
            return True

        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "fairy_output.txt"
            token_path = Path(tmp) / "speech.token"
            exe = r"C:\Program Files\Rainmeter\Rainmeter.exe"
            with mock.patch.object(backend, "send_rainmeter_bang", return_value=True) as mock_bang:
                backend.ask_fairy(
                    "打开记事本",
                    output_path=out_path,
                    rainmeter_exe=exe,
                    ring_config=backend.DEFAULT_RING_CONFIG,
                    terminal_config=backend.DEFAULT_TERMINAL_CONFIG,
                    client=fake_client,
                    custom_apps={},
                    launcher=lambda _argv: None,
                    tts_enabled=True,
                    speech_token_path=token_path,
                    tts_synthesizer=fake_synth,
                    audio_player=fake_player,
                )

            self.assertEqual(len(synth_calls), 1)
            self.assertEqual(synth_calls[0]["text"], "已启动记事本，绳匠。")
            self.assertNotIn("[EXEC]", synth_calls[0]["text"])
            self.assertEqual(len(played_paths), 1)
            self.assertFalse(played_paths[0].exists(), "Temp MP3 must be deleted after playback")

            self.assertEqual(
                mock_bang.call_args_list,
                [
                    mock.call(exe, "!CommandMeasure", "MeasureFairyReply", "Update", backend.DEFAULT_TERMINAL_CONFIG),
                    mock.call(exe, "!SetVariable", "SpeakTicks", str(backend.SPEAK_SAFETY_TICKS), backend.DEFAULT_RING_CONFIG),
                    mock.call(exe, "!SetVariable", "IsThinking", "2", backend.DEFAULT_RING_CONFIG),
                    mock.call(exe, "!UpdateMeasure", "MeasureFairyState", backend.DEFAULT_RING_CONFIG),
                    mock.call(exe, "!SetVariable", "SpeakTicks", "0", backend.DEFAULT_RING_CONFIG),
                    mock.call(exe, "!SetVariable", "IsThinking", "0", backend.DEFAULT_RING_CONFIG),
                    mock.call(exe, "!UpdateMeasure", "MeasureFairyState", backend.DEFAULT_RING_CONFIG),
                ],
            )

    def test_ask_fairy_tts_failure_falls_back_to_timed_visual_speaking(self):
        fake_client = _FakeClient(reply_text="离线测试回复。")
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "fairy_output.txt"
            token_path = Path(tmp) / "speech.token"
            exe = r"C:\Program Files\Rainmeter\Rainmeter.exe"
            with mock.patch.object(backend, "send_rainmeter_bang", return_value=True) as mock_bang:
                result = backend.ask_fairy(
                    "你好",
                    output_path=out_path,
                    rainmeter_exe=exe,
                    ring_config=backend.DEFAULT_RING_CONFIG,
                    terminal_config=backend.DEFAULT_TERMINAL_CONFIG,
                    client=fake_client,
                    tts_enabled=True,
                    speech_token_path=token_path,
                    tts_synthesizer=lambda *_a, **_kw: False,
                )

            expected_ticks = backend.compute_speak_ticks(result)
            self.assertEqual(
                mock_bang.call_args_list,
                [
                    mock.call(exe, "!CommandMeasure", "MeasureFairyReply", "Update", backend.DEFAULT_TERMINAL_CONFIG),
                    mock.call(exe, "!SetVariable", "SpeakTicks", str(expected_ticks), backend.DEFAULT_RING_CONFIG),
                    mock.call(exe, "!SetVariable", "IsThinking", "2", backend.DEFAULT_RING_CONFIG),
                    mock.call(exe, "!UpdateMeasure", "MeasureFairyState", backend.DEFAULT_RING_CONFIG),
                ],
            )

    def test_ask_fairy_superseded_mid_playback_skips_standby_reset(self):
        fake_client = _FakeClient(reply_text="第一条回复。")
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "fairy_output.txt"
            token_path = Path(tmp) / "speech.token"
            exe = r"C:\Program Files\Rainmeter\Rainmeter.exe"

            def fake_synth(_text, out_mp3, **_kw):
                Path(out_mp3).write_bytes(b"ID3fake")
                return True

            def fake_player(_audio_path, *, is_superseded=None):
                token_path.write_text("newer-request-token", encoding="utf-8")
                self.assertTrue(is_superseded())
                return True

            with mock.patch.object(backend, "send_rainmeter_bang", return_value=True) as mock_bang:
                backend.ask_fairy(
                    "你好",
                    output_path=out_path,
                    rainmeter_exe=exe,
                    ring_config=backend.DEFAULT_RING_CONFIG,
                    terminal_config=backend.DEFAULT_TERMINAL_CONFIG,
                    client=fake_client,
                    tts_enabled=True,
                    speech_token_path=token_path,
                    tts_synthesizer=fake_synth,
                    audio_player=fake_player,
                )

            self.assertEqual(
                mock_bang.call_args_list,
                [
                    mock.call(exe, "!CommandMeasure", "MeasureFairyReply", "Update", backend.DEFAULT_TERMINAL_CONFIG),
                    mock.call(exe, "!SetVariable", "SpeakTicks", str(backend.SPEAK_SAFETY_TICKS), backend.DEFAULT_RING_CONFIG),
                    mock.call(exe, "!SetVariable", "IsThinking", "2", backend.DEFAULT_RING_CONFIG),
                    mock.call(exe, "!UpdateMeasure", "MeasureFairyState", backend.DEFAULT_RING_CONFIG),
                ],
            )

    def test_cli_speak_success_and_error(self):
        with mock.patch.object(backend, "speak_text", return_value=True) as mock_speak:
            rc = backend.main(["--no-rainmeter", "--speak", "测试语音"])
        self.assertEqual(rc, 0)
        mock_speak.assert_called_once()

        err_buf = io.StringIO()
        with (
            mock.patch.object(backend, "speak_text", return_value=False),
            contextlib.redirect_stderr(err_buf),
        ):
            rc_err = backend.main(["--no-rainmeter", "--speak", "测试语音"])
        self.assertEqual(rc_err, 1)
        self.assertIn("edge-tts", err_buf.getvalue())


class _FakeModelListClient:
    def __init__(self, entries):
        self.models = SimpleNamespace(list=lambda: entries)


class ModelConfigurationTests(unittest.TestCase):
    def test_default_model_is_gemini_35_flash_lite(self):
        self.assertEqual(backend.DEFAULT_MODEL, "gemini-3.5-flash-lite")

    def test_resolve_model_name_precedence_and_prefix_stripping(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(backend.resolve_model_name(), "gemini-3.5-flash-lite")
            self.assertEqual(
                backend.resolve_model_name("models/gemini-3.5-flash"),
                "gemini-3.5-flash",
            )

        with mock.patch.dict(os.environ, {"FAIRY_MODEL": "models/gemini-env-model"}, clear=True):
            self.assertEqual(backend.resolve_model_name(), "gemini-env-model")
            self.assertEqual(
                backend.resolve_model_name("models/gemini-explicit"),
                "gemini-explicit",
            )

    def test_ask_fairy_passes_resolved_model_to_client(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "fairy_output.txt"
            token_path = Path(tmp) / "speech.token"
            env_client = _FakeClient(reply_text="收到。")
            with mock.patch.dict(os.environ, {"FAIRY_MODEL": "models/gemini-from-env"}, clear=True):
                backend.ask_fairy(
                    "测试",
                    output_path=out_path,
                    notify_rainmeter=False,
                    client=env_client,
                    tts_enabled=False,
                    speech_token_path=token_path,
                )
            self.assertEqual(env_client.models.calls[0]["model"], "gemini-from-env")

            explicit_client = _FakeClient(reply_text="收到。")
            with mock.patch.dict(os.environ, {"FAIRY_MODEL": "models/gemini-from-env"}, clear=True):
                backend.ask_fairy(
                    "测试",
                    output_path=out_path,
                    notify_rainmeter=False,
                    client=explicit_client,
                    model="models/gemini-explicit",
                    tts_enabled=False,
                    speech_token_path=token_path,
                )
            self.assertEqual(explicit_client.models.calls[0]["model"], "gemini-explicit")

    def test_list_available_models_filters_and_deduplicates(self):
        entries = [
            SimpleNamespace(name="models/gemini-3.5-flash-lite", supported_actions=["generateContent", "countTokens"]),
            SimpleNamespace(name="models/gemini-3.5-flash-lite", supported_actions=["generateContent"]),
            SimpleNamespace(name="models/text-embedding-004", supported_actions=["embedContent"]),
            SimpleNamespace(name="models/gemini-3.5-flash", supported_actions=None),
            SimpleNamespace(name="", supported_actions=["generateContent"]),
        ]
        client = _FakeModelListClient(entries)
        self.assertEqual(
            backend.list_available_models(client=client),
            ["gemini-3.5-flash", "gemini-3.5-flash-lite"],
        )

    def test_cli_list_models_success_and_error(self):
        out_buf = io.StringIO()
        with (
            mock.patch.object(backend, "list_available_models", return_value=["gemini-3.5-flash", "gemini-3.5-flash-lite"]),
            contextlib.redirect_stdout(out_buf),
        ):
            rc = backend.main(["--list-models"])
        self.assertEqual(rc, 0)
        self.assertEqual(out_buf.getvalue().splitlines(), ["gemini-3.5-flash", "gemini-3.5-flash-lite"])

        err_buf = io.StringIO()
        with (
            mock.patch.object(backend, "list_available_models", side_effect=RuntimeError("no key")),
            contextlib.redirect_stderr(err_buf),
        ):
            rc_err = backend.main(["--list-models"])
        self.assertEqual(rc_err, 1)
        self.assertIn("no key", err_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
