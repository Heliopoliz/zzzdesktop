"""Unit tests for ZZZ_Desktop/@Resources/fairy_backend.py."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_PATH = REPO_ROOT / "ZZZ_Desktop" / "@Resources" / "fairy_backend.py"


def _load_backend():
    spec = importlib.util.spec_from_file_location("fairy_backend", BACKEND_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


backend = _load_backend()
_MEM_PATCHER: mock._patch | None = None


def setUpModule() -> None:
    global _MEM_PATCHER
    mem_mod = backend._import_memory_module()
    _MEM_PATCHER = mock.patch.object(mem_mod, "is_memory_enabled", return_value=False)
    _MEM_PATCHER.start()


def tearDownModule() -> None:
    if _MEM_PATCHER is not None:
        _MEM_PATCHER.stop()


class _FakeModels:
    def __init__(
        self,
        reply_text: str | None = None,
        exc: Exception | None = None,
        outcomes: dict[str, str | Exception | None] | None = None,
    ):
        self.reply_text = reply_text
        self.exc = exc
        self.outcomes = outcomes or {}
        self.calls: list[dict] = []

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        model = kwargs.get("model")
        if model in self.outcomes:
            outcome = self.outcomes[model]
            if isinstance(outcome, Exception):
                raise outcome
            return SimpleNamespace(text=outcome)
        if self.exc is not None:
            raise self.exc
        return SimpleNamespace(text=self.reply_text)


class _FakeClient:
    def __init__(
        self,
        reply_text: str | None = None,
        exc: Exception | None = None,
        outcomes: dict[str, str | Exception | None] | None = None,
    ):
        self.models = _FakeModels(reply_text=reply_text, exc=exc, outcomes=outcomes)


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

    def test_resolve_tts_lead_silence_ms(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(backend.resolve_tts_lead_silence_ms(), backend.DEFAULT_TTS_LEAD_SILENCE_MS)
            self.assertEqual(backend.resolve_tts_lead_silence_ms(0), 0)
            self.assertEqual(backend.resolve_tts_lead_silence_ms(5000), 1500)
        with mock.patch.dict(os.environ, {"FAIRY_TTS_LEAD_SILENCE_MS": "420"}, clear=True):
            self.assertEqual(backend.resolve_tts_lead_silence_ms(), 420)
        with mock.patch.dict(os.environ, {"FAIRY_TTS_LEAD_SILENCE_MS": "bad"}, clear=True):
            self.assertEqual(backend.resolve_tts_lead_silence_ms(), backend.DEFAULT_TTS_LEAD_SILENCE_MS)

    def test_prepend_mp3_silence_mpeg2_id3_and_invalid(self):
        # edge-tts format: MPEG-2 Layer III, 24 kHz, 48 kbps, mono, no CRC -> 144 bytes/frame (24 ms)
        hdr = bytes((0xFF, 0xF3, 0x64, 0xC0))
        frame1 = hdr + (b"\xAA" * 140)
        frame2 = hdr + (b"\xBB" * 140)
        raw_mp3 = frame1 + frame2

        padded = backend.prepend_mp3_silence(raw_mp3, lead_ms=350)
        # 15 silent frames * 24 ms = 360 ms >= 350 ms
        expected_prefix = (hdr + (b"\x00" * 140)) * 15
        self.assertEqual(len(padded), len(expected_prefix) + len(raw_mp3))
        self.assertTrue(padded.startswith(expected_prefix))
        self.assertTrue(padded.endswith(raw_mp3))

        # With ID3v2 header (10 bytes header + 6 bytes payload)
        id3 = b"ID3\x03\x00\x00\x00\x00\x00\x06" + b"TAG123"
        padded_id3 = backend.prepend_mp3_silence(id3 + raw_mp3, lead_ms=48)
        self.assertTrue(padded_id3.startswith(id3))
        self.assertEqual(padded_id3, id3 + (hdr + (b"\x00" * 140)) * 2 + raw_mp3)

        # Disabled or invalid payloads pass through untouched
        self.assertEqual(backend.prepend_mp3_silence(raw_mp3, lead_ms=0), raw_mp3)
        garbage = b"not an mp3 stream at all"
        self.assertEqual(backend.prepend_mp3_silence(garbage, lead_ms=350), garbage)


class _FakeModelListClient:
    def __init__(self, entries):
        self.models = SimpleNamespace(list=lambda: entries)


class ModelConfigurationTests(unittest.TestCase):
    def test_default_model_is_gemini_4_hydrogen(self):
        self.assertEqual(backend.DEFAULT_MODEL, "gemini-4-hydrogen")
        self.assertEqual(backend.DEFAULT_THINKING_LEVEL, "low")
        self.assertEqual(
            backend.DEFAULT_FALLBACK_MODELS,
            ("gemini-4-hydrogen", "gemini-3.5-flash-lite"),
        )

    def test_resolve_model_name_precedence_and_prefix_stripping(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(backend.resolve_model_name(), "gemini-4-hydrogen")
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

    def test_resolve_model_chain(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(
                backend.resolve_model_chain(),
                ["gemini-4-hydrogen", "gemini-3.5-flash-lite"],
            )
            self.assertEqual(
                backend.resolve_model_chain("models/gemini-explicit"),
                ["gemini-explicit"],
            )
            self.assertEqual(
                backend.resolve_model_chain(
                    "models/gemini-helium",
                    fallback_models=("models/gemini-4-hydrogen", "gemini-helium", "gemini-3.5-flash-lite"),
                ),
                ["gemini-helium", "gemini-4-hydrogen", "gemini-3.5-flash-lite"],
            )

        with mock.patch.dict(os.environ, {"FAIRY_MODEL": "gemini-helium"}, clear=True):
            self.assertEqual(
                backend.resolve_model_chain(),
                ["gemini-helium", "gemini-4-hydrogen", "gemini-3.5-flash-lite"],
            )

        with mock.patch.dict(
            os.environ,
            {"FAIRY_MODEL": "gemini-helium", "FAIRY_FALLBACK_MODELS": "none"},
            clear=True,
        ):
            self.assertEqual(backend.resolve_model_chain(), ["gemini-helium"])

        with mock.patch.dict(
            os.environ,
            {"FAIRY_FALLBACK_MODELS": "models/gemini-3.8-flash, gemini-4-hydrogen, gemini-3.5-flash-lite"},
            clear=True,
        ):
            self.assertEqual(
                backend.resolve_model_chain(),
                ["gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.5-flash-lite"],
            )

    def test_resolve_and_effective_thinking_level(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(backend.resolve_thinking_level(), "low")
            self.assertIsNone(backend.resolve_thinking_level("default"))
            self.assertIsNone(backend.resolve_thinking_level("none"))
            self.assertEqual(backend.resolve_thinking_level("MEDIUM"), "medium")
            self.assertEqual(backend.resolve_thinking_level("invalid"), "low")

        with mock.patch.dict(os.environ, {"FAIRY_THINKING_LEVEL": "xhigh"}, clear=True):
            self.assertEqual(backend.resolve_thinking_level(), "xhigh")

        self.assertEqual(backend._effective_thinking_level("gemini-4-hydrogen", "minimal"), "low")
        self.assertEqual(backend._effective_thinking_level("gemini-4-hydrogen", "xhigh"), "xhigh")
        self.assertEqual(backend._effective_thinking_level("gemini-helium", "minimal"), "minimal")
        self.assertEqual(backend._effective_thinking_level("gemini-helium", "xhigh"), "xhigh")
        self.assertEqual(backend._effective_thinking_level("gemini-3.5-flash-lite", "minimal"), "minimal")
        self.assertEqual(backend._effective_thinking_level("gemini-3.5-flash-lite", "xhigh"), "high")
        self.assertIsNone(backend._effective_thinking_level("gemini-2.5-flash-lite", "low"))
        self.assertIsNone(backend._effective_thinking_level("gemini-4-hydrogen", None))

    def test_build_generate_config_dict_and_sdk_paths(self):
        cfg_h = backend._build_generate_config("sys", 0.7, model="gemini-4-hydrogen", thinking_level="low")
        self.assertNotIn("temperature", cfg_h)
        self.assertEqual(cfg_h["thinking_config"], {"thinking_level": "low"})

        cfg_h_min = backend._build_generate_config("sys", 0.7, model="gemini-4-hydrogen", thinking_level="minimal")
        self.assertNotIn("temperature", cfg_h_min)
        self.assertEqual(cfg_h_min["thinking_config"], {"thinking_level": "low"})

        cfg_he = backend._build_generate_config("sys", 0.7, model="gemini-helium", thinking_level="minimal")
        self.assertNotIn("temperature", cfg_he)
        self.assertEqual(cfg_he["thinking_config"], {"thinking_level": "minimal"})

        cfg_fl = backend._build_generate_config("sys", 0.7, model="gemini-3.5-flash-lite", thinking_level="xhigh")
        self.assertEqual(cfg_fl["temperature"], 0.7)
        self.assertEqual(cfg_fl["thinking_config"], {"thinking_level": "high"})

        cfg_25 = backend._build_generate_config("sys", 0.7, model="gemini-2.5-flash-lite", thinking_level="low")
        self.assertEqual(cfg_25["temperature"], 0.7)
        self.assertNotIn("thinking_config", cfg_25)

        cfg_def = backend._build_generate_config("sys", 0.7, model="gemini-4-hydrogen", thinking_level=None)
        self.assertNotIn("temperature", cfg_def)
        self.assertNotIn("thinking_config", cfg_def)

        class _FakeThinkingLevel:
            LOW = "ENUM_LOW"
            MINIMAL = "ENUM_MINIMAL"

        class _FakeThinkingConfig:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        class _FakeGenerateContentConfig:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        fake_types = SimpleNamespace(
            ThinkingLevel=_FakeThinkingLevel,
            ThinkingConfig=_FakeThinkingConfig,
            GenerateContentConfig=_FakeGenerateContentConfig,
        )
        fake_genai = SimpleNamespace(types=fake_types)
        fake_google = SimpleNamespace(genai=fake_genai)
        with mock.patch.dict(
            sys.modules,
            {"google": fake_google, "google.genai": fake_genai, "google.genai.types": fake_types},
        ):
            sdk_cfg = backend._build_generate_config("sys", 0.7, model="gemini-4-hydrogen", thinking_level="low")
            self.assertNotIn("temperature", sdk_cfg.kwargs)
            self.assertEqual(sdk_cfg.kwargs["thinking_config"].kwargs, {"thinking_level": "ENUM_LOW"})

            sdk_cfg_fl = backend._build_generate_config("sys", 0.7, model="gemini-3.5-flash-lite", thinking_level="minimal")
            self.assertEqual(sdk_cfg_fl.kwargs["temperature"], 0.7)
            self.assertEqual(sdk_cfg_fl.kwargs["thinking_config"].kwargs, {"thinking_level": "ENUM_MINIMAL"})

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

    def test_ask_fairy_fallback_on_503_and_429(self):
        for err in (
            RuntimeError("503 UNAVAILABLE. This model is currently experiencing high demand."),
            RuntimeError("429 RESOURCE_EXHAUSTED. Quota exceeded."),
        ):
            fake_client = _FakeClient(
                outcomes={
                    "gemini-4-hydrogen": err,
                    "gemini-3.5-flash-lite": "已切换备用链路，绳匠。",
                }
            )
            with tempfile.TemporaryDirectory() as tmp:
                out_path = Path(tmp) / "fairy_output.txt"
                token_path = Path(tmp) / "speech.token"
                with mock.patch.dict(os.environ, {}, clear=True):
                    result = backend.ask_fairy(
                        "汇报状态",
                        output_path=out_path,
                        notify_rainmeter=False,
                        client=fake_client,
                        tts_enabled=False,
                        speech_token_path=token_path,
                    )

            self.assertEqual(result, "已切换备用链路，绳匠。")
            self.assertEqual(
                [call["model"] for call in fake_client.models.calls],
                ["gemini-4-hydrogen", "gemini-3.5-flash-lite"],
            )
            self.assertNotIn("temperature", fake_client.models.calls[0]["config"])
            self.assertEqual(fake_client.models.calls[0]["config"]["thinking_config"], {"thinking_level": "low"})
            self.assertEqual(fake_client.models.calls[1]["config"]["temperature"], 0.7)
            self.assertEqual(fake_client.models.calls[1]["config"]["thinking_config"], {"thinking_level": "low"})

    def test_ask_fairy_no_fallback_on_non_retryable_error(self):
        for err in (
            RuntimeError("403 PERMISSION_DENIED. API key restricted."),
            RuntimeError("network timeout"),
        ):
            fake_client = _FakeClient(
                outcomes={
                    "gemini-4-hydrogen": err,
                    "gemini-3.5-flash-lite": "should not be called",
                }
            )
            with tempfile.TemporaryDirectory() as tmp:
                out_path = Path(tmp) / "fairy_output.txt"
                token_path = Path(tmp) / "speech.token"
                with mock.patch.dict(os.environ, {}, clear=True):
                    result = backend.ask_fairy(
                        "测试",
                        output_path=out_path,
                        notify_rainmeter=False,
                        client=fake_client,
                        tts_enabled=False,
                        speech_token_path=token_path,
                    )

            self.assertTrue(result.startswith("[警告]"))
            self.assertEqual([call["model"] for call in fake_client.models.calls], ["gemini-4-hydrogen"])

    def test_ask_fairy_all_models_503_resets_ring_to_standby(self):
        fake_client = _FakeClient(
            outcomes={
                "gemini-4-hydrogen": RuntimeError("503 UNAVAILABLE"),
                "gemini-3.5-flash-lite": RuntimeError("503 UNAVAILABLE"),
            }
        )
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
                    client=fake_client,
                    tts_enabled=False,
                    speech_token_path=token_path,
                )

            self.assertTrue(result.startswith("[警告]"))
            self.assertEqual(
                [call["model"] for call in fake_client.models.calls],
                ["gemini-4-hydrogen", "gemini-3.5-flash-lite"],
            )
            mock_term.assert_called_once()
            mock_ring.assert_called_once()
            self.assertEqual(mock_ring.call_args.kwargs["state"], 0)
            self.assertEqual(mock_ring.call_args.kwargs["speak_ticks"], 0)

    def test_cli_passes_fallback_models_and_thinking_level(self):
        with mock.patch.object(backend, "ask_fairy", return_value="OK") as mock_ask:
            rc = backend.main(
                [
                    "--no-rainmeter",
                    "--model",
                    "gemini-helium",
                    "--fallback-models",
                    "gemini-4-hydrogen,gemini-3.5-flash-lite",
                    "--thinking-level",
                    "minimal",
                    "你好",
                ]
            )
        self.assertEqual(rc, 0)
        self.assertEqual(mock_ask.call_args.kwargs["model"], "gemini-helium")
        self.assertEqual(
            mock_ask.call_args.kwargs["fallback_models"],
            ["gemini-4-hydrogen", "gemini-3.5-flash-lite"],
        )
        self.assertEqual(mock_ask.call_args.kwargs["thinking_level"], "minimal")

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


class DiagnosticsAndFailoverTests(unittest.TestCase):
    def test_configure_stdio_utf8_reconfigures_and_tolerates_missing_method(self):
        stdout_calls: list[dict] = []
        stderr_calls: list[dict] = []

        class _Reconfigurable:
            def __init__(self, sink: list[dict]):
                self._sink = sink

            def reconfigure(self, **kwargs):
                self._sink.append(kwargs)

        with (
            mock.patch.object(sys, "stdout", _Reconfigurable(stdout_calls)),
            mock.patch.object(sys, "stderr", _Reconfigurable(stderr_calls)),
        ):
            backend._configure_stdio_utf8()

        self.assertEqual(stdout_calls, [{"encoding": "utf-8", "errors": "replace"}])
        self.assertEqual(stderr_calls, [{"encoding": "utf-8", "errors": "replace"}])

        with (
            mock.patch.object(sys, "stdout", object()),
            mock.patch.object(sys, "stderr", None),
        ):
            backend._configure_stdio_utf8()

    def test_get_genai_client_sets_fast_fail_http_options_and_env_timeout(self):
        captured: list[dict] = []

        class _FakeHttpRetryOptions:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        class _FakeHttpOptions:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        class _FakeGenaiClient:
            def __init__(self, **kwargs):
                captured.append(kwargs)

        fake_types = SimpleNamespace(
            HttpRetryOptions=_FakeHttpRetryOptions,
            HttpOptions=_FakeHttpOptions,
        )
        fake_genai = SimpleNamespace(Client=_FakeGenaiClient, types=fake_types)
        fake_google = SimpleNamespace(genai=fake_genai)

        with (
            mock.patch.dict(os.environ, {"FAIRY_HTTP_TIMEOUT_MS": "12345"}, clear=True),
            mock.patch.dict(
                sys.modules,
                {"google": fake_google, "google.genai": fake_genai, "google.genai.types": fake_types},
            ),
        ):
            backend._get_genai_client("test-key", fast_fail=True)

        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]["api_key"], "test-key")
        http_opts = captured[0]["http_options"]
        self.assertEqual(http_opts.kwargs["timeout"], 12345)
        self.assertEqual(http_opts.kwargs["retry_options"].kwargs, {"attempts": 1})

        with (
            mock.patch.dict(os.environ, {"FAIRY_HTTP_TIMEOUT_MS": "500"}, clear=True),
            mock.patch.dict(
                sys.modules,
                {"google": fake_google, "google.genai": fake_genai, "google.genai.types": fake_types},
            ),
        ):
            backend._get_genai_client("test-key-2", fast_fail=True)

        self.assertEqual(captured[1]["http_options"].kwargs["timeout"], backend.DEFAULT_HTTP_TIMEOUT_MS)

    def test_is_retryable_model_error_handles_timeouts(self):
        self.assertTrue(backend._is_retryable_model_error(TimeoutError("read timed out")))
        self.assertTrue(backend._is_retryable_model_error(RuntimeError("DEADLINE_EXCEEDED")))
        self.assertFalse(backend._is_retryable_model_error(RuntimeError("network timeout")))

    def test_ask_fairy_verbose_logs_fallback_timing_and_tokens(self):
        class _UsageModels:
            def __init__(self):
                self.calls: list[dict] = []

            def generate_content(self, **kwargs):
                self.calls.append(kwargs)
                if kwargs["model"] == "gemini-4-hydrogen":
                    raise RuntimeError("503 UNAVAILABLE")
                return SimpleNamespace(
                    text="链路已切换，绳匠。",
                    usage_metadata=SimpleNamespace(thoughts_token_count=42, candidates_token_count=12),
                )

        usage_client = SimpleNamespace(models=_UsageModels())
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "fairy_output.txt"
            token_path = Path(tmp) / "speech.token"
            err_buf = io.StringIO()
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                contextlib.redirect_stderr(err_buf),
            ):
                backend.ask_fairy(
                    "你好",
                    output_path=out_path,
                    notify_rainmeter=False,
                    client=usage_client,
                    tts_enabled=False,
                    speech_token_path=token_path,
                    verbose=True,
                )

            stderr_text = err_buf.getvalue()
            self.assertIn("[fairy] chain=", stderr_text)
            self.assertIn("[fairy] fallback model=gemini-4-hydrogen", stderr_text)
            self.assertIn("503 UNAVAILABLE", stderr_text)
            self.assertIn("[fairy] ok model=gemini-3.5-flash-lite", stderr_text)
            self.assertIn("thoughts_tokens=42", stderr_text)
            self.assertIn("output_tokens=12", stderr_text)

            quiet_err = io.StringIO()
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                contextlib.redirect_stderr(quiet_err),
            ):
                backend.ask_fairy(
                    "你好",
                    output_path=out_path,
                    notify_rainmeter=False,
                    client=usage_client,
                    tts_enabled=False,
                    speech_token_path=token_path,
                    verbose=False,
                )
            self.assertEqual(quiet_err.getvalue(), "")

    def test_cli_verbose_flag_forwards_to_ask_fairy(self):
        for flag in ("-v", "--verbose"):
            with mock.patch.object(backend, "ask_fairy", return_value="OK") as mock_ask:
                rc = backend.main(["--no-rainmeter", flag, "你好"])
            self.assertEqual(rc, 0)
            self.assertTrue(mock_ask.call_args.kwargs["verbose"])


class AudioInputTests(unittest.TestCase):
    def test_build_audio_contents_dict_fallback_and_sdk_part(self):
        payload = b"RIFFfakewav"
        contents = backend._build_audio_contents(payload, mime_type="audio/wav")
        self.assertEqual(len(contents), 2)
        self.assertEqual(contents[0], {"mime_type": "audio/wav", "data": payload})
        self.assertEqual(contents[1], backend.DEFAULT_AUDIO_PROMPT)

        custom = backend._build_audio_contents(payload, prompt="custom prompt", mime_type="audio/mpeg")
        self.assertEqual(custom, [{"mime_type": "audio/mpeg", "data": payload}, "custom prompt"])

        class _FakePart:
            @classmethod
            def from_bytes(cls, *, data, mime_type):
                return ("SDK_PART", data, mime_type)

        fake_types = SimpleNamespace(Part=_FakePart)
        fake_genai = SimpleNamespace(types=fake_types)
        fake_google = SimpleNamespace(genai=fake_genai)
        with mock.patch.dict(
            sys.modules,
            {"google": fake_google, "google.genai": fake_genai, "google.genai.types": fake_types},
        ):
            sdk_contents = backend._build_audio_contents(payload, mime_type="audio/wav")
        self.assertEqual(sdk_contents[0], ("SDK_PART", payload, "audio/wav"))
        self.assertEqual(sdk_contents[1], backend.DEFAULT_AUDIO_PROMPT)

    def test_ask_fairy_audio_valid_wav_runs_cmd_tts_and_syncs_rainmeter(self):
        fake_client = _FakeClient(reply_text="了解，绳匠。已启动记事本。[CMD:notepad]")
        launched: list[list[str]] = []
        synth_calls: list[str] = []

        def fake_synth(text, out_mp3, **_kw):
            synth_calls.append(text)
            Path(out_mp3).write_bytes(b"ID3fake")
            return True

        def fake_player(audio_path, *, is_superseded=None):
            self.assertTrue(Path(audio_path).is_file())
            self.assertFalse(is_superseded())
            return True

        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "fairy_output.txt"
            token_path = Path(tmp) / "speech.token"
            exe = r"C:\Program Files\Rainmeter\Rainmeter.exe"
            with mock.patch.object(backend, "send_rainmeter_bang", return_value=True) as mock_bang:
                result = backend.ask_fairy_audio(
                    b"RIFF\x00\x00\x00\x00WAVE",
                    output_path=out_path,
                    rainmeter_exe=exe,
                    ring_config=backend.DEFAULT_RING_CONFIG,
                    terminal_config=backend.DEFAULT_TERMINAL_CONFIG,
                    client=fake_client,
                    custom_apps={},
                    launcher=launched.append,
                    tts_enabled=True,
                    speech_token_path=token_path,
                    tts_synthesizer=fake_synth,
                    audio_player=fake_player,
                )

            self.assertEqual(launched, [["notepad.exe"]])
            self.assertIn("了解，绳匠。已启动记事本。", result)
            self.assertIn("[EXEC] 已启动: notepad", result)
            self.assertNotIn("[CMD:", result)
            self.assertEqual(synth_calls, ["了解，绳匠。已启动记事本。"])
            self.assertEqual(out_path.read_text(encoding="utf-8"), result)

            sent_contents = fake_client.models.calls[0]["contents"]
            self.assertIsInstance(sent_contents, list)
            self.assertEqual(sent_contents[0]["mime_type"], "audio/wav")
            self.assertEqual(sent_contents[0]["data"], b"RIFF\x00\x00\x00\x00WAVE")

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

    def test_ask_fairy_audio_empty_bytes_writes_warning_and_resets_standby(self):
        fake_client = _FakeClient(reply_text="should not be called")
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "fairy_output.txt"
            token_path = Path(tmp) / "speech.token"
            with (
                mock.patch.object(backend, "notify_rainmeter_terminal") as mock_term,
                mock.patch.object(backend, "notify_rainmeter_ring") as mock_ring,
            ):
                result = backend.ask_fairy_audio(
                    b"",
                    output_path=out_path,
                    rainmeter_exe="Rainmeter.exe",
                    client=fake_client,
                    speech_token_path=token_path,
                )

            self.assertEqual(fake_client.models.calls, [])
            self.assertEqual(result, "[警告] 未采集到有效语音，请重试。")
            self.assertEqual(out_path.read_text(encoding="utf-8"), result)
            mock_term.assert_called_once()
            mock_ring.assert_called_once()
            self.assertEqual(mock_ring.call_args.kwargs["state"], 0)
            self.assertEqual(mock_ring.call_args.kwargs["speak_ticks"], 0)

    def test_ask_fairy_audio_fallback_on_503(self):
        fake_client = _FakeClient(
            outcomes={
                "gemini-4-hydrogen": RuntimeError("503 UNAVAILABLE"),
                "gemini-3.5-flash-lite": "语音指令已确认，绳匠。",
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "fairy_output.txt"
            token_path = Path(tmp) / "speech.token"
            with mock.patch.dict(os.environ, {}, clear=True):
                result = backend.ask_fairy_audio(
                    b"RIFFdata",
                    output_path=out_path,
                    notify_rainmeter=False,
                    client=fake_client,
                    tts_enabled=False,
                    speech_token_path=token_path,
                )

        self.assertEqual(result, "语音指令已确认，绳匠。")
        self.assertEqual(
            [call["model"] for call in fake_client.models.calls],
            ["gemini-4-hydrogen", "gemini-3.5-flash-lite"],
        )

    def test_notify_rainmeter_voice_state_sends_wake_active_bangs(self):
        exe = r"C:\Program Files\Rainmeter\Rainmeter.exe"
        with mock.patch.object(backend, "send_rainmeter_bang", return_value=True) as mock_bang:
            backend.notify_rainmeter_voice_state(exe, backend.DEFAULT_TERMINAL_CONFIG, wake_active=True)
            backend.notify_rainmeter_voice_state(exe, backend.DEFAULT_TERMINAL_CONFIG, wake_active=False)

        self.assertEqual(
            mock_bang.call_args_list,
            [
                mock.call(exe, "!SetVariable", "WakeActive", "1", backend.DEFAULT_TERMINAL_CONFIG),
                mock.call(exe, "!UpdateMeasure", "MeasureWakeState", backend.DEFAULT_TERMINAL_CONFIG),
                mock.call(exe, "!SetVariable", "WakeActive", "0", backend.DEFAULT_TERMINAL_CONFIG),
                mock.call(exe, "!UpdateMeasure", "MeasureWakeState", backend.DEFAULT_TERMINAL_CONFIG),
            ],
        )

    def test_cli_audio_file_success_mime_inference_and_missing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav_path = Path(tmp) / "cmd.wav"
            mp3_path = Path(tmp) / "cmd.mp3"
            wav_path.write_bytes(b"RIFFwav")
            mp3_path.write_bytes(b"ID3mp3")

            out_buf = io.StringIO()
            with (
                mock.patch.object(backend, "ask_fairy_audio", return_value="语音已收到。") as mock_audio,
                contextlib.redirect_stdout(out_buf),
            ):
                rc = backend.main(["--no-rainmeter", "--audio-file", str(wav_path)])
            self.assertEqual(rc, 0)
            self.assertEqual(out_buf.getvalue().strip(), "语音已收到。")
            self.assertEqual(mock_audio.call_args.args[0], b"RIFFwav")
            self.assertEqual(mock_audio.call_args.kwargs["mime_type"], "audio/wav")

            with mock.patch.object(backend, "ask_fairy_audio", return_value="MP3收到。") as mock_mp3:
                rc_mp3 = backend.main(["--no-rainmeter", "--audio-file", str(mp3_path)])
            self.assertEqual(rc_mp3, 0)
            self.assertEqual(mock_mp3.call_args.kwargs["mime_type"], "audio/mpeg")

            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                rc_missing = backend.main(["--no-rainmeter", "--audio-file", str(Path(tmp) / "missing.wav")])
            self.assertEqual(rc_missing, 1)
            self.assertIn("无法读取音频文件", err_buf.getvalue())


class UpdateCommandTests(unittest.TestCase):
    def test_extract_speakable_text_skips_update_lines(self):
        raw = (
            "收到，正在为您升级。\n"
            "[UPDATE] 已从 v0.2.0 更新至 v0.3.0（git）。\n"
            "升级完成后界面会自动刷新。"
        )
        self.assertEqual(
            backend.extract_speakable_text(raw),
            "收到，正在为您升级。 升级完成后界面会自动刷新。",
        )

    def test_notify_rainmeter_update_state_and_refresh(self):
        exe = r"C:\Program Files\Rainmeter\Rainmeter.exe"
        with mock.patch.object(backend, "send_rainmeter_bang", return_value=True) as mock_bang:
            backend.notify_rainmeter_update_state(
                exe, backend.DEFAULT_TERMINAL_CONFIG, available=True, latest_version="v0.3.0"
            )
            backend.notify_rainmeter_update_state(
                exe, backend.DEFAULT_TERMINAL_CONFIG, available=False, latest_version="v0.3.0"
            )
            backend.notify_rainmeter_refresh(exe, backend.DEFAULT_RING_CONFIG, backend.DEFAULT_TERMINAL_CONFIG)

        self.assertEqual(
            mock_bang.call_args_list,
            [
                mock.call(exe, "!SetVariable", "UpdateVersion", "v0.3.0", backend.DEFAULT_TERMINAL_CONFIG),
                mock.call(exe, "!SetVariable", "UpdateAvailable", "1", backend.DEFAULT_TERMINAL_CONFIG),
                mock.call(exe, "!UpdateMeasure", "MeasureUpdateState", backend.DEFAULT_TERMINAL_CONFIG),
                mock.call(exe, "!SetVariable", "UpdateVersion", "", backend.DEFAULT_TERMINAL_CONFIG),
                mock.call(exe, "!SetVariable", "UpdateAvailable", "0", backend.DEFAULT_TERMINAL_CONFIG),
                mock.call(exe, "!UpdateMeasure", "MeasureUpdateState", backend.DEFAULT_TERMINAL_CONFIG),
                mock.call(exe, "!Refresh", backend.DEFAULT_RING_CONFIG),
                mock.call(exe, "!Refresh", backend.DEFAULT_TERMINAL_CONFIG),
            ],
        )

    def test_execute_command_routes_update_aliases(self):
        seen: list[str] = []

        def fake_handler(action: str) -> str:
            seen.append(action)
            return f"[UPDATE] handled:{action}"

        for alias, expected in (
            ("CHECK_UPDATE", "CHECK_UPDATE"),
            ("检查更新", "CHECK_UPDATE"),
            ("UPDATE", "UPDATE"),
            ("更新", "UPDATE"),
            ("升级", "UPDATE"),
        ):
            out = backend.execute_command(alias, custom_apps={}, update_handler=fake_handler)
            self.assertEqual(out, f"[UPDATE] handled:{expected}")

        self.assertEqual(seen, ["CHECK_UPDATE", "CHECK_UPDATE", "UPDATE", "UPDATE", "UPDATE"])

    def test_ask_fairy_update_speaks_before_refreshing_skins(self):
        fake_client = _FakeClient(reply_text="明白，正在为您更新至最新版本。[CMD:UPDATE]")
        events: list[str] = []

        fake_updater = SimpleNamespace(
            perform_update=lambda **_kw: SimpleNamespace(
                ok=True,
                updated=True,
                message="[UPDATE] 已从 v0.2.0 更新至 v0.3.0（git）。",
            ),
            check_for_update=lambda **_kw: None,
            format_check_reply=lambda _r: "",
            format_version=lambda v: v,
        )

        def fake_synth(text, out_mp3, **_kw):
            events.append(f"synth:{text}")
            Path(out_mp3).write_bytes(b"ID3fake")
            return True

        def fake_player(_audio_path, *, is_superseded=None):
            events.append("play")
            return True

        def fake_refresh(_exe, _ring, _term):
            events.append("refresh")

        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "fairy_output.txt"
            token_path = Path(tmp) / "speech.token"
            with (
                mock.patch.dict(sys.modules, {"fairy_updater": fake_updater}),
                mock.patch.object(backend, "notify_rainmeter_terminal"),
                mock.patch.object(backend, "notify_rainmeter_ring"),
                mock.patch.object(backend, "notify_rainmeter_refresh", side_effect=fake_refresh),
            ):
                result = backend.ask_fairy(
                    "帮我更新",
                    output_path=out_path,
                    rainmeter_exe="Rainmeter.exe",
                    client=fake_client,
                    tts_enabled=True,
                    speech_token_path=token_path,
                    tts_synthesizer=fake_synth,
                    audio_player=fake_player,
                )

            self.assertIn("明白，正在为您更新至最新版本。", result)
            self.assertIn("[UPDATE] 已从 v0.2.0 更新至 v0.3.0（git）。", result)
            self.assertEqual(out_path.read_text(encoding="utf-8"), result)
            self.assertEqual(events, ["synth:明白，正在为您更新至最新版本。", "play", "refresh"])

    def test_ask_fairy_audio_update_triggers_refresh_after_tts(self):
        fake_client = _FakeClient(reply_text="收到语音指令，开始升级。[CMD:UPDATE]")
        events: list[str] = []

        fake_updater = SimpleNamespace(
            perform_update=lambda **_kw: SimpleNamespace(
                ok=True,
                updated=True,
                message="[UPDATE] 已从 v0.2.0 更新至 v0.3.0（zip）。",
            ),
            check_for_update=lambda **_kw: None,
            format_check_reply=lambda _r: "",
            format_version=lambda v: v,
        )

        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "fairy_output.txt"
            token_path = Path(tmp) / "speech.token"
            with (
                mock.patch.dict(sys.modules, {"fairy_updater": fake_updater}),
                mock.patch.object(backend, "notify_rainmeter_terminal"),
                mock.patch.object(backend, "notify_rainmeter_ring"),
                mock.patch.object(backend, "notify_rainmeter_refresh", side_effect=lambda *_a: events.append("refresh")),
            ):
                result = backend.ask_fairy_audio(
                    b"RIFFwav",
                    output_path=out_path,
                    rainmeter_exe="Rainmeter.exe",
                    client=fake_client,
                    tts_enabled=True,
                    speech_token_path=token_path,
                    tts_synthesizer=lambda text, out_mp3, **_kw: (events.append(f"synth:{text}"), Path(out_mp3).write_bytes(b"ID3"), True)[2],
                    audio_player=lambda _p, **_kw: (events.append("play"), True)[1],
                )

            self.assertIn("[UPDATE] 已从 v0.2.0 更新至 v0.3.0（zip）。", result)
            self.assertEqual(events, ["synth:收到语音指令，开始升级。", "play", "refresh"])


class NetworkWeatherAndTtsRetryTests(unittest.TestCase):
    def test_persona_does_not_force_unprompted_hardware_or_sleep_roasts(self):
        self.assertNotIn("顺便吐槽主人的作息或硬件负载", backend.FAIRY_PERSONA)
        self.assertIn("[CMD:WEATHER]", backend.FAIRY_PERSONA)

    def test_is_web_search_enabled(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(backend.is_web_search_enabled())
        with mock.patch.dict(os.environ, {"FAIRY_WEB_SEARCH": "off"}, clear=True):
            self.assertFalse(backend.is_web_search_enabled())
            self.assertTrue(backend.is_web_search_enabled(explicit=True))
        with mock.patch.dict(os.environ, {"FAIRY_WEB_SEARCH": "on"}, clear=True):
            self.assertTrue(backend.is_web_search_enabled())
            self.assertFalse(backend.is_web_search_enabled(explicit=False))

    def test_is_grounding_unsupported_error(self):
        self.assertTrue(backend._is_grounding_unsupported_error(RuntimeError("400 INVALID_ARGUMENT: google_search tool not supported")))
        self.assertTrue(backend._is_grounding_unsupported_error(RuntimeError("403 PERMISSION_DENIED: grounding disabled")))
        self.assertFalse(backend._is_grounding_unsupported_error(RuntimeError("503 UNAVAILABLE")))
        self.assertTrue(backend._is_quota_429_error(RuntimeError("429 RESOURCE_EXHAUSTED: You exceeded your current quota")))
        self.assertFalse(backend._is_quota_429_error(RuntimeError("503 UNAVAILABLE")))

    def test_parse_weather_command(self):
        self.assertEqual(backend._parse_weather_command("WEATHER"), (True, None))
        self.assertEqual(backend._parse_weather_command("天气"), (True, None))
        self.assertEqual(backend._parse_weather_command("实时天气:上海"), (True, "上海"))
        self.assertEqual(backend._parse_weather_command("weather：New York"), (True, "New York"))
        self.assertEqual(backend._parse_weather_command("SYSINFO"), (False, None))

    def test_collect_weather_info_mocked_invalid_and_error(self):
        sample_payload = {
            "nearest_area": [{"areaName": [{"value": "Shanghai"}]}],
            "current_condition": [
                {
                    "lang_zh-cn": [{"value": "多云"}],
                    "temp_C": "18",
                    "FeelsLikeC": "17",
                    "humidity": "60",
                    "windspeedKmph": "12",
                }
            ],
        }
        requested_urls: list[str] = []

        class _FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return json.dumps(sample_payload).encode("utf-8")

        class _FakeOpener:
            def open(self, req, timeout=6.0):
                requested_urls.append(req.full_url)
                return _FakeResp()

        with mock.patch.dict(os.environ, {}, clear=True):
            out = backend.collect_weather_info(opener=_FakeOpener())
        self.assertEqual(requested_urls[0], "https://wttr.in/?format=j1&lang=zh-cn")
        self.assertEqual(out, "[WEATHER] Shanghai：多云，18°C，体感 17°C，湿度 60%，风速 12km/h")

        # City with spaces is URL-encoded and preferred over nearest_area.
        out_city = backend.collect_weather_info("San Francisco", opener=_FakeOpener())
        self.assertEqual(requested_urls[1], "https://wttr.in/San%20Francisco?format=j1&lang=zh-cn")
        self.assertTrue(out_city.startswith("[WEATHER] San Francisco："))

        # Reject shell metacharacters and path separators.
        self.assertTrue(backend.collect_weather_info("Tokyo;ls", opener=_FakeOpener()).startswith("[WARN]"))
        self.assertTrue(backend.collect_weather_info("a/b", opener=_FakeOpener()).startswith("[WARN]"))

        class _BrokenOpener:
            def open(self, _req, timeout=6.0):
                raise RuntimeError("offline")

        err_out = backend.collect_weather_info("Beijing", opener=_BrokenOpener())
        self.assertIn("[WARN] 获取实时天气失败：offline", err_out)

    def test_execute_command_routes_weather_aliases(self):
        seen: list[str | None] = []

        def fake_weather(city: str | None) -> str:
            seen.append(city)
            return f"[WEATHER] {city or 'auto'}：晴，20°C"

        out1 = backend.execute_command("WEATHER", custom_apps={}, weather_handler=fake_weather)
        out2 = backend.execute_command("天气:上海", custom_apps={}, weather_handler=fake_weather)
        self.assertEqual(out1, "[WEATHER] auto：晴，20°C")
        self.assertEqual(out2, "[WEATHER] 上海：晴，20°C")
        self.assertEqual(seen, [None, "上海"])

    def test_build_generate_config_with_web_search_dict_and_sdk(self):
        cfg_dict = backend._build_generate_config(
            "sys", 0.7, model="gemini-4-hydrogen", thinking_level="low", use_web_search=True
        )
        self.assertEqual(cfg_dict["tools"], [{"google_search": {}}])

        class _FakeGoogleSearch:
            pass

        class _FakeTool:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        class _FakeGenerateContentConfig:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        fake_types = SimpleNamespace(
            GoogleSearch=_FakeGoogleSearch,
            Tool=_FakeTool,
            GenerateContentConfig=_FakeGenerateContentConfig,
        )
        fake_genai = SimpleNamespace(types=fake_types)
        fake_google = SimpleNamespace(genai=fake_genai)
        with mock.patch.dict(
            sys.modules,
            {"google": fake_google, "google.genai": fake_genai, "google.genai.types": fake_types},
        ):
            sdk_cfg = backend._build_generate_config(
                "sys", 0.7, model="gemini-4-hydrogen", thinking_level=None, use_web_search=True
            )
        self.assertEqual(len(sdk_cfg.kwargs["tools"]), 1)
        self.assertIsInstance(sdk_cfg.kwargs["tools"][0].kwargs["google_search"], _FakeGoogleSearch)

    def test_execute_fairy_contents_retries_same_model_without_grounding_on_400_and_429(self):
        for err_msg in (
            "400 INVALID_ARGUMENT: google_search tool not supported on this tier",
            "429 RESOURCE_EXHAUSTED: You exceeded your current quota, please check your plan and billing details.",
        ):
            class _GroundingFallbackModels:
                def __init__(self, msg=err_msg):
                    self.calls: list[dict] = []
                    self._msg = msg

                def generate_content(self, **kwargs):
                    self.calls.append(kwargs)
                    cfg = kwargs["config"]
                    if isinstance(cfg, dict) and cfg.get("tools"):
                        raise RuntimeError(self._msg)
                    return SimpleNamespace(text="今天多云。[CMD:WEATHER]")

            fake_models = _GroundingFallbackModels()
            fake_client = SimpleNamespace(models=fake_models)
            with tempfile.TemporaryDirectory() as tmp:
                out_path = Path(tmp) / "fairy_output.txt"
                token_path = Path(tmp) / "speech.token"
                with (
                    mock.patch.dict(os.environ, {"FAIRY_WEB_SEARCH": "on"}, clear=True),
                    mock.patch.object(backend, "collect_weather_info", return_value="[WEATHER] 上海：多云，18°C"),
                ):
                    result = backend.ask_fairy(
                        "今天的天气怎么样",
                        output_path=out_path,
                        notify_rainmeter=False,
                        client=fake_client,
                        tts_enabled=False,
                        speech_token_path=token_path,
                    )

            self.assertEqual(len(fake_models.calls), 2)
            self.assertEqual(fake_models.calls[0]["model"], "gemini-4-hydrogen")
            self.assertEqual(fake_models.calls[1]["model"], "gemini-4-hydrogen")
            self.assertIn("tools", fake_models.calls[0]["config"])
            self.assertNotIn("tools", fake_models.calls[1]["config"])
            self.assertIn("[WEATHER] 上海：多云，18°C", result)
            # [WEATHER] lines stay speakable so Fairy reads live weather aloud.
            self.assertIn("上海：多云", backend.extract_speakable_text(result))

    def test_synthesize_edge_tts_retries_after_tiny_mp3_and_error(self):
        attempts = {"count": 0}

        class _FakeCommunicate:
            def __init__(self, **_kwargs):
                pass

            async def save(self, path: str):
                attempts["count"] += 1
                if attempts["count"] == 1:
                    Path(path).write_bytes(b"tiny")
                elif attempts["count"] == 2:
                    raise RuntimeError("transient websocket drop")
                else:
                    Path(path).write_bytes(b"\x00" * 512)

        fake_edge_tts = SimpleNamespace(Communicate=_FakeCommunicate)
        with tempfile.TemporaryDirectory() as tmp:
            out_mp3 = Path(tmp) / "reply.mp3"
            with (
                mock.patch.dict(sys.modules, {"edge_tts": fake_edge_tts}),
                mock.patch.object(backend.time, "sleep"),
            ):
                ok = backend.synthesize_edge_tts(
                    "你好",
                    out_mp3,
                    lead_silence_ms=0,
                    retries=3,
                )
            self.assertTrue(ok)
            self.assertEqual(attempts["count"], 3)
            self.assertEqual(out_mp3.stat().st_size, 512)

    def test_copy_reply_to_clipboard_and_cli(self):
        copied: list[str] = []
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "fairy_output.txt"
            ok_missing, msg_missing = backend.copy_reply_to_clipboard(out_path, clipboard_fn=lambda s: (copied.append(s), True)[1])
            self.assertFalse(ok_missing)
            self.assertTrue(msg_missing.startswith("[警告]"))

            out_path.write_text("   \n", encoding="utf-8")
            ok_empty, _ = backend.copy_reply_to_clipboard(out_path, clipboard_fn=lambda s: (copied.append(s), True)[1])
            self.assertFalse(ok_empty)

            sample = '你好，"绳匠"！\n[WEATHER] 上海：多云，18°C'
            out_path.write_text(sample, encoding="utf-8")
            ok, payload = backend.copy_reply_to_clipboard(out_path, clipboard_fn=lambda s: (copied.append(s), True)[1])
            self.assertTrue(ok)
            self.assertEqual(payload, sample)
            self.assertEqual(copied, [sample])

            ok_fail, msg_fail = backend.copy_reply_to_clipboard(out_path, clipboard_fn=lambda _s: False)
            self.assertFalse(ok_fail)
            self.assertIn("剪贴板", msg_fail)

            with mock.patch.object(backend, "copy_reply_to_clipboard", return_value=(True, sample)) as mock_copy:
                rc = backend.main(["--copy-reply", "--output", str(out_path)])
            self.assertEqual(rc, 0)
            mock_copy.assert_called_once_with(out_path)

            err_buf = io.StringIO()
            with (
                mock.patch.object(backend, "copy_reply_to_clipboard", return_value=(False, "[警告] 写入剪贴板失败。")),
                contextlib.redirect_stderr(err_buf),
            ):
                rc_fail = backend.main(["--copy-reply", "--output", str(out_path)])
            self.assertEqual(rc_fail, 1)
            self.assertIn("剪贴板", err_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
