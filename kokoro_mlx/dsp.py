"""Pure-MLX STFT/ISTFT and window functions (adapted from mlx-audio, MIT License)."""

import math
from functools import lru_cache

import mlx.core as mx


@lru_cache(maxsize=None)
def hanning(size, periodic=False):
    denom = size if periodic else size - 1
    return mx.array(
        [0.5 * (1 - math.cos(2 * math.pi * n / denom)) for n in range(size)]
    )


@lru_cache(maxsize=None)
def hamming(size, periodic=False):
    denom = size if periodic else size - 1
    return mx.array(
        [0.54 - 0.46 * math.cos(2 * math.pi * n / denom) for n in range(size)]
    )


@lru_cache(maxsize=None)
def blackman(size, periodic=False):
    denom = size if periodic else size - 1
    return mx.array(
        [
            0.42
            - 0.5 * math.cos(2 * math.pi * n / denom)
            + 0.08 * math.cos(4 * math.pi * n / denom)
            for n in range(size)
        ]
    )


@lru_cache(maxsize=None)
def bartlett(size, periodic=False):
    denom = size if periodic else size - 1
    return mx.array([1 - 2 * abs(n - denom / 2) / denom for n in range(size)])


STR_TO_WINDOW_FN = {
    "hann": hanning,
    "hanning": hanning,
    "hamming": hamming,
    "blackman": blackman,
    "bartlett": bartlett,
}


def stft(
    x,
    n_fft=800,
    hop_length=None,
    win_length=None,
    window: mx.array | str = "hann",
    center=True,
    pad_mode="reflect",
):
    if hop_length is None:
        hop_length = n_fft // 4
    if win_length is None:
        win_length = n_fft

    if isinstance(window, str):
        window_fn = STR_TO_WINDOW_FN.get(window.lower())
        if window_fn is None:
            raise ValueError(f"Unknown window function: {window}")
        w = window_fn(win_length)
    else:
        w = window

    if w.shape[0] < n_fft:
        padding = n_fft - w.shape[0]
        w = mx.pad(w, [(padding // 2, padding - padding // 2)])

    def _pad(arr, padding, mode="reflect"):
        if mode == "constant":
            return mx.pad(arr, [(padding, padding)])
        if mode == "reflect":
            prefix = arr[1 : padding + 1][::-1]
            suffix = arr[-(padding + 1) : -1][::-1]
            return mx.concatenate([prefix, arr, suffix])
        raise ValueError(f"Invalid pad_mode {mode}")

    if center:
        x = _pad(x, n_fft // 2, pad_mode)

    num_frames = 1 + (x.shape[0] - n_fft) // hop_length
    if num_frames <= 0:
        raise ValueError(
            f"Input is too short (length={x.shape[0]}) for n_fft={n_fft} with hop_length={hop_length} and center={center}."
        )

    frames = mx.as_strided(x, shape=(num_frames, n_fft), strides=(hop_length, 1))
    return mx.fft.rfft(frames * w)


def istft(
    x,
    hop_length=None,
    win_length=None,
    window="hann",
    center=True,
    length=None,
    normalized=False,
):
    n_fft = (x.shape[0] - 1) * 2
    if win_length is None:
        win_length = n_fft
    if hop_length is None:
        hop_length = win_length // 4

    if isinstance(window, str):
        window_fn = STR_TO_WINDOW_FN.get(window.lower())
        if window_fn is None:
            raise ValueError(f"Unknown window function: {window}")
        w = window_fn(win_length + 1)[:-1]
    else:
        w = window

    if w.shape[0] < n_fft:
        padding = n_fft - w.shape[0]
        w = mx.pad(w, [(padding // 2, padding - padding // 2)])

    num_frames = x.shape[1]
    t = (num_frames - 1) * hop_length + n_fft

    reconstructed = mx.zeros(t)
    window_sum = mx.zeros(t)

    frames_time = mx.fft.irfft(x, axis=0).transpose(1, 0)

    frame_offsets = mx.arange(num_frames) * hop_length
    indices = frame_offsets[:, None] + mx.arange(n_fft)
    indices_flat = indices.flatten()

    updates_reconstructed = (frames_time * w).flatten()
    window_norm = (w * w) if normalized else w
    updates_window = mx.tile(window_norm, (num_frames,)).flatten()

    reconstructed = reconstructed.at[indices_flat].add(updates_reconstructed)
    window_sum = window_sum.at[indices_flat].add(updates_window)

    denominator = mx.where(window_sum > 1e-10, window_sum, 1.0)
    reconstructed = reconstructed / denominator

    start = n_fft // 2 if center else 0
    end = start + length if length is not None else t - start
    reconstructed = reconstructed[start:end]
    if length is not None and reconstructed.shape[0] < length:
        reconstructed = mx.pad(reconstructed, [(0, length - reconstructed.shape[0])])

    return reconstructed
