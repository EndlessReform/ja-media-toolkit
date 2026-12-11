from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any, Iterable

import pysrt

_ASS_DRAWING_TAG_RE = re.compile(r"\\p(\d*)(?![a-zA-Z])")
_ASS_KARAOKE_RE = re.compile(r"\{[^}]*\\[kK][fo]?\d+")
_ASS_POS_MOVE_RE = re.compile(r"\{[^}]*\\(?:pos|move)\(")
_ASS_AN8_RE = re.compile(r"\{[^}]*\\an8(?![0-9])")
_ASS_FONT_SIZE_RE = re.compile(r"\{[^}]*\\fs(\d+(?:\.\d+)?)")


def decode_subtitle_bytes(data: bytes) -> str:
    """Decode raw subtitle bytes handling UTF-16 BOM, UTF-8, and legacy CJK encodings."""

    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            pass
    for encoding in ("utf-8-sig", "cp932", "utf-16", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


@dataclass(frozen=True)
class SubtitleCue:
    """One subtitle cue expressed in source-clock seconds.

    The parser keeps cue text and trailing timing settings, but deliberately
    normalizes timestamps to seconds. That gives the rest of the toolkit a
    small, format-agnostic contract for timing work while preserving enough SRT
    detail to write a useful sidecar later.
    """

    source_path: str | None
    index: int
    start_s: float
    end_s: float
    text: str
    timing_settings: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def duration_s(self) -> float:
        return self.end_s - self.start_s


def read_srt(path: str | Path, *, strict_timing: bool = True) -> list[SubtitleCue]:
    """Read and parse an SRT file, handling UTF-8/UTF-16/CP932 encodings."""

    source_path = Path(path).expanduser().resolve()
    return parse_srt(
        decode_subtitle_bytes(source_path.read_bytes()),
        source_path=source_path,
        strict_timing=strict_timing,
    )


def parse_srt(
    text: str,
    *,
    source_path: str | Path | None = None,
    strict_timing: bool = True,
) -> list[SubtitleCue]:
    """Parse SRT text into cue objects.

    Parsing is delegated to :mod:`pysrt`; this function is the adapter between
    that format-specific model and the toolkit's small, stable cue contract.
    Missing indexes receive their document-order index, and timing-line
    positioning settings are retained for later serialization. When
    ``strict_timing=False``, inverted cues (``end_s < start_s``) are retained
    with ``metadata["timing_issue"] = "inverted_duration"`` instead of raising.
    """

    normalized = text.lstrip("\ufeff")
    if not normalized.strip():
        return []

    cues: list[SubtitleCue] = []
    source = None if source_path is None else str(Path(source_path).expanduser().resolve())
    try:
        parsed = pysrt.from_string(normalized, error_handling=pysrt.ERROR_RAISE)
    except pysrt.Error as exc:
        raise ValueError(f"Malformed SRT: {exc}") from exc

    for fallback_index, item in enumerate(parsed, start=1):
        index = item.index if isinstance(item.index, int) else fallback_index
        start_s = item.start.ordinal / 1000
        end_s = item.end.ordinal / 1000
        metadata: dict[str, Any] = {"block_index": fallback_index}
        if end_s < start_s:
            if strict_timing:
                raise ValueError(f"SRT cue {index} ends before it starts")
            metadata["timing_issue"] = "inverted_duration"
        elif end_s == start_s:
            metadata["timing_issue"] = "zero_duration"

        cues.append(
            SubtitleCue(
                source_path=source,
                index=index,
                start_s=start_s,
                end_s=end_s,
                text=item.text.strip(),
                timing_settings=f" {item.position}" if item.position else "",
                metadata=metadata,
            )
        )

    return cues


def format_srt(cues: Iterable[SubtitleCue]) -> str:
    """Format cues as a conventional SRT document with sequential indexes."""

    blocks = []
    for output_index, cue in enumerate(cues, start=1):
        settings = cue.timing_settings
        blocks.append(
            "\n".join(
                [
                    str(output_index),
                    (
                        f"{format_srt_timestamp(cue.start_s)} --> "
                        f"{format_srt_timestamp(cue.end_s)}{settings}"
                    ),
                    cue.text.strip(),
                ]
            )
        )
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def shift_srt_cues(
    cues: Iterable[SubtitleCue],
    offset_s: float,
    *,
    negative: str = "reject",
) -> list[SubtitleCue]:
    """Return cues shifted by a constant offset.

    `negative="reject"` protects against silently creating impossible cue
    times. Use `negative="clamp"` for exploratory/manual workflows where cues
    that would cross zero should be pinned to the start of the file.
    """

    if negative not in {"reject", "clamp"}:
        raise ValueError("negative must be 'reject' or 'clamp'")

    shifted = []
    for cue in cues:
        start_s = cue.start_s + offset_s
        end_s = cue.end_s + offset_s
        if start_s < 0 or end_s < 0:
            if negative == "reject":
                raise ValueError(
                    f"Offset {offset_s:+.3f}s makes cue {cue.index} negative"
                )
            start_s = max(0.0, start_s)
            end_s = max(start_s, end_s)
        shifted.append(
            SubtitleCue(
                source_path=cue.source_path,
                index=cue.index,
                start_s=start_s,
                end_s=end_s,
                text=cue.text,
                timing_settings=cue.timing_settings,
                metadata=dict(cue.metadata),
            )
        )
    return shifted


def parse_srt_timestamp(value: str) -> float:
    """Parse an SRT timestamp into seconds."""

    return pysrt.SubRipTime.from_string(value).ordinal / 1000


def format_srt_timestamp(seconds: float) -> str:
    """Format seconds as an SRT timestamp."""

    milliseconds_total = max(0, round(seconds * 1000))
    return str(pysrt.SubRipTime.from_ordinal(milliseconds_total))


def read_ass(path: str | Path) -> list[SubtitleCue]:
    """Read and parse an ASS/SSA file, handling UTF-16/UTF-8/CP932 encodings."""

    source_path = Path(path).expanduser().resolve()
    return parse_ass(
        decode_subtitle_bytes(source_path.read_bytes()),
        source_path=source_path,
    )


def parse_ass(
    text: str,
    *,
    source_path: str | Path | None = None,
    sort: bool = True,
) -> list[SubtitleCue]:
    """Parse ASS/SSA dialogue events into plain subtitle cues.

    Processes ``[V4+ Styles]`` / ``[V4 Styles]`` for declared font sizes and
    ``[Events]`` for dialogue cues. Override tags (``{\\...}``) and vector
    drawing spans (``{\\p1}``..``{\\p0}``) are stripped, and common ASS escape
    sequences (``\\N``, ``\\n``, ``\\h``) are converted to plain text. Standard
    event columns (``style``, ``effect``, ``name``, ``layer``, ``event_index``),
    structural signals (``has_pos_move``, ``has_karaoke``, ``has_an8``,
    ``font_size``), and timing diagnostics (``timing_issue``) are preserved on
    ``SubtitleCue.metadata``.

    Cues are stably sorted by ``(start_s, end_s)`` by default because ASS
    ``[Events]`` blocks are not guaranteed to be in chronological order.
    Raises ``ValueError`` when no non-empty dialogue cues are found.
    """

    source = None if source_path is None else str(Path(source_path).expanduser().resolve())

    section = ""
    style_fields: list[str] = []
    style_fontsizes: dict[str, float] = {}
    fields: list[str] = []
    cues: list[SubtitleCue] = []
    event_index = 0
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(";"):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped.lower()
            continue
        low = stripped.lower()
        if section in {"[v4+ styles]", "[v4 styles]"}:
            if low.startswith("format:"):
                style_fields = [f.strip().lower() for f in stripped.split(":", 1)[1].split(",")]
            elif low.startswith("style:") and style_fields:
                s_vals = stripped.split(":", 1)[1].split(",", max(0, len(style_fields) - 1))
                if len(s_vals) == len(style_fields):
                    s_row = dict(zip(style_fields, s_vals, strict=True))
                    try:
                        style_fontsizes[s_row["name"].strip()] = float(s_row["fontsize"].strip())
                    except (KeyError, ValueError):
                        pass
            continue
        if section != "[events]":
            continue
        if low.startswith("format:"):
            fields = [
                field.strip().lower() for field in stripped.split(":", 1)[1].split(",")
            ]
            continue
        if not low.startswith("dialogue:") or not fields:
            continue

        values = stripped.split(":", 1)[1].split(",", max(0, len(fields) - 1))
        if len(values) != len(fields):
            continue
        event_index += 1
        row = dict(zip(fields, values, strict=True))
        try:
            start_s = parse_ass_timestamp(row["start"])
            end_s = parse_ass_timestamp(row["end"])
        except (KeyError, ValueError):
            continue
        raw_text = row.get("text", "")
        cue_text = clean_ass_text(raw_text)
        if not cue_text:
            continue
        style_name = row.get("style", "").strip()
        metadata: dict[str, Any] = {
            "event_index": event_index,
            "style": style_name,
            "effect": row.get("effect", "").strip(),
            "name": row.get("name", "").strip(),
            "has_pos_move": bool(_ASS_POS_MOVE_RE.search(raw_text)),
            "has_karaoke": bool(_ASS_KARAOKE_RE.search(raw_text)),
            "has_an8": bool(_ASS_AN8_RE.search(raw_text)),
        }
        fs_match = _ASS_FONT_SIZE_RE.search(raw_text)
        font_size = float(fs_match.group(1)) if fs_match else style_fontsizes.get(style_name)
        if font_size is not None:
            metadata["font_size"] = font_size
        if end_s < start_s:
            metadata["timing_issue"] = "inverted_duration"
        elif end_s == start_s:
            metadata["timing_issue"] = "zero_duration"
        if "layer" in row:
            raw_layer = row["layer"].strip()
            try:
                metadata["layer"] = int(raw_layer)
            except ValueError:
                metadata["layer"] = raw_layer
        cues.append(
            SubtitleCue(
                source_path=source,
                index=len(cues) + 1,
                start_s=start_s,
                end_s=end_s,
                text=cue_text,
                metadata=metadata,
            )
        )

    if not cues:
        label = f" from {source_path}" if source_path else ""
        raise ValueError(f"No ASS dialogue cues found{label}")
    if sort:
        cues.sort(key=lambda cue: (cue.start_s, cue.end_s))
        cues = [
            SubtitleCue(
                source_path=cue.source_path,
                index=idx,
                start_s=cue.start_s,
                end_s=cue.end_s,
                text=cue.text,
                timing_settings=cue.timing_settings,
                metadata=cue.metadata,
            )
            for idx, cue in enumerate(cues, start=1)
        ]
    return cues


def parse_ass_timestamp(value: str) -> float:
    """Parse an ASS timestamp (``H:MM:SS.cc``) into seconds."""

    parts = value.strip().split(":")
    if len(parts) != 3:
        raise ValueError(f"Invalid ASS timestamp: {value!r}")
    hours = int(parts[0])
    minutes = int(parts[1])
    seconds = float(parts[2])
    return hours * 3600 + minutes * 60 + seconds


def clean_ass_text(value: str) -> str:
    """Strip ASS override tags and vector drawing commands, normalizing escapes.

    Tracks ASS drawing mode (``\\pN`` with ``N >= 1`` until ``\\p0`` or bare
    ``\\p``) so vector coordinate payloads are discarded rather than emitted as
    dialogue text. Converts ``\\N`` / ``\\n`` to newlines and ``\\h`` to spaces.
    """

    cleaned: list[str] = []
    in_override = False
    in_drawing = False
    override_buf: list[str] = []
    for char in value:
        if char == "{":
            in_override = True
            override_buf.clear()
            continue
        if char == "}" and in_override:
            in_override = False
            override_text = "".join(override_buf)
            for match in _ASS_DRAWING_TAG_RE.finditer(override_text):
                scale = match.group(1)
                in_drawing = bool(scale) and int(scale) > 0
            override_buf.clear()
            continue
        if in_override:
            override_buf.append(char)
        elif not in_drawing:
            cleaned.append(char)
    plain = "".join(cleaned)
    return plain.replace(r"\N", "\n").replace(r"\n", "\n").replace(r"\h", " ").strip()


def parse_subtitle(
    text: str,
    *,
    codec: str | None = None,
    source_path: str | Path | None = None,
    strict_timing: bool = True,
) -> list[SubtitleCue]:
    """Parse SRT or ASS/SSA subtitle text using extension and codec metadata."""

    ext = Path(source_path).suffix.casefold().lstrip(".") if source_path else ""
    normalized_codec = (codec or "").strip().casefold()
    if ext == "srt":
        return parse_srt(text, source_path=source_path, strict_timing=strict_timing)
    if ext in {"ass", "ssa"} or normalized_codec in {"ass", "ssa"}:
        return parse_ass(text, source_path=source_path)
    return parse_srt(text, source_path=source_path, strict_timing=strict_timing)


def read_subtitle(path: str | Path) -> list[SubtitleCue]:
    """Read a subtitle file, auto-detecting SRT or ASS/SSA format.

    The format is determined by the file extension (case-insensitive).
    Raises ``ValueError`` for unsupported extensions.
    """

    ext = Path(path).suffix.lower().lstrip(".")
    if ext == "srt":
        return read_srt(path)
    if ext in {"ass", "ssa"}:
        return read_ass(path)
    raise ValueError(f"Unsupported subtitle extension: .{ext}")
