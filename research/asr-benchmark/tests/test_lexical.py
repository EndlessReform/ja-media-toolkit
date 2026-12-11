"""Learner-facing contrasts shared by the two offline scorer candidates."""

import pytest

from asr_benchmark._lexical import Analyzer, score


@pytest.fixture(scope="module", params=["unidic", "sudachi_a"])
def analyzer(request):
    return Analyzer(request.param)


@pytest.mark.parametrize("a,b", [("サスケ君", "サスケくん"), ("分かった", "わかった")])
def test_whole_variants(analyzer, a, b):
    for left, right in [(a, b), (b, a)]:
        row = score(analyzer, left, right)
        assert row["edits"] > 0 and row["adjusted"] == 0


@pytest.mark.parametrize(
    "a,b",
    [
        ("内申", "内心"),
        ("科学技術", "化学技術"),
        ("潤一郎", "純一郎"),
        ("食べる", "食べない"),
        ("信じられる", "信じられない"),
        ("待て", ""),
        ("はいはい", "はい"),
        ("ZXQXY", "ZXQXZ"),
        ("君は誰", "くんは誰"),
    ],
)
def test_keep_errors(analyzer, a, b):
    row = score(analyzer, a, b)
    assert row["edits"] == row["adjusted"] > 0


def test_boundaries(analyzer):
    words = analyzer.parse("大神くん、君は")
    assert [t.key[1] for t in words[1:3]] == ["接尾辞", "代名詞"]
    assert score(analyzer, "サスケ君", "サスケくんだ")["adjusted"] >= 1
    assert score(analyzer, "あ、あ", "ああ")["adjusted"] == 0
    row = score(analyzer, "サスケ君は内申", "サスケくんは内心")
    assert row["adjusted"] == 1 and row["edits"] == 3


def test_potential_and_ordinary_negative_are_distinct(analyzer):
    row = score(analyzer, "魔法を使えません", "魔法を使いません")
    assert row["adjusted"] == row["edits"] == 1


def test_wave_dash_does_not_disable_other_credits(analyzer):
    row = score(analyzer, "サスケ君、すご～い", "サスケくん、すごーい")
    assert not row["unmapped"] and row["adjusted"] == 0
