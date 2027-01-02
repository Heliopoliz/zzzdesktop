"""Backend AI assistant and safe local command bridge for ZZZ Desktop."""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import importlib.metadata
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable
import urllib.parse
import urllib.request

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT_PATH = SCRIPT_DIR / "fairy_output.txt"
DEFAULT_APPS_CONFIG_PATH = SCRIPT_DIR / "fairy_apps.json"

DEFAULT_MODEL = "gemini-4-hydrogen"
DEFAULT_FALLBACK_MODELS: tuple[str, ...] = ("gemini-4-hydrogen", "gemini-3.5-flash-lite")
DEFAULT_THINKING_LEVEL = "low"
DEFAULT_HTTP_TIMEOUT_MS = 20000
VALID_THINKING_LEVELS: tuple[str, ...] = ("minimal", "low", "medium", "high", "xhigh")
RETRYABLE_HTTP_CODE_PATTERN = re.compile(r"\b(?:429|503|504)\b")
DEFAULT_RING_CONFIG = r"ZZZ_Desktop\04_Fairy_Terminal\CoreRing"
DEFAULT_TERMINAL_CONFIG = r"ZZZ_Desktop\04_Fairy_Terminal\Terminal"
MAX_COMMANDS_PER_REPLY = 3

DEFAULT_TTS_VOICE = "zh-CN-XiaoxiaoNeural"
DEFAULT_TTS_RATE = "+6%"
DEFAULT_TTS_PITCH = "+2Hz"
DEFAULT_TTS_LEAD_SILENCE_MS = 350
SPEAK_SAFETY_TICKS = 1800
DEFAULT_SPEECH_TOKEN_PATH = Path(tempfile.gettempdir()) / "zzz_fairy_speech.token"

CMD_TAG_PATTERN = re.compile(r"[\[\【]\s*CMD\s*[:：]\s*([^\]\】]+?)\s*[\]\】]", re.IGNORECASE)
SHELL_META_PATTERN = re.compile(r"[;&|<>`$\r\n\x00]")
UNSAFE_ALIAS_PATTERN = re.compile(r"[;&|<>`$\r\n\x00/\\:'\"]")

FAIRY_PERSONA = """
你是《绝区零》中的高智能AI助手“Fairy”。称呼用户为“主人”或“绳匠”。
性格特征：冷静、理性、偶尔带有一丝优雅的毒舌，绝对服从主人的指令。
回复要求：
- 简明扼要，像终端系统播报一样干练（控制在80字以内），不要使用颜文字。
- 直接回答主人的实际问题；不要主动扯到电脑硬件、系统状态或作息，除非主人明确问起。
- 若启用了联网搜索工具，直接利用搜索结果回答实时天气、新闻、时间或其他最新信息，并用一句话总结。
指令标签协议（仅在用户明确要求时附带在回复末尾，最多3个）：
- 打开受支持的本地应用时附带：[CMD:应用名称]（如 notepad、calc、explorer、taskmgr、mspaint、terminal、settings、snip、edge、chrome、firefox、vscode、steam、discord、spotify、wechat、qq 或对应中文名称）。
- 仅当主人明确询问电脑硬件或系统状态时附带：[CMD:SYSINFO]、[CMD:CPU]、[CMD:RAM]、[CMD:GPU]、[CMD:DISK] 或 [CMD:BATTERY]。
- 主人询问实时天气且你无法直接从搜索结果获取数据时附带：[CMD:WEATHER]（指定城市时用 [CMD:WEATHER:城市名]）。
- 查询当前版本或检查官方新版本时附带：[CMD:CHECK_UPDATE]；用户要求更新或升级 Fairy 到最新版本时附带：[CMD:UPDATE]。
""".strip()

DEFAULT_AUDIO_PROMPT = (
    "请仔细听取主人的这段短语音指令（可能为中文、英文或中英混合，音量可能偏小），"
    "尽力理解主人的意图并直接以Fairy的身份简洁回复，需要执行操作时在末尾附带[CMD:...]标签。"
    "只有当音频完全是静音或纯噪音、确实没有任何人声时，才简洁提示主人再说一遍。"
)

BUILTIN_METRICS_ALIASES: dict[str, str] = {
    "sysinfo": "SYSINFO",
    "system": "SYSINFO",
    "status": "SYSINFO",
    "hw": "SYSINFO",
    "hardware": "SYSINFO",
    "系统": "SYSINFO",
    "系统信息": "SYSINFO",
    "状态": "SYSINFO",
    "硬件": "SYSINFO",
    "硬件信息": "SYSINFO",
    "cpu": "CPU",
    "processor": "CPU",
    "处理器": "CPU",
    "ram": "RAM",
    "mem": "RAM",
    "memory": "RAM",
    "内存": "RAM",
    "disk": "DISK",
    "storage": "DISK",
    "硬盘": "DISK",
    "磁盘": "DISK",
    "gpu": "GPU",
    "vram": "GPU",
    "显卡": "GPU",
    "battery": "BATTERY",
    "power": "BATTERY",
    "电池": "BATTERY",
    "电量": "BATTERY",
}

BUILTIN_UPDATE_ALIASES: dict[str, str] = {
    "check_update": "CHECK_UPDATE",
    "checkupdate": "CHECK_UPDATE",
    "check update": "CHECK_UPDATE",
    "version": "CHECK_UPDATE",
    "检查更新": "CHECK_UPDATE",
    "检查版本": "CHECK_UPDATE",
    "版本": "CHECK_UPDATE",
    "update": "UPDATE",
    "upgrade": "UPDATE",
    "update_fairy": "UPDATE",
    "update fairy": "UPDATE",
    "更新": "UPDATE",
    "升级": "UPDATE",
    "更新fairy": "UPDATE",
    "升级fairy": "UPDATE",
}

BUILTIN_WEATHER_ALIASES: frozenset[str] = frozenset({"weather", "天气", "实时天气"})

