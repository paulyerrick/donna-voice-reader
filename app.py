#!/usr/bin/env python3
"""Donna — Voice Reader desktop app."""

import sys
import os
import io
import json
import secrets
import threading
import webview
from flask import Flask, request, jsonify, Response

# ─── Paths (dev + PyInstaller bundle) ─────────────────────────────────────────
def get_app_root():
    if getattr(sys, 'frozen', False):
        return sys._MEIPASS
    return os.path.dirname(os.path.abspath(__file__))

APP_ROOT = get_app_root()
STATIC_FOLDER = os.path.join(APP_ROOT, 'static')
INDEX_HTML_PATH = os.path.join(STATIC_FOLDER, 'index.html')
MINI_HTML_PATH = os.path.join(STATIC_FOLDER, 'mini.html')
VOICES_CATALOG_PATH = os.path.join(APP_ROOT, 'voices.json')
ICON_PATH = os.path.join(APP_ROOT, 'assets', 'Donna.icns')
if not os.path.isfile(ICON_PATH):
    ICON_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'assets', 'Donna.icns')

def get_config_dir():
    if sys.platform == 'darwin':
        base = os.path.join(os.path.expanduser('~'), 'Library', 'Application Support', 'Donna')
    else:
        base = os.path.join(os.path.expanduser('~'), '.donna')
    os.makedirs(base, exist_ok=True)
    return base

CONFIG_PATH = os.path.join(get_config_dir(), 'config.json')
TOKEN_PATH = os.path.join(get_config_dir(), '.api_token')

app = Flask(__name__, static_folder=STATIC_FOLDER, static_url_path='')

API_TOKEN = secrets.token_urlsafe(32)
PORT = 17895
BASE_URL = f'http://127.0.0.1:{PORT}'
_shell = None        # macos_shell module on macOS
AppHelper = None
MAX_TTS_CHARS = 8000
FLUID_SCHEMES = frozenset({'donna', 'ocean', 'sunset', 'forest', 'mono'})
_page_html_cache = {}

# Reading speed (1.0 = normal). Local Kokoro voices honor the full range; cloud
# providers clamp to what their APIs accept. OpenAI's gpt-4o-mini-tts ignores
# the speed parameter, so pace is requested through its instructions instead.
SPEED_MIN = 0.5
SPEED_MAX = 2.0
PROVIDER_SPEED_RANGE = {
    'elevenlabs': (0.7, 1.2),
    'cartesia': (0.6, 1.5),
}


def parse_speed(value):
    """Return a speed in [SPEED_MIN, SPEED_MAX], or None if value is not a number."""
    try:
        speed = float(value)
    except (TypeError, ValueError):
        return None
    if speed != speed:  # NaN
        return None
    return round(min(SPEED_MAX, max(SPEED_MIN, speed)), 3)


def provider_speed(provider, speed):
    low, high = PROVIDER_SPEED_RANGE.get(provider, (SPEED_MIN, SPEED_MAX))
    return min(high, max(low, speed))


def _openai_pace_instructions(speed):
    if abs(speed - 1.0) < 0.02:
        return None
    pace = 'faster' if speed > 1 else 'slower'
    return (f"Speak at a {pace} pace than normal, about {speed:g} times your usual "
            "speaking rate, while staying clear and natural.")

DEFAULT_CONFIG = {
    "openai_api_key": "",
    "elevenlabs_api_key": "",
    "cartesia_api_key": "",
    "default_provider": "local",
    "selected_voice": "",
    "account_tier": "free",
    "fluid_scheme": "donna",
    "fluid_reactive": True,
    "launch_at_login": True,
    "speed": 1.0,
}

# Held across load -> modify -> save so concurrent requests don't drop changes.
_config_lock = threading.RLock()

def load_config():
    with _config_lock:
        if os.path.exists(CONFIG_PATH):
            try:
                os.chmod(CONFIG_PATH, 0o600)
            except OSError:
                pass
            with open(CONFIG_PATH) as f:
                cfg = DEFAULT_CONFIG.copy()
                cfg.update(json.load(f))
                return cfg
        return DEFAULT_CONFIG.copy()

