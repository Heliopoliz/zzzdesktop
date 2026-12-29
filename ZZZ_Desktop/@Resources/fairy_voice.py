"""Voice input, offline Vosk "Hi Fairy" wake-word daemon, and push-to-talk bridge."""

from __future__ import annotations

import argparse
import array
from collections import deque
import ctypes
import hashlib
import io
import json
import os
from pathlib import Path
import queue
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Iterator
import urllib.request
import wave
import zipfile

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import fairy_backend

SAMPLE_RATE = 16000
CHANNELS = 1
SAMPLE_WIDTH = 2
BLOCK_SAMPLES = 1600  # 100 ms chunks at 16 kHz

DEFAULT_WAKE_PHRASES: tuple[str, ...] = ("hi fairy", "hey fairy", "hello fairy", "ok fairy")
PHONETIC_WAKE_ALIASES: tuple[str, ...] = (
    "hi ferry",
    "hey ferry",
    "high fairy",
    "high ferry",
    "hello ferry",
)
DEFAULT_VOSK_MODEL_NAME = "vosk-model-small-en-us-0.15"
DEFAULT_VOSK_MODEL_URL = "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip"
DEFAULT_VOICE_PID_PATH = Path(tempfile.gettempdir()) / "zzz_fairy_voice.pid"
DEFAULT_PTT_LOCK_PATH = Path(tempfile.gettempdir()) / "zzz_fairy_voice_ptt.lock"

DEFAULT_PRE_SPEECH_TIMEOUT = 6.0
DEFAULT_SILENCE_SECONDS = 1.2
DEFAULT_MIN_SPEECH_SECONDS = 0.35
DEFAULT_MAX_RECORD_SECONDS = 12.0
DEFAULT_VAD_MIN_THRESHOLD = 0.004
DEFAULT_VAD_MAX_THRESHOLD = 0.05
DEFAULT_WAKE_ACK_TEXT = "我在"
WAKE_COOLDOWN_SECONDS = 1.5

_CHIME_TONES: dict[str, tuple[tuple[int, int], ...]] = {
    "wake": ((880, 55), (1320, 75)),
    "done": ((660, 65),),
    "cancel": ((420, 70),),
}
_PUNCT_RE = re.compile(r"[^a-z0-9\u4e00-\u9fff\s]+")
_ASCII_PHRASE_RE = re.compile(r"^[a-z0-9\s]+$")


def _normalize_phrase(text: str) -> str:
    cleaned = _PUNCT_RE.sub(" ", text.lower())
    return " ".join(cleaned.split())


def resolve_wake_phrases(explicit: str | None = None) -> list[str]:
    """Resolve wake phrases from CLI arg, FAIRY_WAKE_PHRASES env var, or defaults."""
    raw = explicit if explicit is not None else os.environ.get("FAIRY_WAKE_PHRASES", "")
    if raw.strip():
        phrases: list[str] = []
        for part in raw.split(","):
            norm = _normalize_phrase(part)
            if norm and norm not in phrases:
                phrases.append(norm)
        if phrases:
            return phrases
    return list(DEFAULT_WAKE_PHRASES)


def _expand_wake_phrases(phrases: list[str]) -> list[str]:
    expanded: list[str] = []
    include_aliases = any("fairy" in _normalize_phrase(p) for p in phrases)
    candidates = [*phrases, *(PHONETIC_WAKE_ALIASES if include_aliases else ())]
    for item in candidates:
        norm = _normalize_phrase(item)
        if norm and norm not in expanded:
            expanded.append(norm)
    return expanded


def build_vosk_grammar(phrases: list[str]) -> str:
    """Build a constrained JSON grammar string for fast, accurate Vosk wake spotting."""
    grammar = _expand_wake_phrases(phrases)
    if "[unk]" not in grammar:
        grammar.append("[unk]")
    return json.dumps(grammar, ensure_ascii=False)


def match_wake_phrase(text: str, phrases: list[str]) -> bool:
    """Return True if any configured wake phrase (or phonetic alias) appears in text."""
    norm_text = _normalize_phrase(text)
    if not norm_text:
        return False
    for phrase in _expand_wake_phrases(phrases):
        if _ASCII_PHRASE_RE.match(phrase):
            if re.search(rf"\b{re.escape(phrase)}\b", norm_text):
                return True
        elif phrase in norm_text:
            return True
    return False


def resolve_vosk_model_dir(explicit: str | None = None) -> Path:
    """Resolve local directory for the offline Vosk wake-word model."""
    override = (explicit or "").strip() or os.environ.get("FAIRY_VOSK_MODEL_PATH", "").strip()
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = Path(local_app_data) if local_app_data else (Path.home() / "AppData" / "Local")
        return base / "ZZZ_Desktop" / "models" / DEFAULT_VOSK_MODEL_NAME
    xdg_cache = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg_cache) if xdg_cache else (Path.home() / ".cache")
    return base / "zzz_desktop" / "models" / DEFAULT_VOSK_MODEL_NAME


def resolve_mic_device(explicit: str | None = None) -> int | str | None:
    """Resolve microphone device index/name from CLI arg or FAIRY_MIC_DEVICE env var."""
    raw = explicit if explicit is not None else os.environ.get("FAIRY_MIC_DEVICE", "")
    cleaned = str(raw).strip()
    if not cleaned:
        return None
    if cleaned.isdigit() or (cleaned.startswith("-") and cleaned[1:].isdigit()):
        return int(cleaned)
    return cleaned


def resolve_vad_threshold(explicit: float | None = None) -> float | None:
    """Resolve manual VAD RMS threshold, or None for adaptive calibration."""
    if explicit is not None:
        return max(0.001, float(explicit))
    raw = os.environ.get("FAIRY_VAD_THRESHOLD", "").strip()
    if not raw:
        return None
    try:
        return max(0.001, float(raw))
    except ValueError:
        return None


def is_chime_enabled(no_chime: bool = False) -> bool:
    """Return whether Windows feedback chimes are enabled."""
    if no_chime:
        return False
    mode = os.environ.get("FAIRY_CHIME", "on").strip().lower()
    return mode not in {"0", "false", "off", "no", "none", "disabled"}


def is_wake_ack_enabled(no_tts: bool = False) -> bool:
    """Return whether spoken wake acknowledgement is enabled."""
    if no_tts or not fairy_backend.is_tts_enabled():
        return False
    mode = os.environ.get("FAIRY_WAKE_ACK", "on").strip().lower()
    return mode not in {"0", "false", "off", "no", "none", "disabled"}


def resolve_wake_ack_text(explicit: str | None = None) -> str:
    """Resolve spoken wake acknowledgement phrase from arg, env var, or default."""
    return (explicit or "").strip() or os.environ.get("FAIRY_WAKE_ACK_TEXT", "").strip() or DEFAULT_WAKE_ACK_TEXT


def resolve_wake_ack_cache_dir(explicit: Path | None = None) -> Path:
    """Resolve local cache directory for pre-synthesized wake acknowledgement audio."""
    if explicit is not None:
        return Path(explicit)
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = Path(local_app_data) if local_app_data else (Path.home() / "AppData" / "Local")
        return base / "ZZZ_Desktop" / "cache"
    xdg_cache = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg_cache) if xdg_cache else (Path.home() / ".cache")
    return base / "zzz_desktop" / "cache"


