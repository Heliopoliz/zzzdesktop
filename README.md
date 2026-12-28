# ZZZ Roskellia Desktop & "Fairy" AI Assistant

Zenless Zone Zero (绝区零) — **Roskellia (罗斯凯莉法)** faction themed Windows desktop suite built with native **Rainmeter** Direct2D vector skins and a **Python** Gemini API backend (`google-genai`).

> **New here?** Follow the step-by-step **[Windows Setup Guide (`SETUP.md`)](SETUP.md)** to install and test everything in about 5 minutes (handles OneDrive `Documents`, `setx` reload, `edge-tts` voice, and troubleshooting).

## Project Status (Checkpoint 1)

| Component | Status | Notes |
| :--- | :--- | :--- |
| `@Resources/` AI & Command Backend | Ready | Gemini `generateContent` (`gemini-4-hydrogen`, `low` thinking), fast `503`/`429`/timeout fallback, `edge-tts` voice, safe `[CMD:...]` allowlist & metrics, `--verbose` diagnostics |
| `04_Fairy_Terminal/CoreRing/` | Ready | 60FPS Direct2D Fairy H.D.D. Eye with Standby / Thinking / outward-wave Speaking states |
| `04_Fairy_Terminal/Terminal/` | Ready | 45° chamfered interactive prompt terminal with live UTF-8 `WebParser` bridge |
| `01_SystemMonitor/` | Planned | Reserved for CPU / GPU / RAM bars |
| `02_Clock_Weather/` | Planned | Reserved for stylized ZZZ typography clock & date |
| `03_QuickLaunch_Files/` | Planned | Reserved for app shortcuts & file management tiles |

## Directory Structure

```text
ZZZ_Roskellia_Desktop/
├── @Resources/
│   ├── Fonts/                  # Optional custom .ttf/.otf fonts (auto-loaded by Rainmeter)
│   ├── Variables.inc           # Shared RGBA colors, typography, chamfer metrics, config names
│   ├── fairy_apps.json         # Optional custom allowlisted app aliases (shell=False)
│   ├── fairy_backend.py        # Gemini API bridge, Rainmeter bang notifier & safe [CMD:...] handler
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
> Rainmeter only allows one active `.ini` file per config directory. Placing `Fairy_Core_Ring.ini` and `Fairy_Terminal.ini` in `CoreRing/` and `Terminal/` lets both skins stay loaded simultaneously while still sharing `#@#` (`ZZZ_Roskellia_Desktop\@Resources\`).

## Quick Start (Windows)

For full walkthroughs, ZIP install, font tips, and troubleshooting, see **[`SETUP.md`](SETUP.md)**.

1. Link (or copy) `ZZZ_Roskellia_Desktop` into your Rainmeter skins folder (works with OneDrive-redirected `Documents` too):
   ```powershell
   $skinsDir = Join-Path ([Environment]::GetFolderPath("MyDocuments")) "Rainmeter\Skins"
   New-Item -ItemType Directory -Force -Path $skinsDir | Out-Null
   cmd /c mklink /J (Join-Path $skinsDir "ZZZ_Roskellia_Desktop") (Resolve-Path ".\ZZZ_Roskellia_Desktop").Path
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
   python ZZZ_Roskellia_Desktop\@Resources\fairy_backend.py --list-models
   python ZZZ_Roskellia_Desktop\@Resources\fairy_backend.py --no-rainmeter --no-tts --verbose "你好"
   python ZZZ_Roskellia_Desktop\@Resources\fairy_backend.py --no-rainmeter --model gemini-helium --fallback-models gemini-4-hydrogen,gemini-3.5-flash-lite "你好"
   # Or persist overrides across Rainmeter runs (restart Rainmeter after setx):
   setx FAIRY_MODEL "gemini-4-hydrogen"
   setx FAIRY_THINKING_LEVEL "low"                                      # minimal|low|medium|high|xhigh|default
   setx FAIRY_FALLBACK_MODELS "gemini-4-hydrogen,gemini-3.5-flash-lite" # or "none" to disable
   setx FAIRY_HTTP_TIMEOUT_MS "20000"                                   # per-model timeout in ms (min 1000)
   ```
