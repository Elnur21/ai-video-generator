"""Helpers for the GPU workers (ComfyUI Python)."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np
import soundfile
import torch

from studio.common import BASE, emit

DEVICE = "cuda" if torch.cuda.is_available() else "cpu"

# faster-whisper (CTranslate2) uses the CUDA libraries that ship inside PyTorch.
_TORCH_LIB = Path(torch.__file__).parent / "lib"
if os.name == "nt" and _TORCH_LIB.is_dir():
    os.add_dll_directory(str(_TORCH_LIB))
    os.environ["PATH"] = f"{_TORCH_LIB}{os.pathsep}{os.environ['PATH']}"


class Timer:
    def __init__(self) -> None:
        self.start = time.perf_counter()

    def seconds(self) -> float:
        return round(time.perf_counter() - self.start, 2)


def load_wav(path: Path) -> np.ndarray:
    audio, rate = soundfile.read(path, dtype="float32", always_2d=True)
    assert rate == 16000, f"{path} must be 16 kHz"
    return audio.mean(axis=1)


class Whisper:
    """Local speech-to-text. 'large-v3' is the most accurate for Azerbaijani, 'turbo' is several times faster."""

    def __init__(self, size: str) -> None:
        from faster_whisper import WhisperModel

        folder = BASE / f"whisper-{size}"
        if not (folder / "model.bin").is_file():
            raise RuntimeError(f"Speech-to-text model is missing: {folder}. Run setup_training.ps1.")
        compute = "int8_float16" if DEVICE == "cuda" else "int8"
        self.model = WhisperModel(str(folder), device=DEVICE, compute_type=compute)

    def transcribe(self, audio: np.ndarray, language: str = "az", beam: int = 2) -> tuple[str, float]:
        """Return the text and a confidence (mean log probability; closer to 0 is surer)."""
        segments, _ = self.model.transcribe(
            audio, language=language, beam_size=beam, best_of=beam, temperature=(0.0, 0.4),
            condition_on_previous_text=False, without_timestamps=False,
        )
        parts = list(segments)
        if not parts:
            return "", -10.0
        text = " ".join(part.text.strip() for part in parts).strip()
        return text, sum(part.avg_logprob for part in parts) / len(parts)


class Speakers:
    """Speaker embeddings, used to measure how much a generated voice sounds like the recordings."""

    def __init__(self) -> None:
        from transformers import AutoFeatureExtractor, WavLMForXVector

        folder = BASE / "speaker-encoder"
        if not (folder / "config.json").is_file():
            raise RuntimeError(f"Speaker model is missing: {folder}. Run setup_training.ps1.")
        self.features = AutoFeatureExtractor.from_pretrained(folder, local_files_only=True)
        self.model = WavLMForXVector.from_pretrained(folder, local_files_only=True).eval()

    @torch.no_grad()
    def embed(self, audio: np.ndarray) -> torch.Tensor:
        inputs = self.features(audio, sampling_rate=16000, return_tensors="pt")
        return torch.nn.functional.normalize(self.model(**inputs).embeddings[0], dim=0)


def fail_loudly(main) -> None:
    try:
        main()
    except Exception as exc:
        emit(error=f"{type(exc).__name__}: {exc}")
        raise