def get_wake_ack_audio_path(
    text: str,
    *,
    voice: str,
    rate: str,
    pitch: str,
    cache_dir: Path | None = None,
) -> Path:
    """Compute deterministic cache MP3 path for a given wake-ack phrase and TTS config."""
    lead_ms = fairy_backend.resolve_tts_lead_silence_ms()
    digest = hashlib.sha256(f"v2|{text}|{voice}|{rate}|{pitch}|lead={lead_ms}".encode("utf-8")).hexdigest()[:12]
    return resolve_wake_ack_cache_dir(cache_dir) / f"wake_ack_{digest}.mp3"


def ensure_wake_ack_audio(
    text: str,
    *,
    voice: str,
    rate: str,
    pitch: str,
    cache_dir: Path | None = None,
    synthesizer: Callable[..., bool] | None = None,
) -> Path | None:
    """Return cached wake-ack MP3 path, synthesizing it once via edge-tts if missing."""
    target = get_wake_ack_audio_path(text, voice=voice, rate=rate, pitch=pitch, cache_dir=cache_dir)
    if target.is_file():
        try:
            if target.stat().st_size > 0:
                return target
        except OSError:
            pass

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.parent / f".{target.stem}.{os.getpid()}.tmp.mp3"
    synth = fairy_backend.synthesize_edge_tts if synthesizer is None else synthesizer
    try:
        ok = bool(synth(text, tmp_path, voice=voice, rate=rate, pitch=pitch))
        if ok and tmp_path.is_file() and tmp_path.stat().st_size > 0:
            os.replace(tmp_path, target)
            return target
    except Exception:
        pass
    try:
        tmp_path.unlink(missing_ok=True)
    except OSError:
        pass
    return None


