"""Golden test vectors for Tier-1 Japanese Surface CER and Reading CER."""

from __future__ import annotations

from asr_benchmark.metrics import normalize_reading_ja, normalize_surface_ja


def test_surface_nfkc_case_and_punctuation_stripping() -> None:
    assert normalize_surface_ja("ＡＩって、すご〜い！！") == "aiってすごーい"
    assert normalize_surface_ja("や～い！や～い！") == "やーいやーい"
    assert normalize_surface_ja("2501～2505") == "25012505"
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

    n1, _, _, _ = normalize_reading_ja("2人とも")
    n2, _, _, _ = normalize_reading_ja("二人とも")
    assert n1 == n2

    t1, _, _, _ = normalize_reading_ja("午前1時20分")
    t2, _, _, _ = normalize_reading_ja("午前一時二十分")
    assert t1 == t2

    m1, _, _, _ = normalize_reading_ja("5万円")
    m2, _, _, _ = normalize_reading_ja("五万円")
    assert m1 == m2


def test_reading_v2_g2p_and_final_glottal_stop_vectors() -> None:
    # Word-final expressive glottal stop っ/ッ is neutralized while medial っ survives
    assert normalize_reading_ja("あれ？ 相良君は？えっ？")[0] == normalize_reading_ja("あれ？相良くんは？え？")[0]
    assert normalize_reading_ja("姫様の年には")[0] == normalize_reading_ja("姫さまの年には")[0]
    assert normalize_reading_ja("あっ！")[0] == normalize_reading_ja("あ！")[0]
    assert normalize_reading_ja("きって")[0] != normalize_reading_ja("きて")[0]

    # Contextual OpenJTalk G2P fixes UniDic kun'yomi & proper-noun regressions
    assert normalize_reading_ja("吉野さんが じかに手を差し入れて")[0] == normalize_reading_ja("吉野さんが直に手を差し入れて")[0]
    assert normalize_reading_ja("一昨日来やがれ")[0] == normalize_reading_ja("おととい来やがれ")[0]
    assert normalize_reading_ja("大神人見殿はなぜ")[0] == normalize_reading_ja("大神、瞳殿はなぜ")[0]