def save_config(cfg):
    # Write a temp file and swap it in, so a crash or overlapping save can
    # never leave a half-written config (which holds the API keys).
    with _config_lock:
        tmp_path = f'{CONFIG_PATH}.tmp'
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as f:
            json.dump(cfg, f, indent=2)
        os.replace(tmp_path, CONFIG_PATH)

def require_api_token():
    if request.headers.get('X-Donna-Token') != API_TOKEN:
        return jsonify({"error": "Forbidden"}), 403
    return None

def get_json_body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return None
    return data

def provider_http_error(provider_name, status_code):
    raise ValueError(f"{provider_name} API error ({status_code}). Check your API key and try again.")

# ─── Curated voice catalog (edit voices.json to change offerings) ─────────────
_voice_catalog_cache = None

def load_voice_catalog():
    global _voice_catalog_cache
    if _voice_catalog_cache is None:
        with open(VOICES_CATALOG_PATH, encoding='utf-8') as f:
            _voice_catalog_cache = json.load(f)
    return _voice_catalog_cache

def get_account_tier(cfg):
    return cfg.get('account_tier', 'free')

def voices_for_provider(provider, cfg):
    """Return voices available to this user. Beta unlocks premium; free tier gets 5 curated voices."""
    catalog = load_voice_catalog()
    prov = catalog.get('providers', {}).get(provider, {})
    free = prov.get('free', [])
    premium = prov.get('premium', [])
    tier = get_account_tier(cfg)
    if catalog.get('beta_all_free') or tier in ('beta', 'premium'):
        return free + premium
    return free

def is_voice_allowed(provider, voice_id, cfg):
    return any(v['id'] == voice_id for v in voices_for_provider(provider, cfg))

# ─── TTS Providers ────────────────────────────────────────────────────────────
CARTESIA_API_VERSION = '2026-03-01'
CARTESIA_MODEL_ID = 'sonic-3.5'
STREAM_SAMPLE_RATE = 24000
# Even byte counts (2 bytes/sample at 24 kHz mono = 48,000 B/s):
# ~100 ms initial flush for snappy start, ~400 ms steady-state chunks.
FIRST_CLOUD_PCM_BYTES = 4800
CLOUD_PCM_CHUNK_BYTES = 19200

_http_pool_instance = None
_http_pool_lock = threading.Lock()


def _http_pool():
    """Shared keep-alive HTTPS pool so cloud TTS skips repeated TLS handshakes."""
    global _http_pool_instance
    if _http_pool_instance is None:
        with _http_pool_lock:
            if _http_pool_instance is None:
                import certifi
                import urllib3

                _http_pool_instance = urllib3.PoolManager(
                    num_pools=4,
                    maxsize=4,
                    cert_reqs='CERT_REQUIRED',
                    ca_certs=certifi.where(),
                )
    return _http_pool_instance


def _cloud_post_bytes(provider_name, url, headers, payload):
    import urllib3

    body = json.dumps(payload).encode('utf-8')
    resp = _http_pool().request(
        'POST',
        url,
        body=body,
        headers=headers,
        timeout=urllib3.Timeout(connect=10.0, read=60.0),
        retries=False,
    )
    if resp.status >= 400:
        provider_http_error(provider_name, resp.status)
    return resp.data


def _cloud_stream_pcm(provider_name, url, headers, payload, should_stop=None):
    """Stream 24 kHz 16-bit LE mono PCM chunks over a keep-alive HTTPS connection."""
    import urllib3

    body = json.dumps(payload).encode('utf-8')
    resp = _http_pool().request(
        'POST',
        url,
        body=body,
        headers=headers,
        preload_content=False,
        timeout=urllib3.Timeout(connect=10.0, read=60.0),
        retries=False,
    )
    aborted = False
    try:
        if resp.status >= 400:
            resp.read()
            provider_http_error(provider_name, resp.status)

        buf = bytearray()
        sent_first = False
        produced = False
        for chunk in resp.stream(4096):
            if should_stop and should_stop():
                aborted = True
                resp.close()
                return
            if not chunk:
                continue
            buf.extend(chunk)
            target = CLOUD_PCM_CHUNK_BYTES if sent_first else FIRST_CLOUD_PCM_BYTES
            if len(buf) >= target:
                even = len(buf) & ~1
                if even:
                    yield bytes(buf[:even])
                    del buf[:even]
                    sent_first = True
                    produced = True

        even = len(buf) & ~1
        if even and not (should_stop and should_stop()):
            yield bytes(buf[:even])
            produced = True
        if not produced and not (should_stop and should_stop()):
            raise ValueError(f"{provider_name} returned no audio.")
    finally:
        if not aborted:
            resp.release_conn()


