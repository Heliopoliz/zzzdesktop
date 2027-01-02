# ZZZ Desktop & "Fairy" AI Assistant

Zenless Zone Zero (绝区零) themed Windows desktop suite built with native **Rainmeter** Direct2D vector skins and a **Python** Gemini API backend (`google-genai`).

> **New here?** Follow the step-by-step **[Windows Setup Guide (`SETUP.md`)](SETUP.md)** to install and test everything in about 5 minutes (handles OneDrive `Documents`, `setx` reload, `edge-tts` voice, and troubleshooting).

## Project Status (Checkpoint 1)

| Component | Status | Notes |
| :--- | :--- | :--- |
| `@Resources/` AI & Command Backend | Ready | Gemini `generateContent` (`gemini-4-hydrogen`, `low` thinking) with persistent local memory (`fairy_memory.py`), optional Google Search grounding (`FAIRY_WEB_SEARCH`), free `wttr.in` weather (`[CMD:WEATHER]`), native audio input, fast `503`/`429`/timeout fallback, offline Vosk `"Hi Fairy"` wake word, `edge-tts` voice with retry, official GitHub Releases auto-updater, safe `[CMD:...]` allowlist & metrics, `--verbose` diagnostics |
| `04_Fairy_Terminal/CoreRing/` | Ready | 60FPS Direct2D Fairy H.D.D. Eye with Standby / Thinking / outward-wave Speaking states |
| `04_Fairy_Terminal/Terminal/` | Ready | 45° chamfered interactive prompt terminal with live UTF-8 `WebParser` bridge, one-click `COPY` (full reply, double-click / context menu), `MIC` push-to-talk, `WAKE OFF` / `WAKE ON` toggle, and `NEW vX.Y.Z` update badge |
| `01_SystemMonitor/` | Planned | Reserved for CPU / GPU / RAM bars |
| `02_Clock_Weather/` | Planned | Reserved for stylized ZZZ typography clock & date |
| `03_QuickLaunch_Files/` | Planned | Reserved for app shortcuts & file management tiles |

## Directory Structure

```text
ZZZ_Desktop/
├── @Resources/
│   ├── Fonts/                  # Optional custom .ttf/.otf fonts (auto-loaded by Rainmeter)
│   ├── Variables.inc           # Shared RGBA colors, typography, chamfer metrics, config names
│   ├── VERSION                 # Installed suite version compared against GitHub Releases
│   ├── fairy_apps.json         # Optional custom allowlisted app aliases (shell=False)
│   ├── fairy_backend.py        # Gemini API bridge, native audio input, clipboard copy & safe [CMD:...] handler
│   ├── fairy_memory.py         # Local persistent memory (user profile, facts, rolling history)
│   ├── fairy_updater.py        # Official GitHub Releases checker & safe Git/ZIP self-updater
│   ├── fairy_voice.py          # Offline Vosk "Hi Fairy" wake-word daemon & push-to-talk microphone capture
│   └── fairy_output.txt        # UTF-8 IPC bridge file created at runtime (git-ignored)
├── 01_SystemMonitor/           # Reserved for CPU/GPU/RAM skins
├── 02_Clock_Weather/           # Reserved for stylized ZZZ typography clock & date
├── 03_QuickLaunch_Files/       # Reserved for app shortcuts & file management tiles
└── 04_Fairy_Terminal/
    ├── CoreRing/
    │   └── Fairy_Core_Ring.ini # 60FPS Direct2D rotating Fairy H.D.D. Eye
    └── Terminal/
        └── Fairy_Terminal.ini  # 45-degree chamfered interactive AI terminal
```

