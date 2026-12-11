"""Golden test vectors for Tier-1 Japanese Surface CER and Reading CER."""

from __future__ import annotations

from asr_benchmark.metrics import normalize_reading_ja, normalize_surface_ja


def test_surface_nfkc_case_and_punctuation_stripping() -> None:
    assert normalize_surface_ja("ＡＩって、すご〜い！！") == "aiってすごい"
    assert normalize_surface_ja("AIってすごい") == "aiってすごい"
    assert normalize_surface_ja("魔法少女ミラクル☆ルナ") == "魔法少女ミラクルルナ"


def test_surface_preserves_phonemic_japanese_marks() -> None:
    assert normalize_surface_ja("ビール") != normalize_surface_ja("ビル")
    assert normalize_surface_ja("きって") != normalize_surface_ja("きて")
    assert normalize_surface_ja("きゃく") != normalize_surface_ja("きやく")
    assert "々" in normalize_surface_ja("人々")


def test_surface_does_not_delete_parenthesized_text() -> None:
    assert normalize_surface_ja("（ささやき）ありがとう") == "ささやきありがとう"


def test_reading_preserves_vowel_length_gemination_and_small_kana() -> None:
    r_beer, _, _, _ = normalize_reading_ja("ビール")
    r_bldg, _, _, _ = normalize_reading_ja("ビル")
    assert r_beer != r_bldg

    r_stamp, _, _, _ = normalize_reading_ja("きって")
    r_come, _, _, _ = normalize_reading_ja("きて")
    assert r_stamp != r_come

    r_guest, _, _, _ = normalize_reading_ja("きゃく")
    r_split, _, _, _ = normalize_reading_ja("きやく")
    assert r_guest != r_split


def test_reading_unifies_orthographic_variants_and_particles() -> None:
    r1, _, _, _ = normalize_reading_ja("分かる")
    r2, _, _, _ = normalize_reading_ja("わかる")
    assert r1 == r2

    p1, _, _, _ = normalize_reading_ja("今日は")
    p2, _, _, _ = normalize_reading_ja("今日わ")
    assert p1 == p2

    h1, _, _, _ = normalize_reading_ja("橋")
    h2, _, _, _ = normalize_reading_ja("箸")
    assert h1 == h2