def _openai_request(text, voice, cfg, fmt, speed=1.0):
    api_key = cfg.get('openai_api_key', '')
    if not api_key:
        raise ValueError("OpenAI API key not set. Add it in Settings.")
    voices = [v['id'] for v in voices_for_provider('openai', cfg)]
    if voice not in voices:
        voice = voices[0] if voices else "alloy"
    url = "https://api.openai.com/v1/audio/speech"
    headers = {
        'Authorization': f'Bearer {api_key}',
        'Content-Type': 'application/json',
    }
    payload = {
        "model": "gpt-4o-mini-tts",
        "input": text,
        "voice": voice,
        "response_format": fmt,
    }
    instructions = _openai_pace_instructions(speed)
    if instructions:
        payload["instructions"] = instructions
    return url, headers, payload


def _elevenlabs_request(text, voice, cfg, stream=False, speed=1.0):
    api_key = cfg.get('elevenlabs_api_key', '')
    if not api_key:
        raise ValueError("ElevenLabs API key not set. Add it in Settings.")
    if stream:
        url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice}/stream?output_format=pcm_24000"
        accept = 'application/octet-stream'
    else:
        url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice}"
        accept = 'audio/mpeg'
    headers = {
        'xi-api-key': api_key,
        'Content-Type': 'application/json',
        'Accept': accept,
    }
    payload = {
        "text": text,
        "model_id": "eleven_multilingual_v2",
        "voice_settings": {
            "stability": 0.5,
            "similarity_boost": 0.75,
            "speed": provider_speed('elevenlabs', speed),
        },
    }
    return url, headers, payload


def _cartesia_request(text, voice, cfg, stream=False, speed=1.0):
    api_key = cfg.get('cartesia_api_key', '')
    if not api_key:
        raise ValueError("Cartesia API key not set. Add it in Settings.")
    url = "https://api.cartesia.ai/tts/bytes"
    if stream:
        output_format = {
            "container": "raw",
            "encoding": "pcm_s16le",
            "sample_rate": STREAM_SAMPLE_RATE,
        }
        accept = 'application/octet-stream'
    else:
        output_format = {
            "container": "mp3",
            "sample_rate": 44100,
            "bit_rate": 128000,
        }
        accept = 'audio/mpeg'
    headers = {
        'X-API-Key': api_key,
        'Cartesia-Version': CARTESIA_API_VERSION,
        'Content-Type': 'application/json',
        'Accept': accept,
    }
    payload = {
        "model_id": CARTESIA_MODEL_ID,
        "transcript": text,
        "voice": {"mode": "id", "id": voice},
        "output_format": output_format,
    }
    if abs(speed - 1.0) >= 0.01:
        payload["generation_config"] = {"speed": provider_speed('cartesia', speed)}
    return url, headers, payload


def _local_voice(voice, cfg):
    from kokoro_engine import VOICE_FILES

    voices = [v['id'] for v in voices_for_provider('local', cfg)]
    if voice not in voices:
        voice = voices[0] if voices else "af_heart"
    if voice not in VOICE_FILES:
        voice = "af_heart"
    return voice


def tts_local(text, voice, cfg, speed=1.0):
    """Local neural TTS via bundled Kokoro-82M (MLX, Apache 2.0)."""
    from kokoro_engine import synthesize

    return synthesize(text, _local_voice(voice, cfg), APP_ROOT, speed=speed)


def tts_openai(text, voice, cfg, speed=1.0):
    """OpenAI TTS via pooled HTTPS (no SDK dependency)."""
    url, headers, payload = _openai_request(text, voice, cfg, fmt="mp3", speed=speed)
    return _cloud_post_bytes("OpenAI", url, headers, payload)


def tts_elevenlabs(text, voice, cfg, speed=1.0):
    """ElevenLabs TTS via pooled HTTPS."""
    url, headers, payload = _elevenlabs_request(text, voice, cfg, stream=False, speed=speed)
    return _cloud_post_bytes("ElevenLabs", url, headers, payload)


