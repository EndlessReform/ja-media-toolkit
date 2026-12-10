"""Pydantic HTTP contracts for the Cohere Transcribe 2.0 forced-alignment adapter."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ctc_posteriors import TIMESTAMP_CLASSES, TIMESTAMP_STEP_MS


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AudioCacheRequest(_Contract):
    object_bucket: str = Field(min_length=1)
    object_key: str = Field(min_length=1)
    sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    codec: str = Field(pattern=r"^[a-z0-9]{1,8}$")


class AudioCacheResponse(_Contract):
    audio_id: str
    cached: bool
    byte_count: int
    duration_s: float | None = None


class AlignmentTokenRequest(_Contract):
    id: str = Field(min_length=1)
    text: str = Field(min_length=1)
    group_id: str = Field(min_length=1)
    group_index: int = Field(ge=0)
    char_start: int | None = Field(default=None, ge=0)
    char_end: int | None = Field(default=None, ge=0)


class AlignmentRequest(_Contract):
    audio_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    crop_start_s: float = Field(ge=0)
    crop_end_s: float = Field(gt=0)
    tokens: list[AlignmentTokenRequest] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_crop(self) -> AlignmentRequest:
        if self.crop_end_s <= self.crop_start_s:
            raise ValueError("crop end must follow crop start")
        if len({t.id for t in self.tokens}) != len(self.tokens):
            raise ValueError("alignment token IDs must be unique")
        return self


class TokenAlignmentResponse(_Contract):
    token_id: str
    start_s: float
    end_s: float
    confidence: float | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class AlignmentResponse(_Contract):
    audio_id: str
    crop_start_s: float
    crop_end_s: float
    alignments: list[TokenAlignmentResponse]
    profile: dict[str, float | int] = Field(default_factory=dict)


class BatchAlignmentRequest(_Contract):
    items: list[AlignmentRequest] = Field(min_length=1)
    max_chunks_per_forward: int | None = Field(default=None, ge=1)


class BatchAlignmentResponse(_Contract):
    items: list[AlignmentResponse]
    profile: dict[str, float | int] = Field(default_factory=dict)


class AlignmentDistributionsResponse(AlignmentResponse):
    model: str
    prompt_layout: str = "cohere-ctc-posteriors-v1"
    step_ms: float = TIMESTAMP_STEP_MS
    num_classes: int = TIMESTAMP_CLASSES
    shape: list[int]
    rows_fp16_zlib_b64: str


class HealthResponse(_Contract):
    status: str
    vllm_base_url: str
    audio_cache_dir: str