def play_wake_ack(
    *,
    text: str | None = None,
    tts_enabled: bool | None = None,
    tts_voice: str | None = None,
    tts_rate: str | None = None,
    tts_pitch: str | None = None,
    chime_enabled: bool = True,
    rainmeter_exe: str | None = None,
    ring_config: str | None = None,
    notify_rainmeter: bool = True,
    cache_dir: Path | None = None,
    synthesizer: Callable[..., bool] | None = None,
    audio_player: Callable[..., bool] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> bool:
    """Speak cached wake acknowledgement ("我在") with Eye ripple, or fall back to blocking chime."""
    if tts_enabled is False:
        use_ack = False
    elif tts_enabled is True:
        use_ack = os.environ.get("FAIRY_WAKE_ACK", "on").strip().lower() not in {
            "0",
            "false",
            "off",
            "no",
            "none",
            "disabled",
        }
    else:
        use_ack = is_wake_ack_enabled()

    if use_ack:
        voice, rate, pitch = fairy_backend.resolve_tts_config(
            voice=tts_voice,
            rate=tts_rate,
            pitch=tts_pitch,
        )
        ack_text = resolve_wake_ack_text(text)
        mp3_path = ensure_wake_ack_audio(
            ack_text,
            voice=voice,
            rate=rate,
            pitch=pitch,
            cache_dir=cache_dir,
            synthesizer=synthesizer,
        )
        if mp3_path is not None:
            player = (
                audio_player
                if audio_player is not None
                else (fairy_backend._play_audio_windows_mci if sys.platform == "win32" else None)
            )
            if player is not None:
                if notify_rainmeter and ring_config:
                    fairy_backend.notify_rainmeter_ring(
                        rainmeter_exe,
                        ring_config,
                        state=2,
                        speak_ticks=120,
                    )
                played = False
                try:
                    played = bool(player(mp3_path))
                finally:
                    if notify_rainmeter and ring_config:
                        fairy_backend.notify_rainmeter_ring(
                            rainmeter_exe,
                            ring_config,
                            state=0,
                            speak_ticks=0,
                        )
                if played:
                    sleep_fn(0.25)
                    return True

    play_chime("wake", enabled=chime_enabled, blocking=True)
    if chime_enabled:
        sleep_fn(0.18)
    return False


def compute_rms_pcm16(pcm_bytes: bytes) -> float:
    """Return normalized RMS energy in [0.0, 1.0] for little-endian 16-bit PCM bytes."""
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable <= 0:
        return 0.0
    samples = array.array("h")
    samples.frombytes(pcm_bytes[:usable])
    if sys.byteorder != "little":
        samples.byteswap()
    if not samples:
        return 0.0
    sum_sq = sum(s * s for s in samples)
    return (sum_sq / len(samples)) ** 0.5 / 32768.0


def pcm16_to_wav_bytes(
    pcm_bytes: bytes,
    sample_rate: int = SAMPLE_RATE,
    channels: int = CHANNELS,
) -> bytes:
    """Wrap raw 16-bit PCM bytes into a standard RIFF WAV payload."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav_file:
        wav_file.setnchannels(channels)
        wav_file.setsampwidth(SAMPLE_WIDTH)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(pcm_bytes)
    return buf.getvalue()


def normalize_pcm16(
    pcm_bytes: bytes,
    *,
    target_peak: float = 0.80,
    max_gain: float = 16.0,
    min_peak: float = 0.005,
) -> tuple[bytes, float]:
    """Boost quiet int16 PCM recordings toward target_peak (capped by max_gain).

    Returns (normalized_pcm_bytes, applied_gain).
    """
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable <= 0:
        return b"", 1.0

    try:
        import numpy as np  # type: ignore[import-not-found]

        src = np.frombuffer(pcm_bytes[:usable], dtype="<i2").astype(np.float32)
        if src.size == 0:
            return b"", 1.0
        peak = float(np.max(np.abs(src))) / 32768.0
        if peak < min_peak or peak >= target_peak:
            return pcm_bytes[:usable], 1.0
        gain = min(max_gain, target_peak / peak)
        if gain <= 1.05:
            return pcm_bytes[:usable], 1.0
        dst = np.clip(np.rint(src * gain), -32768, 32767).astype("<i2")
        return dst.tobytes(), gain
    except ImportError:
        samples = array.array("h")
        samples.frombytes(pcm_bytes[:usable])
        if sys.byteorder != "little":
            samples.byteswap()
        if not samples:
            return b"", 1.0
        max_abs = max(abs(s) for s in samples)
        peak = max_abs / 32768.0
        if peak < min_peak or peak >= target_peak:
            return pcm_bytes[:usable], 1.0
        gain = min(max_gain, target_peak / peak)
        if gain <= 1.05:
            return pcm_bytes[:usable], 1.0
        out = array.array(
            "h",
            (max(-32768, min(32767, int(round(s * gain)))) for s in samples),
        )
        if sys.byteorder != "little":
            out.byteswap()
        return out.tobytes(), gain


def _save_debug_wav(wav_bytes: bytes, path: Path) -> bool:
    """Best-effort overwrite of last captured WAV clip for local Windows mic diagnostics."""
    try:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.parent / f".{target.stem}.{os.getpid()}.tmp.wav"
        tmp_path.write_bytes(wav_bytes)
        os.replace(tmp_path, target)
        return True
    except OSError:
        return False


def resample_pcm16(
    pcm_bytes: bytes,
    src_rate: int,
    dst_rate: int = SAMPLE_RATE,
) -> bytes:
    """Resample mono little-endian int16 PCM bytes from src_rate to dst_rate."""
    if src_rate <= 0 or dst_rate <= 0 or src_rate == dst_rate:
        return pcm_bytes
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable <= 0:
        return b""

    try:
        import numpy as np  # type: ignore[import-not-found]

        src = np.frombuffer(pcm_bytes[:usable], dtype="<i2").astype(np.float32)
        if src.size == 0:
            return b""
        # Simple moving-average low-pass filter when downsampling to reduce hiss aliasing.
        ratio = src_rate / dst_rate
        if ratio >= 2.0:
            win = max(2, int(round(ratio)))
            if src.size >= win:
                kernel = np.ones(win, dtype=np.float32) / float(win)
                src = np.convolve(src, kernel, mode="same")
        dst_len = max(1, int(round(src.size * (dst_rate / src_rate))))
        x_old = np.linspace(0.0, 1.0, num=src.size, endpoint=False)
        x_new = np.linspace(0.0, 1.0, num=dst_len, endpoint=False)
        dst = np.clip(np.rint(np.interp(x_new, x_old, src)), -32768, 32767).astype("<i2")
        return dst.tobytes()
    except ImportError:
        samples = array.array("h")
        samples.frombytes(pcm_bytes[:usable])
        if sys.byteorder != "little":
            samples.byteswap()
        n_src = len(samples)
        if n_src == 0:
            return b""
        n_dst = max(1, int(round(n_src * (dst_rate / src_rate))))
        ratio = src_rate / dst_rate
        win = int(round(ratio)) if ratio >= 2.0 else 1
        out = array.array("h")
        for i in range(n_dst):
            if win >= 2:
                start = int(round(i * ratio))
                end = min(n_src, max(start + 1, int(round((i + 1) * ratio))))
                val = sum(samples[start:end]) / float(max(1, end - start))
            else:
                pos = i * ratio
                idx = min(int(pos), n_src - 1)
                nxt = min(idx + 1, n_src - 1)
                frac = pos - idx
                val = samples[idx] * (1.0 - frac) + samples[nxt] * frac
            out.append(max(-32768, min(32767, int(round(val)))))
        if sys.byteorder != "little":
            out.byteswap()
        return out.tobytes()


def compute_adaptive_threshold(recent_rms: list[float] | deque[float]) -> float | None:
    """Estimate a personalized VAD threshold from room ambient RMS and wake-phrase RMS."""
    if len(recent_rms) < 4:
        return None
    vals = sorted(float(v) for v in recent_rms)
    ambient_rms = vals[len(vals) // 5]
    wake_rms = vals[min(len(vals) - 1, int(len(vals) * 0.9))]
    if wake_rms <= max(ambient_rms * 2.0, 0.002):
        return None
    candidate = max(
        ambient_rms * 1.8,
        min(wake_rms * 0.18, ambient_rms + (wake_rms - ambient_rms) * 0.20),
    )
    return max(0.002, min(DEFAULT_VAD_MAX_THRESHOLD, candidate))


def record_command_from_chunks(
    chunk_iter: Iterator[bytes],
    *,
    sample_rate: int = SAMPLE_RATE,
    chunk_duration: float = 0.1,
    threshold: float | None = None,
    pre_speech_timeout: float = DEFAULT_PRE_SPEECH_TIMEOUT,
    silence_seconds: float = DEFAULT_SILENCE_SECONDS,
    min_speech_seconds: float = DEFAULT_MIN_SPEECH_SECONDS,
    max_record_seconds: float = DEFAULT_MAX_RECORD_SECONDS,
    pre_roll_chunks: int = 6,
    normalize: bool = True,
    verbose: bool = False,
) -> bytes | None:
    """Capture a single spoken command from raw PCM16 chunks using hysteresis energy VAD."""
    if chunk_duration <= 0:
        raise ValueError("chunk_duration must be positive")

    pre_roll: deque[bytes] = deque(maxlen=max(1, pre_roll_chunks))
    recorded: list[bytes] = []
    calibration_rms: list[float] = []
    active_threshold = threshold
    sustain_threshold = (active_threshold * 0.65) if active_threshold is not None else None

    speech_started = False
    speech_chunks = 0
    silent_chunks = 0
    total_chunks = 0
    recorded_chunks = 0
    max_rms = 0.0

    max_pre_speech_chunks = max(1, int(round(pre_speech_timeout / chunk_duration)))
    silence_limit_chunks = max(1, int(round(silence_seconds / chunk_duration)))
    min_speech_chunks = max(1, int(round(min_speech_seconds / chunk_duration)))
    max_record_chunks = max(1, int(round(max_record_seconds / chunk_duration)))

    for chunk in chunk_iter:
        if not chunk:
            continue
        rms = compute_rms_pcm16(chunk)
        if rms > max_rms:
            max_rms = rms
        total_chunks += 1

        if not speech_started:
            pre_roll.append(chunk)
            if active_threshold is None:
                calibration_rms.append(rms)
                if len(calibration_rms) < 2:
                    continue
                noise_floor = min(calibration_rms)
                active_threshold = max(
                    DEFAULT_VAD_MIN_THRESHOLD,
                    noise_floor * 1.35,
                    min(DEFAULT_VAD_MAX_THRESHOLD, noise_floor * 1.8),
                )
                sustain_threshold = active_threshold * 0.65

            if rms >= active_threshold:
                speech_started = True
                recorded.extend(pre_roll)
                recorded_chunks = len(pre_roll)
                speech_chunks = 1
                silent_chunks = 0
                if recorded_chunks >= max_record_chunks:
                    break
            elif total_chunks >= max_pre_speech_chunks:
                break
        else:
            recorded.append(chunk)
            recorded_chunks += 1
            if sustain_threshold is not None and rms >= sustain_threshold:
                speech_chunks += 1
                silent_chunks = 0
            else:
                silent_chunks += 1
                if silent_chunks >= silence_limit_chunks:
                    if speech_chunks >= min_speech_chunks:
                        break
                    # Brief click or blip below min_speech_seconds: reset and keep listening.
                    speech_started = False
                    recorded.clear()
                    recorded_chunks = 0
                    speech_chunks = 0
                    silent_chunks = 0
                    pre_roll.clear()
                    if total_chunks >= max_pre_speech_chunks:
                        break
                    continue
            if recorded_chunks >= max_record_chunks:
                break

    captured = bool(speech_started and speech_chunks >= min_speech_chunks and recorded)
    if not captured:
        fairy_backend._log_verbose(
            verbose,
            f"vad onset={active_threshold or 0.0:.4f} sustain={sustain_threshold or 0.0:.4f} "
            f"max_rms={max_rms:.4f} speech_chunks={speech_chunks}/{min_speech_chunks} "
            f"total_chunks={total_chunks} captured=False",
        )
        return None

    raw_pcm = b"".join(recorded)
    gain = 1.0
    if normalize:
        raw_pcm, gain = normalize_pcm16(raw_pcm)
    duration_s = (len(raw_pcm) / 2.0) / float(sample_rate) if sample_rate > 0 else 0.0
    fairy_backend._log_verbose(
        verbose,
        f"vad onset={active_threshold or 0.0:.4f} sustain={sustain_threshold or 0.0:.4f} "
        f"max_rms={max_rms:.4f} speech_chunks={speech_chunks}/{min_speech_chunks} "
        f"total_chunks={total_chunks} duration={duration_s:.2f}s gain={gain:.2f}x captured=True",
    )
    return pcm16_to_wav_bytes(raw_pcm, sample_rate=sample_rate)


def _is_model_dir_ready(model_dir: Path) -> bool:
    if not model_dir.is_dir():
        return False
    if (model_dir / "am" / "final.mdl").is_file() or (model_dir / "conf" / "model.conf").is_file():
        return True
    try:
        return any(model_dir.iterdir())
    except OSError:
        return False


def safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    """Safely extract a zip archive while rejecting path traversal (zip-slip) entries."""
    dest_root = dest_dir.resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as archive:
        for member in archive.infolist():
            target = (dest_root / member.filename).resolve()
            try:
                target.relative_to(dest_root)
            except ValueError as exc:
                raise ValueError(f"Refusing unsafe zip member path: {member.filename!r}") from exc
        archive.extractall(dest_root)


def ensure_vosk_model(
    model_dir: Path | None = None,
    *,
    url: str = DEFAULT_VOSK_MODEL_URL,
    on_status: Callable[[str], None] | None = None,
) -> Path:
    """Ensure the offline Vosk wake-word model exists locally, downloading it on first use."""
    target_dir = Path(model_dir) if model_dir is not None else resolve_vosk_model_dir()
    if _is_model_dir_ready(target_dir):
        return target_dir

    if on_status is not None:
        on_status("[VOICE] 首次启用，正在下载离线唤醒模型 (~40MB)...")

    parent_dir = target_dir.parent
    parent_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix="vosk_model_", suffix=".zip", dir=str(parent_dir))
    os.close(fd)
    tmp_zip = Path(tmp_name)
    try:
        urllib.request.urlretrieve(url, str(tmp_zip))
        safe_extract_zip(tmp_zip, parent_dir)
    finally:
        try:
            tmp_zip.unlink(missing_ok=True)
        except OSError:
            pass

    if not _is_model_dir_ready(target_dir):
        raise RuntimeError(f"Vosk 模型解压后未找到预期目录：{target_dir}")
    return target_dir


def list_input_devices() -> list[dict[str, Any]]:
    """Return available audio input devices via sounddevice."""
    import sounddevice as sd  # type: ignore[import-not-found]

    devices = sd.query_devices()
    default_pair = getattr(sd.default, "device", (None, None))
    default_in = default_pair[0] if isinstance(default_pair, (list, tuple)) and default_pair else default_pair

    result: list[dict[str, Any]] = []
    for idx, info in enumerate(devices):
        if int(info.get("max_input_channels", 0)) > 0:
            result.append(
                {
                    "index": idx,
                    "name": str(info.get("name", f"Device {idx}")),
                    "default_samplerate": int(round(float(info.get("default_samplerate", SAMPLE_RATE)))),
                    "is_default": idx == default_in,
                }
            )
    return result


def play_chime(kind: str = "wake", *, enabled: bool = True, blocking: bool = False) -> None:
    """Play a brief confirmation tone on Windows (optionally blocking)."""
    if not enabled or sys.platform != "win32":
        return
    tones = _CHIME_TONES.get(kind, _CHIME_TONES["wake"])

    def _worker() -> None:
        try:
            import winsound

            for freq, dur in tones:
                winsound.Beep(freq, dur)
        except (ImportError, RuntimeError, OSError):
            pass

    if blocking:
        _worker()
    else:
        threading.Thread(target=_worker, daemon=True).start()


def _iter_mic_chunks(
    device: int | str | None,
    stop_event: threading.Event,
) -> Iterator[bytes]:
    """Yield 100 ms mono 16 kHz PCM16 chunks from the selected microphone."""
    import sounddevice as sd  # type: ignore[import-not-found]

    audio_queue: queue.Queue[bytes] = queue.Queue(maxsize=64)

    def _open_stream(stream_rate: int) -> Any:
        blocksize = max(1, int(round(stream_rate * (BLOCK_SAMPLES / SAMPLE_RATE))))

        def _callback(indata: Any, _frames: int, _time_info: Any, _status: Any) -> None:
            raw = bytes(indata)
            if stream_rate != SAMPLE_RATE:
                raw = resample_pcm16(raw, stream_rate, SAMPLE_RATE)
            try:
                audio_queue.put_nowait(raw)
            except queue.Full:
                try:
                    audio_queue.get_nowait()
                except queue.Empty:
                    pass
                try:
                    audio_queue.put_nowait(raw)
                except queue.Full:
                    pass

        return sd.RawInputStream(
            samplerate=stream_rate,
            blocksize=blocksize,
            device=device,
            dtype="int16",
            channels=CHANNELS,
            callback=_callback,
        )

    stream = None
    try:
        try:
            stream = _open_stream(SAMPLE_RATE)
        except Exception as exc:
            port_err = getattr(sd, "PortAudioError", None)
            if port_err is not None and not isinstance(exc, port_err):
                raise
            info = sd.query_devices(device, "input")
            fallback_rate = int(round(float(info.get("default_samplerate", SAMPLE_RATE))))
            if fallback_rate == SAMPLE_RATE:
                raise
            stream = _open_stream(fallback_rate)

        with stream:
            while not stop_event.is_set():
                try:
                    chunk = audio_queue.get(timeout=0.1)
                except queue.Empty:
                    continue
                yield chunk
    finally:
        pass


def is_pid_alive(pid: int) -> bool:
    """Return True if a live (non-zombie) process exists for pid."""
    if pid <= 0:
        return False
    try:
        import psutil  # type: ignore[import-not-found]

        if not psutil.pid_exists(pid):
            return False
        try:
            proc = psutil.Process(pid)
            return proc.status() != psutil.STATUS_ZOMBIE
        except Exception:
            return False
    except ImportError:
        pass

    if sys.platform == "win32":
        try:
            kernel32 = ctypes.windll.kernel32
            process_query_limited_info = 0x1000
            still_active = 259
            handle = kernel32.OpenProcess(process_query_limited_info, False, pid)
            if not handle:
                return False
            try:
                exit_code = ctypes.c_ulong(0)
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return False
                return exit_code.value == still_active
            finally:
                kernel32.CloseHandle(handle)
        except (AttributeError, OSError):
            return False

    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def get_running_listener_pid(pid_path: Path = DEFAULT_VOICE_PID_PATH) -> int | None:
    """Read and validate the wake-word daemon PID, removing stale PID files."""
    path = Path(pid_path)
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    try:
        pid = int(raw)
    except ValueError:
        path.unlink(missing_ok=True)
        return None
    if is_pid_alive(pid):
        return pid
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
    return None


def _emit_status(
    text: str,
    *,
    output_path: Path,
    rainmeter_exe: str | None,
    terminal_config: str | None,
    notify_rainmeter: bool,
    ring_config: str | None = None,
    ring_state: int | None = None,
    wake_active: bool | None = None,
    verbose: bool = False,
) -> None:
    if text:
        try:
            fairy_backend.atomic_write_text(output_path, text)
        except OSError:
            pass
    if notify_rainmeter:
        if wake_active is not None:
            fairy_backend.notify_rainmeter_voice_state(
                rainmeter_exe,
                terminal_config,
                wake_active=wake_active,
            )
        if ring_state is not None and ring_config is not None:
            fairy_backend.notify_rainmeter_ring(
                rainmeter_exe,
                ring_config,
                state=ring_state,
                speak_ticks=0,
            )
        fairy_backend.notify_rainmeter_terminal(rainmeter_exe, terminal_config)
    fairy_backend._log_verbose(verbose, text)


def _terminate_pid(pid: int) -> bool:
    try:
        import psutil  # type: ignore[import-not-found]

        proc = psutil.Process(pid)
        proc.terminate()
        try:
            proc.wait(timeout=3.0)
        except Exception:
            proc.kill()
        return True
    except ImportError:
        pass
    except Exception:
        return False

    if sys.platform == "win32":
        try:
            kernel32 = ctypes.windll.kernel32
            process_terminate = 0x0001
            handle = kernel32.OpenProcess(process_terminate, False, pid)
            if not handle:
                return False
            try:
                return bool(kernel32.TerminateProcess(handle, 0))
            finally:
                kernel32.CloseHandle(handle)
        except (AttributeError, OSError):
            return False

    try:
        os.kill(pid, signal.SIGTERM)
        return True
    except OSError:
        return False


def stop_listener(
    pid_path: Path = DEFAULT_VOICE_PID_PATH,
    *,
    rainmeter_exe: str | None = None,
    terminal_config: str | None = fairy_backend.DEFAULT_TERMINAL_CONFIG,
    output_path: Path | None = None,
    notify_rainmeter: bool = True,
    verbose: bool = False,
) -> bool:
    """Stop any running wake-word daemon and reset the terminal wake button."""
    target_output = Path(output_path) if output_path is not None else fairy_backend.DEFAULT_OUTPUT_PATH
    pid = get_running_listener_pid(pid_path)
    stopped = False
    if pid is not None:
        stopped = _terminate_pid(pid)
        try:
            Path(pid_path).unlink(missing_ok=True)
        except OSError:
            pass
    _emit_status(
        "[VOICE] 语音唤醒已关闭。",
        output_path=target_output,
        rainmeter_exe=rainmeter_exe,
        terminal_config=terminal_config,
        notify_rainmeter=notify_rainmeter,
        wake_active=False,
        verbose=verbose,
    )
    return stopped


def _build_vosk_recognizer(model_dir: Path, phrases: list[str]) -> Any:
    from vosk import KaldiRecognizer, Model, SetLogLevel  # type: ignore[import-not-found]

    SetLogLevel(-1)
    model = Model(str(model_dir))
    return KaldiRecognizer(model, SAMPLE_RATE, build_vosk_grammar(phrases))


def _extract_vosk_text(raw_json: str) -> str:
    try:
        data = json.loads(raw_json)
    except (TypeError, ValueError):
        return ""
    if not isinstance(data, dict):
        return ""
    return str(data.get("text") or data.get("partial") or "")


def run_push_to_talk(
    *,
    device: int | str | None = None,
    vad_threshold: float | None = None,
    silence_seconds: float = DEFAULT_SILENCE_SECONDS,
    max_record_seconds: float = DEFAULT_MAX_RECORD_SECONDS,
    pre_speech_timeout: float = DEFAULT_PRE_SPEECH_TIMEOUT,
    chime_enabled: bool | None = None,
    ptt_lock_path: Path = DEFAULT_PTT_LOCK_PATH,
    output_path: Path | None = None,
    rainmeter_exe: str | None = None,
    ring_config: str | None = fairy_backend.DEFAULT_RING_CONFIG,
    terminal_config: str | None = fairy_backend.DEFAULT_TERMINAL_CONFIG,
    notify_rainmeter: bool = True,
    model: str | None = None,
    fallback_models: list[str] | tuple[str, ...] | None = None,
    thinking_level: str | None = None,
    tts_enabled: bool | None = None,
    tts_voice: str | None = None,
    tts_rate: str | None = None,
    tts_pitch: str | None = None,
    verbose: bool = False,
    chunk_stream_factory: Callable[[int | str | None, threading.Event], Iterator[bytes]] | None = None,
    ask_audio_fn: Callable[..., str] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> str:
    """Record one spoken command from the mic, pause wake daemon via lock, and ask Fairy."""
    target_output = Path(output_path) if output_path is not None else fairy_backend.DEFAULT_OUTPUT_PATH
    lock_path = Path(ptt_lock_path)
    resolved_device = resolve_mic_device() if device is None else device
    resolved_threshold = resolve_vad_threshold(vad_threshold)
    use_chime = is_chime_enabled() if chime_enabled is None else chime_enabled
    stream_factory = _iter_mic_chunks if chunk_stream_factory is None else chunk_stream_factory
    submit_audio = fairy_backend.ask_fairy_audio if ask_audio_fn is None else ask_audio_fn

    lock_created = False
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path.write_text(str(os.getpid()), encoding="utf-8")
        lock_created = True
    except OSError:
        pass

    stop_event = threading.Event()
    chunk_iter: Iterator[bytes] | None = None
    try:
        _emit_status(
            "[VOICE] 正在聆听，请说出指令...",
            output_path=target_output,
            rainmeter_exe=rainmeter_exe,
            terminal_config=terminal_config,
            notify_rainmeter=notify_rainmeter,
            verbose=verbose,
        )
        play_chime("wake", enabled=use_chime, blocking=True)
        if use_chime:
            sleep_fn(0.18)
        chunk_iter = iter(stream_factory(resolved_device, stop_event))
        wav_bytes = record_command_from_chunks(
            chunk_iter,
            sample_rate=SAMPLE_RATE,
            threshold=resolved_threshold,
            pre_speech_timeout=pre_speech_timeout,
            silence_seconds=silence_seconds,
            max_record_seconds=max_record_seconds,
            verbose=verbose,
        )
        stop_event.set()
    except ImportError as exc:
        msg = f"[警告] 缺少语音输入依赖（sounddevice/numpy）：{exc}"
        _emit_status(
            msg,
            output_path=target_output,
            rainmeter_exe=rainmeter_exe,
            terminal_config=terminal_config,
            notify_rainmeter=notify_rainmeter,
            ring_config=ring_config,
            ring_state=0,
            verbose=verbose,
        )
        return msg
    except Exception as exc:
        msg = f"[警告] 麦克风采集失败：{exc}"
        _emit_status(
            msg,
            output_path=target_output,
            rainmeter_exe=rainmeter_exe,
            terminal_config=terminal_config,
            notify_rainmeter=notify_rainmeter,
            ring_config=ring_config,
            ring_state=0,
            verbose=verbose,
        )
        return msg
    finally:
        stop_event.set()
        if chunk_iter is not None and hasattr(chunk_iter, "close"):
            try:
                chunk_iter.close()
            except Exception:
                pass
        if lock_created:
            try:
                lock_path.unlink(missing_ok=True)
            except OSError:
                pass

    if not wav_bytes:
        play_chime("cancel", enabled=use_chime)
        msg = "[VOICE] 未检测到有效语音，已返回待命。"
        _emit_status(
            msg,
            output_path=target_output,
            rainmeter_exe=rainmeter_exe,
            terminal_config=terminal_config,
            notify_rainmeter=notify_rainmeter,
            ring_config=ring_config,
            ring_state=0,
            verbose=verbose,
        )
        return msg

    if chunk_stream_factory is None and os.environ.get("FAIRY_DEBUG_AUDIO", "on").strip().lower() not in {
        "0",
        "false",
        "off",
        "no",
        "none",
        "disabled",
    }:
        dbg_path = resolve_wake_ack_cache_dir() / "last_command.wav"
        if _save_debug_wav(wav_bytes, dbg_path):
            fairy_backend._log_verbose(verbose, f"saved debug wav={dbg_path} bytes={len(wav_bytes)}")

    play_chime("done", enabled=use_chime)
    _emit_status(
        "[VOICE] 正在解析指令...",
        output_path=target_output,
        rainmeter_exe=rainmeter_exe,
        terminal_config=terminal_config,
        notify_rainmeter=notify_rainmeter,
        ring_config=ring_config,
        ring_state=1,
        verbose=verbose,
    )
    return submit_audio(
        wav_bytes,
        mime_type="audio/wav",
        output_path=target_output,
        rainmeter_exe=rainmeter_exe,
        ring_config=ring_config,
        terminal_config=terminal_config,
        notify_rainmeter=notify_rainmeter,
        model=model,
        fallback_models=fallback_models,
        thinking_level=thinking_level,
        tts_enabled=tts_enabled,
        tts_voice=tts_voice,
        tts_rate=tts_rate,
        tts_pitch=tts_pitch,
        verbose=verbose,
    )


def run_wake_daemon(
    *,
    device: int | str | None = None,
    wake_phrases: list[str] | None = None,
    vosk_model_dir: Path | None = None,
    vad_threshold: float | None = None,
    silence_seconds: float = DEFAULT_SILENCE_SECONDS,
    max_record_seconds: float = DEFAULT_MAX_RECORD_SECONDS,
    pre_speech_timeout: float = DEFAULT_PRE_SPEECH_TIMEOUT,
    chime_enabled: bool | None = None,
    pid_path: Path = DEFAULT_VOICE_PID_PATH,
    ptt_lock_path: Path = DEFAULT_PTT_LOCK_PATH,
    output_path: Path | None = None,
    rainmeter_exe: str | None = None,
    ring_config: str | None = fairy_backend.DEFAULT_RING_CONFIG,
    terminal_config: str | None = fairy_backend.DEFAULT_TERMINAL_CONFIG,
    notify_rainmeter: bool = True,
    model: str | None = None,
    fallback_models: list[str] | tuple[str, ...] | None = None,
    thinking_level: str | None = None,
    tts_enabled: bool | None = None,
    tts_voice: str | None = None,
    tts_rate: str | None = None,
    tts_pitch: str | None = None,
    verbose: bool = False,
    stop_event: threading.Event | None = None,
    chunk_stream_factory: Callable[[int | str | None, threading.Event], Iterator[bytes]] | None = None,
    recognizer: Any | None = None,
    model_loader: Callable[[Path], Path] | None = None,
    ask_audio_fn: Callable[..., str] | None = None,
    wake_ack_fn: Callable[[], bool] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
    """Run the continuous offline Vosk wake-word listener loop."""
    target_output = Path(output_path) if output_path is not None else fairy_backend.DEFAULT_OUTPUT_PATH
    pid_file = Path(pid_path)
    lock_file = Path(ptt_lock_path)
    existing_pid = get_running_listener_pid(pid_file)
    if existing_pid is not None and existing_pid != os.getpid():
        fairy_backend._log_verbose(verbose, f"wake daemon already running (pid={existing_pid})")
        return 0

    phrases = wake_phrases if wake_phrases is not None else resolve_wake_phrases()
    resolved_device = resolve_mic_device() if device is None else device
    resolved_threshold = resolve_vad_threshold(vad_threshold)
    use_chime = is_chime_enabled() if chime_enabled is None else chime_enabled
    outer_stop = stop_event if stop_event is not None else threading.Event()
    stream_factory = _iter_mic_chunks if chunk_stream_factory is None else chunk_stream_factory
    submit_audio = fairy_backend.ask_fairy_audio if ask_audio_fn is None else ask_audio_fn

    def _default_wake_ack() -> bool:
        return play_wake_ack(
            tts_enabled=tts_enabled,
            tts_voice=tts_voice,
            tts_rate=tts_rate,
            tts_pitch=tts_pitch,
            chime_enabled=use_chime,
            rainmeter_exe=rainmeter_exe,
            ring_config=ring_config,
            notify_rainmeter=notify_rainmeter,
            sleep_fn=sleep_fn,
        )

    ack_fn = _default_wake_ack if wake_ack_fn is None else wake_ack_fn

    def _status_cb(text: str) -> None:
        _emit_status(
            text,
            output_path=target_output,
            rainmeter_exe=rainmeter_exe,
            terminal_config=terminal_config,
            notify_rainmeter=notify_rainmeter,
            verbose=verbose,
        )

    def _handle_signal(_signum: int, _frame: Any) -> None:
        outer_stop.set()

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _handle_signal)
            except (ValueError, OSError):
                pass

    pid_file.parent.mkdir(parents=True, exist_ok=True)
    pid_file.write_text(str(os.getpid()), encoding="utf-8")

    try:
        active_recognizer = recognizer
        if active_recognizer is None:
            target_model_dir = Path(vosk_model_dir) if vosk_model_dir is not None else resolve_vosk_model_dir()
            if model_loader is not None:
                model_path = model_loader(target_model_dir)
            else:
                model_path = ensure_vosk_model(target_model_dir, on_status=_status_cb)
            active_recognizer = _build_vosk_recognizer(model_path, phrases)

        if wake_ack_fn is None and tts_enabled is not False and is_wake_ack_enabled(no_tts=(tts_enabled is False)):
            def _prewarm_ack() -> None:
                try:
                    voice, rate, pitch = fairy_backend.resolve_tts_config(
                        voice=tts_voice,
                        rate=tts_rate,
                        pitch=tts_pitch,
                    )
                    ensure_wake_ack_audio(
                        resolve_wake_ack_text(),
                        voice=voice,
                        rate=rate,
                        pitch=pitch,
                    )
                except Exception:
                    pass

            threading.Thread(target=_prewarm_ack, daemon=True).start()

        _emit_status(
            '[VOICE] 语音唤醒已开启，说 "Hi Fairy" 唤醒。',
            output_path=target_output,
            rainmeter_exe=rainmeter_exe,
            terminal_config=terminal_config,
            notify_rainmeter=notify_rainmeter,
            wake_active=True,
            verbose=verbose,
        )

        last_wake_time = 0.0
        while not outer_stop.is_set():
            if lock_file.exists():
                sleep_fn(0.2)
                continue

            session_stop = threading.Event()
            wav_to_send: bytes | None = None
            wake_triggered = False
            detected_threshold: float | None = resolved_threshold
            recent_rms: deque[float] = deque(maxlen=40)
            chunk_iter: Iterator[bytes] | None = None
            try:
                chunk_iter = iter(stream_factory(resolved_device, session_stop))
                for chunk in chunk_iter:
                    if outer_stop.is_set() or lock_file.exists():
                        break
                    if not chunk:
                        continue
                    recent_rms.append(compute_rms_pcm16(chunk))
                    accepted = active_recognizer.AcceptWaveform(chunk)
                    raw_text = active_recognizer.Result() if accepted else active_recognizer.PartialResult()
                    transcript = _extract_vosk_text(raw_text)
                    if not match_wake_phrase(transcript, phrases):
                        continue
                    now = time.monotonic()
                    if last_wake_time > 0.0 and (now - last_wake_time) < WAKE_COOLDOWN_SECONDS:
                        continue
                    last_wake_time = now
                    wake_triggered = True
                    detected_threshold = (
                        resolved_threshold
                        if resolved_threshold is not None
                        else compute_adaptive_threshold(recent_rms)
                    )
                    fairy_backend._log_verbose(
                        verbose,
                        f"wake triggered transcript={transcript!r} "
                        f"adaptive_threshold={detected_threshold}",
                    )
                    if hasattr(active_recognizer, "Reset"):
                        active_recognizer.Reset()
                    break
                else:
                    if chunk_stream_factory is not None:
                        break
            finally:
                session_stop.set()
                if chunk_iter is not None and hasattr(chunk_iter, "close"):
                    try:
                        chunk_iter.close()
                    except Exception:
                        pass

            if outer_stop.is_set():
                break

            if wake_triggered and not lock_file.exists():
                _status_cb("[VOICE] 我在，请说出指令...")
                ack_fn()
                if outer_stop.is_set() or lock_file.exists():
                    break
                record_stop = threading.Event()
                record_iter: Iterator[bytes] | None = None
                try:
                    record_iter = iter(stream_factory(resolved_device, record_stop))
                    wav_to_send = record_command_from_chunks(
                        record_iter,
                        sample_rate=SAMPLE_RATE,
                        threshold=detected_threshold,
                        pre_speech_timeout=pre_speech_timeout,
                        silence_seconds=silence_seconds,
                        max_record_seconds=max_record_seconds,
                        verbose=verbose,
                    )
                finally:
                    record_stop.set()
                    if record_iter is not None and hasattr(record_iter, "close"):
                        try:
                            record_iter.close()
                        except Exception:
                            pass

            if outer_stop.is_set():
                break

            if wav_to_send is not None:
                if chunk_stream_factory is None and os.environ.get("FAIRY_DEBUG_AUDIO", "on").strip().lower() not in {
                    "0",
                    "false",
                    "off",
                    "no",
                    "none",
                    "disabled",
                }:
                    dbg_path = resolve_wake_ack_cache_dir() / "last_command.wav"
                    if _save_debug_wav(wav_to_send, dbg_path):
                        fairy_backend._log_verbose(verbose, f"saved debug wav={dbg_path} bytes={len(wav_to_send)}")
                play_chime("done", enabled=use_chime)
                _emit_status(
                    "[VOICE] 正在解析指令...",
                    output_path=target_output,
                    rainmeter_exe=rainmeter_exe,
                    terminal_config=terminal_config,
                    notify_rainmeter=notify_rainmeter,
                    ring_config=ring_config,
                    ring_state=1,
                    verbose=verbose,
                )
                submit_audio(
                    wav_to_send,
                    mime_type="audio/wav",
                    output_path=target_output,
                    rainmeter_exe=rainmeter_exe,
                    ring_config=ring_config,
                    terminal_config=terminal_config,
                    notify_rainmeter=notify_rainmeter,
                    model=model,
                    fallback_models=fallback_models,
                    thinking_level=thinking_level,
                    tts_enabled=tts_enabled,
                    tts_voice=tts_voice,
                    tts_rate=tts_rate,
                    tts_pitch=tts_pitch,
                    verbose=verbose,
                )
                if not outer_stop.is_set():
                    sleep_fn(0.4)
                if hasattr(active_recognizer, "Reset"):
                    active_recognizer.Reset()
            elif wake_triggered and not lock_file.exists():
                play_chime("cancel", enabled=use_chime)
                _emit_status(
                    "[VOICE] 未检测到有效语音，已返回待命。",
                    output_path=target_output,
                    rainmeter_exe=rainmeter_exe,
                    terminal_config=terminal_config,
                    notify_rainmeter=notify_rainmeter,
                    ring_config=ring_config,
                    ring_state=0,
                    verbose=verbose,
                )
                last_wake_time = 0.0
    except ImportError as exc:
        _emit_status(
            f"[警告] 缺少语音唤醒依赖（vosk/sounddevice/numpy）：{exc}",
            output_path=target_output,
            rainmeter_exe=rainmeter_exe,
            terminal_config=terminal_config,
            notify_rainmeter=notify_rainmeter,
            wake_active=False,
            verbose=verbose,
        )
        return 1
    except Exception as exc:
        _emit_status(
            f"[警告] 语音唤醒启动失败：{exc}",
            output_path=target_output,
            rainmeter_exe=rainmeter_exe,
            terminal_config=terminal_config,
            notify_rainmeter=notify_rainmeter,
            wake_active=False,
            verbose=verbose,
        )
        return 1
    finally:
        try:
            current = pid_file.read_text(encoding="utf-8").strip()
            if current == str(os.getpid()):
                pid_file.unlink(missing_ok=True)
        except OSError:
            pass
        if notify_rainmeter:
            fairy_backend.notify_rainmeter_voice_state(
                rainmeter_exe,
                terminal_config,
                wake_active=False,
            )
    return 0


def toggle_listener(
    *,
    pid_path: Path = DEFAULT_VOICE_PID_PATH,
    forwarded_args: list[str] | None = None,
    rainmeter_exe: str | None = None,
    terminal_config: str | None = fairy_backend.DEFAULT_TERMINAL_CONFIG,
    output_path: Path | None = None,
    notify_rainmeter: bool = True,
    verbose: bool = False,
    spawner: Callable[..., Any] | None = None,
) -> int:
    """Stop the wake-word daemon if running, otherwise start it detached."""
    if get_running_listener_pid(pid_path) is not None:
        stop_listener(
            pid_path=pid_path,
            rainmeter_exe=rainmeter_exe,
            terminal_config=terminal_config,
            output_path=output_path,
            notify_rainmeter=notify_rainmeter,
            verbose=verbose,
        )
        return 0

    cmd = [sys.executable, str(Path(__file__).resolve()), "--daemon", *(forwarded_args or [])]
    popen_kwargs: dict[str, Any] = {
        "shell": False,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if sys.platform == "win32":
        flags = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
        popen_kwargs["creationflags"] = flags
    else:
        popen_kwargs["start_new_session"] = True

    launch = subprocess.Popen if spawner is None else spawner
    launch(cmd, **popen_kwargs)
    if notify_rainmeter:
        fairy_backend.notify_rainmeter_voice_state(
            rainmeter_exe,
            terminal_config,
            wake_active=True,
        )
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="ZZZ Desktop Fairy voice input & wake-word bridge")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--list-devices", action="store_true", help="List microphone input devices and exit")
    mode.add_argument("--once", action="store_true", help="Record one voice command (push-to-talk) and send to Fairy")
    mode.add_argument("--daemon", action="store_true", help='Run continuous offline Vosk "Hi Fairy" wake-word listener')
    mode.add_argument("--toggle", action="store_true", help="Start wake-word daemon if stopped, or stop it if running")
    mode.add_argument("--stop", action="store_true", help="Stop any running wake-word daemon and exit")
    mode.add_argument("--status", action="store_true", help="Print wake-word daemon status and exit")

    parser.add_argument("--device", default=None, help="Microphone device index or name (or FAIRY_MIC_DEVICE)")
    parser.add_argument("--wake-phrases", default=None, help="Comma-separated wake phrases (or FAIRY_WAKE_PHRASES)")
    parser.add_argument("--vosk-model", default=None, help="Path to offline Vosk model directory (or FAIRY_VOSK_MODEL_PATH)")
    parser.add_argument("--vad-threshold", type=float, default=None, help="Manual RMS threshold (default: auto-calibrate)")
    parser.add_argument("--silence-seconds", type=float, default=DEFAULT_SILENCE_SECONDS, help="Silence duration to end recording")
    parser.add_argument("--max-seconds", type=float, default=DEFAULT_MAX_RECORD_SECONDS, help="Maximum recording length in seconds")
    parser.add_argument("--no-chime", action="store_true", help="Disable Windows confirmation chimes")

    parser.add_argument("--rainmeter-exe", default=None, help="Path to Rainmeter.exe")
    parser.add_argument("--ring-config", default=fairy_backend.DEFAULT_RING_CONFIG, help="Rainmeter config name for Fairy_Core_Ring.ini")
    parser.add_argument("--terminal-config", default=fairy_backend.DEFAULT_TERMINAL_CONFIG, help="Rainmeter config name for Fairy_Terminal.ini")
    parser.add_argument("--output", default=str(fairy_backend.DEFAULT_OUTPUT_PATH), help="Path to fairy_output.txt")
    parser.add_argument("--model", default=None, help="Gemini model ID override")
    parser.add_argument("--fallback-models", default=None, help="Comma-separated fallback model IDs (or 'none')")
    parser.add_argument("--thinking-level", default=None, help="Thinking level: minimal|low|medium|high|xhigh|default")
    parser.add_argument("--no-tts", action="store_true", help="Disable edge-tts voice playback")
    parser.add_argument("--tts-voice", default=None, help="edge-tts voice name override")
    parser.add_argument("--tts-rate", default=None, help="edge-tts speech rate override")
    parser.add_argument("--tts-pitch", default=None, help="edge-tts pitch override")
    parser.add_argument("--no-rainmeter", action="store_true", help="Disable sending Rainmeter bangs")
    parser.add_argument("-v", "--verbose", action="store_true", help="Print diagnostics to stderr")
    return parser


def _collect_forwarded_daemon_args(args: argparse.Namespace) -> list[str]:
    forwarded: list[str] = []
    if args.device is not None:
        forwarded.extend(["--device", str(args.device)])
    if args.wake_phrases is not None:
        forwarded.extend(["--wake-phrases", args.wake_phrases])
    if args.vosk_model is not None:
        forwarded.extend(["--vosk-model", args.vosk_model])
    if args.vad_threshold is not None:
        forwarded.extend(["--vad-threshold", str(args.vad_threshold)])
    if args.silence_seconds != DEFAULT_SILENCE_SECONDS:
        forwarded.extend(["--silence-seconds", str(args.silence_seconds)])
    if args.max_seconds != DEFAULT_MAX_RECORD_SECONDS:
        forwarded.extend(["--max-seconds", str(args.max_seconds)])
    if args.no_chime:
        forwarded.append("--no-chime")
    if args.rainmeter_exe is not None:
        forwarded.extend(["--rainmeter-exe", args.rainmeter_exe])
    if args.ring_config != fairy_backend.DEFAULT_RING_CONFIG:
        forwarded.extend(["--ring-config", args.ring_config])
    if args.terminal_config != fairy_backend.DEFAULT_TERMINAL_CONFIG:
        forwarded.extend(["--terminal-config", args.terminal_config])
    if args.output != str(fairy_backend.DEFAULT_OUTPUT_PATH):
        forwarded.extend(["--output", args.output])
    if args.model is not None:
        forwarded.extend(["--model", args.model])
    if args.fallback_models is not None:
        forwarded.extend(["--fallback-models", args.fallback_models])
    if args.thinking_level is not None:
        forwarded.extend(["--thinking-level", args.thinking_level])
    if args.no_tts:
        forwarded.append("--no-tts")
    if args.tts_voice is not None:
        forwarded.extend(["--tts-voice", args.tts_voice])
    if args.tts_rate is not None:
        forwarded.extend(["--tts-rate", args.tts_rate])
    if args.tts_pitch is not None:
        forwarded.extend(["--tts-pitch", args.tts_pitch])
    if args.no_rainmeter:
        forwarded.append("--no-rainmeter")
    if args.verbose:
        forwarded.append("--verbose")
    return forwarded


def main(argv: list[str] | None = None) -> int:
    fairy_backend._configure_stdio_utf8()
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.list_devices:
        try:
            devices = list_input_devices()
        except ImportError as exc:
            print(f"[警告] 缺少依赖 sounddevice：{exc}", file=sys.stderr)
            return 1
        except Exception as exc:
            print(f"[警告] 无法枚举麦克风设备：{exc}", file=sys.stderr)
            return 1
        for dev in devices:
            marker = "*" if dev["is_default"] else " "
            print(f"[{marker}] {dev['index']}: {dev['name']} ({dev['default_samplerate']} Hz)")
        return 0

    if args.status:
        pid = get_running_listener_pid()
        if pid is not None:
            print(f"RUNNING (pid={pid})")
        else:
            print("STOPPED")
        return 0

    if args.stop:
        stop_listener(
            rainmeter_exe=args.rainmeter_exe,
            terminal_config=args.terminal_config,
            output_path=Path(args.output),
            notify_rainmeter=not args.no_rainmeter,
            verbose=args.verbose,
        )
        return 0

    if args.toggle:
        return toggle_listener(
            forwarded_args=_collect_forwarded_daemon_args(args),
            rainmeter_exe=args.rainmeter_exe,
            terminal_config=args.terminal_config,
            output_path=Path(args.output),
            notify_rainmeter=not args.no_rainmeter,
            verbose=args.verbose,
        )

    fallback_models = (
        fairy_backend._parse_fallback_models_str(args.fallback_models)
        if args.fallback_models is not None
        else None
    )

    if args.daemon:
        return run_wake_daemon(
            device=resolve_mic_device(args.device),
            wake_phrases=resolve_wake_phrases(args.wake_phrases),
            vosk_model_dir=resolve_vosk_model_dir(args.vosk_model),
            vad_threshold=args.vad_threshold,
            silence_seconds=args.silence_seconds,
            max_record_seconds=args.max_seconds,
            chime_enabled=False if args.no_chime else None,
            output_path=Path(args.output),
            rainmeter_exe=args.rainmeter_exe,
            ring_config=args.ring_config,
            terminal_config=args.terminal_config,
            notify_rainmeter=not args.no_rainmeter,
            model=args.model,
            fallback_models=fallback_models,
            thinking_level=args.thinking_level,
            tts_enabled=False if args.no_tts else None,
            tts_voice=args.tts_voice,
            tts_rate=args.tts_rate,
            tts_pitch=args.tts_pitch,
            verbose=args.verbose,
        )

    # Default action when invoked with --once or no mode flag: push-to-talk once.
    output = run_push_to_talk(
        device=resolve_mic_device(args.device),
        vad_threshold=args.vad_threshold,
        silence_seconds=args.silence_seconds,
        max_record_seconds=args.max_seconds,
        chime_enabled=False if args.no_chime else None,
        output_path=Path(args.output),
        rainmeter_exe=args.rainmeter_exe,
        ring_config=args.ring_config,
        terminal_config=args.terminal_config,
        notify_rainmeter=not args.no_rainmeter,
        model=args.model,
        fallback_models=fallback_models,
        thinking_level=args.thinking_level,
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
