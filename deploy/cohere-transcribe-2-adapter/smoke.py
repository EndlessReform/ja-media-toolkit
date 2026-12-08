"""Quick 1-clip RTX 5090 smoke test for Cohere Transcribe 2 forced alignment."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import torch
from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor

MODEL_ID = "CohereLabs/cohere-transcribe-2.0"


def main() -> None:
    audio_path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("../../examples/forced-alignment/qwen3-tts/openai-tts-ground-truth.wav")
    text_path = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("../../examples/forced-alignment/qwen3-tts/source.txt")
    lines = [line.strip() for line in text_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    full_text = "".join(lines)

    t0 = time.perf_counter()
    processor = AutoProcessor.from_pretrained(MODEL_ID)
    model = AutoModelForSpeechSeq2Seq.from_pretrained(
        MODEL_ID,
        dtype=torch.bfloat16,
        device_map="cuda",
    )
    model.eval()
    t_load = time.perf_counter() - t0
    print(f"Loaded {MODEL_ID} on {model.device} ({model.dtype}) in {t_load:.2f}s")

    t1 = time.perf_counter()
    inputs = processor.apply_transcription_request(str(audio_path), language="ja").to(
        model.device, dtype=model.dtype
    )
    with torch.inference_mode():
        encoder_outputs = model.model.encoder(
            inputs["input_features"],
            attention_mask=inputs["attention_mask"],
            output_hidden_states=True,
        )
        alignment_logits = model.get_alignment_logits(
            encoder_outputs, inputs["input_features"], inputs["attention_mask"]
        )
    torch.cuda.synchronize()
    t_enc = time.perf_counter() - t1

    t2 = time.perf_counter()
    result = processor.align_word_timestamps(
        full_text,
        alignment_logits,
        inputs["attention_mask"],
        language="ja",
        audio_chunk_index=inputs["audio_chunk_index"],
    )
    t_align = time.perf_counter() - t2

    chunks = result["chunks"]
    unaligned = result["unaligned_words"]
    error = result["alignment_error"]
    print(f"Encoder+heads: {t_enc:.3f}s | CTC+DP align: {t_align:.3f}s")
    print(f"Chunks: {len(chunks)} | Unaligned: {len(unaligned)} | Error: {error}")

    # Map chunks back to source lines via per-line timeable token counts
    cursor = 0
    for idx, line in enumerate(lines, start=1):
        words, _labels, _repeats = processor._alignment_targets(line, "ja")
        timeable_count = sum(1 for _w, w_labels in words if w_labels)
        line_chunks = chunks[cursor : cursor + timeable_count]
        cursor += timeable_count
        if line_chunks:
            start_s = line_chunks[0]["timestamp"][0]
            end_s = line_chunks[-1]["timestamp"][1]
            print(f"Line {idx:02d} [{start_s:6.2f}s -> {end_s:6.2f}s] ({len(line_chunks):2d} tok): {line}")
        else:
            print(f"Line {idx:02d} [  MISSING  ]: {line}")


if __name__ == "__main__":
    main()