def tts_cartesia(text, voice, cfg, speed=1.0):
    """Cartesia TTS via pooled HTTPS."""
    url, headers, payload = _cartesia_request(text, voice, cfg, stream=False, speed=speed)
    return _cloud_post_bytes("Cartesia", url, headers, payload)


# Stream providers yield (span, pcm_bytes). span is (start, length) of the text
# segment that pcm_bytes begins, or None when the provider can't tell (cloud).
def _js_index(text, index):
    """Python str index -> JavaScript (UTF-16 code unit) index."""
    return len(text[:index].encode('utf-16-le')) // 2


def stream_local(text, voice, cfg, speed=1.0, should_stop=None):
    from kokoro_engine import stream_segments, pcm16

    for start, length, audio in stream_segments(
        text, _local_voice(voice, cfg), APP_ROOT, should_stop=should_stop, speed=speed
    ):
        js_start = _js_index(text, start)
        js_length = _js_index(text, start + length) - js_start
        yield (js_start, js_length), pcm16(audio)


def _unmarked(chunks):
    for chunk in chunks:
        yield None, chunk


def stream_openai(text, voice, cfg, speed=1.0, should_stop=None):
    url, headers, payload = _openai_request(text, voice, cfg, fmt="pcm", speed=speed)
    yield from _unmarked(_cloud_stream_pcm("OpenAI", url, headers, payload, should_stop=should_stop))


def stream_elevenlabs(text, voice, cfg, speed=1.0, should_stop=None):
    url, headers, payload = _elevenlabs_request(text, voice, cfg, stream=True, speed=speed)
    yield from _unmarked(_cloud_stream_pcm("ElevenLabs", url, headers, payload, should_stop=should_stop))


def stream_cartesia(text, voice, cfg, speed=1.0, should_stop=None):
    url, headers, payload = _cartesia_request(text, voice, cfg, stream=True, speed=speed)
    yield from _unmarked(_cloud_stream_pcm("Cartesia", url, headers, payload, should_stop=should_stop))


PROVIDERS = {
    'local': tts_local,
    'openai': tts_openai,
    'elevenlabs': tts_elevenlabs,
    'cartesia': tts_cartesia,
}

STREAM_PROVIDERS = {
    'local': stream_local,
    'openai': stream_openai,
    'elevenlabs': stream_elevenlabs,
    'cartesia': stream_cartesia,
}

# ─── Routes ───────────────────────────────────────────────────────────────────
def get_page_html(path):
    """Serve a static page with the per-launch API token injected."""
    if path not in _page_html_cache:
        with open(path, encoding='utf-8') as f:
            body = f.read()
        inject = f'<script>window.__DONNA_API_TOKEN={json.dumps(API_TOKEN)};</script>'
        _page_html_cache[path] = body.replace('</head>', inject + '\n</head>', 1)
    return _page_html_cache[path]

@app.route('/')
def index():
    return Response(get_page_html(INDEX_HTML_PATH), mimetype='text/html')

@app.route('/mini')
def mini():
    return Response(get_page_html(MINI_HTML_PATH), mimetype='text/html')

@app.route('/api/voices')
def get_voices():
    cfg = load_config()
    catalog = load_voice_catalog()
    return jsonify({
        'local': voices_for_provider('local', cfg),
        'openai': voices_for_provider('openai', cfg),
        'elevenlabs': voices_for_provider('elevenlabs', cfg),
        'cartesia': voices_for_provider('cartesia', cfg),
        'account_tier': get_account_tier(cfg),
        'beta_all_free': catalog.get('beta_all_free', False),
    })

@app.route('/api/config', methods=['GET'])
def get_config():
    cfg = load_config()
    return jsonify({
        "openai_set": bool(cfg.get('openai_api_key')),
        "elevenlabs_set": bool(cfg.get('elevenlabs_api_key')),
        "cartesia_set": bool(cfg.get('cartesia_api_key')),
        "default_provider": cfg.get('default_provider', 'local'),
        "selected_voice": cfg.get('selected_voice', ''),
        "account_tier": get_account_tier(cfg),
        "fluid_scheme": cfg.get('fluid_scheme', 'donna'),
        "fluid_reactive": cfg.get('fluid_reactive', True),
        "speed": parse_speed(cfg.get('speed', 1.0)) or 1.0,
    })

