"""Tier-1 Dual-Metric Japanese ASR scorer (Surface CER + Reading CER + slices)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import re
import statistics
from typing import Any
import unicodedata

from fugashi import Tagger
import jaconv
import jiwer
import kanjize
import pyopenjtalk

_NUMERAL_RE = re.compile(r"[\d一二三四五六七八九十百千万億]")
_LATIN_RE = re.compile(r"[a-zA-Z]")
_KANA_TILDE_RE = re.compile(r"(?<=[ぁ-んァ-ヶー])[～〜~]+")
_ARABIC_INT_RE = re.compile(r"\d+")
_FINAL_GLOTTAL_TSU_RE = re.compile(r"[っッ]+(?=$|[\s\u3000、。,.!?！？…・「」『』（）()《》【】\[\]\"'ー〜～~])")


def _replace_arabic_with_kanji(match: re.Match[str]) -> str:
    raw = match.group(0)
    if len(raw) > 8 or (len(raw) > 1 and raw.startswith("0")):
        return raw
    val = int(raw)
    if val == 0:
        return "ゼロ"
    try:
        return kanjize.number2kanji(val)
    except (ValueError, OverflowError):
        return raw


def normalize_surface_ja(text: str) -> str:
    """Primary Surface CER normalizer: NFKC, lowercase, strip M/S/P and whitespace.

    Maps kana-adjacent Japanese wave dashes (～/〜) to the standard prolonged sound
    mark (ー) before NFKC so expressive elongation matches ー rather than being
    deleted. Preserves Japanese letters, digits, ー, 々, and small kana (っ/ゃ/...).
    """

    pre = _KANA_TILDE_RE.sub("ー", text)
    nfkc = unicodedata.normalize("NFKC", pre).lower()
    kept = []
    for ch in nfkc:
        if ch.isspace():
            continue
        cat = unicodedata.category(ch)
        if cat[0] in {"M", "S", "P", "C"}:
            continue
        kept.append(ch)
    return "".join(kept)


@lru_cache(maxsize=1)
def _get_tagger() -> Tagger:
    return Tagger()


def normalize_reading_ja(text: str) -> tuple[str, int, int, list[str]]:
    """Secondary Reading CER normalizer (reading_v2) using pyopenjtalk-plus contextual G2P.

    Returns ``(katakana_reading, oov_chars, total_chars, proper_noun_surfaces)``.
    Strips only clause/word-final expressive glottal stops (っ/ッ before punctuation/space/EOS)
    while preserving medial phonemic gemination (きって vs きて), small kana, and vowel length.
    """

    surface = normalize_surface_ja(text)
    if not surface:
        return "", 0, 0, []

    # 1. Strip ONLY word/clause-final expressive glottal stops (っ/ッ) before punctuation/space/EOS
    pre = _KANA_TILDE_RE.sub("ー", text)
    pre = _FINAL_GLOTTAL_TSU_RE.sub("", pre)
    pre = unicodedata.normalize("NFKC", pre)
    # Replace ASCII digits with kanji so OpenJTalk resolves counter euphony consistently
    pre = _ARABIC_INT_RE.sub(_replace_arabic_with_kanji, pre)

    # 2. Run contextual OpenJTalk G2P on full utterance (preserving prosodic/punctuation boundaries)
    g2p_kana = pyopenjtalk.g2p(pre, kana=True)
    # Unify object particle ヲ -> オ and residual hiragana -> katakana, then strip M/S/P/C + whitespace
    g2p_kana = jaconv.hira2kata(g2p_kana).replace("ヲ", "オ")
    reading = normalize_surface_ja(g2p_kana)

    # 3. Lightweight proper-noun & OOV diagnostics via UniDic (unchanged contract)
    oov_chars = 0
    total_chars = len(surface)
    proper_nouns: list[str] = []
    for tok in _get_tagger()(surface):
        surf = str(tok.surface)
        if not surf:
            continue
        feat = tok.feature
        if getattr(feat, "pos1", None) == "名詞" and getattr(feat, "pos2", None) == "固有名詞":
            proper_nouns.append(surf)
        pron = getattr(feat, "pron", None)
        if not pron or pron == "*":
            oov_chars += len(surf)

    return reading, oov_chars, total_chars, proper_nouns


@dataclass
class EditCounts:
    substitutions: int = 0
    deletions: int = 0
    insertions: int = 0
    ref_chars: int = 0

    def add(self, ref: str, hyp: str) -> tuple[int, int, int, int]:
        if not ref:
            return 0, 0, len(hyp), 0
        out = jiwer.process_characters(ref, hyp)
        s, d, i, n = out.substitutions, out.deletions, out.insertions, len(ref)
        self.substitutions += s
        self.deletions += d
        self.insertions += i
        self.ref_chars += n
        return s, d, i, n

    def summary(self) -> dict[str, Any]:
        n = self.ref_chars
        if n == 0:
            return {"cer": None, "sub_rate": None, "del_rate": None, "ins_rate": None, "ref_chars": 0}
        return {
            "cer": round((self.substitutions + self.deletions + self.insertions) / n, 4),
            "sub_rate": round(self.substitutions / n, 4),
            "del_rate": round(self.deletions / n, 4),
            "ins_rate": round(self.insertions / n, 4),
            "ref_chars": n,
        }


def score_predictions(slice_dir: Path, predictions_path: Path) -> dict[str, Any]:
    """Score one model's JSONL predictions against ``slice_dir/manifest.jsonl``."""

    manifest = {
        str(row["segment_id"]): row
        for line in (slice_dir / "manifest.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
        for row in [json.loads(line)]
    }
    preds: dict[str, dict[str, Any]] = {}
    for line in predictions_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        # Keep latest non-error prediction per segment_id; treat Alibaba NO_WORDS as empty hyp
        sid = str(row["segment_id"])
        err = str(row.get("error") or "")
        if not err:
            preds[sid] = row
        elif "ASR_RESPONSE_HAVE_NO_WORDS" in err and (sid not in preds or preds[sid].get("error")):
            preds[sid] = {**row, "hyp_text": "", "error": None}
        elif sid not in preds:
            preds[sid] = row

    surf_all = EditCounts()
    read_all = EditCounts()
    surf_by_series: dict[str, EditCounts] = defaultdict(EditCounts)
    read_by_series: dict[str, EditCounts] = defaultdict(EditCounts)
    slices_surf: dict[str, EditCounts] = defaultdict(EditCounts)
    slices_read: dict[str, EditCounts] = defaultdict(EditCounts)

    oov_chars_total = 0
    ref_chars_total = 0
    empty_ref_count = 0
    empty_ref_nonempty_hyp = 0
    error_count = 0
    per_seg_rows: list[dict[str, Any]] = []

    for seg_id, seg in manifest.items():
        pred = preds.get(seg_id)
        if pred is None or pred.get("error"):
            error_count += 1
            continue
        ref_raw = str(seg["ref_text"])
        hyp_raw = str(pred.get("hyp_text", ""))
        ref_s = normalize_surface_ja(ref_raw)
        hyp_s = normalize_surface_ja(hyp_raw)
        if not ref_s:
            empty_ref_count += 1
            if hyp_s:
                empty_ref_nonempty_hyp += 1
            continue

        ref_r, oov_c, tot_c, proper_nouns = normalize_reading_ja(ref_raw)
        hyp_r, _, _, _ = normalize_reading_ja(hyp_raw)
        oov_chars_total += oov_c
        ref_chars_total += tot_c

        s_s, d_s, i_s, n_s = surf_all.add(ref_s, hyp_s)
        s_r, d_r, i_r, n_r = read_all.add(ref_r, hyp_r)

        series_id = str(seg["series_id"])
        surf_by_series[series_id].add(ref_s, hyp_s)
        read_by_series[series_id].add(ref_r, hyp_r)

        if proper_nouns:
            slices_surf["has_proper_noun"].add(ref_s, hyp_s)
            slices_read["has_proper_noun"].add(ref_r, hyp_r)
        if _NUMERAL_RE.search(ref_raw):
            slices_surf["has_numeral"].add(ref_s, hyp_s)
            slices_read["has_numeral"].add(ref_r, hyp_r)
        if _LATIN_RE.search(ref_raw):
            slices_surf["has_latin"].add(ref_s, hyp_s)
            slices_read["has_latin"].add(ref_r, hyp_r)

        seg_surf_cer = (s_s + d_s + i_s) / n_s
        seg_read_cer = (s_r + d_r + i_r) / n_r if n_r else 0.0
        per_seg_rows.append(
            {
                "segment_id": seg_id,
                "canonical_id": seg["canonical_id"],
                "series_id": series_id,
                "source_ext": seg["source_ext"],
                "duration_s": seg["duration_s"],
                "surface_cer": round(seg_surf_cer, 4),
                "reading_cer": round(seg_read_cer, 4),
                "ref": ref_raw,
                "hyp": hyp_raw,
            }
        )

    series_surf_cers = [c.summary()["cer"] for c in surf_by_series.values() if c.ref_chars > 0]
    series_read_cers = [c.summary()["cer"] for c in read_by_series.values() if c.ref_chars > 0]
    worst_50 = sorted(per_seg_rows, key=lambda r: (r["reading_cer"], r["surface_cer"]), reverse=True)[:50]

    return {
        "model": next((p["model"] for p in preds.values() if p.get("model")), predictions_path.stem),
        "scored_segments": len(per_seg_rows),
        "missing_or_error_segments": error_count,
        "empty_ref_segments": empty_ref_count,
        "empty_ref_nonempty_hyp": empty_ref_nonempty_hyp,
        "surface": surf_all.summary(),
        "reading": read_all.summary(),
        "macro_series_surface_cer": round(statistics.mean(series_surf_cers), 4) if series_surf_cers else None,
        "macro_series_reading_cer": round(statistics.mean(series_read_cers), 4) if series_read_cers else None,
        "g2p_oov_char_ratio": round(oov_chars_total / ref_chars_total, 4) if ref_chars_total else 0.0,
        "by_series": {
            sid: {
                "surface": surf_by_series[sid].summary(),
                "reading": read_by_series[sid].summary(),
            }
            for sid in sorted(surf_by_series)
        },
        "slices": {
            name: {
                "surface": slices_surf[name].summary(),
                "reading": slices_read[name].summary(),
            }
            for name in sorted(slices_surf)
        },
        "worst_50": worst_50,
    }
