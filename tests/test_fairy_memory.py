"""Unit tests for ZZZ_Desktop/@Resources/fairy_memory.py and memory integration."""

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
MEMORY_PATH = REPO_ROOT / "ZZZ_Desktop" / "@Resources" / "fairy_memory.py"
BACKEND_PATH = REPO_ROOT / "ZZZ_Desktop" / "@Resources" / "fairy_backend.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mem = _load_module("fairy_memory", MEMORY_PATH)
backend = _load_module("fairy_backend_for_mem", BACKEND_PATH)


class _ScriptedModels:
    def __init__(self, replies: list[str]):
        self._replies = list(replies)
        self.calls: list[dict] = []

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        text = self._replies.pop(0) if self._replies else "OK"
        return SimpleNamespace(text=text)


class FairyMemoryUnitTests(unittest.TestCase):
    def test_remember_forget_clear_and_secret_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            mpath = Path(tmp) / "fairy_memory.json"

            ok, msg = mem.handle_memory_payload("城市=上海", path=mpath)
            self.assertTrue(ok)
            self.assertIn("location=上海", msg)
            self.assertEqual(mem.get_remembered_location(mpath), "上海")

            ok2, msg2 = mem.handle_memory_payload("fact=偏好简短回复", path=mpath)
            self.assertTrue(ok2)
            self.assertIn("偏好简短回复", msg2)

            ok_sec, msg_sec = mem.handle_memory_payload("api_key=super-secret", path=mpath)
            self.assertFalse(ok_sec)
            self.assertTrue(msg_sec.startswith("[DENIED]"))

            ok_forget, _ = mem.forget_entry("简短", path=mpath)
            self.assertTrue(ok_forget)
            self.assertEqual(mem.load_memory(mpath)["facts"], [])
            self.assertEqual(mem.get_remembered_location(mpath), "上海")

            ok_forget_loc, _ = mem.forget_entry("位置", path=mpath)
            self.assertTrue(ok_forget_loc)
            self.assertIsNone(mem.get_remembered_location(mpath))

            mem.remember_entry("nickname", "阿哲", path=mpath)
            ok_clear, _ = mem.clear_memory(mpath)
            self.assertTrue(ok_clear)
            self.assertFalse(mpath.exists())

    def test_parse_memory_command(self):
        self.assertEqual(mem.parse_memory_command("MEM:location=上海"), ("MEM", "location=上海"))
        self.assertEqual(mem.parse_memory_command("记住：城市=北京"), ("MEM", "城市=北京"))
        self.assertEqual(mem.parse_memory_command("FORGET:location"), ("FORGET", "location"))
        self.assertEqual(mem.parse_memory_command("忘记：上海"), ("FORGET", "上海"))
        self.assertEqual(mem.parse_memory_command("CLEAR_MEM"), ("CLEAR_MEM", ""))
        self.assertEqual(mem.parse_memory_command("清空记忆"), ("CLEAR_MEM", ""))
        self.assertIsNone(mem.parse_memory_command("SYSINFO"))
        self.assertIsNone(mem.parse_memory_command("WEATHER:上海"))

    def test_record_turn_caps_history_and_skips_errors_and_status_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            mpath = Path(tmp) / "fairy_memory.json"
            self.assertFalse(mem.record_turn("hi", "[警告] 失败", path=mpath))
            for i in range(10):
                self.assertTrue(
                    mem.record_turn(
                        f"问题{i}",
                        f"回复{i}\n[MEM] 已记住 location=上海\n[EXEC] 已启动: notepad",
                        path=mpath,
                    )
                )
            data = mem.load_memory(mpath)
            self.assertEqual(len(data["history"]), mem.MAX_HISTORY_ENTRIES)
            self.assertNotIn("[MEM]", data["history"][-1]["text"])
            self.assertNotIn("[EXEC]", data["history"][-1]["text"])
            self.assertIn("回复9", data["history"][-1]["text"])

    def test_corrupt_json_falls_back_gracefully(self):
        with tempfile.TemporaryDirectory() as tmp:
            mpath = Path(tmp) / "fairy_memory.json"
            mpath.write_text("{not valid json", encoding="utf-8")
            self.assertEqual(mem.load_memory(mpath), {"version": 1, "profile": {}, "facts": [], "history": []})

    def test_ask_fairy_remembers_location_and_reuses_it_for_weather(self):
        with tempfile.TemporaryDirectory() as tmp:
            mpath = Path(tmp) / "fairy_memory.json"
            out_path = Path(tmp) / "fairy_output.txt"
            token_path = Path(tmp) / "speech.token"

            models = _ScriptedModels(
                [
                    "了解，已记住主人位于上海。[CMD:MEM:location=上海]",
                    "正在查询主人所在城市的实时气温。[CMD:WEATHER]",
                ]
            )
            fake_client = SimpleNamespace(models=models)
            seen_urls: list[str] = []

            class _FakeResp:
                def __enter__(self):
                    return self

                def __exit__(self, *_args):
                    return False

                def read(self):
                    return json.dumps(
                        {
                            "current_condition": [
                                {"lang_zh-cn": [{"value": "晴"}], "temp_C": "22", "humidity": "50"}
                            ]
                        }
                    ).encode("utf-8")

            class _FakeOpener:
                def open(self, req, timeout=6.0):
                    seen_urls.append(req.full_url)
                    return _FakeResp()

            orig_collect = backend.collect_weather_info

            def _patched_collect(city=None, **kw):
                return orig_collect(city, opener=_FakeOpener(), **kw)

            with (
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch.object(backend, "collect_weather_info", side_effect=_patched_collect),
            ):
                r1 = backend.ask_fairy(
                    "我住在上海",
                    output_path=out_path,
                    notify_rainmeter=False,
                    client=fake_client,
                    tts_enabled=False,
                    speech_token_path=token_path,
                    memory_path=mpath,
                )
                r2 = backend.ask_fairy(
                    "现在气温多少？",
                    output_path=out_path,
                    notify_rainmeter=False,
                    client=fake_client,
                    tts_enabled=False,
                    speech_token_path=token_path,
                    memory_path=mpath,
                )

            self.assertIn("[MEM] 已记住 location=上海", r1)
            # [MEM] status line must not be read aloud by TTS.
            self.assertNotIn("[MEM]", backend.extract_speakable_text(r1))

            second_sys = models.calls[1]["config"]["system_instruction"]
            self.assertIn("location: 上海", second_sys)
            self.assertIn("我住在上海", second_sys)

            # [CMD:WEATHER] without explicit city automatically used remembered location "上海".
            self.assertEqual(len(seen_urls), 1)
            self.assertIn("wttr.in/%E4%B8%8A%E6%B5%B7?", seen_urls[0])
            self.assertIn("[WEATHER] 上海：晴，22°C", r2)

    def test_clear_mem_command_does_not_recreate_history_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            mpath = Path(tmp) / "fairy_memory.json"
            mem.remember_entry("location", "上海", path=mpath)
            self.assertTrue(mpath.exists())

            models = _ScriptedModels(["已清空全部记忆。[CMD:CLEAR_MEM]"])
            fake_client = SimpleNamespace(models=models)
            out_path = Path(tmp) / "fairy_output.txt"
            token_path = Path(tmp) / "speech.token"
            backend.ask_fairy(
                "清空你的记忆",
                output_path=out_path,
                notify_rainmeter=False,
                client=fake_client,
                tts_enabled=False,
                speech_token_path=token_path,
                memory_path=mpath,
            )
            self.assertFalse(mpath.exists())

    def test_cli_memory_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            mpath = Path(tmp) / "fairy_memory.json"

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc1 = backend.main(["--memory-file", str(mpath), "--remember", "location=杭州"])
            self.assertEqual(rc1, 0)
            self.assertIn("location=杭州", buf.getvalue())

            buf_show = io.StringIO()
            with contextlib.redirect_stdout(buf_show):
                rc2 = backend.main(["--memory-file", str(mpath), "--show-memory"])
            self.assertEqual(rc2, 0)
            self.assertIn("location: 杭州", buf_show.getvalue())

            buf_forget = io.StringIO()
            with contextlib.redirect_stdout(buf_forget):
                rc3 = backend.main(["--memory-file", str(mpath), "--forget", "location"])
            self.assertEqual(rc3, 0)
            self.assertIn("已忘记", buf_forget.getvalue())

            buf_clear = io.StringIO()
            with contextlib.redirect_stdout(buf_clear):
                rc4 = backend.main(["--memory-file", str(mpath), "--clear-memory"])
            self.assertEqual(rc4, 0)
            self.assertIn("已清空", buf_clear.getvalue())


if __name__ == "__main__":
    unittest.main()