@app.route('/api/config', methods=['POST'])
def set_config():
    denied = require_api_token()
    if denied:
        return denied
    data = get_json_body()
    if data is None:
        return jsonify({"error": "Invalid JSON body"}), 400
    with _config_lock:
        return _apply_config(data)

def _apply_config(data):
    cfg = load_config()
    for key in ['openai_api_key', 'elevenlabs_api_key', 'cartesia_api_key']:
        if key in data:
            cfg[key] = str(data[key]).strip()
    if 'default_provider' in data:
        provider = data['default_provider']
        if provider not in PROVIDERS:
            return jsonify({"error": f"Unknown provider: {provider}"}), 400
        cfg['default_provider'] = provider
    if 'selected_voice' in data:
        cfg['selected_voice'] = str(data['selected_voice']).strip()
    if 'fluid_scheme' in data:
        scheme = data['fluid_scheme']
        if scheme not in FLUID_SCHEMES:
            return jsonify({"error": f"Unknown theme: {scheme}"}), 400
        cfg['fluid_scheme'] = scheme
    if 'fluid_reactive' in data:
        cfg['fluid_reactive'] = bool(data['fluid_reactive'])
    if 'speed' in data:
        speed = parse_speed(data['speed'])
        if speed is None:
            return jsonify({"error": "Speed must be a number"}), 400
        cfg['speed'] = speed
    save_config(cfg)
    return jsonify({"ok": True})

def parse_tts_request():
    """Validate a TTS request. Returns (params, None) or (None, error_response)."""
    denied = require_api_token()
    if denied:
        return None, denied
    data = get_json_body()
    if data is None:
        return None, (jsonify({"error": "Invalid JSON body"}), 400)

    text = str(data.get('text', '')).strip()
    provider = data.get('provider', 'openai')
    voice = str(data.get('voice', '')).strip()
    speed = parse_speed(data.get('speed', 1.0))
    if speed is None:
        return None, (jsonify({"error": "Speed must be a number"}), 400)
    if not text:
        return None, (jsonify({"error": "No text provided"}), 400)
    if len(text) > MAX_TTS_CHARS:
        return None, (jsonify({"error": f"Text too long (max {MAX_TTS_CHARS} characters)"}), 400)
    if provider not in PROVIDERS:
        return None, (jsonify({"error": f"Unknown provider: {provider}"}), 400)

    cfg = load_config()
    if not is_voice_allowed(provider, voice, cfg):
        return None, (jsonify({"error": "That voice is not available on your plan."}), 400)
    return (text, provider, voice, speed, cfg), None

@app.route('/api/tts', methods=['POST'])
def synthesize():
    params, error = parse_tts_request()
    if error:
        return error
    text, provider, voice, speed, cfg = params

    try:
        audio_bytes = PROVIDERS[provider](text, voice, cfg, speed=speed)
        if provider == 'local':
            mime = 'audio/wav'
            filename = 'tts.wav'
        else:
            mime = 'audio/mpeg'
            filename = 'tts.mp3'
        return Response(io.BytesIO(audio_bytes), mimetype=mime,
                        headers={'Content-Disposition': f'inline; filename="{filename}"'})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception:
        return jsonify({"error": "Speech generation failed. Please try again."}), 500

# Streaming wire format: a sequence of frames, each
#   1 byte type | 4 bytes big-endian payload length | payload
# Types: b'A' = 16-bit little-endian mono PCM at 24 kHz, b'T' = text marker
# (two 4-byte big-endian ints: start and length, in UTF-16 code units, of the
# text segment whose audio follows; local voices only), b'E' = UTF-8 error
# message, b'D' = done (empty payload). A stream that ends without 'D' or 'E'
# was cut off.
_stream_generation = 0
_stream_generation_lock = threading.Lock()

def _frame(kind, payload=b''):
    return kind + len(payload).to_bytes(4, 'big') + payload

