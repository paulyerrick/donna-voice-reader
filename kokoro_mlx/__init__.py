"""Minimal pure-MLX Kokoro-82M inference package.

Model architecture adapted from mlx-audio (MIT License).
"""

from .kokoro import Model, ModelConfig
from .pipeline import KokoroPipeline

__all__ = ["Model", "ModelConfig", "KokoroPipeline"]
