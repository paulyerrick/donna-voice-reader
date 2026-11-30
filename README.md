# Donna Voice Reader

A macOS desktop app that reads text aloud with natural voices. Paste or type text, press play, and listen — with a reactive WebGL fluid background that responds to the audio.

**Default voices run fully offline** via bundled [Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M) (Apache 2.0). Cloud providers are optional.

## Download & install

1. Go to **[Releases](https://github.com/paulyerrick/donna-voice-reader/releases)** and download **Donna-Voice-Reader-*-macOS.dmg** (recommended) or the ZIP.
2. Open the DMG and drag **Donna** to **Applications**.
3. **First launch:** Donna is not code-signed. Right-click **Donna** in Applications → **Open** → **Open** again to confirm.

The download is ~250 MB (Apple Silicon, macOS 14+) and includes the local neural TTS model and MLX runtime.

## Quick start

1. Launch **Donna**.
2. Paste or type text in the main field.
3. Press **Play** (or `⌘↩` / Space when the text field is not focused).
4. Use **Settings** (gear icon) to pick a voice, theme, or cloud provider.

**Local voices** (Settings → Provider → **Local**) work with no API key. For OpenAI, ElevenLabs, or Cartesia, add your API key under Settings → Provider.

## Features

- **Offline TTS** — five curated Kokoro voices running locally on Apple Silicon GPU via MLX, no account required
- **Cloud TTS** — OpenAI, ElevenLabs, and Cartesia (API keys in Settings)
- **Reactive background** — WebGL fluid shader with audio-reactive motion (toggle in Settings)
- **Themes** — Donna, Ocean, Sunset, Forest, Mono
- **Playback controls** — play/pause, skip ±10 seconds
- **Reading speed** — 0.75× to 2× under the play button (local voices use the full range; ElevenLabs caps at 1.2×, Cartesia at 1.5×, OpenAI follows it loosely). Changing speed mid-read picks up from the current sentence
- **Quick read from the menu bar** — click the waveform icon for a small panel; paste text and Donna starts reading right away. Reading continues after the panel closes
- **Menu-bar app** — closing the window keeps Donna running in the menu bar (waveform icon); right-click the icon to open the full window, toggle Open at Login, or quit. **Open at Login** (on by default in the built app, toggle it in the menu-bar menu) starts Donna in the background when you log in

## Keyboard shortcuts

| Shortcut | Action |
|----------|--------|
| `⌘↩` | Play / pause |
| Space | Play / pause (when text field is not focused) |
| `⌘F` | Toggle fullscreen |
| `Shift` + `.` / `Shift` + `,` | Faster / slower |
| `⌘W` | Close window (Donna stays in the menu bar) |
| `⌘Q` | Quit Donna |

## Requirements

- **Apple Silicon Mac** (M1 or newer) running **macOS 14 (Sonoma)** or later
- **Optional:** API keys for cloud providers only

Config is stored at `~/Library/Application Support/Donna/config.json`.

## Build from source

Requires an **Apple Silicon Mac** and native arm64 **Python 3.10–3.12**. Install one with `uv python install 3.12` or Apple Silicon Homebrew (`/opt/homebrew`).

```bash
git clone https://github.com/paulyerrick/donna-voice-reader.git
cd donna-voice-reader
./build_mac.sh
open dist/Donna.app
```

`build_mac.sh` creates a venv, installs dependencies (targeting macOS 14+ MLX wheels), downloads and compacts Kokoro MLX weights into `assets/kokoro/`, and runs PyInstaller.

### Development

```bash
python3.12 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
./scripts/download_kokoro_assets.sh   # once, for local voices
python app.py
```

The dev server runs at `http://127.0.0.1:17895` inside a pywebview window.

## Release packaging

Maintainers with [GitHub CLI](https://cli.github.com/) authenticated:

```bash
./scripts/publish_release.sh v0.3.0
```

This builds `Donna.app`, creates DMG + ZIP under `release/`, and publishes to GitHub Releases.

## Project layout

| Path | Purpose |
|------|---------|
| `app.py` | Flask API + pywebview desktop shell |
| `macos_shell.py` | Window buttons, menu-bar icon, Open at Login (LaunchAgent) |
| `kokoro_engine.py` | Local MLX Kokoro TTS engine and streaming segmentation |
| `kokoro_mlx/` | Minimal pure-MLX Kokoro-82M model and pipeline |
| `static/index.html` | UI (fluid shader, glass panels, settings) |
| `static/mini.html` | Menu-bar quick-read panel (remote for the main window) |
| `voices.json` | Curated voice catalog per provider |
| `Donna.spec` | PyInstaller bundle spec |
| `build_mac.sh` | One-command macOS build |
| `scripts/download_kokoro_assets.sh` | Fetch and compact MLX Kokoro weights for dev/build |

## License

See repository license. Kokoro-82M is [Apache 2.0](https://huggingface.co/hexgrad/Kokoro-82M).
