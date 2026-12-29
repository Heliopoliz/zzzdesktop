"""Unit tests for ZZZ_Desktop/@Resources/fairy_voice.py."""

from __future__ import annotations

import array
import contextlib
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock
import wave
import zipfile

REPO_ROOT = Path(__file__).resolve().parent.parent
VOICE_PATH = REPO_ROOT / "ZZZ_Desktop" / "@Resources" / "fairy_voice.py"


def _load_voice():
    spec = importlib.util.spec_from_file_location("fairy_voice", VOICE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


voice = _load_voice()


def _make_pcm_chunk(amplitude: int, num_samples: int = voice.BLOCK_SAMPLES, freq_hz: float = 440.0) -> bytes:
    samples = array.array("h")
    if amplitude == 0:
        samples.extend([0] * num_samples)
    else:
        for i in range(num_samples):
            val = int(round(amplitude * math.sin(2.0 * math.pi * freq_hz * i / voice.SAMPLE_RATE)))
            samples.append(max(-32768, min(32767, val)))
    if sys.byteorder != "little":
        samples.byteswap()
    return samples.tobytes()


class AudioDspAndVadTests(unittest.TestCase):
    def test_compute_rms_pcm16_silence_and_tone(self):
        self.assertEqual(voice.compute_rms_pcm16(b""), 0.0)
        self.assertEqual(voice.compute_rms_pcm16(_make_pcm_chunk(0)), 0.0)

        loud = _make_pcm_chunk(16384)
        rms = voice.compute_rms_pcm16(loud)
        self.assertAlmostEqual(rms, 0.5 / math.sqrt(2.0), places=2)

    def test_pcm16_to_wav_bytes_roundtrip(self):
        pcm = _make_pcm_chunk(8000, num_samples=800)
        wav_bytes = voice.pcm16_to_wav_bytes(pcm, sample_rate=16000, channels=1)
        self.assertTrue(wav_bytes.startswith(b"RIFF"))

        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            self.assertEqual(wf.getnchannels(), 1)
            self.assertEqual(wf.getsampwidth(), 2)
            self.assertEqual(wf.getframerate(), 16000)
            self.assertEqual(wf.getnframes(), 800)
            self.assertEqual(wf.readframes(800), pcm)

    def test_resample_pcm16_48k_to_16k(self):
        pcm_48k = _make_pcm_chunk(10000, num_samples=4800)
        pcm_16k = voice.resample_pcm16(pcm_48k, 48000, 16000)
        self.assertEqual(len(pcm_16k), 1600 * 2)
        self.assertGreater(voice.compute_rms_pcm16(pcm_16k), 0.1)
        self.assertEqual(voice.resample_pcm16(pcm_16k, 16000, 16000), pcm_16k)

    def test_record_command_speech_then_silence_with_preroll(self):
        quiet = _make_pcm_chunk(100)
        speech = _make_pcm_chunk(8000)
        chunks = [quiet] * 4 + [speech] * 5 + [quiet] * 20

        wav_bytes = voice.record_command_from_chunks(
            iter(chunks),
            chunk_duration=0.1,
            threshold=0.05,
            pre_speech_timeout=2.0,
            silence_seconds=0.5,
            min_speech_seconds=0.3,
            max_record_seconds=5.0,
            pre_roll_chunks=3,
        )
        self.assertIsNotNone(wav_bytes)
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            # 3 pre-roll chunks (including first speech chunk) + 4 more speech + 5 silence = 12 chunks
            self.assertEqual(wf.getnframes(), 12 * voice.BLOCK_SAMPLES)

    def test_record_command_pure_silence_times_out(self):
        quiet = _make_pcm_chunk(50)
        wav_bytes = voice.record_command_from_chunks(
            iter([quiet] * 50),
            chunk_duration=0.1,
            threshold=0.05,
            pre_speech_timeout=1.0,
            silence_seconds=0.5,
            min_speech_seconds=0.25,
        )
        self.assertIsNone(wav_bytes)

    def test_record_command_rejects_brief_click(self):
        quiet = _make_pcm_chunk(50)
        click = _make_pcm_chunk(12000)
        chunks = [quiet] * 2 + [click] + [quiet] * 10
        wav_bytes = voice.record_command_from_chunks(
            iter(chunks),
            chunk_duration=0.1,
            threshold=0.05,
            silence_seconds=0.4,
            min_speech_seconds=0.3,
        )
        self.assertIsNone(wav_bytes)

    def test_record_command_caps_at_max_record_seconds(self):
        speech = _make_pcm_chunk(9000)
        wav_bytes = voice.record_command_from_chunks(
            iter([speech] * 50),
            chunk_duration=0.1,
            threshold=0.05,
            max_record_seconds=1.0,
            min_speech_seconds=0.2,
            pre_roll_chunks=2,
        )
        self.assertIsNotNone(wav_bytes)
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            self.assertEqual(wf.getnframes(), 10 * voice.BLOCK_SAMPLES)

    def test_record_command_adaptive_noise_floor_calibration(self):
        # Ambient hum ~0.022 RMS -> adaptive threshold ~0.053; speech ~0.22 RMS triggers cleanly
        hum = _make_pcm_chunk(1000)
        speech = _make_pcm_chunk(10000)
        chunks = [hum] * 3 + [speech] * 4 + [hum] * 8
        wav_bytes = voice.record_command_from_chunks(
            iter(chunks),
            chunk_duration=0.1,
            threshold=None,
            silence_seconds=0.5,
            min_speech_seconds=0.3,
        )
        self.assertIsNotNone(wav_bytes)

    def test_record_command_captures_quiet_windows_mic_speech(self):
        # Quiet laptop/headset mic: ambient ~0.00065 RMS, speech ~0.0086 RMS (below old 0.015 floor)
        ambient = _make_pcm_chunk(30)
        quiet_speech = _make_pcm_chunk(400)
        chunks = [ambient] * 3 + [quiet_speech] * 4 + [ambient] * 8
        wav_bytes = voice.record_command_from_chunks(
            iter(chunks),
            chunk_duration=0.1,
            threshold=None,
            silence_seconds=0.5,
            min_speech_seconds=0.3,
        )
        self.assertIsNotNone(wav_bytes)
        self.assertTrue(wav_bytes.startswith(b"RIFF"))
        # Quiet speech should be gain-boosted so Gemini receives clear audio
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            frames = wf.readframes(wf.getnframes())
        self.assertGreater(voice.compute_rms_pcm16(frames), 0.05)

    def test_normalize_pcm16_quiet_loud_and_silence(self):
        quiet = _make_pcm_chunk(400)
        norm_q, gain_q = voice.normalize_pcm16(quiet, target_peak=0.80, max_gain=16.0)
        self.assertAlmostEqual(gain_q, 16.0, places=2)
        self.assertGreater(voice.compute_rms_pcm16(norm_q), voice.compute_rms_pcm16(quiet) * 15.0)

        loud = _make_pcm_chunk(28000)
        norm_l, gain_l = voice.normalize_pcm16(loud)
        self.assertEqual(gain_l, 1.0)
        self.assertEqual(norm_l, loud)

        floor_noise = _make_pcm_chunk(10)
        norm_n, gain_n = voice.normalize_pcm16(floor_noise)
        self.assertEqual(gain_n, 1.0)
        self.assertEqual(norm_n, floor_noise)

    def test_wake_ack_cache_key_tracks_lead_silence_ms(self):
        with mock.patch.dict(os.environ, {"FAIRY_TTS_LEAD_SILENCE_MS": "0"}, clear=True):
            p0 = voice.get_wake_ack_audio_path("我在", voice="v", rate="+0%", pitch="+0Hz")
        with mock.patch.dict(os.environ, {"FAIRY_TTS_LEAD_SILENCE_MS": "350"}, clear=True):
            p350 = voice.get_wake_ack_audio_path("我在", voice="v", rate="+0%", pitch="+0Hz")
        self.assertNotEqual(p0, p350)

    def test_record_command_recovers_after_brief_click_before_real_speech(self):
        quiet = _make_pcm_chunk(50)
        click = _make_pcm_chunk(12000)
        speech = _make_pcm_chunk(8000)
        chunks = [quiet] * 2 + [click] + [quiet] * 5 + [speech] * 4 + [quiet] * 6
        wav_bytes = voice.record_command_from_chunks(
            iter(chunks),
            chunk_duration=0.1,
            threshold=0.05,
            pre_speech_timeout=3.0,
            silence_seconds=0.4,
            min_speech_seconds=0.3,
        )
        self.assertIsNotNone(wav_bytes)
        self.assertTrue(wav_bytes.startswith(b"RIFF"))

    def test_compute_adaptive_threshold_scales_for_quiet_and_noisy_mics(self):
        self.assertIsNone(voice.compute_adaptive_threshold([0.001, 0.002, 0.003]))

        quiet_samples = [0.0006] * 15 + [0.009] * 5
        quiet_th = voice.compute_adaptive_threshold(quiet_samples)
        self.assertIsNotNone(quiet_th)
        self.assertGreaterEqual(quiet_th, 0.002)
        self.assertLessEqual(quiet_th, 0.005)

        noisy_samples = [0.012] * 15 + [0.070] * 5
        noisy_th = voice.compute_adaptive_threshold(noisy_samples)
        self.assertIsNotNone(noisy_th)
        self.assertGreaterEqual(noisy_th, 0.008)
        self.assertLessEqual(noisy_th, voice.DEFAULT_VAD_MAX_THRESHOLD)

        # Loud "Hi Fairy" in a quiet room must not push the command threshold into shouting territory.
        loud_wake = [0.003] * 15 + [0.080] * 5
        loud_wake_th = voice.compute_adaptive_threshold(loud_wake)
        self.assertIsNotNone(loud_wake_th)
        self.assertLessEqual(loud_wake_th, voice.DEFAULT_VAD_MAX_THRESHOLD)

    def test_record_command_hysteresis_keeps_soft_syllables(self):
        # Onset threshold = 0.05 -> sustain threshold = 0.0325
        quiet = _make_pcm_chunk(100)       # ~0.0022 RMS (below sustain)
        soft = _make_pcm_chunk(1800)       # ~0.0388 RMS (between sustain and onset)
        onset = _make_pcm_chunk(3000)      # ~0.0647 RMS (above onset)
        chunks = [quiet] * 2 + [onset] + [soft] * 3 + [quiet] * 6

        wav_bytes = voice.record_command_from_chunks(
            iter(chunks),
            chunk_duration=0.1,
            threshold=0.05,
            pre_speech_timeout=2.0,
            silence_seconds=0.5,
            min_speech_seconds=0.3,
            pre_roll_chunks=3,
        )
        self.assertIsNotNone(wav_bytes)
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            # 3 pre-roll (2 quiet + onset) + 3 soft + 5 quiet silence = 11 chunks
            self.assertEqual(wf.getnframes(), 11 * voice.BLOCK_SAMPLES)


class WakePhraseAndModelTests(unittest.TestCase):
    def test_resolve_wake_phrases_and_grammar(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            default_phrases = voice.resolve_wake_phrases()
            self.assertEqual(default_phrases, list(voice.DEFAULT_WAKE_PHRASES))

        with mock.patch.dict(os.environ, {"FAIRY_WAKE_PHRASES": "Hi Fairy, Yo Fairy, hi fairy!"}, clear=True):
            env_phrases = voice.resolve_wake_phrases()
            self.assertEqual(env_phrases, ["hi fairy", "yo fairy"])

        grammar = json.loads(voice.build_vosk_grammar(["hi fairy"]))
        self.assertIn("hi fairy", grammar)
        self.assertIn("hi ferry", grammar)
        self.assertEqual(grammar[-1], "[unk]")

    def test_match_wake_phrase_positive_and_negative(self):
        phrases = list(voice.DEFAULT_WAKE_PHRASES)
        for positive in (
            "hi fairy",
            "Hey Fairy!",
            "hi ferry",
            "uh hi fairy please",
            "HIGH FAIRY",
            "hello fairy",
        ):
            self.assertTrue(voice.match_wake_phrase(positive, phrases), f"Expected match for {positive!r}")

        for negative in (
            "",
            "[unk]",
            "hello world",
            "fairy",
            "ferry",
            "hi there",
            "myfairy",
        ):
            self.assertFalse(voice.match_wake_phrase(negative, phrases), f"Unexpected match for {negative!r}")

    def test_safe_extract_zip_normal_and_rejects_zip_slip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            good_zip = tmp_path / "good.zip"
            with zipfile.ZipFile(good_zip, "w") as zf:
                zf.writestr("vosk-model-small-en-us-0.15/conf/model.conf", "ok")

            dest_ok = tmp_path / "out_ok"
            voice.safe_extract_zip(good_zip, dest_ok)
            self.assertTrue((dest_ok / "vosk-model-small-en-us-0.15" / "conf" / "model.conf").is_file())

            bad_zip = tmp_path / "bad.zip"
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr("../evil.txt", "pwned")

            dest_bad = tmp_path / "out_bad"
            with self.assertRaises(ValueError):
                voice.safe_extract_zip(bad_zip, dest_bad)
            self.assertFalse((tmp_path / "evil.txt").exists())

    def test_ensure_vosk_model_existing_skips_download_and_missing_downloads(self):
        with tempfile.TemporaryDirectory() as tmp:
            models_root = Path(tmp) / "models"
            model_dir = models_root / voice.DEFAULT_VOSK_MODEL_NAME
            (model_dir / "conf").mkdir(parents=True)
            (model_dir / "conf" / "model.conf").write_text("ready", encoding="utf-8")

            with mock.patch.object(voice.urllib.request, "urlretrieve") as mock_dl:
                resolved = voice.ensure_vosk_model(model_dir)
            self.assertEqual(resolved, model_dir)
            mock_dl.assert_not_called()

        with tempfile.TemporaryDirectory() as tmp:
            models_root = Path(tmp) / "models"
            model_dir = models_root / voice.DEFAULT_VOSK_MODEL_NAME
            statuses: list[str] = []

            def fake_urlretrieve(_url, filename):
                with zipfile.ZipFile(filename, "w") as zf:
                    zf.writestr(f"{voice.DEFAULT_VOSK_MODEL_NAME}/am/final.mdl", "model-data")
                return filename, None

            with mock.patch.object(voice.urllib.request, "urlretrieve", side_effect=fake_urlretrieve) as mock_dl:
                resolved = voice.ensure_vosk_model(model_dir, on_status=statuses.append)

            mock_dl.assert_called_once()
            self.assertEqual(resolved, model_dir)
            self.assertTrue((model_dir / "am" / "final.mdl").is_file())
            self.assertTrue(any("40MB" in s for s in statuses))


class LifecycleAndDaemonTests(unittest.TestCase):
    def test_get_running_listener_pid_cleans_stale_pid_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            pid_path = Path(tmp) / "voice.pid"
            pid_path.write_text("999999", encoding="utf-8")
            with mock.patch.object(voice, "is_pid_alive", return_value=False):
                self.assertIsNone(voice.get_running_listener_pid(pid_path))
            self.assertFalse(pid_path.exists())

            pid_path.write_text("12345", encoding="utf-8")
            with mock.patch.object(voice, "is_pid_alive", return_value=True):
                self.assertEqual(voice.get_running_listener_pid(pid_path), 12345)

    def test_toggle_listener_starts_detached_and_stops_when_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            pid_path = Path(tmp) / "voice.pid"
            out_path = Path(tmp) / "fairy_output.txt"
            spawned: list[tuple[list[str], dict]] = []

            def fake_spawner(cmd, **kwargs):
                spawned.append((cmd, kwargs))
                return object()

            with mock.patch.object(voice.fairy_backend, "notify_rainmeter_voice_state") as mock_voice_state:
                rc = voice.toggle_listener(
                    pid_path=pid_path,
                    forwarded_args=["--no-tts"],
                    rainmeter_exe="Rainmeter.exe",
                    output_path=out_path,
                    spawner=fake_spawner,
                )
            self.assertEqual(rc, 0)
            self.assertEqual(len(spawned), 1)
            cmd, kwargs = spawned[0]
            self.assertIn("--daemon", cmd)
            self.assertIn("--no-tts", cmd)
            self.assertFalse(kwargs["shell"])
            mock_voice_state.assert_called_once_with(
                "Rainmeter.exe",
                voice.fairy_backend.DEFAULT_TERMINAL_CONFIG,
                wake_active=True,
            )

            pid_path.write_text("4242", encoding="utf-8")
            with (
                mock.patch.object(voice, "get_running_listener_pid", return_value=4242),
                mock.patch.object(voice, "stop_listener", return_value=True) as mock_stop,
            ):
                rc_stop = voice.toggle_listener(
                    pid_path=pid_path,
                    rainmeter_exe="Rainmeter.exe",
                    output_path=out_path,
                    spawner=fake_spawner,
                )
            self.assertEqual(rc_stop, 0)
            mock_stop.assert_called_once()
            self.assertEqual(len(spawned), 1)

    def test_run_push_to_talk_creates_and_cleans_lock_and_submits_audio(self):
        quiet = _make_pcm_chunk(50)
        speech = _make_pcm_chunk(9000)
        captured_wavs: list[bytes] = []
        lock_seen_during_record: list[bool] = []

        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "ptt.lock"
            out_path = Path(tmp) / "fairy_output.txt"

            def fake_stream(_device, _stop_event):
                lock_seen_during_record.append(lock_path.exists())
                for chunk in ([quiet] * 2 + [speech] * 4 + [quiet] * 8):
                    yield chunk

            def fake_ask_audio(wav_bytes, **_kwargs):
                self.assertFalse(lock_path.exists(), "PTT lock must be removed before ask_fairy_audio")
                captured_wavs.append(wav_bytes)
                return "收到语音指令，绳匠。"

            result = voice.run_push_to_talk(
                vad_threshold=0.05,
                silence_seconds=0.5,
                chime_enabled=False,
                ptt_lock_path=lock_path,
                output_path=out_path,
                notify_rainmeter=False,
                chunk_stream_factory=fake_stream,
                ask_audio_fn=fake_ask_audio,
            )

            self.assertEqual(result, "收到语音指令，绳匠。")
            self.assertEqual(lock_seen_during_record, [True])
            self.assertFalse(lock_path.exists())
            self.assertEqual(len(captured_wavs), 1)
            self.assertTrue(captured_wavs[0].startswith(b"RIFF"))

    def test_run_wake_daemon_triggers_on_hi_fairy_and_resets_state(self):
        quiet = _make_pcm_chunk(50)
        speech = _make_pcm_chunk(9000)

        class _FakeRecognizer:
            def __init__(self):
                self.chunks_seen = 0
                self.reset_count = 0

            def AcceptWaveform(self, _chunk):
                self.chunks_seen += 1
                return self.chunks_seen == 2

            def Result(self):
                return json.dumps({"text": "hi fairy"})

            def PartialResult(self):
                return json.dumps({"partial": ""})

            def Reset(self):
                self.reset_count += 1

        fake_rec = _FakeRecognizer()
        submitted: list[bytes] = []
        wake_states: list[bool] = []
        events: list[str] = []
        stop_event = threading.Event()
        stream_calls = 0

        def fake_stream(_device, _session_stop):
            nonlocal stream_calls
            stream_calls += 1
            idx = stream_calls
            events.append(f"open_{idx}")
            try:
                if idx == 1:
                    for chunk in [quiet, quiet, quiet]:
                        yield chunk
                elif idx == 2:
                    for chunk in ([quiet, quiet] + [speech] * 4 + [quiet] * 8):
                        yield chunk
            finally:
                events.append(f"close_{idx}")

        def fake_wake_ack():
            events.append("wake_ack")
            return True

        def fake_ask_audio(wav_bytes, **_kwargs):
            submitted.append(wav_bytes)
            stop_event.set()
            return "已收到指令，绳匠。"

        with tempfile.TemporaryDirectory() as tmp:
            pid_path = Path(tmp) / "voice.pid"
            lock_path = Path(tmp) / "ptt.lock"
            out_path = Path(tmp) / "fairy_output.txt"

            with (
                mock.patch.object(
                    voice.fairy_backend,
                    "notify_rainmeter_voice_state",
                    side_effect=lambda *_a, wake_active, **_kw: wake_states.append(wake_active),
                ),
                mock.patch.object(voice.fairy_backend, "notify_rainmeter_terminal"),
                mock.patch.object(voice.fairy_backend, "notify_rainmeter_ring"),
            ):
                rc = voice.run_wake_daemon(
                    vad_threshold=0.05,
                    silence_seconds=0.5,
                    chime_enabled=False,
                    pid_path=pid_path,
                    ptt_lock_path=lock_path,
                    output_path=out_path,
                    rainmeter_exe="Rainmeter.exe",
                    notify_rainmeter=True,
                    stop_event=stop_event,
                    chunk_stream_factory=fake_stream,
                    recognizer=fake_rec,
                    ask_audio_fn=fake_ask_audio,
                    wake_ack_fn=fake_wake_ack,
                    sleep_fn=lambda _s: None,
                )

            self.assertEqual(rc, 0)
            self.assertEqual(events, ["open_1", "close_1", "wake_ack", "open_2", "close_2"])
            self.assertEqual(len(submitted), 1)
            self.assertTrue(submitted[0].startswith(b"RIFF"))
            self.assertGreaterEqual(fake_rec.reset_count, 2)
            self.assertEqual(wake_states, [True, False])
            self.assertFalse(pid_path.exists())

    def test_ensure_and_play_wake_ack_caches_mp3_and_syncs_eye(self):
        synth_calls: list[str] = []
        ring_states: list[int] = []
        played: list[Path] = []

        def fake_synth(text, out_mp3, **_kw):
            synth_calls.append(text)
            Path(out_mp3).write_bytes(b"ID3wake")
            return True

        def fake_player(mp3_path):
            played.append(Path(mp3_path))
            return True

        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "cache"
            first = voice.ensure_wake_ack_audio(
                "我在",
                voice="zh-CN-XiaoxiaoNeural",
                rate="+6%",
                pitch="+2Hz",
                cache_dir=cache_dir,
                synthesizer=fake_synth,
            )
            second = voice.ensure_wake_ack_audio(
                "我在",
                voice="zh-CN-XiaoxiaoNeural",
                rate="+6%",
                pitch="+2Hz",
                cache_dir=cache_dir,
                synthesizer=fake_synth,
            )
            self.assertIsNotNone(first)
            self.assertEqual(first, second)
            self.assertEqual(synth_calls, ["我在"])

            with mock.patch.object(
                voice.fairy_backend,
                "notify_rainmeter_ring",
                side_effect=lambda *_a, state, **_kw: ring_states.append(state),
            ):
                spoke = voice.play_wake_ack(
                    text="我在",
                    tts_enabled=True,
                    chime_enabled=True,
                    rainmeter_exe="Rainmeter.exe",
                    ring_config=voice.fairy_backend.DEFAULT_RING_CONFIG,
                    notify_rainmeter=True,
                    cache_dir=cache_dir,
                    synthesizer=fake_synth,
                    audio_player=fake_player,
                    sleep_fn=lambda _s: None,
                )

            self.assertTrue(spoke)
            self.assertEqual(len(played), 1)
            self.assertEqual(synth_calls, ["我在"])
            self.assertEqual(ring_states, [2, 0])

            with mock.patch.object(voice, "play_chime") as mock_chime:
                fallback = voice.play_wake_ack(
                    text="我在",
                    tts_enabled=False,
                    chime_enabled=True,
                    cache_dir=cache_dir,
                    sleep_fn=lambda _s: None,
                )
            self.assertFalse(fallback)
            mock_chime.assert_called_once_with("wake", enabled=True, blocking=True)

    def test_cli_status_prints_stopped_or_running(self):
        buf = io.StringIO()
        with (
            mock.patch.object(voice, "get_running_listener_pid", return_value=None),
            contextlib.redirect_stdout(buf),
        ):
            rc = voice.main(["--status"])
        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue().strip(), "STOPPED")

        buf2 = io.StringIO()
        with (
            mock.patch.object(voice, "get_running_listener_pid", return_value=777),
            contextlib.redirect_stdout(buf2),
        ):
            rc2 = voice.main(["--status"])
        self.assertEqual(rc2, 0)
        self.assertEqual(buf2.getvalue().strip(), "RUNNING (pid=777)")


if __name__ == "__main__":
    unittest.main()