> **Why sibling subfolders under `04_Fairy_Terminal/`?**  
> Rainmeter only allows one active `.ini` file per config directory. Placing `Fairy_Core_Ring.ini` and `Fairy_Terminal.ini` in `CoreRing/` and `Terminal/` lets both skins stay loaded simultaneously while still sharing `#@#` (`ZZZ_Desktop\@Resources\`).

## Quick Start (Windows)

For full walkthroughs, ZIP install, font tips, and troubleshooting, see **[`SETUP.md`](SETUP.md)**.

1. Link (or copy) `ZZZ_Desktop` into your Rainmeter skins folder (works with OneDrive-redirected `Documents` too):
   ```powershell
   $skinsDir = Join-Path ([Environment]::GetFolderPath("MyDocuments")) "Rainmeter\Skins"
   New-Item -ItemType Directory -Force -Path $skinsDir | Out-Null
   cmd /c mklink /J (Join-Path $skinsDir "ZZZ_Desktop") (Resolve-Path ".\ZZZ_Desktop").Path
   ```
2. Install Python dependencies (Python 3.10+ recommended):
   ```powershell
   python -m pip install -r requirements.txt
   ```
3. Configure your Gemini API key as a user environment variable (and **restart Rainmeter** so it inherits the variable):
   ```powershell
   setx GEMINI_API_KEY "your_api_key_here"
   ```
   The backend defaults to `gemini-4-hydrogen` with `thinking_level=low` (fast chat), a `20s` per-model timeout (`FAIRY_HTTP_TIMEOUT_MS`), single-attempt SDK retries for fast failover, and automatic fallback to `gemini-3.5-flash-lite` on `429`/`503`/`504`/timeout spikes (omitting `temperature` on Gemini 4 models per Google's migration guide). To inspect or override settings:
   ```powershell
   python ZZZ_Desktop\@Resources\fairy_backend.py --list-models
   python ZZZ_Desktop\@Resources\fairy_backend.py --no-rainmeter --no-tts --verbose "你好"
   python ZZZ_Desktop\@Resources\fairy_backend.py --no-rainmeter --model gemini-helium --fallback-models gemini-4-hydrogen,gemini-3.5-flash-lite "你好"
   # Or persist overrides across Rainmeter runs (restart Rainmeter after setx):
   setx FAIRY_MODEL "gemini-4-hydrogen"
   setx FAIRY_THINKING_LEVEL "low"                                      # minimal|low|medium|high|xhigh|default
   setx FAIRY_FALLBACK_MODELS "gemini-4-hydrogen,gemini-3.5-flash-lite" # or "none" to disable
   setx FAIRY_HTTP_TIMEOUT_MS "20000"                                   # per-model timeout in ms (min 1000)
   setx FAIRY_WEB_SEARCH "on"                                           # optional: Google Search grounding (requires billed Tier 1 key)
   setx FAIRY_LOCATION "Shanghai"                                       # optional default city for free wttr.in [CMD:WEATHER]
   ```
4. *(Optional)* Drop font files (`Orbitron`, `Rajdhani`, `Source Han Sans`) into `ZZZ_Desktop\@Resources\Fonts\`. Rainmeter loads them automatically.
5. Refresh Rainmeter and load both skins:
   - `ZZZ_Desktop\04_Fairy_Terminal\CoreRing\Fairy_Core_Ring.ini`
   - `ZZZ_Desktop\04_Fairy_Terminal\Terminal\Fairy_Terminal.ini`

## Cross-Skin State Linking (`IsThinking` / Fairy Eye States)

The eye widget (`Fairy_Core_Ring.ini`) renders Zenless Zone Zero's electric-blue Fairy H.D.D. Eye with 3 states:
- **`0` — Standby:** Slow-rotating 4-point star frame, gentle breathing halo, drifting catchlight, and periodic blinking.
- **`1` — Thinking:** Half-closed upper eyelid and faster frame rotation while waiting for Gemini.
- **`2` — Speaking:** Wide-open eye with an outward-propagating, phase-lagged radial wave rippling sequentially from the pupil through each concentric ring (squishing and plumping the white sclera ring), a 45°/s clockwise 4-corner frame, an anchored ~4:30 specular orb, and subtle expanding outer ripples.

Flow when submitting a prompt:
1. Clicking the input bar in `Fairy_Terminal.ini` triggers `MeasureInput` (`ExecuteBatch 1-2`).
2. `Command1` updates `#UserInput#`, resets `SpeakTicks=0`, sets `IsThinking=1` on `CoreRing` via `!SetVariable`, and triggers `!UpdateMeasure MeasureFairyState`.
3. `Command2` runs `fairy_backend.py` passing `--rainmeter-exe`, `--ring-config`, `--terminal-config`, and `[MeasureInput]` (section variable so Rainmeter supplies the newly entered text instead of expanding `#UserInput#` early).
4. Once `fairy_backend.py` finishes, it writes `fairy_output.txt` atomically and signals Rainmeter:
   - Immediately refreshes `MeasureFairyReply` on the terminal so the reply text appears right away.
   - **On success with TTS enabled (`edge-tts`):** skips `[SYS]`/`[EXEC]`/`[WARN]`/`[DENIED]` lines, synthesizes speech, switches the eye to Speaking (`IsThinking=2`, safety cap `SpeakTicks=1800`) right as audio starts, and returns to Standby (`IsThinking=0`) when playback finishes (unless superseded by a newer request).
   - **Fallback (offline / `edge-tts` unavailable / `--no-tts`):** sets timed visual Speaking (`SpeakTicks`, 3–9s scaled to reply length) and `IsThinking=2`, returning to Standby automatically.
   - **On empty input / error:** resets `SpeakTicks=0`, `IsThinking=0`, and triggers `MeasureFairyState`.

**Manual previews:** Left-click the eye to toggle Standby ↔ Speaking, middle-click to toggle Standby ↔ Thinking, or right-click to pick any state from the context menu.

### Voice Output (`edge-tts`)
`edge-tts` is included in `requirements.txt` (requires internet; plays MP3 natively via Windows MCI/`winmm.dll`, no `ffmpeg` needed).

```powershell
# Standalone voice test (no Gemini call)
python ZZZ_Desktop\@Resources\fairy_backend.py --no-rainmeter --speak "系统启动完毕，欢迎回来，绳匠。"

# Mute a single run
python ZZZ_Desktop\@Resources\fairy_backend.py --no-rainmeter --no-tts "汇报当前系统负载"

# Optional persistent tuning (restart Rainmeter after setx)
setx FAIRY_TTS "edge"                      # set to "off" to disable globally
setx FAIRY_TTS_VOICE "zh-CN-XiaoxiaoNeural" # e.g. zh-CN-XiaoyiNeural
setx FAIRY_TTS_RATE "+6%"
setx FAIRY_TTS_PITCH "+2Hz"
setx FAIRY_TTS_LEAD_SILENCE_MS "350"         # leading silence so first syllable isn't clipped
```

### Voice Input ("Hi Fairy" Wake Word & Push-to-Talk)
`Fairy_Terminal.ini` includes two voice controls beside the input box (powered by `fairy_voice.py` and Gemini native `audio/wav` input, supporting Chinese, English, and mixed commands):
- **`MIC`** — One-shot push-to-talk capture (pauses any active wake listener while recording, auto-stops on silence, plays brief Windows chimes, and sends the audio straight to Gemini).
- **`WAKE OFF` / `WAKE ON`** — Toggles the background offline **Vosk** wake-word daemon (`"Hi Fairy"`, `"Hey Fairy"`, `"Hello Fairy"`, `"OK Fairy"`). Zero idle API calls; on first enable it automatically downloads `vosk-model-small-en-us-0.15` (~40 MB) to `%LOCALAPPDATA%\ZZZ_Desktop\models\`. When triggered, Fairy replies with a cached spoken **`"我在"`** (with Eye Speaking ripple; falls back to chime if muted/offline) before recording your command.

```powershell
# Inspect microphone device indexes
python ZZZ_Desktop\@Resources\fairy_voice.py --list-devices

# One-shot push-to-talk smoke test
python ZZZ_Desktop\@Resources\fairy_voice.py --once --no-rainmeter

# Foreground "Hi Fairy" wake-word listener (auto-downloads ~40 MB Vosk model on first run)
python ZZZ_Desktop\@Resources\fairy_voice.py --daemon --no-rainmeter --verbose

# Manage background daemon state
python ZZZ_Desktop\@Resources\fairy_voice.py --toggle
python ZZZ_Desktop\@Resources\fairy_voice.py --status
python ZZZ_Desktop\@Resources\fairy_voice.py --stop

# Send an existing WAV/MP3/OGG/FLAC file directly to Fairy
python ZZZ_Desktop\@Resources\fairy_backend.py --no-rainmeter --audio-file path\to\command.wav

# Optional persistent tuning (restart Rainmeter after setx)
setx FAIRY_WAKE_PHRASES "hi fairy,hey fairy"
setx FAIRY_WAKE_ACK "on"                    # set to "off" to use chime only instead of spoken "我在"
setx FAIRY_WAKE_ACK_TEXT "我在"             # customize the spoken wake reply
setx FAIRY_MIC_DEVICE "1"                   # index or partial device name
setx FAIRY_VAD_THRESHOLD "0.005"            # manual RMS onset threshold (unset = auto-calibrate)
setx FAIRY_VOSK_MODEL_PATH "D:\models\vosk-model-small-en-us-0.15"
setx FAIRY_CHIME "on"                       # set to "off" to silence confirmation beeps
```

## Official Version Updates (GitHub Releases)

Fairy checks published **non-draft, non-prerelease GitHub Releases** (`/repos/Heliopoliz/zzzdesktop/releases/latest`) against `ZZZ_Desktop/@Resources/VERSION` automatically on load and roughly every hour (`UpdateDivider=7200`, cached with ETags + TTL). Development commits on `main` never trigger false alerts.

- **Desktop notification:** A persistent **`NEW vX.Y.Z`** badge appears in the Terminal header (hidden when up to date) alongside a one-time notice in `fairy_output.txt` when a new release is first detected.
- **Update via Fairy or click:** Tell Fairy by text, `MIC`, or `"Hi Fairy"` (e.g., `"更新"`, `"帮我升级到最新版本"`, `"Update Fairy"`, `"检查更新"`), right-click the Terminal → **Check for Fairy Updates**, or click the **`NEW vX.Y.Z`** badge.
- **Safe Git & ZIP modes:** Git-clone installs fast-forward cleanly (refusing to overwrite uncommitted edits to tracked files); standalone ZIP installs download from HTTPS GitHub hosts only, reject zip-slip paths, and preserve existing `fairy_apps.json`, `fairy_output.txt`, and `Fonts/`. Dependencies are refreshed via `pip`, an active wake-word daemon pauses and restarts automatically, and Rainmeter skins refresh after Fairy finishes speaking.

```powershell
# CLI helpers
python ZZZ_Desktop\@Resources\fairy_updater.py --version
python ZZZ_Desktop\@Resources\fairy_updater.py --check --no-rainmeter
python ZZZ_Desktop\@Resources\fairy_updater.py --update --no-rainmeter

# Optional persistent tuning (restart Rainmeter after setx)
setx FAIRY_AUTO_UPDATE_CHECK "on"            # set to "off" to disable background checks
setx FAIRY_UPDATE_REPO "Heliopoliz/zzzdesktop"
setx FAIRY_UPDATE_INTERVAL_MINUTES "30"      # minimum 5
setx FAIRY_GITHUB_TOKEN "<token>"            # optional, raises GitHub API rate limits
```

> **Publishing a new official release (maintainers):** Bump `ZZZ_Desktop/@Resources/VERSION` (e.g., `0.3.0`), commit and push, then publish a GitHub Release tagged `v0.3.0` (e.g., `gh release create v0.3.0 --title "v0.3.0" --generate-notes`).

## Safe `[CMD:...]` Command Parser

Fairy's persona can append up to 3 `[CMD:...]` tags to a reply. The backend strips the tags before writing the text to `fairy_output.txt`, executes each allowed command **without a shell** (`shell=False`), and appends concise status lines.

### Persistent Local Memory Tags
Stored locally outside the Git repository (`%LOCALAPPDATA%\ZZZ_Desktop\fairy_memory.json` on Windows), surviving restarts and updates:
- `[CMD:MEM:location=城市名]` / `[CMD:MEM:键=值]` / `[CMD:MEM:fact=内容]` — saves user profile info or durable facts (also used automatically as the default city for `[CMD:WEATHER]` when `FAIRY_LOCATION` is unset).
- `[CMD:FORGET:键名或关键词]` — removes a remembered profile entry or matching fact.
- `[CMD:CLEAR_MEM]` — clears all stored profile data, facts, and recent conversation turns.

```powershell
# Inspect or manage Fairy's memory from PowerShell
python ZZZ_Desktop\@Resources\fairy_backend.py --show-memory
python ZZZ_Desktop\@Resources\fairy_backend.py --remember "location=Shanghai"
python ZZZ_Desktop\@Resources\fairy_backend.py --forget "location"
python ZZZ_Desktop\@Resources\fairy_backend.py --clear-memory
# Optional env vars: FAIRY_MEMORY=off | FAIRY_MEMORY_PATH=<path>
```

### Live Weather Tag (Zero API Key)
- `[CMD:WEATHER]` / `[CMD:WEATHER:城市名]` (`天气`, `实时天气`) — fetches current conditions from free `wttr.in` (uses `FAIRY_LOCATION` or IP geolocation when omitted; read aloud by TTS).

### Hardware Metrics Tags
- `[CMD:SYSINFO]` (`system`, `status`, `hw`, `hardware`, `系统`, `系统信息`, `状态`, `硬件`)
- `[CMD:CPU]` (`processor`, `处理器`)
- `[CMD:RAM]` (`mem`, `memory`, `内存`)
- `[CMD:DISK]` (`storage`, `硬盘`, `磁盘`)
- `[CMD:GPU]` (`vram`, `显卡` — uses `nvidia-smi` when available)
- `[CMD:BATTERY]` (`power`, `电池`, `电量`)

Quick CLI check:
```bash
python ZZZ_Desktop/@Resources/fairy_backend.py --no-rainmeter --check-metrics SYSINFO
```

### Allowlisted Applications
Built-in aliases (English & Chinese):
`notepad`/`记事本`, `calc`/`calculator`/`计算器`, `explorer`/`资源管理器`/`文件资源管理器`/`文件管理器`, `taskmgr`/`任务管理器`, `mspaint`/`paint`/`画图`, `terminal`/`wt`/`终端`, `settings`/`设置`/`系统设置`, `snip`/`snippingtool`/`截图`/`截图工具`, `edge`/`msedge`/`浏览器`, `chrome`/`谷歌`/`谷歌浏览器`, `firefox`/`火狐`/`火狐浏览器`, `vscode`/`code`/`vs code`, `steam`, `discord`, `spotify`, `wechat`/`微信`, `qq`.

To add custom applications safely, edit `ZZZ_Desktop/@Resources/fairy_apps.json`:
```json
{
  "apps": {
    "zzz": ["C:\\Program Files\\HoYoPlay\\launcher.exe"]
  }
}
```
Any unrecognized alias, path traversal, or shell metacharacter string is rejected with `[DENIED]`.

## Development & Tests

```bash
python3 -m unittest discover -s tests -v
```
