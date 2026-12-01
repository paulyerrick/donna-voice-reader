"""Bundled Kokoro-82M local TTS engine powered by Apple Silicon MLX."""

import io
import json
import os
import re
import threading
import wave
import numpy as np

_model = None
_pipelines = {}
_voice_dir = None
_init_lock = threading.Lock()
# MLX command streams and misaki G2P are shared across Flask worker threads,
# so serialize synthesis calls cleanly.
_synth_lock = threading.Lock()
SAMPLE_RATE = 24000
# MLX keeps freed GPU buffers for reuse and, by default, never gives them back.
# Varying sentence lengths make those buffers pile up (24 GB after a few minutes
# of audio in testing), and the oversized cache also halves synthesis speed.
MLX_CACHE_LIMIT_BYTES = 64 * 1024 * 1024

# Streaming segment sizes (characters). Keep the very first segment concise so
# audio starts quickly; later segments group sentences for natural prosody.
FIRST_SEGMENT_CHARS = 100
SEGMENT_CHARS = 360

# Whitespace after sentence-ending punctuation, optionally followed by one closing
# quote/bracket (kept with its sentence). Two fixed-width lookbehinds because
# Python's re does not support variable-width lookbehind.
_SENTENCE_END = re.compile(r'(?<=[.!?\u2026])\s+|(?<=[.!?\u2026]["\'\u201d\u2019)\]])\s+')

MODEL_FP16_FILENAME = "kokoro-v1_0-mlx-fp16.safetensors"
MODEL_RAW_FILENAME = "kokoro-v1_0.safetensors"

VOICE_FILES = {
    "af_heart": "af_heart.safetensors",
    "af_bella": "af_bella.safetensors",
    "am_adam": "am_adam.safetensors",
    "am_michael": "am_michael.safetensors",
    "bf_emma": "bf_emma.safetensors",
}


def _find_model_file(directory):
    for name in (MODEL_FP16_FILENAME, MODEL_RAW_FILENAME):
        path = os.path.join(directory, name)
        if os.path.isfile(path):
            return path
    return None


def resolve_kokoro_dir(app_root):
    bundled = os.path.join(app_root, "kokoro")
    if _find_model_file(bundled):
        return bundled
    dev = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "kokoro")
    if _find_model_file(dev):
        return dev
    raise FileNotFoundError(
        "Kokoro MLX model files not found. Run scripts/download_kokoro_assets.sh before building."
    )


