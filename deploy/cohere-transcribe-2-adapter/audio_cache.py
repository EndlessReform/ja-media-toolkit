"""S3-backed local audio cache and ffmpeg crop decoding for the Cohere adapter."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Lock
import tomllib
from typing import Iterator

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from contracts import AudioCacheRequest

DEFAULT_MAX_CACHE_BYTES = int(
    float(os.environ.get("ALIGNER_AUDIO_CACHE_MAX_GB", "10.0")) * (1024**3)
)


class AudioCache:
    """Read-only S3-to-local-disk audio cache keyed by content SHA-256 with LRU eviction."""

    def __init__(
        self,
        root: Path,
        data_config_path: Path,
        *,
        max_bytes: int = DEFAULT_MAX_CACHE_BYTES,
    ) -> None:
        self.root = root
        self.max_bytes = max_bytes
        self._lock = Lock()
        self.root.mkdir(parents=True, exist_ok=True)
        bronze = tomllib.loads(data_config_path.read_text(encoding="utf-8")).get("bronze", {})
        self._bucket = str(bronze.get("bucket", ""))
        self._prefix = str(bronze.get("prefix", "")).strip("/")
        self._s3 = boto3.client(
            "s3",
            endpoint_url=str(bronze["endpoint_url"]),
            aws_access_key_id=os.environ.get("JA_MEDIA_BRONZE__ACCESS_KEY_ID") or None,
            aws_secret_access_key=os.environ.get("JA_MEDIA_BRONZE__SECRET_ACCESS_KEY") or None,
            config=Config(
                s3={"addressing_style": str(bronze.get("addressing_style", "path"))},
                response_checksum_validation="when_required",
            ),
        )

    def ensure(self, req: AudioCacheRequest) -> tuple[Path, str, bool]:
        if req.object_bucket != self._bucket:
            raise ValueError(f"unexpected bucket: {req.object_bucket}")
        if self._prefix and not req.object_key.startswith(f"{self._prefix}/"):
            raise ValueError(f"object key outside prefix: {req.object_key}")
        if req.sha256 is not None:
            target = self.root / f"{req.sha256}.{req.codec}"
            if target.is_file():
                self._touch(target)
                return target, req.sha256, True
        key_hash = hashlib.sha256(
            f"{req.object_bucket}:{req.object_key}".encode("utf-8")
        ).hexdigest()
        tmp = self.root / f".{req.sha256 or key_hash}.{os.getpid()}.tmp"
        try:
            self._s3.download_file(self._bucket, req.object_key, str(tmp))
            digest = hashlib.sha256(tmp.read_bytes()).hexdigest()
            if req.sha256 is not None and digest != req.sha256:
                raise ValueError(f"sha256 mismatch: expected {req.sha256}, got {digest}")
            target = self.root / f"{digest}.{req.codec}"
            if target.is_file():
                tmp.unlink(missing_ok=True)
                self._touch(target)
                return target, digest, True
            tmp.replace(target)
        except (BotoCoreError, ClientError) as exc:
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"S3 download failed: {exc}") from exc
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
        self._touch(target)
        self.evict_if_needed(protected={target})
        return target, digest, False

    def resolve(self, audio_id: str) -> Path:
        matches = sorted(self.root.glob(f"{audio_id}.*"))
        if not matches:
            raise FileNotFoundError(f"audio not cached: {audio_id}")
        self._touch(matches[0])
        return matches[0]

    def evict_if_needed(self, *, protected: set[Path] | None = None) -> int:
        """Evict least-recently-used cached audio files until total size <= ``max_bytes``."""

        if self.max_bytes <= 0:
            return 0
        keep = {p.resolve() for p in (protected or ())}
        evicted = 0
        with self._lock:
            entries: list[tuple[float, int, Path]] = []
            total = 0
            for path in self.root.iterdir():
                if not path.is_file() or path.name.startswith("."):
                    continue
                try:
                    stat = path.stat()
                except FileNotFoundError:
                    continue
                total += stat.st_size
                entries.append((stat.st_mtime, stat.st_size, path))
            if total <= self.max_bytes:
                return 0
            entries.sort(key=lambda item: item[0])
            for _mtime, size, path in entries:
                if total <= self.max_bytes:
                    break
                if path.resolve() in keep:
                    continue
                try:
                    path.unlink()
                except FileNotFoundError:
                    continue
                total -= size
                evicted += 1
        return evicted

    @staticmethod
    def _touch(path: Path) -> None:
        try:
            os.utime(path, None)
        except OSError:
            pass


def probe_audio_duration_s(source: Path) -> float | None:
    """Return audio duration in seconds via ffprobe, or None if unavailable."""

    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(source),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        return None
    try:
        value = float(proc.stdout.strip())
    except ValueError:
        return None
    return value if value > 0 else None


def decode_crop_file(source: Path, *, start_s: float, end_s: float) -> Path:
    """Decode one 16 kHz mono WAV crop to a temporary file."""

    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as handle:
        out_path = Path(handle.name)
    try:
        cmd = [
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-ss", f"{start_s:.6f}", "-to", f"{end_s:.6f}",
            "-i", str(source),
            "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
            str(out_path),
        ]
        subprocess.run(cmd, check=True)
        return out_path
    except Exception:
        out_path.unlink(missing_ok=True)
        raise


@contextmanager
def decoded_crop(source: Path, *, start_s: float, end_s: float) -> Iterator[Path]:
    """Context manager yielding a temporary 16 kHz mono WAV crop."""

    out_path = decode_crop_file(source, start_s=start_s, end_s=end_s)
    try:
        yield out_path
    finally:
        out_path.unlink(missing_ok=True)
