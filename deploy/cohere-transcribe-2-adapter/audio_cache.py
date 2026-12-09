"""S3-backed local audio cache and ffmpeg crop decoding for the Cohere adapter."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import tomllib
from typing import Iterator

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from contracts import AudioCacheRequest


class AudioCache:
    """Read-only S3-to-local-disk audio cache keyed by content SHA-256."""

    def __init__(self, root: Path, data_config_path: Path) -> None:
        self.root = root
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

    def ensure(self, req: AudioCacheRequest) -> tuple[Path, bool]:
        if req.object_bucket != self._bucket:
            raise ValueError(f"unexpected bucket: {req.object_bucket}")
        if self._prefix and not req.object_key.startswith(f"{self._prefix}/"):
            raise ValueError(f"object key outside prefix: {req.object_key}")
        target = self.root / f"{req.sha256}.{req.codec}"
        if target.is_file():
            return target, True
        tmp = self.root / f".{req.sha256}.{os.getpid()}.tmp"
        try:
            self._s3.download_file(self._bucket, req.object_key, str(tmp))
            digest = hashlib.sha256(tmp.read_bytes()).hexdigest()
            if digest != req.sha256:
                raise ValueError(f"sha256 mismatch: expected {req.sha256}, got {digest}")
            tmp.replace(target)
        except (BotoCoreError, ClientError) as exc:
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"S3 download failed: {exc}") from exc
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
        return target, False

    def resolve(self, audio_id: str) -> Path:
        matches = sorted(self.root.glob(f"{audio_id}.*"))
        if not matches:
            raise FileNotFoundError(f"audio not cached: {audio_id}")
        return matches[0]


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
