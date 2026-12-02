"""Local two-output separator for the DJ blend proof of concept."""

import ctypes
import math
import sys
import time
from ctypes import wintypes

import numpy as np
from scipy.signal import resample_poly


MODEL_NAME = "HDEMUCS_HIGH_MUSDB_PLUS"
SEGMENT_SECONDS = 8
OVERLAP_SECONDS = 1


def _working_set_mib():
    """Windows process-lifetime peak resident memory, including earlier stages."""
    if sys.platform != "win32":
        return None

    class ProcessMemoryCounters(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD), ("page_faults", wintypes.DWORD),
            ("peak_working_set", ctypes.c_size_t), ("working_set", ctypes.c_size_t),
            ("peak_paged_pool", ctypes.c_size_t), ("paged_pool", ctypes.c_size_t),
            ("peak_nonpaged_pool", ctypes.c_size_t), ("nonpaged_pool", ctypes.c_size_t),
            ("pagefile", ctypes.c_size_t), ("peak_pagefile", ctypes.c_size_t),
        ]

    kernel = ctypes.WinDLL("kernel32")
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    read = kernel.K32GetProcessMemoryInfo
    read.argtypes = (wintypes.HANDLE, ctypes.POINTER(ProcessMemoryCounters), wintypes.DWORD)
    read.restype = wintypes.BOOL
    counters = ProcessMemoryCounters()
    counters.size = ctypes.sizeof(counters)
    if read(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.size):
        return round(counters.peak_working_set / 2**20, 1)
    return None


def _resample(audio, source_rate, target_rate):
    if source_rate == target_rate:
        return audio
    divisor = math.gcd(source_rate, target_rate)
    return resample_poly(audio, target_rate // divisor, source_rate // divisor, axis=0,
                         window=("kaiser", 8.6)).astype(np.float32, copy=False)


def _power(audio):
    return float(np.einsum("ij,ij->", audio, audio, dtype=np.float64))


def _relative_db(power, mix_power):
    return round(10 * math.log10(max(1e-16, power / mix_power)), 2) if mix_power > 0 else None


class HDemucs:
    """Separate stereo frames into a vocal estimate and its complementary backing."""

    def __init__(self, device: str = "cpu", threads: int = 4):
        started = time.perf_counter()
        import torch
        import torchaudio

        self._torch = torch
        self._device = torch.device(device)
        if self._device.type not in ("cpu", "cuda"):
            raise ValueError("Choose cpu or cuda for stem separation.")
        if self._device.type == "cuda" and not torch.cuda.is_available():
            raise ValueError("CUDA is unavailable in this PyTorch installation. Use --device cpu.")
        if threads < 1:
            raise ValueError("Stem CPU threads must be at least one.")
        torch.set_num_threads(threads)

        bundle = torchaudio.pipelines.HDEMUCS_HIGH_MUSDB_PLUS
        self._rate = bundle.sample_rate
        try:
            self._model = bundle.get_model().to(self._device).eval()
        except torch.cuda.OutOfMemoryError as error:
            raise RuntimeError("GPU memory is too small to load Hybrid Demucs. Use --device cpu.") from error
        self._vocal_index = self._model.sources.index("vocals")
        self.metadata = {
            "model": MODEL_NAME,
            "backend": "torchaudio",
            "torch_version": str(torch.__version__),
            "torchaudio_version": str(torchaudio.__version__),
            "device": str(self._device),
            "cpu_threads": threads,
            "gpu": torch.cuda.get_device_name(self._device) if self._device.type == "cuda" else None,
            "model_sample_rate": self._rate,
            "segment_seconds": SEGMENT_SECONDS,
            "overlap_seconds": OVERLAP_SECONDS,
            "model_load_wall_seconds": round(time.perf_counter() - started, 3),
            "instrumental_method": "original stereo mix minus estimated vocal",
        }

    def separate(self, audio: np.ndarray, rate: int) -> tuple[np.ndarray, np.ndarray, dict]:
        """Return aligned float32 stems on the input clock and separation diagnostics."""
        started = time.perf_counter()
        mix = np.asarray(audio, dtype=np.float32)
        if mix.ndim != 2 or mix.shape[1] != 2 or len(mix) == 0 or rate <= 0 or not np.isfinite(mix).all():
            raise ValueError("Separation requires a nonempty, finite stereo signal and positive sample rate.")

        torch = self._torch
        on_cuda = self._device.type == "cuda"
        if on_cuda:
            torch.cuda.reset_peak_memory_stats(self._device)
        native = _resample(mix, rate, self._rate)
        try:
            vocal_native, native_sum, blocks = self._predict(native)
        except torch.cuda.OutOfMemoryError as error:
            raise RuntimeError("Hybrid Demucs ran out of GPU memory. Use --device cpu.") from error
        if not np.isfinite(vocal_native).all() or not np.isfinite(native_sum).all():
            raise RuntimeError("Hybrid Demucs returned non-finite samples.")
        vocal = _resample(vocal_native, self._rate, rate)[:len(mix)]
        instrumental = mix - vocal
        mix_power = _power(mix)
        vocal_power = _power(vocal)
        instrumental_power = _power(instrumental)
        common_scale = math.sqrt(vocal_power * instrumental_power)
        metrics = {
            "input_seconds": round(len(mix) / rate, 6),
            "wall_seconds": round(time.perf_counter() - started, 3),
            "inference_blocks": blocks,
            "process_peak_working_set_mib": _working_set_mib(),
            "cuda_peak_allocated_mib": round(torch.cuda.max_memory_allocated(self._device) / 2**20, 1)
            if on_cuda else None,
            "raw_model_reconstruction_residual_db": _relative_db(_power(native_sum - native), _power(native)),
            "delivered_reconstruction_residual_db": _relative_db(_power(vocal + instrumental - mix), mix_power),
            "vocals_to_mix_db": _relative_db(vocal_power, mix_power),
            "instrumental_to_mix_db": _relative_db(instrumental_power, mix_power),
            "stem_zero_lag_correlation": round(float(np.einsum(
                "ij,ij->", vocal, instrumental, dtype=np.float64)) / common_scale, 4)
            if common_scale else None,
        }
        return vocal, instrumental, metrics

    def _predict(self, audio):
        torch = self._torch
        segment = SEGMENT_SECONDS * self._rate
        overlap = OVERLAP_SECONDS * self._rate
        hop = segment - overlap
        fade = np.linspace(0, 1, overlap, dtype=np.float32)[:, None]
        vocals = np.zeros_like(audio)
        raw_sum = np.zeros_like(audio)
        blocks = 0

        with torch.inference_mode():
            for start in range(0, len(audio), hop):
                stop = min(start + segment, len(audio))
                block = audio[start:stop]
                scale = math.sqrt(_power(block) / block.size)
                if scale >= 1e-7:
                    signal = torch.from_numpy(np.ascontiguousarray(block.T / scale)).to(self._device)
                    signal = torch.nn.functional.pad(signal, (0, segment - len(block)))
                    estimates = self._model(signal[None])[0, :, :, :len(block)]
                    vocal = estimates[self._vocal_index].transpose(0, 1).cpu().numpy() * scale
                    combined = estimates.sum(dim=0).transpose(0, 1).cpu().numpy() * scale
                    if start:
                        vocal[:overlap] *= fade
                        combined[:overlap] *= fade
                    if stop < len(audio):
                        vocal[-overlap:] *= 1 - fade
                        combined[-overlap:] *= 1 - fade
                    vocals[start:stop] += vocal
                    raw_sum[start:stop] += combined
                    blocks += 1
                if stop == len(audio):
                    break
        return vocals, raw_sum, blocks