4. *(Optional)* Drop font files (`Orbitron`, `Rajdhani`, `Source Han Sans`) into `ZZZ_Roskellia_Desktop\@Resources\Fonts\`. Rainmeter loads them automatically.
5. Refresh Rainmeter and load both skins:
   - `ZZZ_Roskellia_Desktop\04_Fairy_Terminal\CoreRing\Fairy_Core_Ring.ini`
   - `ZZZ_Roskellia_Desktop\04_Fairy_Terminal\Terminal\Fairy_Terminal.ini`

## Cross-Skin State Linking (`IsThinking` / Fairy Eye States)

The eye widget (`Fairy_Core_Ring.ini`) renders Zenless Zone Zero's electric-blue Fairy H.D.D. Eye with 3 states:
- **`0` — Standby:** Slow-rotating 4-point star frame, gentle breathing halo, drifting catchlight, and periodic blinking.
- **`1` — Thinking:** Half-closed upper eyelid, faster frame rotation, and amber status text while waiting for Gemini.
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
python ZZZ_Roskellia_Desktop\@Resources\fairy_backend.py --no-rainmeter --speak "系统启动完毕，欢迎回来，绳匠。"

# Mute a single run
python ZZZ_Roskellia_Desktop\@Resources\fairy_backend.py --no-rainmeter --no-tts "汇报当前系统负载"

# Optional persistent tuning (restart Rainmeter after setx)
setx FAIRY_TTS "edge"                      # set to "off" to disable globally
setx FAIRY_TTS_VOICE "zh-CN-XiaoxiaoNeural" # e.g. zh-CN-XiaoyiNeural
setx FAIRY_TTS_RATE "+6%"
setx FAIRY_TTS_PITCH "+2Hz"
```

## Safe `[CMD:...]` Command Parser

Fairy's persona can append up to 3 `[CMD:...]` tags to a reply. The backend strips the tags before writing the text to `fairy_output.txt`, executes each allowed command **without a shell** (`shell=False`), and appends concise status lines.

### Hardware Metrics Tags
- `[CMD:SYSINFO]` (`system`, `status`, `hw`, `hardware`, `系统`, `系统信息`, `状态`, `硬件`)
- `[CMD:CPU]` (`processor`, `处理器`)
- `[CMD:RAM]` (`mem`, `memory`, `内存`)
- `[CMD:DISK]` (`storage`, `硬盘`, `磁盘`)
- `[CMD:GPU]` (`vram`, `显卡` — uses `nvidia-smi` when available)
- `[CMD:BATTERY]` (`power`, `电池`, `电量`)

Quick CLI check:
```bash
python ZZZ_Roskellia_Desktop/@Resources/fairy_backend.py --no-rainmeter --check-metrics SYSINFO
```

### Allowlisted Applications
Built-in aliases (English & Chinese):
`notepad`/`记事本`, `calc`/`calculator`/`计算器`, `explorer`/`资源管理器`/`文件资源管理器`/`文件管理器`, `taskmgr`/`任务管理器`, `mspaint`/`paint`/`画图`, `terminal`/`wt`/`终端`, `settings`/`设置`/`系统设置`, `snip`/`snippingtool`/`截图`/`截图工具`, `edge`/`msedge`/`浏览器`, `chrome`/`谷歌`/`谷歌浏览器`, `firefox`/`火狐`/`火狐浏览器`, `vscode`/`code`/`vs code`, `steam`, `discord`, `spotify`, `wechat`/`微信`, `qq`.

To add custom applications safely, edit `ZZZ_Roskellia_Desktop/@Resources/fairy_apps.json`:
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
