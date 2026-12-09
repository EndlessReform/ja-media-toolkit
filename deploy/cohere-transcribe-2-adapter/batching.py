"""Tensor padding, sub-batching, and ModelOutput slicing for batched Cohere alignment."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any

import torch
import torch.nn.functional as F


def pad_and_concat_features(
    feature_list: Sequence[torch.Tensor],
    mask_list: Sequence[torch.Tensor],
) -> tuple[torch.Tensor, torch.Tensor, list[tuple[int, int]]]:
    """Pad variable-length audio chunk tensors along the time axis and stack on dim 0.

    Returns ``(batched_features, batched_mask, item_chunk_slices)`` where each
    slice ``(start, end)`` indexes the rows belonging to one request item.
    """

    if len(feature_list) != len(mask_list) or not feature_list:
        raise ValueError("feature_list and mask_list must be non-empty and equal length")

    max_time = max(int(mask.shape[1]) for mask in mask_list)
    padded_features: list[torch.Tensor] = []
    padded_masks: list[torch.Tensor] = []
    slices: list[tuple[int, int]] = []
    cursor = 0

    for feat, mask in zip(feature_list, mask_list, strict=True):
        if feat.ndim != 3 or mask.ndim != 2:
            raise ValueError(
                f"expected 3D features and 2D mask, got {tuple(feat.shape)} and {tuple(mask.shape)}"
            )
        chunk_count = int(feat.shape[0])
        cur_time = int(mask.shape[1])
        pad_t = max_time - cur_time
        if pad_t > 0:
            if feat.shape[1] == cur_time:
                feat = F.pad(feat, (0, 0, 0, pad_t))
            elif feat.shape[2] == cur_time:
                feat = F.pad(feat, (0, pad_t))
            else:
                raise ValueError(
                    f"feature shape {tuple(feat.shape)} does not match mask time dim {cur_time}"
                )
            mask = F.pad(mask, (0, pad_t))
        padded_features.append(feat)
        padded_masks.append(mask)
        slices.append((cursor, cursor + chunk_count))
        cursor += chunk_count

    return torch.cat(padded_features, dim=0), torch.cat(padded_masks, dim=0), slices


def iter_chunk_slices(total_chunks: int, max_chunks: int) -> Iterator[tuple[int, int]]:
    """Yield ``(start, end)`` row slices bounded by ``max_chunks``."""

    if max_chunks < 1:
        raise ValueError("max_chunks must be >= 1")
    for start in range(0, total_chunks, max_chunks):
        yield start, min(total_chunks, start + max_chunks)


def concat_alignment_logits(outputs: Sequence[Any]) -> Any:
    """Concatenate per-subbatch alignment logit ModelOutput objects along dim 0."""

    if not outputs:
        raise ValueError("outputs must be non-empty")
    if len(outputs) == 1:
        return outputs[0]
    first = outputs[0]
    merged: dict[str, Any] = {}
    for key in first.keys():
        values = [out[key] for out in outputs]
        if all(torch.is_tensor(v) for v in values):
            merged[key] = torch.cat(values, dim=0)
        else:
            merged[key] = values[0]
    return type(first)(**merged)


def slice_alignment_logits(
    alignment_logits: Any,
    *,
    start: int,
    end: int,
    total_chunks: int,
) -> Any:
    """Extract chunk rows ``[start:end]`` from a batched alignment logits object."""

    sliced: dict[str, Any] = {}
    for key, value in alignment_logits.items():
        if torch.is_tensor(value) and value.ndim >= 1 and value.shape[0] == total_chunks:
            sliced[key] = value[start:end]
        else:
            sliced[key] = value
    return type(alignment_logits)(**sliced)