@app.route('/api/tts/stream', methods=['POST'])
def synthesize_stream():
    """Stream 24 kHz PCM16 audio for local and cloud providers as chunks arrive."""
    global _stream_generation
    params, error = parse_tts_request()
    if error:
        return error
    text, provider, voice, speed, cfg = params

    # A newer stream supersedes this one (new text, voice change, or Clear), so
    # stop generating or reading upstream for a listener that moved on.
    with _stream_generation_lock:
        _stream_generation += 1
        my_generation = _stream_generation

    def superseded():
        return _stream_generation != my_generation

    def generate():
        try:
            chunks = STREAM_PROVIDERS[provider](
                text, voice, cfg, speed=speed, should_stop=superseded
            )
            for span, pcm_bytes in chunks:
                if span is not None:
                    start, length = span
                    yield _frame(b'T', start.to_bytes(4, 'big') + length.to_bytes(4, 'big'))
                if pcm_bytes:
                    yield _frame(b'A', pcm_bytes)
            if not superseded():
                yield _frame(b'D')
        except ValueError as e:
            yield _frame(b'E', str(e).encode('utf-8'))
        except Exception:
            yield _frame(b'E', b'Speech generation failed. Please try again.')

    return Response(generate(), mimetype='application/octet-stream', headers={
        'Cache-Control': 'no-store',
        'X-Sample-Rate': str(STREAM_SAMPLE_RATE),
    })

# ─── Desktop launcher ─────────────────────────────────────────────────────────
def warm_local_engine():
    """Load Kokoro while the window opens so the first Play doesn't wait on it."""
    try:
        from kokoro_engine import warm_up
        warm_up(APP_ROOT)
    except Exception as e:
        # Not fatal: the first local request will load the model (and report
        # any real problem to the user).
        print(f"Local voice warm-up skipped: {e}", file=sys.stderr)


class DonnaApi:
    """JS bridge for native window actions (shared by the main window and the
    menu-bar quick-read panel)."""

    def toggle_fullscreen(self):
        window = webview.active_window()
        if window:
            window.toggle_fullscreen()

    # Main window -> panel
    def report_state(self, state):
        if _shell:
            _shell.relay_state(state)

    # Panel -> main window
    def remote(self, action, value=None):
        if _shell:
            _shell.remote(action, value)

    def get_state(self):
        return _shell.last_state() if _shell else {}

    def hide_panel(self):
        if _shell:
            AppHelper.callAfter(_shell.hide_mini)

    def open_main(self):
        if _shell:
            AppHelper.callAfter(_shell.hide_mini, False)
            AppHelper.callAfter(_shell.show_window)


def _save_launch_at_login(enabled):
    with _config_lock:
        cfg = load_config()
        cfg['launch_at_login'] = bool(enabled)
        save_config(cfg)


def main():
    try:
        with open(TOKEN_PATH, 'w', encoding='utf-8') as f:
            f.write(API_TOKEN)
        os.chmod(TOKEN_PATH, 0o600)
    except OSError:
        pass

    from werkzeug.serving import make_server
    server = make_server('127.0.0.1', PORT, app, threaded=True)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    threading.Thread(target=warm_local_engine, daemon=True).start()

    global _shell, AppHelper
    if sys.platform == 'darwin':
        import macos_shell
        from PyObjCTools import AppHelper
        _shell = macos_shell
    shell = _shell
    api = DonnaApi()

    window = webview.create_window(
        'Donna - Voice Reader',
        BASE_URL,
        width=960,
        height=900,
        min_size=(640, 700),
        text_select=True,
        frameless=True,
        easy_drag=True,
        js_api=api,
        hidden=bool(shell and shell.started_in_background()),
    )
    mini_window = None
    if shell:
        mini_window = webview.create_window(
            'Donna Quick Read',
            f'{BASE_URL}/mini',
            width=380,
            height=236,
            resizable=False,
            frameless=True,
            easy_drag=False,
            hidden=True,
            on_top=True,
            background_color='#0c0c10',
            js_api=api,
        )
        shell.install(
            window,
            mini_window,
            get_launch_at_login=lambda: bool(load_config().get('launch_at_login', True)),
            save_launch_at_login=_save_launch_at_login,
        )
    # The built Donna.app gets its Dock icon from the bundle (Info.plist), which
    # lets macOS apply its own icon treatment. Only override at runtime when
    # running from source, where the Dock would otherwise show the Python icon.
    frozen = getattr(sys, 'frozen', False)
    icon = ICON_PATH if not frozen and os.path.isfile(ICON_PATH) else None
    webview.start(icon=icon)
    os._exit(0)

if __name__ == '__main__':
    main()
