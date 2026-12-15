"""Local speech-to-text via faster-whisper.

Speed, fastest first (a 3 s push-to-talk clip): base.en / small.en on the GPU ~0.2 s;
small.en int8 on the CPU ~1-2 s; medium on the CPU ~10 s. The ".en" models are
English-only: faster and more accurate for English than the multilingual ones."""
from __future__ import annotations
import logging
import os
import sys
import threading
import time
from pathlib import Path

import numpy as np

from voice.audio_util import TARGET_SR

log = logging.getLogger(__name__)


def _add_cuda_dlls() -> None:
    """Windows: let ctranslate2 find the CUDA DLLs that the nvidia-cublas-cu12 /
    nvidia-cudnn-cu12 packages install (they aren't on PATH by themselves)."""
    if sys.platform != "win32":
        return
    base = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    for d in (str(p) for p in base.glob("*/bin")):
        if d not in os.environ.get("PATH", "").split(os.pathsep):
            os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
            os.add_dll_directory(d)


class WhisperSTT:
    def __init__(self, model_size: str = "small", device: str = "auto",
                 compute_type: str = "auto", initial_prompt: str | None = None, cpu_threads: int = 0):
        self.model_size = model_size
        self.cpu_threads = int(cpu_threads or 0)
        self.device = device
        self.compute_type = compute_type
        self.initial_prompt = (initial_prompt or "").strip() or None
        self._model = None
        self._lock = threading.Lock()
        self._err: str | None = None

    def ensure(self) -> bool:
        if self._model is not None:
            return True
        if self._err:
            return False
        try:
            _add_cuda_dlls()
            from faster_whisper import WhisperModel
            device = self.device
            compute = self.compute_type
            if device == "auto":
                try:
                    import torch
                    device = "cuda" if torch.cuda.is_available() else "cpu"
                except Exception:
                    device = "cpu"
            if compute == "auto":
                compute = "float16" if device == "cuda" else "int8"
            try:
                self._model = WhisperModel(self.model_size, device=device, compute_type=compute,
                                           cpu_threads=self.cpu_threads)
            except Exception as e:
                if device != "cuda":
                    raise
                # CUDA libraries missing / GPU out of memory: still hear the trainee, just slower
                log.warning("Whisper on the GPU failed (%s): using the CPU", e)
                device, compute = "cpu", "int8"
                self._model = WhisperModel(self.model_size, device=device, compute_type=compute,
                                           cpu_threads=self.cpu_threads)
            self._device_used = f"{device}/{compute}"
            log.info("Whisper model %s on %s (%s)", self.model_size, device, compute)
            if device == "cpu" and not self.model_size.startswith(("tiny", "base", "small", "distil-small")):
                log.warning("Whisper %s is on the CPU: expect ~10s per clip. Use stt_model: small.en "
                            "(or base.en) on the CPU, or for the GPU "
                            "install CUDA torch: pip install torch --index-url "
                            "https://download.pytorch.org/whl/cu128  (plus "
                            "nvidia-cublas-cu12 nvidia-cudnn-cu12 for ctranslate2)", self.model_size)
            return True
        except Exception as e:
            self._err = str(e)
            log.warning("faster-whisper unavailable: %s", e)
            return False

    def transcribe(self, pcm: np.ndarray, language: str = "en",
                   prompt: str | None = None, wait: bool = True,
                   fast: bool = False) -> str | None:
        """prompt: replaces the configured initial_prompt for this clip. wait=False
        (hands-free listening): None at once if another clip is being transcribed,
        so always-on listening never makes push-to-talk queue behind it.
        fast (hands-free): one decoding pass and a short answer. On cockpit noise
        Whisper otherwise retries at up to 5 higher temperatures and can write out
        a long made-up sentence, holding itself for seconds while the real
        question waits."""
        if not self.ensure() or self._model is None:
            return ""
        wav = np.asarray(pcm, dtype=np.float32).reshape(-1)
        if wav.size < int(0.2 * TARGET_SR):
            return ""
        t0 = time.perf_counter()
        kw: dict = dict(
            language=language,
            beam_size=1,
            vad_filter=True,
            condition_on_previous_text=False,
            without_timestamps=True,     # one short utterance: no timestamp tokens to decode
        )
        if fast:
            kw["temperature"] = 0.0
            kw["max_new_tokens"] = 96
        if prompt or self.initial_prompt:
            kw["initial_prompt"] = prompt or self.initial_prompt
        if not self._lock.acquire(blocking=wait):
            return None
        try:
            segments, _info = self._model.transcribe(wav, **kw)
            parts = [s.text.strip() for s in segments if s.text and s.text.strip()]
        finally:
            self._lock.release()
        dt = time.perf_counter() - t0
        log.info("whisper: %.1fs audio -> %.2fs compute (%s)",
                 wav.size / TARGET_SR, dt, getattr(self, "_device_used", "?"))
        return " ".join(parts).strip()
