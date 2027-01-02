# Windows Setup Guide — ZZZ Desktop & "Fairy" AI Assistant

> **Checkpoint 1** — Covers the interactive **Fairy H.D.D. Eye** (`CoreRing`), **Fairy Terminal** (`Terminal`), Gemini AI backend with automatic failover, `edge-tts` voice output, and safe local `[CMD:...]` actions.

Follow the steps below in **PowerShell** to get up and running in about 5 minutes.

---

## Prerequisites

| Requirement | Notes |
| :--- | :--- |
| **Windows 10 / 11** | Native Direct2D rendering and Windows MCI (`winmm.dll`) audio playback. |
| **Rainmeter 4.5+** | Download from [rainmeter.net](https://www.rainmeter.net/) (Standard or Portable install). |
| **Python 3.10+** | Install from [python.org](https://www.python.org/downloads/windows/) and check **"Add python.exe to PATH"**. |
| **Gemini API Key** | Create a free key at [aistudio.google.com/apikey](https://aistudio.google.com/apikey) (no credit card required). |
| **Git** *(recommended)* | Makes pulling future updates a single command (`git pull`). You can also download a ZIP instead. |

Quick check in PowerShell:

```powershell
python --version
where.exe pythonw
```

Both commands should succeed and print paths. If `pythonw` is not found, re-run the Python installer and enable **Add Python to PATH** (or see `PythonExe` in [Troubleshooting](#troubleshooting)).

---

## Step 1 — Get the Project

### Option A: Clone with Git (Recommended)

```powershell
git clone https://github.com/Heliopoliz/zzzdesktop.git
cd zzzdesktop
```

### Option B: Download ZIP (No Git Needed)

1. Open [github.com/Heliopoliz/zzzdesktop](https://github.com/Heliopoliz/zzzdesktop).
2. Click **Code → Download ZIP** and extract it to a permanent folder (for example, `D:\zzzdesktop`).
3. Open PowerShell inside the extracted folder (the one containing `README.md`, `requirements.txt`, and `ZZZ_Desktop\`).

---

## Step 2 — Install Python Dependencies

From the project root folder:

```powershell
python -m pip install -r requirements.txt
```

This installs:
- `google-genai` — Official Gemini API SDK (text + native audio input).
- `psutil` — Local CPU/RAM/Disk/Battery metrics for `[CMD:SYSINFO]`.
- `edge-tts` — Free neural TTS voice output (requires internet; no `ffmpeg` needed).
- `sounddevice` — Cross-platform microphone capture (prebuilt Windows wheel; no compiler needed).
- `numpy` — Fast audio resampling when a mic rejects native 16 kHz capture.
- `vosk` — Offline speech recognition for zero-API `"Hi Fairy"` wake-word detection.

> **Using a virtual environment or custom Python install?**  
> Open `ZZZ_Desktop\@Resources\Variables.inc` and set `PythonExe=` to the full path of that environment's `pythonw.exe` (for example, `PythonExe=D:\zzzdesktop\.venv\Scripts\pythonw.exe`).

---

## Step 3 — Set Your Gemini API Key

Save your key as a Windows **User** environment variable:

```powershell
setx GEMINI_API_KEY "YOUR_API_KEY_HERE"
```

> **Important (`setx` gotcha):** `setx` does **not** update the PowerShell window you already have open, and already-running apps will not see it until restarted.
> - To load it into your **current** PowerShell session immediately:
>   ```powershell
>   $env:GEMINI_API_KEY = [Environment]::GetEnvironmentVariable("GEMINI_API_KEY", "User")
>   ```
> - After changing any environment variable with `setx`, **fully exit Rainmeter** (right-click the system tray droplet → **Exit**) and launch it again.

---

## Step 4 — Smoke-Test the Backend (Before Loading Rainmeter)

Testing from PowerShell first makes it obvious if a key, dependency, or network setting needs attention.

### 4a. Offline hardware metrics

```powershell
python ZZZ_Desktop\@Resources\fairy_backend.py --no-rainmeter --check-metrics SYSINFO
```

Expected output starts with `[SYS] CPU: ... | RAM: ... | DISK: ...`.

### 4b. Neural voice output (`edge-tts`)

```powershell
python ZZZ_Desktop\@Resources\fairy_backend.py --no-rainmeter --speak "神经连接已建立，欢迎回来，绳匠。"
```

You should hear Fairy speak the line aloud using `zh-CN-XiaoxiaoNeural`.

### 4c. Live Gemini AI + timing diagnostics

```powershell
python ZZZ_Desktop\@Resources\fairy_backend.py --no-rainmeter --no-tts --verbose "你好，汇报当前状态"
```

- Default model: `gemini-4-hydrogen` with `thinking_level=low` (tuned for snappy replies).
- Automatic fast failover: if the primary model returns `503`, `429`, `504`, or exceeds `20s`, Fairy switches immediately to `gemini-3.5-flash-lite` instead of stalling on multi-attempt retries.
- `--verbose` prints `[fairy]` diagnostics (SDK version, model chain, per-attempt latency, `thoughts_tokens`, `output_tokens`) to `stderr`.
- To list every model your API key can access:
  ```powershell
  python ZZZ_Desktop\@Resources\fairy_backend.py --list-models
  ```

### 4d. Voice Input & `"Hi Fairy"` Wake-Word Smoke Test

```powershell
# List available microphone device indexes
python ZZZ_Desktop\@Resources\fairy_voice.py --list-devices

# Test one-shot push-to-talk (speak a Chinese or English command after the chime)
python ZZZ_Desktop\@Resources\fairy_voice.py --once --no-rainmeter

# Test offline "Hi Fairy" wake-word detection (auto-downloads ~40 MB Vosk model on first run)
python ZZZ_Desktop\@Resources\fairy_voice.py --daemon --no-rainmeter --verbose
```

On first wake-word run, the ~40 MB `vosk-model-small-en-us-0.15` archive downloads automatically to `%LOCALAPPDATA%\ZZZ_Desktop\models\`. Press `Ctrl+C` to stop the foreground test.

---

## Step 5 — Install the Skins into Rainmeter

Run this from the project root folder (`zzzdesktop`). Using `[Environment]::GetFolderPath("MyDocuments")` handles both normal `Documents` folders and **OneDrive-redirected** `Documents` folders automatically.

### Option A: Directory Junction Link (Recommended for Git Users)

This links Rainmeter directly to your repo so future `git pull` updates apply on the next Rainmeter refresh — no copying needed:

```powershell
$docsDir  = [Environment]::GetFolderPath("MyDocuments")
$skinsDir = Join-Path $docsDir "Rainmeter\Skins"
$target   = Join-Path $skinsDir "ZZZ_Desktop"
$source   = (Resolve-Path ".\ZZZ_Desktop").Path

New-Item -ItemType Directory -Force -Path $skinsDir | Out-Null
cmd /c mklink /J "$target" "$source"
```

### Option B: Standalone Copy (Best for ZIP Downloads)

```powershell
$docsDir  = [Environment]::GetFolderPath("MyDocuments")
$skinsDir = Join-Path $docsDir "Rainmeter\Skins"
$target   = Join-Path $skinsDir "ZZZ_Desktop"

New-Item -ItemType Directory -Force -Path $skinsDir | Out-Null
Copy-Item -Recurse -Force ".\ZZZ_Desktop" "$target"
```

> **Portable Rainmeter install?**  
> Replace `$skinsDir` with the `Skins` folder inside your Rainmeter directory (for example, `$skinsDir = "C:\Tools\Rainmeter\Skins"`).

---

## Step 6 — *(Optional)* Add Custom Fonts

The suite looks sharpest with geometric/futuristic fonts. Drop any `.ttf` or `.otf` files into:

```text
ZZZ_Desktop\@Resources\Fonts\
```

Recommended fonts:
- **Orbitron** (display headers & status labels)
- **Rajdhani** (geometric UI labels)
- **Source Han Sans SC** (Chinese typography)

Rainmeter loads fonts in `@Resources\Fonts\` automatically when the skin loads — no system-wide font installation required. If you skip this step, Windows falls back cleanly to **Consolas** and **Microsoft YaHei UI**.

---

## Step 7 — Load and Test Both Skins in Rainmeter

1. **Restart Rainmeter** (if it was already running before `setx GEMINI_API_KEY`).
2. Right-click the Rainmeter droplet icon in the system tray → **Refresh all**.
3. Click **Manage** in the tray menu and load **both** configs:
   - `ZZZ_Desktop\04_Fairy_Terminal\CoreRing\Fairy_Core_Ring.ini`
   - `ZZZ_Desktop\04_Fairy_Terminal\Terminal\Fairy_Terminal.ini`
4. Drag the **Fairy Eye** and **Terminal** anywhere on your desktop.

> **Why are they in separate subfolders (`CoreRing/` and `Terminal/`)?**  
> Rainmeter only allows one active `.ini` file per config folder. Keeping them in sibling folders lets both stay loaded at the same time while sharing `@Resources\`.

### Quick Interactive Checks
- **Preview Eye animations manually:**
  - **Left-click** the eye: toggle **Standby ↔ Speaking** (outward radial wave)
  - **Middle-click** the eye: toggle **Standby ↔ Thinking** (half-closed lid)
  - **Right-click** the eye: pick any state from the context menu
- **Test live AI + voice + safe commands** by clicking the green `> 在此输入指令...` bar in the Terminal and pressing **Enter**:
  - `你好，介绍一下你自己` — Text appears immediately, Fairy speaks aloud while the eye waves in **Speaking** mode, then returns to **Standby** when audio finishes.
  - `帮我看看系统状态` — Appends live `[SYS]` CPU/RAM/Disk metrics (not read aloud).
  - `打开记事本` — Launches Notepad safely via allowlist (`shell=False`) and appends `[EXEC] 已启动: notepad`.
- **Copy Fairy's full reply:** Click **`COPY`** next to the input bar (flashes **`COPIED`**), **double-click** the reply text, or right-click the Terminal → **Copy Last Reply** to copy the entire unclipped UTF-8 response (including quotes, Chinese, and multiline status lines) to your clipboard.
- **Test voice input (`MIC` and `WAKE` buttons):**
  - Click **`MIC`** next to the input bar, wait for the chime, and speak a command in Chinese or English (recording stops automatically after a brief pause).
  - Click **`WAKE OFF`** to toggle it to **`WAKE ON`**, then say **`"Hi Fairy"`**, wait for Fairy to reply **`"我在"`** (or the chime if offline/muted), and speak your command. Click **`WAKE ON`** again to stop background listening.
- **Check or install official updates:**
  - Right-click the Terminal skin → **Check for Fairy Updates**, or ask Fairy by text/voice: `检查更新` / `帮我更新到最新版本` / `Update Fairy`.
  - When a new official GitHub Release is published, a **`NEW vX.Y.Z`** badge appears in the Terminal header (click it or ask Fairy to update).

---

## Step 8 — Configuration & Customization Cheat Sheet

All settings are optional. Set them with `setx` and **restart Rainmeter** afterward:

| Environment Variable | Default | Purpose / Examples |
| :--- | :--- | :--- |
| `GEMINI_API_KEY` | *(required)* | Your Google AI Studio API key. |
| `FAIRY_MODEL` | `gemini-4-hydrogen` | Primary Gemini model ID (e.g., `gemini-helium` or `gemini-3.5-flash-lite`). |
| `FAIRY_FALLBACK_MODELS` | `gemini-4-hydrogen,gemini-3.5-flash-lite` | Comma-separated fallback models on `429`/`503`/`504`/timeout. Set to `none` to disable. |
| `FAIRY_THINKING_LEVEL` | `low` | `minimal`, `low`, `medium`, `high`, `xhigh`, or `default` (auto-clamped per model). |
| `FAIRY_HTTP_TIMEOUT_MS` | `20000` | Per-model HTTP timeout in milliseconds (minimum `1000`). |
| `FAIRY_WEB_SEARCH` | `off` | Set to `on` to enable Gemini Google Search grounding (requires a billed Tier 1 API key; free-tier `429` auto-retries without tools). |
| `FAIRY_MEMORY` | `on` | Persistent local memory (`%LOCALAPPDATA%\ZZZ_Desktop\fairy_memory.json`) for location, preferences, and recent turns. Set to `off` to disable. |
| `FAIRY_MEMORY_PATH` | `%LOCALAPPDATA%\ZZZ_Desktop\fairy_memory.json` | Custom path for Fairy's local memory JSON file. |
| `FAIRY_LOCATION` | *(auto IP / memory)* | Default city used by free zero-key `[CMD:WEATHER]` (`wttr.in`) when no city is spoken/specified (overrides remembered `location`). |
| `FAIRY_TTS` | `edge` (enabled) | Set to `off` (or `0`, `false`, `no`, `none`, `disabled`) to mute voice output globally. |
| `FAIRY_TTS_VOICE` | `zh-CN-XiaoxiaoNeural` | Any `edge-tts` voice (e.g., `zh-CN-XiaoyiNeural`, `en-US-AriaNeural`). |
| `FAIRY_TTS_RATE` | `+6%` | Speech speed adjustment (e.g., `+0%`, `+12%`, `-5%`). |
| `FAIRY_TTS_PITCH` | `+2Hz` | Speech pitch adjustment (e.g., `+0Hz`, `+4Hz`, `-2Hz`). |
| `FAIRY_TTS_LEAD_SILENCE_MS` | `350` | Leading silence (ms) prepended to TTS MP3s so the first syllable isn't clipped. |
| `FAIRY_WAKE_PHRASES` | `hi fairy,hey fairy,hello fairy,ok fairy` | Comma-separated offline Vosk wake phrases. |
| `FAIRY_WAKE_ACK` | `on` | Set to `off` to use a chime only instead of spoken `"我在"` after wake word. |
| `FAIRY_WAKE_ACK_TEXT` | `我在` | Customize the cached spoken wake acknowledgement phrase. |
| `FAIRY_MIC_DEVICE` | *(system default)* | Microphone index or partial name from `fairy_voice.py --list-devices`. |
| `FAIRY_VAD_THRESHOLD` | *(auto-calibrated)* | Manual RMS onset threshold for hysteresis VAD (e.g., `0.005`). |
| `FAIRY_VOSK_MODEL_PATH` | `%LOCALAPPDATA%\ZZZ_Desktop\models\vosk-model-small-en-us-0.15` | Custom local directory for the offline Vosk model. |
| `FAIRY_CHIME` | `on` | Set to `off` to silence Windows confirmation beeps. |
| `FAIRY_AUTO_UPDATE_CHECK` | `on` | Set to `off` to disable background GitHub Release update checks. |
| `FAIRY_UPDATE_REPO` | `Heliopoliz/zzzdesktop` | Override the GitHub `owner/repo` checked for official Releases. |
| `FAIRY_UPDATE_INTERVAL_MINUTES` | `30` | Cache TTL between quiet background GitHub Release checks (min `5`). |
| `FAIRY_GITHUB_TOKEN` | *(unset)* | Optional GitHub token to raise anonymous API rate limits. |

**Example — try `gemini-helium` first with automatic Hydrogen → Flash-Lite fallback:**

```powershell
setx FAIRY_MODEL "gemini-helium"
```

**To clear a previously set user variable and revert to the default:**

```powershell
[Environment]::SetEnvironmentVariable("FAIRY_MODEL", $null, "User")
```

### Add Custom Launchable Apps

Edit `ZZZ_Desktop\@Resources\fairy_apps.json` (commands run with `shell=False`; unsafe characters are rejected):

```json
{
  "apps": {
    "zzz": ["C:\\Program Files\\HoYoPlay\\launcher.exe"]
  }
}
```

Then ask Fairy: `打开 zzz`.

---

## Step 9 — Updating

### Built-In One-Click / Voice Update (Recommended)
Fairy checks published **GitHub Releases** automatically on skin load and roughly once an hour (zero alerts for dev commits). When a **`NEW vX.Y.Z`** badge appears in the Terminal header:
- Tell Fairy by text, `MIC`, or `"Hi Fairy"`: **`更新`** / **`升级到最新版本`** / **`Update Fairy`**, **or**
- Click the **`NEW vX.Y.Z`** badge directly.

Both Git-clone (+ junction) and standalone ZIP installs are supported (preserving `fairy_apps.json`, `fairy_output.txt`, and `Fonts/`), dependencies are updated automatically, the wake daemon restarts if running, and skins refresh once Fairy finishes speaking.

### Manual Git Update
If you installed via Git + Junction Link (Option A) and want the latest unreleased `main` branch commits:

```powershell
git pull
python -m pip install -r requirements.txt
```

Then right-click Rainmeter's tray icon → **Refresh all**.

---

## Troubleshooting

| Symptom | Cause & Fix |
| :--- | :--- |
| `[警告] 未检测到环境变量 GEMINI_API_KEY` | `setx` does not update already-open terminals or running Rainmeter. Reload in PowerShell with `$env:GEMINI_API_KEY = [Environment]::GetEnvironmentVariable("GEMINI_API_KEY", "User")`, and fully **Exit → reopen Rainmeter**. |
| `The system cannot find the path specified.` on `mklink /J` | Your `Documents` folder is redirected by OneDrive or `Rainmeter\Skins` doesn't exist yet. Use the exact Option A PowerShell block above (`GetFolderPath("MyDocuments")` + `New-Item -Force`). |
| `503 UNAVAILABLE` / high demand or slow replies | New free-tier Gemini models (`gemini-helium`, `gemini-3.8-flash`) spike under load. Keep the default `gemini-4-hydrogen` (`thinking_level=low`) with fallback to `gemini-3.5-flash-lite`. Run with `--verbose` to check per-model latency and `thoughts_tokens`. Also avoid clicking inside PowerShell while a command runs (QuickEdit pauses output until you press Enter). |
| `404 NOT_FOUND` on a model name | That model may be retired for your key (e.g., `gemini-2.5-flash`). Run `--list-models` and clear any old `FAIRY_MODEL` override. |
| Fairy replies in text, but no voice plays | Verify `edge-tts` is installed (`python -m pip install -r requirements.txt`), confirm internet access, and run Step 4b with `--verbose` (`python ZZZ_Desktop\@Resources\fairy_backend.py --no-rainmeter --verbose --speak "测试"`) to see retry or Windows MCI error details. Fairy automatically retries transient `edge-tts` drops; if still offline, it falls back to timed visual Speaking animation. |
| Typing in the Terminal and pressing Enter does nothing | Rainmeter may not find `pythonw.exe` on `PATH`. Run `where.exe pythonw` in PowerShell, then put the full path into `PythonExe=` inside `ZZZ_Desktop\@Resources\Variables.inc` and refresh Rainmeter. |
| `fairy_output.txt` is missing after cloning | Normal — `ZZZ_Desktop/@Resources/fairy_output.txt` is created automatically on your first query and intentionally ignored by Git. |
| `MIC` or `WAKE` hears nothing / microphone permission error | Enable desktop app access under **Windows Settings → Privacy & security → Microphone → Let desktop apps access your microphone**. |
| Wrong microphone picked or recording stops too early/late | Run `python ZZZ_Desktop\@Resources\fairy_voice.py --list-devices` to pick the right mic (`setx FAIRY_MIC_DEVICE "<index>"`). Run `--once --no-rainmeter --verbose` or `--daemon --no-rainmeter --verbose` to see `vad onset=... sustain=... max_rms=...`, and tune `setx FAIRY_VAD_THRESHOLD "0.005"` if needed. Restart Rainmeter afterward. |
| First-run Vosk model download fails or is slow | Download `vosk-model-small-en-us-0.15.zip` manually from `https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip`, unzip it to `%LOCALAPPDATA%\ZZZ_Desktop\models\vosk-model-small-en-us-0.15` (or point `FAIRY_VOSK_MODEL_PATH` to the extracted folder). |
| Auto-update says `检测到本地代码存在未提交修改` | In Git-clone installs, Fairy refuses to overwrite uncommitted edits to tracked files. Commit or `git stash` your local edits, then ask Fairy to update again. |
| Update check reports `GitHub API 请求受限 (HTTP 403/429)` | Unauthenticated GitHub API requests share an IP rate limit. Wait and retry later, or set `setx FAIRY_GITHUB_TOKEN "<your_token>"` (read-only public access) and restart Rainmeter. |
