"""Subprocess wrapper for extracting raw Chromaprint sub-fingerprints via fpcalc."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess

import numpy as np


def _parse_fpcalc_stdout(stdout: str) -> np.ndarray:
    for line in stdout.splitlines():
        if line.startswith("FINGERPRINT="):
            raw = line.split("=", 1)[1].strip()
            if not raw:
                return np.empty(0, dtype=np.uint32)
            vals = np.fromstring(raw, dtype=np.int64, sep=",")
            return (vals & 0xFFFFFFFF).astype(np.uint32)
    return np.empty(0, dtype=np.uint32)


def resolve_fpcalc_binary(fpcalc_bin: str = "fpcalc") -> str:
    """Locate ``fpcalc`` on PATH or standard Homebrew/system prefixes."""
    found = shutil.which(fpcalc_bin)
    if found:
        return found
    for candidate in ("/opt/homebrew/bin/fpcalc", "/usr/local/bin/fpcalc", "/usr/bin/fpcalc"):
        if Path(candidate).exists():
            return candidate
    raise FileNotFoundError(
        "fpcalc binary not found; install chromaprint "
        "(brew install chromaprint / apt install libchromaprint-tools)"
    )


def extract_chromaprint_window(
    audio_path: Path,
    *,
    start_s: float,
    duration_s: float,
    fpcalc_bin: str = "fpcalc",
    ffmpeg_bin: str = "ffmpeg",
) -> np.ndarray:
    """Extract raw 32-bit Chromaprint sub-fingerprints for ``[start_s, start_s + duration_s]``.

    When ``start_s <= 0.05`` (opening window), ``fpcalc`` decodes the source file
    directly via libav. For later windows (ending window), ``ffmpeg`` streams
    11025 Hz mono PCM directly to ``fpcalc`` stdin with zero temporary files.
    """
    fpcalc = resolve_fpcalc_binary(fpcalc_bin)
    length_arg = str(max(1, int(duration_s) + 10))

    if start_s <= 0.05:
        proc = subprocess.run(
            [fpcalc, "-raw", "-length", length_arg, str(audio_path)],
            capture_output=True,
            text=True,
            check=True,
        )
        return _parse_fpcalc_stdout(proc.stdout)

    ffmpeg_proc = subprocess.Popen(
        [
            ffmpeg_bin,
            "-v",
            "error",
            "-ss",
            f"{start_s:.3f}",
            "-t",
            f"{duration_s:.3f}",
            "-i",
            str(audio_path),
            "-ac",
            "1",
            "-ar",
            "11025",
            "-f",
            "s16le",
            "pipe:1",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert ffmpeg_proc.stdout is not None
    fp_proc = subprocess.Popen(
        [
            fpcalc,
            "-raw",
            "-format",
            "s16le",
            "-rate",
            "11025",
            "-channels",
            "1",
            "-length",
            length_arg,
            "-",
        ],
        stdin=ffmpeg_proc.stdout,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    ffmpeg_proc.stdout.close()
    stdout, fp_err = fp_proc.communicate()
    ff_rc = ffmpeg_proc.wait()
    if ff_rc != 0:
        err_msg = (
            ffmpeg_proc.stderr.read().decode("utf-8", errors="replace")
            if ffmpeg_proc.stderr
            else ""
        )
        raise RuntimeError(f"ffmpeg failed ({ff_rc}) slicing {audio_path}: {err_msg}")
    if fp_proc.returncode != 0:
        raise RuntimeError(f"fpcalc failed ({fp_proc.returncode}) on {audio_path}: {fp_err}")
    return _parse_fpcalc_stdout(stdout)
