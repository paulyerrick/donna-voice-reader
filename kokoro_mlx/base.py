"""Base helpers for MLX Kokoro model (adapted from mlx-audio, MIT License)."""

import inspect
from dataclasses import dataclass


@dataclass
class BaseModelArgs:
    @classmethod
    def from_dict(cls, params):
        return cls(
            **{
                k: v
                for k, v in params.items()
                if k in inspect.signature(cls).parameters
            }
        )


def check_array_shape(arr):
    shape = arr.shape
    if len(shape) != 3:
        return False
    out_channels, kH, KW = shape
    return (out_channels >= kH) and (out_channels >= KW) and (kH == KW)