def _audio_to_wav(audio):
    audio = np.asarray(audio, dtype=np.float32).reshape(-1)
    if audio.size == 0:
        raise ValueError("Kokoro produced no audio for this text.")
    peak = float(np.max(np.abs(audio)))
    if peak > 1.0:
        audio = audio / peak
    pcm = (np.clip(audio, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm)
    return buf.getvalue()


def _lang_for_voice(voice_id):
    return "b" if voice_id.startswith("b") else "a"


def _load_model(app_root):
    global _model, _voice_dir
    if _model is not None:
        return _model

    import mlx.core as mx
    from kokoro_mlx import Model, ModelConfig

    mx.set_cache_limit(MLX_CACHE_LIMIT_BYTES)

    kokoro_dir = resolve_kokoro_dir(app_root)
    config_path = os.path.join(kokoro_dir, "config.json")
    model_path = _find_model_file(kokoro_dir)
    _voice_dir = os.path.join(kokoro_dir, "voices")

    with open(config_path, encoding="utf-8") as f:
        cfg = ModelConfig.from_dict(json.load(f))

    model = Model(cfg)
    weights = mx.load(model_path)
    if os.path.basename(model_path) == MODEL_FP16_FILENAME:
        # Pre-sanitized mixed float16 on disk -> upcast to float32 for clean audio math.
        weights = {
            k: (v.astype(mx.float32) if v.dtype == mx.float16 else v)
            for k, v in weights.items()
        }
    else:
        weights = model.sanitize(weights)

    model.load_weights(list(weights.items()))
    model.eval()
    mx.eval(model.parameters())
    _model = model
    return _model


def get_pipeline(app_root, lang_code="a"):
    with _init_lock:
        model = _load_model(app_root)
        if lang_code not in _pipelines:
            from kokoro_mlx import KokoroPipeline

            _pipelines[lang_code] = KokoroPipeline(
                lang_code=lang_code,
                model=model,
                voice_dir=_voice_dir or "",
            )
        return _pipelines[lang_code]


def segment_spans(text):
    """Split text into speakable segments for streaming, with their positions.

    Returns a list of (start, segment): start is the index in ``text`` where the
    segment's first sentence begins, so the UI can map playback back to text.

    Line breaks always end a segment. Within a line, sentences are grouped up to
    SEGMENT_CHARS (FIRST_SEGMENT_CHARS for the very first segment). A single
    sentence longer than the limit stays whole; Kokoro splits it.
    """
    spans = []
    for line in re.finditer(r'[^\n]+', text):
        para = line.group()
        sentences = []
        pos = 0
        for end in _SENTENCE_END.finditer(para):
            sentences.append((pos, para[pos:end.start()]))
            pos = end.end()
        sentences.append((pos, para[pos:]))

        current = ""
        current_start = 0
        for offset, sentence in sentences:
            stripped = sentence.strip()
            if not stripped:
                continue
            start = line.start() + offset + (len(sentence) - len(sentence.lstrip()))
            limit = FIRST_SEGMENT_CHARS if not spans else SEGMENT_CHARS
            if current and len(current) + 1 + len(stripped) > limit:
                spans.append((current_start, current))
                current, current_start = stripped, start
            elif current:
                current = f"{current} {stripped}"
            else:
                current, current_start = stripped, start
        if current:
            spans.append((current_start, current))
    return spans


def segment_text(text):
    return [segment for _, segment in segment_spans(text)]


def _voice_path(voice_id):
    if voice_id not in VOICE_FILES:
        voice_id = "af_heart"
    return os.path.join(_voice_dir or "", VOICE_FILES[voice_id])


def _synthesize_segment(pipeline, segment, voice_path, speed=1.0):
    with _synth_lock:
        parts = [
            r.audio for r in pipeline(segment, voice=voice_path, speed=speed)
            if r.audio is not None
        ]
        audio = (
            np.concatenate([np.asarray(p, dtype=np.float32).reshape(-1) for p in parts])
            if parts else None
        )
        # Hand this segment's scratch buffers back to the system so an idle
        # Donna only holds the model weights.
        import mlx.core as mx
        mx.clear_cache()
    if audio is None:
        return None
    return audio if audio.size else None


def pcm16(audio):
    """Float audio in [-1, 1] -> little-endian 16-bit PCM bytes."""
    audio = np.clip(np.asarray(audio, dtype=np.float32).reshape(-1), -1.0, 1.0)
    return (audio * 32767.0).astype("<i2").tobytes()


def stream_segments(text, voice_id, app_root, should_stop=None, speed=1.0):
    """Yield (start, length, audio) per text segment as each is generated.

    start/length locate the segment in ``text``; audio is a float32 array.
    speed scales the speaking rate (1.0 = normal) without changing pitch.
    """
    if voice_id not in VOICE_FILES:
        voice_id = "af_heart"
    pipeline = get_pipeline(app_root, lang_code=_lang_for_voice(voice_id))
    voice_path = _voice_path(voice_id)
    produced = False
    for start, segment in segment_spans(text):
        if should_stop and should_stop():
            return
        audio = _synthesize_segment(pipeline, segment, voice_path, speed)
        if audio is not None:
            produced = True
            yield start, len(segment), audio
    if not produced:
        raise ValueError("Kokoro produced no audio for this text.")


def stream_audio(text, voice_id, app_root, should_stop=None, speed=1.0):
    """Yield float32 audio arrays, one per text segment, as each is generated."""
    for _, _, audio in stream_segments(text, voice_id, app_root, should_stop, speed):
        yield audio


def synthesize(text, voice_id, app_root, speed=1.0):
    """Generate the full clip as a WAV file (non-streaming callers)."""
    audio = np.concatenate(list(stream_audio(text, voice_id, app_root, speed=speed)))
    return _audio_to_wav(audio)


def warm_up(app_root):
    """Load the model and run one short synthesis so the first real request is fast."""
    pipeline = get_pipeline(app_root, lang_code="a")
    _synthesize_segment(pipeline, "Ready.", _voice_path("af_heart"))
