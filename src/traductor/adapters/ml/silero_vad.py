"""Streaming Silero VAD v6 ONNX adapter (zero PyTorch dependency)."""

from __future__ import annotations

from pathlib import Path

import faster_whisper
import numpy as np
import onnxruntime as ort

from traductor.domain.ports import FloatAudio

_CONTEXT_SAMPLES = 64
_FRAME_SAMPLES = 512


def default_silero_vad_onnx_path() -> Path:
    return Path(faster_whisper.__file__).parent / "assets" / "silero_vad_v6.onnx"


class SileroOnnxVad:
    """Frame-by-frame stateful LSTM Voice Activity Detector running on ONNX Runtime CPU."""

    def __init__(self, model_path: Path | None = None) -> None:
        resolved = model_path or default_silero_vad_onnx_path()
        opts = ort.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        opts.enable_cpu_mem_arena = False
        opts.log_severity_level = 4

        self._session = ort.InferenceSession(
            str(resolved),
            providers=["CPUExecutionProvider"],
            sess_options=opts,
        )
        self._h = np.zeros((1, 1, 128), dtype=np.float32)
        self._c = np.zeros((1, 1, 128), dtype=np.float32)
        self._context = np.zeros(_CONTEXT_SAMPLES, dtype=np.float32)

    def reset(self) -> None:
        self._h.fill(0.0)
        self._c.fill(0.0)
        self._context.fill(0.0)

    def speech_probability(self, frame_16k: FloatAudio) -> float:
        if frame_16k.shape[0] != _FRAME_SAMPLES:
            padded = np.zeros(_FRAME_SAMPLES, dtype=np.float32)
            copy_n = min(_FRAME_SAMPLES, frame_16k.shape[0])
            padded[:copy_n] = frame_16k[:copy_n]
            frame = padded
        else:
            frame = frame_16k

        window = np.concatenate([self._context, frame]).reshape(1, _CONTEXT_SAMPLES + _FRAME_SAMPLES)
        probs, self._h, self._c = self._session.run(
            None,
            {
                "input": window.astype(np.float32, copy=False),
                "h": self._h,
                "c": self._c,
            },
        )
        self._context = frame[-_CONTEXT_SAMPLES:].copy()
        return float(np.asarray(probs).reshape(-1)[0])
