"""Local-only English Kokoro G2P & synthesis pipeline for MLX.

Adapted from mlx-audio (MIT License) with all network/HF download paths removed.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from numbers import Number
from typing import Any, Generator, List, Optional, Tuple, Union

import mlx.core as mx
import mlx.nn as nn


def load_voice_tensor(path: str) -> mx.array:
    weights = mx.load(path)
    if isinstance(weights, dict):
        return weights["voice"]
    return weights


class KokoroPipeline:
    """English G2P (misaki + espeak fallback) and local voice loader for MLX Kokoro."""

    def __init__(
        self,
        lang_code: str,
        model: nn.Module,
        voice_dir: str,
    ):
        lang_code = lang_code.lower()
        if lang_code not in ("a", "b"):
            raise ValueError(f"Unsupported lang_code: {lang_code}")
        self.lang_code = lang_code
        self.model = model
        self.voice_dir = voice_dir
        self.voices: dict[str, mx.array] = {}

        from misaki import en, espeak

        try:
            fallback = espeak.EspeakFallback(british=(lang_code == "b"))
        except Exception as e:
            logging.warning("EspeakFallback unavailable: %s", e)
            fallback = None
        self.g2p = en.G2P(
            trf=False,
            british=(lang_code == "b"),
            fallback=fallback,
            unk="",
        )

    def load_voice(self, voice: str) -> mx.array:
        if voice in self.voices:
            return self.voices[voice]
        if os.path.isfile(voice):
            path = voice
        else:
            path = os.path.join(self.voice_dir, f"{voice}.safetensors")
        pack = load_voice_tensor(path)
        self.voices[voice] = pack
        return pack

    @classmethod
    def tokens_to_ps(cls, tokens: List[Any]) -> str:
        return "".join(
            (t.phonemes or "") + (" " if t.whitespace else "") for t in tokens
        ).strip()

    @classmethod
    def tokens_to_text(cls, tokens: List[Any]) -> str:
        return "".join(t.text + t.whitespace for t in tokens).strip()

    @classmethod
    def waterfall_last(
        cls,
        tokens: List[Any],
        next_count: int,
        waterfall: List[str] = ["!.?…", ":;", ",—"],
        bumps: List[str] = [")", "”"],
    ) -> int:
        for w in waterfall:
            z = next(
                (
                    i
                    for i, t in reversed(list(enumerate(tokens)))
                    if t.phonemes in set(w)
                ),
                None,
            )
            if z is None:
                continue
            z += 1
            if z < len(tokens) and tokens[z].phonemes in bumps:
                z += 1
            if next_count - len(cls.tokens_to_ps(tokens[:z])) <= 510:
                return z
        return len(tokens)

    def en_tokenize(
        self, tokens: List[Any]
    ) -> Generator[Tuple[str, str, List[Any]], None, None]:
        tks = []
        pcount = 0
        for t in tokens:
            t.phonemes = "" if t.phonemes is None else t.phonemes.replace("ɾ", "T")
            next_ps = t.phonemes + (" " if t.whitespace else "")
            next_pcount = pcount + len(next_ps.rstrip())
            if next_pcount > 510:
                z = self.waterfall_last(tks, next_pcount)
                yield self.tokens_to_text(tks[:z]), self.tokens_to_ps(tks[:z]), tks[:z]
                tks = tks[z:]
                pcount = len(self.tokens_to_ps(tks))
                if not tks:
                    next_ps = next_ps.lstrip()
            tks.append(t)
            pcount += len(next_ps)
        if tks:
            yield self.tokens_to_text(tks), self.tokens_to_ps(tks), tks

    @dataclass
    class Result:
        graphemes: str
        phonemes: str
        audio: Optional[mx.array] = None

    def __call__(
        self,
        text: Union[str, List[str]],
        voice: str,
        speed: Number = 1,
        split_pattern: Optional[str] = r"\n+",
    ) -> Generator["KokoroPipeline.Result", None, None]:
        pack = self.load_voice(voice)
        if isinstance(text, str):
            text = re.split(split_pattern, text.strip()) if split_pattern else [text]
        for graphemes in text:
            if not graphemes.strip():
                continue
            _, tokens = self.g2p(graphemes)
            for gs, ps, _ in self.en_tokenize(tokens):
                if not ps:
                    continue
                if len(ps) > 510:
                    ps = ps[:510]
                ref_s = pack[len(ps) - 1]
                audio = self.model(ps, ref_s, speed, return_output=False)
                yield self.Result(graphemes=gs, phonemes=ps, audio=audio)