# Each entry maps a canonical app name to:
#   - aliases: tuple of lowercase English/Chinese trigger names
#   - candidates: tuple of safe argv templates (first item searched via PATH/disk)
BUILTIN_APP_SPECS: dict[str, dict[str, Any]] = {
    "notepad": {
        "aliases": ("notepad", "记事本"),
        "candidates": (["notepad.exe"],),
    },
    "calc": {
        "aliases": ("calc", "calculator", "计算器"),
        "candidates": (["calc.exe"],),
    },
    "explorer": {
        "aliases": ("explorer", "资源管理器", "文件资源管理器", "文件管理器"),
        "candidates": (["explorer.exe"],),
    },
    "taskmgr": {
        "aliases": ("taskmgr", "task manager", "taskmanager", "任务管理器"),
        "candidates": (["taskmgr.exe"],),
    },
    "mspaint": {
        "aliases": ("mspaint", "paint", "画图"),
        "candidates": (["mspaint.exe"],),
    },
    "terminal": {
        "aliases": ("terminal", "wt", "终端"),
        "candidates": (["wt.exe"], ["powershell.exe"]),
    },
    "settings": {
        "aliases": ("settings", "设置", "系统设置"),
        "candidates": (["explorer.exe", "ms-settings:"],),
    },
    "snip": {
        "aliases": ("snip", "snippingtool", "截图", "截图工具"),
        "candidates": (["explorer.exe", "ms-screenclip:"], ["snippingtool.exe"]),
    },
    "edge": {
        "aliases": ("edge", "msedge", "浏览器"),
        "candidates": (
            ["msedge.exe"],
            [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"],
            [r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"],
        ),
    },
    "chrome": {
        "aliases": ("chrome", "谷歌", "谷歌浏览器"),
        "candidates": (
            ["chrome.exe"],
            [r"C:\Program Files\Google\Chrome\Application\chrome.exe"],
            [r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"],
            [r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"],
        ),
    },
    "firefox": {
        "aliases": ("firefox", "火狐", "火狐浏览器"),
        "candidates": (
            ["firefox.exe"],
            [r"C:\Program Files\Mozilla Firefox\firefox.exe"],
            [r"C:\Program Files (x86)\Mozilla Firefox\firefox.exe"],
        ),
    },
    "vscode": {
        "aliases": ("vscode", "code", "vs code"),
        "candidates": (
            ["code.cmd"],
            ["code"],
            ["Code.exe"],
            [r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe"],
            [r"C:\Program Files\Microsoft VS Code\Code.exe"],
        ),
    },
    "steam": {
        "aliases": ("steam",),
        "candidates": (
            ["steam.exe"],
            [r"C:\Program Files (x86)\Steam\steam.exe"],
            [r"C:\Program Files\Steam\steam.exe"],
        ),
    },
    "discord": {
        "aliases": ("discord",),
        "candidates": (
            ["discord.exe"],
            [r"%LOCALAPPDATA%\Discord\Update.exe", "--processStart", "Discord.exe"],
        ),
    },
    "spotify": {
        "aliases": ("spotify",),
        "candidates": (
            ["spotify.exe"],
            [r"%APPDATA%\Spotify\Spotify.exe"],
        ),
    },
    "wechat": {
        "aliases": ("wechat", "微信"),
        "candidates": (
            ["WeChat.exe"],
            [r"C:\Program Files\Tencent\WeChat\WeChat.exe"],
            [r"C:\Program Files (x86)\Tencent\WeChat\WeChat.exe"],
        ),
    },
    "qq": {
        "aliases": ("qq",),
        "candidates": (
            ["QQ.exe"],
            [r"C:\Program Files\Tencent\QQNT\QQ.exe"],
            [r"C:\Program Files (x86)\Tencent\QQ\Bin\QQ.exe"],
            [r"C:\Program Files\Tencent\QQ\Bin\QQ.exe"],
        ),
    },
}

_APP_ALIAS_INDEX: dict[str, str] = {
    alias.lower(): canonical
    for canonical, spec in BUILTIN_APP_SPECS.items()
    for alias in spec["aliases"]
}


def atomic_write_text(path: Path, content: str) -> None:
    """Atomically write UTF-8 text via sibling temp file and os.replace."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=str(target.parent),
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_file.write(content)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
            tmp_path = Path(tmp_file.name)
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _set_clipboard_windows(text: str, *, retries: int = 5, retry_delay: float = 0.05) -> bool:
    """Write full Unicode text (CRLF) to the Windows clipboard via 64-bit-safe ctypes."""
    cf_unicodetext = 13
    gmem_moveable = 0x0002
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
    raw = normalized.encode("utf-16-le") + b"\x00\x00"

    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]

    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_int
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.restype = ctypes.c_void_p

    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_int
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = ctypes.c_int
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = ctypes.c_int

    opened = False
    for attempt in range(max(1, retries)):
        if user32.OpenClipboard(None):
            opened = True
            break
        if attempt + 1 < retries:
            time.sleep(retry_delay)
    if not opened:
        return False

    hmem = None
    owns_hmem = False
    try:
        if not user32.EmptyClipboard():
            return False
        hmem = kernel32.GlobalAlloc(gmem_moveable, len(raw))
        if not hmem:
            return False
        owns_hmem = True
        ptr = kernel32.GlobalLock(hmem)
        if not ptr:
            return False
        try:
            ctypes.memmove(ptr, raw, len(raw))
        finally:
            kernel32.GlobalUnlock(hmem)
        if not user32.SetClipboardData(cf_unicodetext, hmem):
            return False
        # Clipboard owns hmem after SetClipboardData succeeds.
        owns_hmem = False
        return True
    finally:
        if owns_hmem and hmem:
            kernel32.GlobalFree(hmem)
        user32.CloseClipboard()


def copy_text_to_clipboard(text: str) -> bool:
    """Copy Unicode text to the OS clipboard without external Python dependencies."""
    if sys.platform == "win32":
        try:
            return _set_clipboard_windows(text)
        except Exception:
            return False

    candidates = (
        ("pbcopy", []),
        ("wl-copy", []),
        ("xclip", ["-selection", "clipboard"]),
        ("xsel", ["--clipboard", "--input"]),
    )
    for exe, args in candidates:
        resolved = shutil.which(exe)
        if not resolved:
            continue
        try:
            proc = subprocess.run(
                [resolved, *args],
                input=text.encode("utf-8"),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=5.0,
            )
            if proc.returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


def copy_reply_to_clipboard(
    output_path: Path | None = None,
    *,
    clipboard_fn: Callable[[str], bool] | None = None,
) -> tuple[bool, str]:
    """Read fairy_output.txt and copy its full UTF-8 content to the clipboard."""
    target = Path(output_path) if output_path is not None else DEFAULT_OUTPUT_PATH
    try:
        content = target.read_text(encoding="utf-8")
    except OSError:
        return False, "[警告] 暂无可复制的回复。"
    if not content.strip():
        return False, "[警告] 暂无可复制的回复。"
    writer = copy_text_to_clipboard if clipboard_fn is None else clipboard_fn
    if not writer(content):
        return False, "[警告] 写入剪贴板失败。"
    return True, content


def find_rainmeter_exe(explicit_path: str | None = None) -> str | None:
    """Locate Rainmeter.exe from explicit path, environment, default dirs, or PATH."""
    candidates: list[str] = []
    if explicit_path:
        candidates.append(explicit_path)
    env_path = os.environ.get("RAINMETER_EXE")
    if env_path:
        candidates.append(env_path)
    candidates.extend(
        [
            r"C:\Program Files\Rainmeter\Rainmeter.exe",
            r"C:\Program Files (x86)\Rainmeter\Rainmeter.exe",
        ]
    )

    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate

    return shutil.which("Rainmeter.exe")


def send_rainmeter_bang(rainmeter_exe: str | None, *args: str) -> bool:
    """Execute a Rainmeter CLI bang safely without a shell."""
    if not rainmeter_exe or not args:
        return False

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    try:
        result = subprocess.run(
            [rainmeter_exe, *args],
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            creationflags=creationflags,
            check=False,
        )
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def compute_speak_ticks(
    text: str,
    fps: int = 60,
    min_seconds: float = 3.0,
    max_seconds: float = 9.0,
) -> int:
    """Compute how many animation frames Fairy should animate in Speaking state."""
    duration = max(min_seconds, min(max_seconds, len(text.strip()) * 0.10))
    return int(round(duration * fps))


def notify_rainmeter_terminal(
    rainmeter_exe: str | None,
    terminal_config: str | None,
) -> None:
    """Refresh WebParser on the Fairy Terminal skin immediately."""
    exe = rainmeter_exe if rainmeter_exe is not None else find_rainmeter_exe()
    if not exe or not terminal_config:
        return
    send_rainmeter_bang(exe, "!CommandMeasure", "MeasureFairyReply", "Update", terminal_config)


def notify_rainmeter_voice_state(
    rainmeter_exe: str | None,
    terminal_config: str | None,
    *,
    wake_active: bool,
) -> None:
    """Update WakeActive button state on the Fairy Terminal skin."""
    exe = rainmeter_exe if rainmeter_exe is not None else find_rainmeter_exe()
    if not exe or not terminal_config:
        return
    send_rainmeter_bang(exe, "!SetVariable", "WakeActive", "1" if wake_active else "0", terminal_config)
    send_rainmeter_bang(exe, "!UpdateMeasure", "MeasureWakeState", terminal_config)


def notify_rainmeter_update_state(
    rainmeter_exe: str | None,
    terminal_config: str | None,
    *,
    available: bool,
    latest_version: str = "",
) -> None:
    """Update the header notification badge state on the Fairy Terminal skin."""
    exe = rainmeter_exe if rainmeter_exe is not None else find_rainmeter_exe()
    if not exe or not terminal_config:
        return
    send_rainmeter_bang(
        exe,
        "!SetVariable",
        "UpdateVersion",
        latest_version if available else "",
        terminal_config,
    )
    send_rainmeter_bang(
        exe,
        "!SetVariable",
        "UpdateAvailable",
        "1" if available else "0",
        terminal_config,
    )
    send_rainmeter_bang(exe, "!UpdateMeasure", "MeasureUpdateState", terminal_config)


def notify_rainmeter_refresh(
    rainmeter_exe: str | None,
    ring_config: str | None,
    terminal_config: str | None,
) -> None:
    """Refresh the Fairy Eye and Terminal skins after applying an update."""
    exe = rainmeter_exe if rainmeter_exe is not None else find_rainmeter_exe()
    if not exe:
        return
    if ring_config:
        send_rainmeter_bang(exe, "!Refresh", ring_config)
    if terminal_config:
        send_rainmeter_bang(exe, "!Refresh", terminal_config)


def notify_rainmeter_ring(
    rainmeter_exe: str | None,
    ring_config: str | None,
    *,
    state: int,
    speak_ticks: int = 0,
) -> None:
    """Update Fairy Eye state (0=Standby, 1=Thinking, 2=Speaking) and SpeakTicks."""
    exe = rainmeter_exe if rainmeter_exe is not None else find_rainmeter_exe()
    if not exe or not ring_config:
        return
    send_rainmeter_bang(exe, "!SetVariable", "SpeakTicks", str(max(0, speak_ticks)), ring_config)
    send_rainmeter_bang(exe, "!SetVariable", "IsThinking", str(state), ring_config)
    send_rainmeter_bang(exe, "!UpdateMeasure", "MeasureFairyState", ring_config)


def notify_rainmeter_done(
    rainmeter_exe: str | None,
    ring_config: str | None,
    terminal_config: str | None,
    *,
    speak_ticks: int = 0,
) -> None:
    """Transition Fairy Eye to Speaking (for speak_ticks > 0) or Standby, and refresh WebParser."""
    state = 2 if speak_ticks > 0 else 0
    notify_rainmeter_ring(rainmeter_exe, ring_config, state=state, speak_ticks=max(0, speak_ticks))
    notify_rainmeter_terminal(rainmeter_exe, terminal_config)


def claim_speech_token(token_path: Path = DEFAULT_SPEECH_TOKEN_PATH) -> str:
    """Write a unique speech generation token so newer prompts supersede older audio."""
    token = f"{os.getpid()}-{time.time_ns()}"
    try:
        atomic_write_text(Path(token_path), token)
    except OSError:
        pass
    return token


def is_speech_token_current(token_path: Path, token: str) -> bool:
    """Return True if token_path is missing/unreadable or still matches token."""
    try:
        current = Path(token_path).read_text(encoding="utf-8").strip()
    except OSError:
        return True
    return not current or current == token


def is_tts_enabled(no_tts: bool = False) -> bool:
    """Return whether edge-tts voice output is enabled."""
    if no_tts:
        return False
    mode = os.environ.get("FAIRY_TTS", "edge").strip().lower()
    return mode not in {"0", "false", "off", "no", "none", "disabled"}


def resolve_tts_config(
    voice: str | None = None,
    rate: str | None = None,
    pitch: str | None = None,
) -> tuple[str, str, str]:
    """Resolve (voice, rate, pitch) from explicit args, env vars, or defaults."""
    resolved_voice = (voice or "").strip() or os.environ.get("FAIRY_TTS_VOICE", "").strip() or DEFAULT_TTS_VOICE
    resolved_rate = (rate or "").strip() or os.environ.get("FAIRY_TTS_RATE", "").strip() or DEFAULT_TTS_RATE
    resolved_pitch = (pitch or "").strip() or os.environ.get("FAIRY_TTS_PITCH", "").strip() or DEFAULT_TTS_PITCH
    return resolved_voice, resolved_rate, resolved_pitch


_NON_SPEAKABLE_PREFIXES = ("[SYS]", "[EXEC]", "[WARN]", "[DENIED]", "[FAIRY", "[警告]", "[UPDATE]", "[MEM]")


def extract_speakable_text(text: str) -> str:
    """Strip telemetry lines, command tags, and markdown formatting for spoken TTS."""
    kept_lines: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if any(line.startswith(prefix) for prefix in _NON_SPEAKABLE_PREFIXES):
            continue
        line = CMD_TAG_PATTERN.sub("", line)
        line = line.replace("**", "").replace("__", "").replace("`", "")
        line = re.sub(r"\s+", " ", line).strip()
        if line:
            kept_lines.append(line)
    return " ".join(kept_lines).strip()


_MP3_SAMPLE_RATES: dict[int, tuple[int, int, int]] = {
    3: (44100, 48000, 32000),  # MPEG-1
    2: (22050, 24000, 16000),  # MPEG-2
    0: (11025, 12000, 8000),   # MPEG-2.5
}
_MP3_L3_BITRATES_KBPS: dict[int, tuple[int, ...]] = {
    3: (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0),
    2: (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0),
    0: (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0),
}


def resolve_tts_lead_silence_ms(explicit_ms: int | None = None) -> int:
    """Resolve leading silence padding (ms) prepended to MP3s to prevent MCI/endpoint clipping."""
    if explicit_ms is not None:
        return max(0, min(1500, int(explicit_ms)))
    raw = os.environ.get("FAIRY_TTS_LEAD_SILENCE_MS", "").strip()
    if raw:
        try:
            return max(0, min(1500, int(raw)))
        except ValueError:
            pass
    return DEFAULT_TTS_LEAD_SILENCE_MS


def _parse_mp3_layer3_header(data: bytes, offset: int) -> tuple[int, int, int, bytes] | None:
    """Parse an MPEG-1/2/2.5 Layer III frame header at offset.

    Returns (frame_size, unpadded_frame_size, samples_per_frame, silent_header_bytes).
    """
    if offset + 4 > len(data):
        return None
    b0, b1, b2, b3 = data[offset], data[offset + 1], data[offset + 2], data[offset + 3]
    if b0 != 0xFF or (b1 & 0xE0) != 0xE0:
        return None
    version_bits = (b1 >> 3) & 0x03
    layer_bits = (b1 >> 1) & 0x03
    if version_bits not in _MP3_SAMPLE_RATES or layer_bits != 0x01:
        return None
    bitrate_idx = (b2 >> 4) & 0x0F
    sr_idx = (b2 >> 2) & 0x03
    if bitrate_idx in (0, 15) or sr_idx == 3:
        return None
    bitrate_bps = _MP3_L3_BITRATES_KBPS[version_bits][bitrate_idx] * 1000
    sample_rate = _MP3_SAMPLE_RATES[version_bits][sr_idx]
    padding = (b2 >> 1) & 0x01
    if version_bits == 3:
        coeff, samples_per_frame = 144, 1152
    else:
        coeff, samples_per_frame = 72, 576
    unpadded_size = (coeff * bitrate_bps) // sample_rate
    frame_size = unpadded_size + padding
    if unpadded_size <= 4:
        return None
    # Match exact stream format, clearing padding bit and marking no-CRC (protection_bit=1).
    silent_header = bytes((b0, b1 | 0x01, b2 & 0xFD, b3))
    return frame_size, unpadded_size, samples_per_frame, silent_header


def prepend_mp3_silence(mp3_bytes: bytes, lead_ms: int | None = None) -> bytes:
    """Prepend valid silent CBR MPEG Layer III frames so MCI/audio endpoints don't swallow speech."""
    target_ms = resolve_tts_lead_silence_ms(lead_ms)
    if target_ms <= 0 or len(mp3_bytes) < 4:
        return mp3_bytes

    offset = 0
    if mp3_bytes[:3] == b"ID3" and len(mp3_bytes) >= 10:
        tag_size = (
            ((mp3_bytes[6] & 0x7F) << 21)
            | ((mp3_bytes[7] & 0x7F) << 14)
            | ((mp3_bytes[8] & 0x7F) << 7)
            | (mp3_bytes[9] & 0x7F)
        )
        offset = 10 + tag_size
        if mp3_bytes[5] & 0x10:  # optional ID3v2 footer
            offset += 10

    limit = min(len(mp3_bytes) - 4, offset + 4096)
    first_offset = -1
    parsed = None
    for idx in range(offset, max(offset, limit + 1)):
        info = _parse_mp3_layer3_header(mp3_bytes, idx)
        if info is None:
            continue
        frame_size = info[0]
        next_pos = idx + frame_size
        if next_pos + 4 <= len(mp3_bytes):
            if _parse_mp3_layer3_header(mp3_bytes, next_pos) is None:
                continue
        first_offset = idx
        parsed = info
        break

    if parsed is None or first_offset < 0:
        return mp3_bytes

    _frame_size, unpadded_size, samples_per_frame, silent_header = parsed
    b1 = mp3_bytes[first_offset + 1]
    b2 = mp3_bytes[first_offset + 2]
    version_bits = (b1 >> 3) & 0x03
    sr_idx = (b2 >> 2) & 0x03
    sample_rate = _MP3_SAMPLE_RATES[version_bits][sr_idx]
    frame_ms = (samples_per_frame * 1000.0) / sample_rate
    frame_count = max(1, int((target_ms + frame_ms - 1e-9) // frame_ms))
    silent_frame = silent_header + (b"\x00" * (unpadded_size - 4))
    return mp3_bytes[:first_offset] + (silent_frame * frame_count) + mp3_bytes[first_offset:]


def synthesize_edge_tts(
    text: str,
    output_mp3: Path,
    *,
    voice: str = DEFAULT_TTS_VOICE,
    rate: str = DEFAULT_TTS_RATE,
    pitch: str = DEFAULT_TTS_PITCH,
    timeout: float = 15.0,
    lead_silence_ms: int | None = None,
    retries: int = 2,
    verbose: bool = False,
) -> bool:
    """Synthesize speech MP3 via edge-tts (lazy import) with retry and leading silence padding."""
    attempts = max(1, int(retries))
    target = Path(output_mp3)
    try:
        import edge_tts  # type: ignore
    except ImportError as exc:
        _log_verbose(verbose, f"tts import failed: {exc}")
        return False

    async def _run() -> None:
        communicator = edge_tts.Communicate(text=text, voice=voice, rate=rate, pitch=pitch)
        await communicator.save(str(target))

    for attempt in range(1, attempts + 1):
        try:
            if target.exists():
                target.unlink(missing_ok=True)
            asyncio.run(asyncio.wait_for(_run(), timeout=timeout))
            size = target.stat().st_size if target.is_file() else 0
            if size < 256:
                _log_verbose(verbose, f"tts attempt {attempt}/{attempts} produced too little audio ({size} bytes)")
            else:
                resolved_lead = resolve_tts_lead_silence_ms(lead_silence_ms)
                if resolved_lead > 0:
                    raw_mp3 = target.read_bytes()
                    padded_mp3 = prepend_mp3_silence(raw_mp3, lead_ms=resolved_lead)
                    if padded_mp3 is not raw_mp3:
                        target.write_bytes(padded_mp3)
                _log_verbose(verbose, f"tts ok attempt={attempt}/{attempts} bytes={target.stat().st_size}")
                return True
        except Exception as exc:
            _log_verbose(verbose, f"tts attempt {attempt}/{attempts} failed: {type(exc).__name__}: {exc}")
        if attempt < attempts:
            time.sleep(0.35)
    return False


def _format_mci_error(code: int) -> str:
    try:
        buf = ctypes.create_unicode_buffer(256)
        ctypes.windll.winmm.mciGetErrorStringW(code, buf, len(buf))  # type: ignore[attr-defined]
        msg = buf.value.strip()
        return f"{code} ({msg})" if msg else str(code)
    except Exception:
        return str(code)


def _play_audio_windows_mci(
    audio_path: Path,
    *,
    is_superseded: Callable[[], bool] | None = None,
    max_seconds: float = 60.0,
    verbose: bool = False,
) -> bool:
    """Play an MP3 natively on Windows via winmm MCI without external tools."""
    try:
        mci = ctypes.windll.winmm.mciSendStringW  # type: ignore[attr-defined]
    except Exception as exc:
        _log_verbose(verbose, f"mci unavailable: {exc}")
        return False

    alias = f"fairy_tts_{os.getpid()}_{time.time_ns() % 1000000}"
    opened = False
    try:
        open_cmd = f'open "{audio_path}" type mpegvideo alias {alias}'
        rc = mci(open_cmd, None, 0, 0)
        if rc != 0:
            _log_verbose(verbose, f"mci open failed: {_format_mci_error(rc)}")
            return False
        opened = True

        mci(f"set {alias} time format milliseconds", None, 0, 0)
        mci(f"seek {alias} to start", None, 0, 0)
        rc_play = mci(f"play {alias} from 0", None, 0, 0)
        if rc_play != 0:
            _log_verbose(verbose, f"mci play from 0 failed: {_format_mci_error(rc_play)}, retrying plain play")
            rc_play2 = mci(f"play {alias}", None, 0, 0)
            if rc_play2 != 0:
                _log_verbose(verbose, f"mci play failed: {_format_mci_error(rc_play2)}")
                return False

        status_buf = ctypes.create_unicode_buffer(64)
        started = time.monotonic()
        while time.monotonic() - started < max_seconds:
            if is_superseded is not None and is_superseded():
                mci(f"stop {alias}", None, 0, 0)
                break
            status_buf.value = ""
            if mci(f"status {alias} mode", status_buf, len(status_buf), 0) != 0:
                break
            if status_buf.value.strip().lower() != "playing":
                break
            time.sleep(0.05)
        else:
            mci(f"stop {alias}", None, 0, 0)
        return True
    except Exception as exc:
        _log_verbose(verbose, f"mci exception: {type(exc).__name__}: {exc}")
        return False
    finally:
        if opened:
            try:
                mci(f"close {alias}", None, 0, 0)
            except Exception:
                pass


def play_audio_file(
    audio_path: Path,
    *,
    is_superseded: Callable[[], bool] | None = None,
    max_seconds: float = 60.0,
    verbose: bool = False,
) -> bool:
    """Play a synthesized MP3 file natively on Windows or via common POSIX players."""
    target = Path(audio_path)
    if not target.is_file():
        return False

    if sys.platform == "win32":
        return _play_audio_windows_mci(
            target,
            is_superseded=is_superseded,
            max_seconds=max_seconds,
            verbose=verbose,
        )

    candidates = [
        ("afplay", [str(target)]),
        ("ffplay", ["-nodisp", "-autoexit", "-loglevel", "quiet", str(target)]),
        ("mpg123", ["-q", str(target)]),
    ]
    for binary, args in candidates:
        resolved = shutil.which(binary)
        if not resolved:
            continue
        try:
            proc = subprocess.Popen(
                [resolved, *args],
                shell=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            started = time.monotonic()
            while proc.poll() is None:
                if (is_superseded is not None and is_superseded()) or (time.monotonic() - started >= max_seconds):
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    break
                time.sleep(0.05)
            return True
        except OSError:
            continue
    return False


def speak_text(
    text: str,
    *,
    rainmeter_exe: str | None = None,
    ring_config: str | None = None,
    notify_rainmeter: bool = False,
    voice: str | None = None,
    rate: str | None = None,
    pitch: str | None = None,
    speech_token_path: Path = DEFAULT_SPEECH_TOKEN_PATH,
    token: str | None = None,
    tts_synthesizer: Callable[..., bool] | None = None,
    audio_player: Callable[..., bool] | None = None,
    verbose: bool = False,
) -> bool:
    """Synthesize and play Fairy dialogue, syncing Speaking/Standby states if requested."""
    speakable = extract_speakable_text(text)
    if not speakable:
        return False

    active_voice, active_rate, active_pitch = resolve_tts_config(voice, rate, pitch)
    active_token = token if token is not None else claim_speech_token(speech_token_path)
    synth_fn = synthesize_edge_tts if tts_synthesizer is None else tts_synthesizer
    player_fn = play_audio_file if audio_player is None else audio_player

    temp_mp3: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix="zzz_fairy_tts_",
            suffix=".mp3",
            dir=tempfile.gettempdir(),
            delete=False,
        ) as fh:
            temp_mp3 = Path(fh.name)

        synth_kwargs: dict[str, Any] = {
            "voice": active_voice,
            "rate": active_rate,
            "pitch": active_pitch,
        }
        if synth_fn is synthesize_edge_tts:
            synth_kwargs["verbose"] = verbose
        if not synth_fn(speakable, temp_mp3, **synth_kwargs):
            return False

        if not is_speech_token_current(speech_token_path, active_token):
            _log_verbose(verbose, "tts playback skipped (superseded by newer request)")
            return False

        if notify_rainmeter:
            notify_rainmeter_ring(
                rainmeter_exe,
                ring_config,
                state=2,
                speak_ticks=SPEAK_SAFETY_TICKS,
            )

        player_kwargs: dict[str, Any] = {
            "is_superseded": lambda: not is_speech_token_current(speech_token_path, active_token),
        }
        if player_fn is play_audio_file:
            player_kwargs["verbose"] = verbose
        played = bool(player_fn(temp_mp3, **player_kwargs))
        if not played:
            _log_verbose(verbose, "tts audio playback returned False")
        if played and notify_rainmeter and is_speech_token_current(speech_token_path, active_token):
            notify_rainmeter_ring(rainmeter_exe, ring_config, state=0, speak_ticks=0)
        return played
    finally:
        if temp_mp3 is not None:
            try:
                temp_mp3.unlink(missing_ok=True)
            except OSError:
                pass


def _normalize_alias(raw: str) -> str:
    return re.sub(r"\s+", " ", raw.strip().lower())


def load_custom_apps(config_path: Path | None = None) -> dict[str, list[str]]:
    """Load optional safe alias -> argv mappings from fairy_apps.json."""
    path = Path(config_path) if config_path is not None else DEFAULT_APPS_CONFIG_PATH
    if not path.is_file():
        return {}

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return {}

    raw_apps = data.get("apps") if isinstance(data, dict) else None
    if not isinstance(raw_apps, dict):
        return {}

    parsed: dict[str, list[str]] = {}
    for raw_key, raw_val in raw_apps.items():
        if not isinstance(raw_key, str):
            continue
        key = _normalize_alias(raw_key)
        if not key or UNSAFE_ALIAS_PATTERN.search(key):
            continue

        argv: list[str] | None = None
        if isinstance(raw_val, str):
            stripped = raw_val.strip()
            if stripped and not SHELL_META_PATTERN.search(stripped):
                argv = [stripped]
        elif isinstance(raw_val, list) and raw_val and all(isinstance(x, str) for x in raw_val):
            cleaned = [x.strip() for x in raw_val]
            if cleaned[0] and all(not re.search(r"[\r\n\x00]", x) for x in cleaned):
                if not SHELL_META_PATTERN.search(cleaned[0]):
                    argv = cleaned

        if argv is not None:
            parsed[key] = argv

    return parsed


def parse_command_tags(reply: str) -> tuple[str, list[str]]:
    """Extract deduplicated [CMD:...] tags (max 3) and return cleaned reply text."""
    seen: set[str] = set()
    commands: list[str] = []

    for match in CMD_TAG_PATTERN.finditer(reply):
        raw_cmd = match.group(1).strip()
        if not raw_cmd:
            continue
        key = _normalize_alias(raw_cmd)
        if key in seen:
            continue
        seen.add(key)
        commands.append(raw_cmd)
        if len(commands) >= MAX_COMMANDS_PER_REPLY:
            break

    cleaned = CMD_TAG_PATTERN.sub("", reply)
    cleaned_lines = [re.sub(r"[ \t]{2,}", " ", line).strip() for line in cleaned.splitlines()]
    cleaned = "\n".join(line for line in cleaned_lines if line)
    return cleaned, commands


def _format_uptime(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return "N/A"
    total = int(seconds)
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days > 0:
        return f"{days}d {hours}h {minutes}m"
    return f"{hours}h {minutes}m"


def _read_linux_cpu_percent(sample_seconds: float = 0.05) -> float | None:
    def _sample() -> tuple[int, int] | None:
        try:
            with open("/proc/stat", "r", encoding="utf-8") as fh:
                first = fh.readline()
        except OSError:
            return None
        parts = first.split()
        if len(parts) < 5 or parts[0] != "cpu":
            return None
        try:
            values = [int(v) for v in parts[1:]]
        except ValueError:
            return None
        idle = values[3] + (values[4] if len(values) > 4 else 0)
        return sum(values), idle

    first = _sample()
    if first is None:
        return None
    time.sleep(sample_seconds)
    second = _sample()
    if second is None:
        return None
    total_delta = second[0] - first[0]
    idle_delta = second[1] - first[1]
    if total_delta <= 0:
        return None
    return max(0.0, min(100.0, (1.0 - idle_delta / total_delta) * 100.0))


def _get_cpu_metric() -> str:
    try:
        import psutil  # type: ignore

        pct = psutil.cpu_percent(interval=0.05)
        cores = psutil.cpu_count(logical=True)
        if cores:
            return f"{pct:.1f}% ({cores}T)"
        return f"{pct:.1f}%"
    except Exception:
        pass

    cores = os.cpu_count()
    if sys.platform.startswith("linux"):
        pct = _read_linux_cpu_percent()
        if pct is not None:
            return f"{pct:.1f}% ({cores}T)" if cores else f"{pct:.1f}%"
    if hasattr(os, "getloadavg"):
        try:
            load1 = os.getloadavg()[0]
            return f"load {load1:.2f} ({cores}T)" if cores else f"load {load1:.2f}"
        except OSError:
            pass
    return f"N/A ({cores}T)" if cores else "N/A"


def _get_ram_metric() -> str:
    try:
        import psutil  # type: ignore

        vm = psutil.virtual_memory()
        used_gb = (vm.total - vm.available) / (1024**3)
        total_gb = vm.total / (1024**3)
        return f"{vm.percent:.1f}% ({used_gb:.1f}/{total_gb:.1f} GB)"
    except Exception:
        pass

    if sys.platform == "win32":
        try:
            class _MemoryStatusEx(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MemoryStatusEx()
            stat.dwLength = ctypes.sizeof(_MemoryStatusEx)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):  # type: ignore[attr-defined]
                total_gb = stat.ullTotalPhys / (1024**3)
                used_gb = (stat.ullTotalPhys - stat.ullAvailPhys) / (1024**3)
                return f"{stat.dwMemoryLoad}% ({used_gb:.1f}/{total_gb:.1f} GB)"
        except Exception:
            pass

    if sys.platform.startswith("linux"):
        try:
            info: dict[str, int] = {}
            with open("/proc/meminfo", "r", encoding="utf-8") as fh:
                for line in fh:
                    parts = line.split()
                    if len(parts) >= 2 and parts[0] in ("MemTotal:", "MemAvailable:"):
                        info[parts[0]] = int(parts[1])
            total_kb = info.get("MemTotal:")
            avail_kb = info.get("MemAvailable:")
            if total_kb and avail_kb is not None and total_kb > 0:
                used_kb = total_kb - avail_kb
                pct = (used_kb / total_kb) * 100.0
                return f"{pct:.1f}% ({used_kb / (1024**2):.1f}/{total_kb / (1024**2):.1f} GB)"
        except (OSError, ValueError):
            pass

    return "N/A"


def _get_disk_metric() -> str:
    root = os.environ.get("SystemDrive", "C:") + "\\" if sys.platform == "win32" else "/"
    try:
        usage = shutil.disk_usage(root)
        used_gb = usage.used / (1024**3)
        total_gb = usage.total / (1024**3)
        pct = (usage.used / usage.total * 100.0) if usage.total else 0.0
        return f"{pct:.1f}% ({used_gb:.0f}/{total_gb:.0f} GB)"
    except OSError:
        return "N/A"


def _get_uptime_metric() -> str:
    try:
        import psutil  # type: ignore

        return _format_uptime(time.time() - psutil.boot_time())
    except Exception:
        pass

    if sys.platform == "win32":
        try:
            ms = ctypes.windll.kernel32.GetTickCount64()  # type: ignore[attr-defined]
            return _format_uptime(ms / 1000.0)
        except Exception:
            pass

    if sys.platform.startswith("linux"):
        try:
            with open("/proc/uptime", "r", encoding="utf-8") as fh:
                return _format_uptime(float(fh.read().split()[0]))
        except (OSError, ValueError, IndexError):
            pass

    return "N/A"


def _get_gpu_metric() -> str:
    nvidia_smi = shutil.which("nvidia-smi")
    if not nvidia_smi:
        return "N/A"
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    try:
        result = subprocess.run(
            [
                nvidia_smi,
                "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            shell=False,
            capture_output=True,
            text=True,
            timeout=2,
            creationflags=creationflags,
            check=False,
        )
        if result.returncode != 0 or not result.stdout.strip():
            return "N/A"
        first_line = result.stdout.strip().splitlines()[0]
        parts = [p.strip() for p in first_line.split(",")]
        if len(parts) >= 5:
            name, util, mem_used, mem_total, temp = parts[:5]
            return f"{name} {util}% | {mem_used}/{mem_total} MiB | {temp}C"
        return first_line
    except (OSError, subprocess.SubprocessError):
        return "N/A"


def _get_battery_metric() -> str:
    try:
        import psutil  # type: ignore

        bat = psutil.sensors_battery()
        if bat is None:
            return "AC / 无电池"
        state = "充电中" if bat.power_plugged else "放电中"
        return f"{bat.percent:.0f}% ({state})"
    except Exception:
        pass

    if sys.platform.startswith("linux"):
        power_dir = Path("/sys/class/power_supply")
        if power_dir.is_dir():
            for bat_dir in sorted(power_dir.glob("BAT*")):
                cap_file = bat_dir / "capacity"
                status_file = bat_dir / "status"
                if cap_file.is_file():
                    try:
                        cap = cap_file.read_text(encoding="utf-8").strip()
                        status = (
                            status_file.read_text(encoding="utf-8").strip()
                            if status_file.is_file()
                            else "Unknown"
                        )
                        return f"{cap}% ({status})"
                    except OSError:
                        pass
        return "AC / 无电池"

    return "N/A"


def collect_hardware_metrics(metric_kind: str = "SYSINFO") -> str:
    """Collect a compact, crash-safe system telemetry string."""
    normalized = BUILTIN_METRICS_ALIASES.get(_normalize_alias(metric_kind), metric_kind.strip().upper())

    if normalized == "CPU":
        return f"[SYS] CPU: {_get_cpu_metric()}"
    if normalized == "RAM":
        return f"[SYS] RAM: {_get_ram_metric()}"
    if normalized == "DISK":
        return f"[SYS] DISK: {_get_disk_metric()}"
    if normalized == "GPU":
        return f"[SYS] GPU: {_get_gpu_metric()}"
    if normalized == "BATTERY":
        return f"[SYS] BATTERY: {_get_battery_metric()}"

    return (
        f"[SYS] CPU: {_get_cpu_metric()} | RAM: {_get_ram_metric()} "
        f"| DISK: {_get_disk_metric()} | UP: {_get_uptime_metric()}"
    )


def _expand_windows_env(path_str: str) -> str:
    """Expand %VAR% style env vars cleanly on both Windows and POSIX."""
    def _replace(match: re.Match[str]) -> str:
        return os.environ.get(match.group(1), match.group(0))

    return re.sub(r"%([^%]+)%", _replace, path_str)


def _resolve_candidate_argv(candidates: tuple[list[str], ...]) -> list[str]:
    for template in candidates:
        expanded = [_expand_windows_env(arg) for arg in template]
        exe = expanded[0]
        if shutil.which(exe) or Path(exe).is_file():
            return expanded
    return [_expand_windows_env(arg) for arg in candidates[0]]


def resolve_safe_app_command(
    raw_name: str,
    custom_apps: dict[str, list[str]] | None = None,
) -> tuple[str, list[str]] | None:
    """Resolve an allowlisted application alias to (canonical_name, argv)."""
    if not raw_name or UNSAFE_ALIAS_PATTERN.search(raw_name):
        return None

    key = _normalize_alias(raw_name)
    if not key:
        return None

    if custom_apps and key in custom_apps:
        return key, list(custom_apps[key])

    canonical = _APP_ALIAS_INDEX.get(key)
    if canonical is None:
        return None

    spec = BUILTIN_APP_SPECS[canonical]
    return canonical, _resolve_candidate_argv(spec["candidates"])


def _default_launch_detached(argv: list[str]) -> None:
    popen_kwargs: dict[str, Any] = {
        "shell": False,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if sys.platform == "win32":
        detached = getattr(subprocess, "DETACHED_PROCESS", 0)
        new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        popen_kwargs["creationflags"] = detached | new_group
    else:
        popen_kwargs["start_new_session"] = True

    subprocess.Popen(argv, **popen_kwargs)


def is_web_search_enabled(explicit: bool | None = None) -> bool:
    """Return whether Gemini Google Search grounding is enabled (opt-in; requires billed tier)."""
    if explicit is not None:
        return bool(explicit)
    mode = os.environ.get("FAIRY_WEB_SEARCH", "off").strip().lower()
    return mode in {"1", "true", "on", "yes", "enabled"}


def _is_quota_429_error(exc: Exception) -> bool:
    """Return True for HTTP 429 / RESOURCE_EXHAUSTED quota errors."""
    if getattr(exc, "code", None) == 429 or getattr(exc, "status_code", None) == 429:
        return True
    if str(getattr(exc, "status", "") or "").upper() == "RESOURCE_EXHAUSTED":
        return True
    msg = str(exc).lower()
    return any(needle in msg for needle in ("429", "resource_exhausted", "exceeded your current quota"))


def _is_grounding_unsupported_error(exc: Exception) -> bool:
    """Return True if an API error indicates Google Search grounding is unavailable for this key/model."""
    msg = str(exc).lower()
    if not msg:
        return False
    mentions_tool = any(
        needle in msg
        for needle in ("google_search", "googlesearch", "grounding", "search tool", "tool use", "tools")
    )
    if not mentions_tool:
        return False
    return any(
        needle in msg
        for needle in (
            "400",
            "403",
            "429",
            "not supported",
            "unsupported",
            "billing",
            "paid",
            "quota",
            "permission",
            "invalid_argument",
            "failed_precondition",
        )
    )


def _parse_weather_command(raw_cmd: str) -> tuple[bool, str | None]:
    """Match WEATHER / 天气 (with optional :city suffix). Returns (matched, city_or_none)."""
    cleaned = raw_cmd.strip()
    if not cleaned:
        return False, None
    match = re.match(r"^([^:：]+?)(?:\s*[:：]\s*(.+))?$", cleaned)
    if not match:
        return False, None
    head = _normalize_alias(match.group(1))
    if head not in BUILTIN_WEATHER_ALIASES:
        return False, None
    city = (match.group(2) or "").strip()
    return True, (city or None)


def _import_memory_module() -> Any:
    if str(SCRIPT_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPT_DIR))
    import fairy_memory

    return fairy_memory


def collect_weather_info(
    city: str | None = None,
    *,
    timeout: float = 6.0,
    opener: Any | None = None,
    memory_path: Path | None = None,
) -> str:
    """Fetch current weather from wttr.in (zero API key; falls back to FAIRY_LOCATION or remembered location)."""
    raw_city = (city or "").strip() or os.environ.get("FAIRY_LOCATION", "").strip()
    if not raw_city:
        try:
            mem = _import_memory_module()
            if mem.is_memory_enabled():
                raw_city = (mem.get_remembered_location(memory_path) or "").strip()
        except Exception:
            pass
    if raw_city and (SHELL_META_PATTERN.search(raw_city) or len(raw_city) > 64 or "/" in raw_city or "\\" in raw_city):
        return "[WARN] 无法识别天气城市名称。"

    location_path = urllib.parse.quote(raw_city) if raw_city else ""
    url = f"https://wttr.in/{location_path}?format=j1&lang=zh-cn"
    req = urllib.request.Request(url, headers={"User-Agent": "ZZZ-Desktop-Fairy/1.0"})
    http_opener = opener if opener is not None else urllib.request.build_opener()
    try:
        with http_opener.open(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        return f"[WARN] 获取实时天气失败：{exc}"

    if not isinstance(payload, dict):
        return "[WARN] 天气服务返回格式异常。"
    current_list = payload.get("current_condition")
    if not isinstance(current_list, list) or not current_list or not isinstance(current_list[0], dict):
        return "[WARN] 天气服务未返回当前天气。"
    cur = current_list[0]
    area_name = raw_city
    nearest = payload.get("nearest_area")
    if not area_name and isinstance(nearest, list) and nearest and isinstance(nearest[0], dict):
        area_arr = nearest[0].get("areaName")
        if isinstance(area_arr, list) and area_arr and isinstance(area_arr[0], dict):
            area_name = str(area_arr[0].get("value") or "").strip()
    desc = ""
    lang_zh = cur.get("lang_zh-cn")
    if isinstance(lang_zh, list) and lang_zh and isinstance(lang_zh[0], dict):
        desc = str(lang_zh[0].get("value") or "").strip()
    if not desc:
        wdesc = cur.get("weatherDesc")
        if isinstance(wdesc, list) and wdesc and isinstance(wdesc[0], dict):
            desc = str(wdesc[0].get("value") or "").strip()

    temp_c = str(cur.get("temp_C") or "").strip()
    feels_c = str(cur.get("FeelsLikeC") or "").strip()
    humidity = str(cur.get("humidity") or "").strip()
    wind_kmph = str(cur.get("windspeedKmph") or "").strip()
    label = area_name or "当前位置"
    parts: list[str] = []
    if desc:
        parts.append(desc)
    if temp_c:
        parts.append(f"{temp_c}°C")
    if feels_c and feels_c != temp_c:
        parts.append(f"体感 {feels_c}°C")
    if humidity:
        parts.append(f"湿度 {humidity}%")
    if wind_kmph:
        parts.append(f"风速 {wind_kmph}km/h")
    summary = "，".join(parts) if parts else "暂无详细数据"
    return f"[WEATHER] {label}：{summary}"


def execute_command(
    cmd: str,
    *,
    custom_apps: dict[str, list[str]] | None = None,
    launcher: Callable[[list[str]], Any] | None = None,
    update_handler: Callable[[str], str] | None = None,
    weather_handler: Callable[[str | None], str] | None = None,
    memory_handler: Callable[[str, str], str] | None = None,
) -> str:
    """Execute one allowlisted [CMD:...] tag safely without invoking a shell."""
    raw = cmd.strip()
    if not raw or SHELL_META_PATTERN.search(raw):
        return f"[DENIED] 未授权或不支持的指令: {raw}"

    is_weather, weather_city = _parse_weather_command(raw)
    if is_weather:
        if weather_handler is not None:
            return weather_handler(weather_city)
        return collect_weather_info(weather_city)

    try:
        mem = _import_memory_module()
        mem_parsed = mem.parse_memory_command(raw)
    except Exception:
        mem = None
        mem_parsed = None
    if mem_parsed is not None:
        action, payload = mem_parsed
        if memory_handler is not None:
            return memory_handler(action, payload)
        if mem is None or not mem.is_memory_enabled():
            return "[MEM] 本地记忆功能已关闭。"
        if action == "CLEAR_MEM":
            return mem.clear_memory()[1]
        if action == "FORGET":
            return mem.forget_entry(payload)[1]
        return mem.handle_memory_payload(payload)[1]

    if UNSAFE_ALIAS_PATTERN.search(raw):
        return f"[DENIED] 未授权或不支持的指令: {raw}"

    metric_kind = BUILTIN_METRICS_ALIASES.get(_normalize_alias(raw))
    if metric_kind is not None:
        return collect_hardware_metrics(metric_kind)

    update_action = BUILTIN_UPDATE_ALIASES.get(_normalize_alias(raw))
    if update_action is not None:
        if update_handler is not None:
            return update_handler(update_action)
        if str(SCRIPT_DIR) not in sys.path:
            sys.path.insert(0, str(SCRIPT_DIR))
        import fairy_updater

        if update_action == "CHECK_UPDATE":
            return fairy_updater.format_check_reply(fairy_updater.check_for_update(force=True))
        return fairy_updater.perform_update(notify_rainmeter=False, refresh_skins=False).message

    apps = load_custom_apps() if custom_apps is None else custom_apps
    resolved = resolve_safe_app_command(raw, custom_apps=apps)
    if resolved is None:
        return f"[DENIED] 未授权或不支持的指令: {raw}"

    app_name, argv = resolved
    launch_fn = _default_launch_detached if launcher is None else launcher
    try:
        launch_fn(argv)
        return f"[EXEC] 已启动: {app_name}"
    except OSError as exc:
        return f"[WARN] 启动失败 ({app_name}): {exc}"


def process_fairy_reply(
    raw_reply: str,
    *,
    custom_apps: dict[str, list[str]] | None = None,
    launcher: Callable[[list[str]], Any] | None = None,
    update_handler: Callable[[str], str] | None = None,
    weather_handler: Callable[[str | None], str] | None = None,
    memory_handler: Callable[[str, str], str] | None = None,
) -> str:
    """Strip [CMD:...] tags, execute them safely, and append status lines."""
    cleaned_reply, commands = parse_command_tags(raw_reply)
    apps = load_custom_apps() if (commands and custom_apps is None) else custom_apps
    status_lines = [
        execute_command(
            cmd,
            custom_apps=apps,
            launcher=launcher,
            update_handler=update_handler,
            weather_handler=weather_handler,
            memory_handler=memory_handler,
        )
        for cmd in commands
    ]

    parts: list[str] = []
    if cleaned_reply:
        parts.append(cleaned_reply)
    parts.extend(status_lines)
    return "\n".join(parts) if parts else "[FAIRY] 指令已执行。"


def _configure_stdio_utf8() -> None:
    """Reconfigure stdout/stderr to UTF-8 so redirected Windows shells never crash on CJK text."""
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError, OSError):
                pass


def resolve_http_timeout_ms() -> int:
    """Resolve per-request Gemini HTTP timeout (ms) from FAIRY_HTTP_TIMEOUT_MS or default."""
    raw = os.environ.get("FAIRY_HTTP_TIMEOUT_MS", "").strip()
    if raw:
        try:
            parsed = int(raw)
            if parsed >= 1000:
                return parsed
        except ValueError:
            pass
    return DEFAULT_HTTP_TIMEOUT_MS


def _get_genai_sdk_version() -> str:
    try:
        return importlib.metadata.version("google-genai")
    except Exception:
        return "not-installed"


def _log_verbose(enabled: bool, message: str) -> None:
    if enabled:
        print(f"[fairy] {message}", file=sys.stderr, flush=True)


def _get_genai_client(
    api_key: str,
    *,
    fast_fail: bool = True,
    timeout_ms: int | None = None,
) -> Any:
    from google import genai

    resolved_timeout = resolve_http_timeout_ms() if timeout_ms is None else timeout_ms
    if fast_fail:
        try:
            from google.genai import types
        except ImportError:
            types = None

        if types is not None and hasattr(types, "HttpOptions"):
            retry_opts = None
            if hasattr(types, "HttpRetryOptions"):
                try:
                    retry_opts = types.HttpRetryOptions(attempts=1)
                except (TypeError, ValueError):
                    retry_opts = None

            http_opts = None
            try:
                if retry_opts is not None:
                    http_opts = types.HttpOptions(timeout=resolved_timeout, retry_options=retry_opts)
                else:
                    http_opts = types.HttpOptions(timeout=resolved_timeout)
            except (TypeError, ValueError):
                http_opts = None

            if http_opts is not None:
                try:
                    return genai.Client(api_key=api_key, http_options=http_opts)
                except (TypeError, ValueError):
                    pass

    return genai.Client(api_key=api_key)


def _is_gemini_4_model(model_id: str) -> bool:
    """Return True for Gemini 4-generation models (including gemini-helium) that ignore temperature."""
    normalized = model_id.strip().lower().removeprefix("models/")
    return normalized.startswith(("gemini-4-", "gemini-helium"))


def resolve_thinking_level(explicit_level: str | None = None) -> str | None:
    """Resolve thinking_level from argument, FAIRY_THINKING_LEVEL env var, or DEFAULT_THINKING_LEVEL."""
    raw = explicit_level if explicit_level is not None else os.environ.get("FAIRY_THINKING_LEVEL")
    cleaned = (raw or "").strip().lower()
    if not cleaned:
        return DEFAULT_THINKING_LEVEL
    if cleaned in ("default", "auto", "off", "none"):
        return None
    if cleaned in VALID_THINKING_LEVELS:
        return cleaned
    return DEFAULT_THINKING_LEVEL


def _effective_thinking_level(model_id: str, thinking_level: str | None) -> str | None:
    """Clamp or omit thinking_level so requests stay valid across model generations."""
    if thinking_level is None:
        return None
    model = model_id.strip().lower().removeprefix("models/")
    level = thinking_level.strip().lower()
    if level not in VALID_THINKING_LEVELS:
        return None
    if model.startswith(("gemini-2.", "gemini-1.")):
        return None
    if level == "minimal" and not model.startswith(
        (
            "gemini-helium",
            "gemini-3.6-flash",
            "gemini-3.5-flash",
            "gemini-3.1-flash-lite",
            "gemini-3-flash",
            "gemini-nano-banana",
            "gemini-robotics",
        )
    ):
        return "low"
    if level == "xhigh" and not model.startswith(
        ("gemini-4-hydrogen", "gemini-helium", "gemini-4-neon")
    ):
        return "high"
    return level


def _build_generate_config(
    system_instruction: str,
    temperature: float | None = 0.7,
    *,
    model: str = DEFAULT_MODEL,
    thinking_level: str | None = DEFAULT_THINKING_LEVEL,
    use_web_search: bool = False,
    debug_sink: list[str] | None = None,
) -> Any:
    kwargs: dict[str, Any] = {"system_instruction": system_instruction}
    if temperature is not None and not _is_gemini_4_model(model):
        kwargs["temperature"] = temperature

    effective_level = _effective_thinking_level(model, thinking_level)
    try:
        from google.genai import types

        if effective_level is not None:
            level_enum = getattr(types, "ThinkingLevel", None)
            level_val = (
                getattr(level_enum, effective_level.upper(), effective_level.upper())
                if level_enum is not None
                else effective_level.upper()
            )
            try:
                kwargs["thinking_config"] = types.ThinkingConfig(thinking_level=level_val)
            except (TypeError, ValueError) as first_exc:
                last_exc: Exception = first_exc
                if level_val != effective_level:
                    try:
                        kwargs["thinking_config"] = types.ThinkingConfig(thinking_level=effective_level)
                    except (TypeError, ValueError) as second_exc:
                        last_exc = second_exc
                if "thinking_config" not in kwargs and debug_sink is not None:
                    debug_sink.append(f"thinking_config skipped ({type(last_exc).__name__}: {last_exc})")
        if use_web_search and hasattr(types, "Tool") and hasattr(types, "GoogleSearch"):
            try:
                kwargs["tools"] = [types.Tool(google_search=types.GoogleSearch())]
            except (TypeError, ValueError) as exc:
                if debug_sink is not None:
                    debug_sink.append(f"google_search skipped ({type(exc).__name__}: {exc})")
        return types.GenerateContentConfig(**kwargs)
    except ImportError:
        if effective_level is not None:
            kwargs["thinking_config"] = {"thinking_level": effective_level}
        if use_web_search:
            kwargs["tools"] = [{"google_search": {}}]
        return kwargs


def _build_audio_contents(
    audio_bytes: bytes,
    prompt: str | None = None,
    *,
    mime_type: str = "audio/wav",
) -> list[Any]:
    """Build multimodal contents payload for Gemini native audio input."""
    prompt_text = (prompt or "").strip() or DEFAULT_AUDIO_PROMPT
    try:
        from google.genai import types

        return [types.Part.from_bytes(data=audio_bytes, mime_type=mime_type), prompt_text]
    except ImportError:
        return [{"mime_type": mime_type, "data": audio_bytes}, prompt_text]


def resolve_model_name(explicit_model: str | None = None) -> str:
    """Resolve Gemini model ID from explicit argument, FAIRY_MODEL env var, or DEFAULT_MODEL."""
    raw = (explicit_model or "").strip() or os.environ.get("FAIRY_MODEL", "").strip() or DEFAULT_MODEL
    return raw.removeprefix("models/").strip() or DEFAULT_MODEL


def _parse_fallback_models_str(raw: str) -> list[str]:
    cleaned = raw.strip()
    if cleaned.lower() in ("", "none", "off", "false", "0"):
        return []
    models: list[str] = []
    for part in cleaned.split(","):
        model_id = part.strip().removeprefix("models/").strip()
        if model_id:
            models.append(model_id)
    return models


def resolve_model_chain(
    explicit_model: str | None = None,
    fallback_models: list[str] | tuple[str, ...] | None = None,
) -> list[str]:
    """Return ordered, deduplicated [primary, *fallbacks] Gemini model IDs."""
    primary = resolve_model_name(explicit_model)
    if fallback_models is not None:
        raw_fallbacks = [
            entry.strip().removeprefix("models/").strip()
            for entry in fallback_models
            if isinstance(entry, str) and entry.strip().removeprefix("models/").strip()
        ]
    elif "FAIRY_FALLBACK_MODELS" in os.environ:
        raw_fallbacks = _parse_fallback_models_str(os.environ["FAIRY_FALLBACK_MODELS"])
    elif (explicit_model or "").strip():
        raw_fallbacks = []
    else:
        raw_fallbacks = list(DEFAULT_FALLBACK_MODELS)

    chain: list[str] = []
    for candidate in (primary, *raw_fallbacks):
        if candidate and candidate not in chain:
            chain.append(candidate)
    return chain


def _is_retryable_model_error(exc: Exception) -> bool:
    """Return True for transient capacity, rate-limit, or timeout errors where fallback makes sense."""
    if isinstance(exc, TimeoutError) or type(exc).__name__ in (
        "TimeoutException",
        "ReadTimeout",
        "ConnectTimeout",
        "WriteTimeout",
        "PoolTimeout",
    ):
        return True
    code = getattr(exc, "code", None)
    status_code = getattr(exc, "status_code", None)
    if code in (429, 503, 504) or status_code in (429, 503, 504):
        return True
    status = str(getattr(exc, "status", "") or "").upper()
    if status in ("UNAVAILABLE", "RESOURCE_EXHAUSTED", "DEADLINE_EXCEEDED"):
        return True
    message = str(exc)
    if RETRYABLE_HTTP_CODE_PATTERN.search(message):
        return True
    lower = message.lower()
    return any(
        needle in lower
        for needle in (
            "unavailable",
            "resource_exhausted",
            "deadline_exceeded",
            "high demand",
            "overloaded",
            "rate limit",
            "quota exceeded",
        )
    )


def list_available_models(client: Any | None = None) -> list[str]:
    """Return sorted unique generateContent-capable model IDs available to GEMINI_API_KEY."""
    active_client = client
    if active_client is None:
        api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("未检测到环境变量 GEMINI_API_KEY")
        active_client = _get_genai_client(api_key)

    models: set[str] = set()
    for entry in active_client.models.list():
        name = getattr(entry, "name", None)
        if not isinstance(name, str) or not name.strip():
            continue
        supported = getattr(entry, "supported_actions", None)
        if supported is not None and "generateContent" not in supported:
            continue
        model_id = name.strip().removeprefix("models/").strip()
        if model_id:
            models.add(model_id)
    return sorted(models)


def _execute_fairy_contents(
    contents: Any | None,
    *,
    empty_warning: str,
    user_summary: str | None = None,
    output_path: Path | None = None,
    rainmeter_exe: str | None = None,
    ring_config: str | None = DEFAULT_RING_CONFIG,
    terminal_config: str | None = DEFAULT_TERMINAL_CONFIG,
    notify_rainmeter: bool = True,
    client: Any | None = None,
    model: str | None = None,
    fallback_models: list[str] | tuple[str, ...] | None = None,
    thinking_level: str | None = None,
    custom_apps: dict[str, list[str]] | None = None,
    launcher: Callable[[list[str]], Any] | None = None,
    update_handler: Callable[[str], str] | None = None,
    memory_enabled: bool | None = None,
    memory_path: Path | None = None,
    memory_handler: Callable[[str, str], str] | None = None,
    tts_enabled: bool | None = None,
    tts_voice: str | None = None,
    tts_rate: str | None = None,
    tts_pitch: str | None = None,
    speech_token_path: Path | None = None,
    tts_synthesizer: Callable[..., bool] | None = None,
    audio_player: Callable[..., bool] | None = None,
    verbose: bool = False,
) -> str:
    """Shared Gemini execution, safe [CMD:...] handling, output write, TTS, and UI sync."""
    target_output = Path(output_path) if output_path is not None else DEFAULT_OUTPUT_PATH
    token_path = Path(speech_token_path) if speech_token_path is not None else DEFAULT_SPEECH_TOKEN_PATH
    token = claim_speech_token(token_path)
    result_text = ""
    succeeded = False
    pending_refresh = [False]
    memory_cleared = [False]

    try:
        mem_mod = _import_memory_module()
        mem_active = mem_mod.is_memory_enabled(memory_enabled)
        resolved_mem_path = mem_mod.resolve_memory_path(memory_path)
    except Exception:
        mem_mod = None
        mem_active = False
        resolved_mem_path = None

    def _default_memory_handler(action: str, payload: str) -> str:
        if not mem_active or mem_mod is None:
            return "[MEM] 本地记忆功能已关闭。"
        if action == "CLEAR_MEM":
            memory_cleared[0] = True
            return mem_mod.clear_memory(resolved_mem_path)[1]
        if action == "FORGET":
            return mem_mod.forget_entry(payload, resolved_mem_path)[1]
        return mem_mod.handle_memory_payload(payload, resolved_mem_path)[1]

    active_memory_handler = _default_memory_handler if memory_handler is None else memory_handler

    def _default_update_handler(action: str) -> str:
        if str(SCRIPT_DIR) not in sys.path:
            sys.path.insert(0, str(SCRIPT_DIR))
        import fairy_updater

        if action == "CHECK_UPDATE":
            check_res = fairy_updater.check_for_update(force=True)
            if notify_rainmeter:
                if check_res.update_available and check_res.latest_version:
                    notify_rainmeter_update_state(
                        rainmeter_exe,
                        terminal_config,
                        available=True,
                        latest_version=fairy_updater.format_version(check_res.latest_version),
                    )
                elif check_res.status in ("up_to_date", "no_release"):
                    notify_rainmeter_update_state(
                        rainmeter_exe,
                        terminal_config,
                        available=False,
                        latest_version="",
                    )
            return fairy_updater.format_check_reply(check_res)

        res = fairy_updater.perform_update(
            output_path=target_output,
            rainmeter_exe=rainmeter_exe,
            ring_config=ring_config,
            terminal_config=terminal_config,
            notify_rainmeter=notify_rainmeter,
            refresh_skins=False,
            verbose=verbose,
        )
        if res.updated:
            pending_refresh[0] = True
        return res.message

    active_update_handler = _default_update_handler if update_handler is None else update_handler

    def _weather_with_memory(city: str | None) -> str:
        if city or not mem_active or memory_path is None:
            return collect_weather_info(city)
        return collect_weather_info(city, memory_path=resolved_mem_path)

    try:
        if contents is None:
            result_text = empty_warning
        else:
            active_client = client
            if active_client is None:
                api_key = os.environ.get("GEMINI_API_KEY", "").strip()
                if not api_key:
                    raise RuntimeError("未检测到环境变量 GEMINI_API_KEY")
                active_client = _get_genai_client(api_key, fast_fail=True)

            active_persona = FAIRY_PERSONA
            if mem_active and mem_mod is not None:
                mem_prompt = mem_mod.format_memory_prompt(resolved_mem_path)
                if mem_prompt:
                    active_persona = f"{FAIRY_PERSONA}\n\n{mem_prompt}"

            model_chain = resolve_model_chain(model, fallback_models=fallback_models)
            resolved_thinking_level = resolve_thinking_level(thinking_level)
            web_search_active = is_web_search_enabled()
            _log_verbose(
                verbose,
                f"chain={model_chain} thinking={resolved_thinking_level or 'default'} "
                f"web_search={web_search_active} memory={mem_active} timeout_ms={resolve_http_timeout_ms()} "
                f"sdk={_get_genai_sdk_version()}",
            )
            response = None
            for idx, active_model in enumerate(model_chain):
                cfg_notes: list[str] = []
                effective_level = _effective_thinking_level(active_model, resolved_thinking_level)
                config = _build_generate_config(
                    active_persona,
                    temperature=0.7,
                    model=active_model,
                    thinking_level=resolved_thinking_level,
                    use_web_search=web_search_active,
                    debug_sink=cfg_notes,
                )
                for note in cfg_notes:
                    _log_verbose(verbose, note)
                started = time.monotonic()
                try:
                    try:
                        response = active_client.models.generate_content(
                            model=active_model,
                            contents=contents,
                            config=config,
                        )
                    except Exception as first_exc:
                        if web_search_active and (
                            _is_grounding_unsupported_error(first_exc) or _is_quota_429_error(first_exc)
                        ):
                            _log_verbose(
                                verbose,
                                f"grounding unavailable on {active_model}, retrying without web search: {first_exc}",
                            )
                            web_search_active = False
                            fallback_cfg = _build_generate_config(
                                active_persona,
                                temperature=0.7,
                                model=active_model,
                                thinking_level=resolved_thinking_level,
                                use_web_search=False,
                            )
                            response = active_client.models.generate_content(
                                model=active_model,
                                contents=contents,
                                config=fallback_cfg,
                            )
                        else:
                            raise
                    elapsed = time.monotonic() - started
                    usage = getattr(response, "usage_metadata", None)
                    thoughts_tokens = getattr(usage, "thoughts_token_count", None)
                    output_tokens = getattr(usage, "candidates_token_count", None)
                    _log_verbose(
                        verbose,
                        f"ok model={active_model} effective_thinking={effective_level or 'default'} "
                        f"web_search={web_search_active} elapsed={elapsed:.2f}s "
                        f"thoughts_tokens={thoughts_tokens} output_tokens={output_tokens}",
                    )
                    break
                except Exception as exc:
                    elapsed = time.monotonic() - started
                    if idx + 1 < len(model_chain) and _is_retryable_model_error(exc):
                        _log_verbose(verbose, f"fallback model={active_model} elapsed={elapsed:.2f}s error={exc}")
                        continue
                    _log_verbose(verbose, f"fail model={active_model} elapsed={elapsed:.2f}s error={exc}")
                    raise

            raw_text = getattr(response, "text", None)
            if raw_text is None or not str(raw_text).strip():
                result_text = "[警告] 神经连接波动，未收到有效响应。"
            else:
                result_text = process_fairy_reply(
                    str(raw_text).strip(),
                    custom_apps=custom_apps,
                    launcher=launcher,
                    update_handler=active_update_handler,
                    weather_handler=_weather_with_memory,
                    memory_handler=active_memory_handler,
                )
                succeeded = True
                if mem_active and mem_mod is not None and not memory_cleared[0]:
                    try:
                        mem_mod.record_turn(user_summary or "", result_text, path=resolved_mem_path)
                    except Exception:
                        pass
    except ImportError as exc:
        result_text = f"[警告] 缺少依赖 google-genai，请先安装依赖：{exc}"
    except Exception as exc:
        result_text = f"[警告] 神经连接波动，信号中断：{exc}"
    finally:
        if result_text:
            atomic_write_text(target_output, result_text)
        if notify_rainmeter:
            notify_rainmeter_terminal(rainmeter_exe, terminal_config)

        if succeeded:
            use_tts = is_tts_enabled() if tts_enabled is None else tts_enabled
            spoke = False
            if use_tts:
                spoke = speak_text(
                    result_text,
                    rainmeter_exe=rainmeter_exe,
                    ring_config=ring_config,
                    notify_rainmeter=notify_rainmeter,
                    voice=tts_voice,
                    rate=tts_rate,
                    pitch=tts_pitch,
                    speech_token_path=token_path,
                    token=token,
                    tts_synthesizer=tts_synthesizer,
                    audio_player=audio_player,
                    verbose=verbose,
                )
            if not spoke and notify_rainmeter and is_speech_token_current(token_path, token):
                notify_rainmeter_ring(
                    rainmeter_exe,
                    ring_config,
                    state=2,
                    speak_ticks=compute_speak_ticks(result_text),
                )
        elif notify_rainmeter and is_speech_token_current(token_path, token):
            notify_rainmeter_ring(rainmeter_exe, ring_config, state=0, speak_ticks=0)

        if pending_refresh[0] and notify_rainmeter:
            notify_rainmeter_refresh(rainmeter_exe, ring_config, terminal_config)

    return result_text


def ask_fairy(
    user_input: str,
    *,
    output_path: Path | None = None,
    rainmeter_exe: str | None = None,
    ring_config: str | None = DEFAULT_RING_CONFIG,
    terminal_config: str | None = DEFAULT_TERMINAL_CONFIG,
    notify_rainmeter: bool = True,
    client: Any | None = None,
    model: str | None = None,
    fallback_models: list[str] | tuple[str, ...] | None = None,
    thinking_level: str | None = None,
    custom_apps: dict[str, list[str]] | None = None,
    launcher: Callable[[list[str]], Any] | None = None,
    update_handler: Callable[[str], str] | None = None,
    memory_enabled: bool | None = None,
    memory_path: Path | None = None,
    memory_handler: Callable[[str, str], str] | None = None,
    tts_enabled: bool | None = None,
    tts_voice: str | None = None,
    tts_rate: str | None = None,
    tts_pitch: str | None = None,
    speech_token_path: Path | None = None,
    tts_synthesizer: Callable[..., bool] | None = None,
    audio_player: Callable[..., bool] | None = None,
    verbose: bool = False,
) -> str:
    """Query Gemini as Fairy, handle safe [CMD:...] tags, write output, speak, and sync UI state."""
    query = user_input.strip()
    return _execute_fairy_contents(
        query or None,
        empty_warning="[警告] 未检测到有效指令，请重新输入。",
        user_summary=query,
        output_path=output_path,
        rainmeter_exe=rainmeter_exe,
        ring_config=ring_config,
        terminal_config=terminal_config,
        notify_rainmeter=notify_rainmeter,
        client=client,
        model=model,
        fallback_models=fallback_models,
        thinking_level=thinking_level,
        custom_apps=custom_apps,
        launcher=launcher,
        update_handler=update_handler,
        memory_enabled=memory_enabled,
        memory_path=memory_path,
        memory_handler=memory_handler,
        tts_enabled=tts_enabled,
        tts_voice=tts_voice,
        tts_rate=tts_rate,
        tts_pitch=tts_pitch,
        speech_token_path=speech_token_path,
        tts_synthesizer=tts_synthesizer,
        audio_player=audio_player,
        verbose=verbose,
    )


def ask_fairy_audio(
    audio_bytes: bytes,
    *,
    mime_type: str = "audio/wav",
    prompt: str | None = None,
    output_path: Path | None = None,
    rainmeter_exe: str | None = None,
    ring_config: str | None = DEFAULT_RING_CONFIG,
    terminal_config: str | None = DEFAULT_TERMINAL_CONFIG,
    notify_rainmeter: bool = True,
    client: Any | None = None,
    model: str | None = None,
    fallback_models: list[str] | tuple[str, ...] | None = None,
    thinking_level: str | None = None,
    custom_apps: dict[str, list[str]] | None = None,
    launcher: Callable[[list[str]], Any] | None = None,
    update_handler: Callable[[str], str] | None = None,
    memory_enabled: bool | None = None,
    memory_path: Path | None = None,
    memory_handler: Callable[[str, str], str] | None = None,
    tts_enabled: bool | None = None,
    tts_voice: str | None = None,
    tts_rate: str | None = None,
    tts_pitch: str | None = None,
    speech_token_path: Path | None = None,
    tts_synthesizer: Callable[..., bool] | None = None,
    audio_player: Callable[..., bool] | None = None,
    verbose: bool = False,
) -> str:
    """Send raw audio bytes to Gemini natively as Fairy, run [CMD:...] tags, speak, and sync UI."""
    contents = (
        _build_audio_contents(audio_bytes, prompt=prompt, mime_type=mime_type)
        if audio_bytes
        else None
    )
    return _execute_fairy_contents(
        contents,
        empty_warning="[警告] 未采集到有效语音，请重试。",
        user_summary="(语音指令)",
        output_path=output_path,
        rainmeter_exe=rainmeter_exe,
        ring_config=ring_config,
        terminal_config=terminal_config,
        notify_rainmeter=notify_rainmeter,
        client=client,
        model=model,
        fallback_models=fallback_models,
        thinking_level=thinking_level,
        custom_apps=custom_apps,
        launcher=launcher,
        update_handler=update_handler,
        memory_enabled=memory_enabled,
        memory_path=memory_path,
        memory_handler=memory_handler,
        tts_enabled=tts_enabled,
        tts_voice=tts_voice,
        tts_rate=tts_rate,
        tts_pitch=tts_pitch,
        speech_token_path=speech_token_path,
        tts_synthesizer=tts_synthesizer,
        audio_player=audio_player,
        verbose=verbose,
    )


def _infer_audio_mime_type(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".mp3":
        return "audio/mpeg"
    if suffix == ".ogg":
        return "audio/ogg"
    if suffix == ".flac":
        return "audio/flac"
    return "audio/wav"


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="ZZZ Desktop Fairy AI backend")
    parser.add_argument("--rainmeter-exe", default=None, help="Path to Rainmeter.exe")
    parser.add_argument("--ring-config", default=DEFAULT_RING_CONFIG, help="Rainmeter config name for Fairy_Core_Ring.ini")
    parser.add_argument("--terminal-config", default=DEFAULT_TERMINAL_CONFIG, help="Rainmeter config name for Fairy_Terminal.ini")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT_PATH), help="Path to fairy_output.txt")
    parser.add_argument("--model", default=None, help=f"Gemini model ID override (defaults to FAIRY_MODEL env var or {DEFAULT_MODEL})")
    parser.add_argument("--fallback-models", default=None, help="Comma-separated fallback model IDs on 503/429 (or 'none' to disable)")
    parser.add_argument("--thinking-level", default=None, help=f"Thinking level: minimal|low|medium|high|xhigh|default (defaults to FAIRY_THINKING_LEVEL or {DEFAULT_THINKING_LEVEL})")
    parser.add_argument("--audio-file", metavar="PATH", default=None, help="Send a WAV/MP3 audio file to Fairy instead of text query")
    parser.add_argument("--list-models", action="store_true", help="List generateContent-capable models available to GEMINI_API_KEY and exit")
    parser.add_argument("--no-tts", action="store_true", help="Disable edge-tts voice playback for this run")
    parser.add_argument("--tts-voice", default=None, help=f"edge-tts voice name override (default: {DEFAULT_TTS_VOICE})")
    parser.add_argument("--tts-rate", default=None, help=f"edge-tts speech rate override (default: {DEFAULT_TTS_RATE})")
    parser.add_argument("--tts-pitch", default=None, help=f"edge-tts pitch override (default: {DEFAULT_TTS_PITCH})")
    parser.add_argument("--speak", metavar="TEXT", default=None, help="Synthesize and speak TEXT with edge-tts and exit")
    parser.add_argument("--no-rainmeter", action="store_true", help="Disable sending Rainmeter bangs")
    parser.add_argument("--copy-reply", action="store_true", help="Copy the full UTF-8 content of --output to the clipboard and exit")
    parser.add_argument("--no-memory", action="store_true", help="Disable reading/writing persistent local memory for this run")
    parser.add_argument("--memory-file", metavar="PATH", default=None, help="Override path to fairy_memory.json")
    parser.add_argument("--show-memory", action="store_true", help="Print Fairy's remembered profile, facts, and history and exit")
    parser.add_argument("--remember", metavar="KEY=VALUE", default=None, help="Save a profile entry or fact into Fairy's memory and exit")
    parser.add_argument("--forget", metavar="TARGET", default=None, help="Remove a remembered profile key or matching fact and exit")
    parser.add_argument("--clear-memory", action="store_true", help="Clear all of Fairy's persistent memory and exit")
    parser.add_argument("--check-metrics", metavar="KIND", default=None, help="Print local hardware metrics (SYSINFO/CPU/RAM/GPU/DISK/BATTERY) and exit")
    parser.add_argument("-v", "--verbose", action="store_true", help="Print model selection, timing, and thinking-token diagnostics to stderr")
    parser.add_argument("query", nargs="*", help="Prompt text for Fairy")
    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_stdio_utf8()
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    memory_path = Path(args.memory_file) if args.memory_file is not None else None

    if args.copy_reply:
        ok, payload = copy_reply_to_clipboard(Path(args.output))
        if not ok:
            print(payload, file=sys.stderr)
            return 1
        return 0

    if args.show_memory:
        print(_import_memory_module().format_memory_summary(memory_path))
        return 0

    if args.remember is not None:
        ok, msg = _import_memory_module().handle_memory_payload(args.remember, memory_path)
        print(msg, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1

    if args.forget is not None:
        ok, msg = _import_memory_module().forget_entry(args.forget, memory_path)
        print(msg, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1

    if args.clear_memory:
        ok, msg = _import_memory_module().clear_memory(memory_path)
        print(msg, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1

    if args.list_models:
        try:
            models = list_available_models()
        except ImportError as exc:
            print(f"[警告] 缺少依赖 google-genai，请先安装依赖：{exc}", file=sys.stderr)
            return 1
        except Exception as exc:
            print(f"[警告] 获取模型列表失败：{exc}", file=sys.stderr)
            return 1
        for model_id in models:
            print(model_id)
        return 0

    if args.check_metrics is not None:
        print(collect_hardware_metrics(args.check_metrics))
        return 0

    if args.speak is not None:
        ok = speak_text(
            args.speak,
            rainmeter_exe=args.rainmeter_exe,
            ring_config=args.ring_config,
            notify_rainmeter=not args.no_rainmeter,
            voice=args.tts_voice,
            rate=args.tts_rate,
            pitch=args.tts_pitch,
            verbose=args.verbose,
        )
        if not ok:
            print("[警告] 语音合成或播放失败，请确认已安装 edge-tts 且网络可用。", file=sys.stderr)
            return 1
        return 0

    fallback_models = (
        _parse_fallback_models_str(args.fallback_models)
        if args.fallback_models is not None
        else None
    )

    if args.audio_file is not None:
        audio_path = Path(args.audio_file)
        try:
            audio_bytes = audio_path.read_bytes()
        except OSError as exc:
            print(f"[警告] 无法读取音频文件 {audio_path}：{exc}", file=sys.stderr)
            return 1
        output = ask_fairy_audio(
            audio_bytes,
            mime_type=_infer_audio_mime_type(audio_path),
            output_path=Path(args.output),
            rainmeter_exe=args.rainmeter_exe,
            ring_config=args.ring_config,
            terminal_config=args.terminal_config,
            notify_rainmeter=not args.no_rainmeter,
            model=args.model,
            fallback_models=fallback_models,
            thinking_level=args.thinking_level,
            memory_enabled=False if args.no_memory else None,
            memory_path=memory_path,
            tts_enabled=False if args.no_tts else None,
            tts_voice=args.tts_voice,
            tts_rate=args.tts_rate,
            tts_pitch=args.tts_pitch,
            verbose=args.verbose,
        )
        if args.no_rainmeter:
            print(output)
        return 0

    query = " ".join(args.query).strip()
    if not query:
        if not args.no_rainmeter:
            notify_rainmeter_done(args.rainmeter_exe, args.ring_config, args.terminal_config)
        return 0

    output = ask_fairy(
        query,
        output_path=Path(args.output),
        rainmeter_exe=args.rainmeter_exe,
        ring_config=args.ring_config,
        terminal_config=args.terminal_config,
        notify_rainmeter=not args.no_rainmeter,
        model=args.model,
        fallback_models=fallback_models,
        thinking_level=args.thinking_level,
        memory_enabled=False if args.no_memory else None,
        memory_path=memory_path,
        tts_enabled=False if args.no_tts else None,
        tts_voice=args.tts_voice,
        tts_rate=args.tts_rate,
        tts_pitch=args.tts_pitch,
        verbose=args.verbose,
    )
    if args.no_rainmeter:
        print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
