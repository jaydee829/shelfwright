import warnings
from datetime import date

import pandas as pd
import pytest

from agentic_librarian.etl.cleaning import parse_completion_date, split_authors, split_formats, split_narrators


@pytest.mark.parametrize(
    "input_fmt,expected",
    [
        ("Hardcover", ["hardcover"]),
        ("Hardcover, eBook", ["hardcover", "ebook"]),
        ("Paperback, Audiobook", ["paperback", "audiobook"]),
        ("  hardcover ,  e-book  ", ["hardcover", "ebook"]),
        # GH #81: variants collapse to the four formats; an unknown one is kept as written.
        ("Trade Paperback, Audio CD", ["paperback", "audiobook"]),
        ("Hardcover, Scroll", ["hardcover", "Scroll"]),
    ],
)
def test_split_formats_parameterized(input_fmt, expected):
    df = pd.DataFrame({"format": [input_fmt]})
    result = split_formats(df)
    assert sorted(result["format"].tolist()) == sorted(expected)


def test_split_formats_no_format_column():
    df = pd.DataFrame({"title": ["Book A"]})
    with pytest.raises(ValueError, match="DataFrame must contain a 'format' column"):
        split_formats(df)


@pytest.mark.parametrize(
    "input_author,expected_list",
    [
        ("Author One", ["Author One"]),
        ("Author A; Author B", ["Author A", "Author B"]),
        ("Author C and Author D", ["Author C", "Author D"]),
        ("Author E & Author F", ["Author E", "Author F"]),
        ("Sanderson, Brandon", ["Sanderson, Brandon"]),
        ("Sanderson, Brandon; Jordan, Robert", ["Sanderson, Brandon", "Jordan, Robert"]),
        ("Robert Jordan, Brandon Sanderson", ["Robert Jordan", "Brandon Sanderson"]),
        ("Kurt Vonnegut, Jr.", ["Kurt Vonnegut, Jr."]),
        ("Martin, George R. R.", ["Martin, George R. R."]),
    ],
)
def test_split_authors_parameterized(input_author, expected_list):
    df = pd.DataFrame({"Author": [input_author]})
    result = split_authors(df)

    # Collect all Author_X values that aren't None/NaN
    actual = []
    for i in range(1, len(expected_list) + 1):
        col = f"Author_{i}"
        val = result.iloc[0][col]
        if val and not pd.isna(val):
            actual.append(val)

    assert actual == expected_list


def test_split_authors_multiple_authors_batch():
    """Verify batched processing and column indexing for multiple rows."""
    df = pd.DataFrame(
        {
            "Author": [
                "Author One; Author Two",
                "Author Three; Author Four; Author Five",
            ]
        }
    )
    result = split_authors(df)
    assert "Author_1" in result.columns
    assert "Author_2" in result.columns
    assert "Author_3" in result.columns

    assert result.iloc[0]["Author_1"] == "Author One"
    assert result.iloc[0]["Author_2"] == "Author Two"
    assert pd.isna(result.iloc[0].get("Author_3"))

    assert result.iloc[1]["Author_1"] == "Author Three"
    assert result.iloc[1]["Author_2"] == "Author Four"
    assert result.iloc[1]["Author_3"] == "Author Five"


@pytest.mark.parametrize(
    "input_date,fallback,expected",
    [
        ("1/7/2020", None, date(2020, 1, 7)),
        ("4-Jan", 2020, date(2020, 1, 4)),
        ("1/24/2020", 2021, date(2020, 1, 24)),  # Explicit year trumps fallback
        (None, 2020, None),
    ],
)
def test_parse_completion_date(input_date, fallback, expected):
    assert parse_completion_date(input_date, fallback_year=fallback) == expected


def test_a_date_without_a_year_takes_the_current_year(monkeypatch):
    # The clock is fixed: with the real one this case named 2026 and failed on 1 Jan 2027.
    class _Today(date):
        @classmethod
        def today(cls):
            return date(2031, 6, 15)

    monkeypatch.setattr("agentic_librarian.etl.cleaning.date", _Today)

    assert parse_completion_date("4-Jan") == date(2031, 1, 4)
    assert parse_completion_date("4-Jan", fallback_year=2020) == date(2020, 1, 4)


def test_split_narrators():
    df = pd.DataFrame({"Narrator": ["Narrator 1; Narrator 2"]})
    result = split_narrators(df)
    assert result.iloc[0]["Narrator_1"] == "Narrator 1"
    assert result.iloc[0]["Narrator_2"] == "Narrator 2"


def test_split_authors_after_multiformat_explode():
    # Regression: split_formats explodes multi-format rows, duplicating index labels. split_authors
    # then concats author columns with axis=1, which raised InvalidIndexError on the non-unique index.
    # split_formats now resets the index so the column-wise concat aligns.
    df = pd.DataFrame(
        {
            "Title": ["Multi", "Single"],
            "Author": ["Solo Author", "First Author and Second Author"],
            "format": ["hardcover, audiobook", "ebook"],
        }
    )
    result = split_authors(split_formats(df))
    assert result.index.is_unique
    assert len(result) == 3  # the multi-format row exploded into two
    assert sorted(result["format"].tolist()) == ["audiobook", "ebook", "hardcover"]
    single = result[result["Title"] == "Single"].iloc[0]
    assert single["Author_1"] == "First Author" and single["Author_2"] == "Second Author"


def test_split_authors_preserves_nondefault_index():
    # Regression (PR #32 review, gemini-code-assist): split_authors built the Author_X frame with a
    # default RangeIndex, discarding the input's index. On any non-default index (e.g. a filtered
    # frame) the axis=1 concat then aligned by label and silently misaligned — NaN authors and
    # phantom rows. The Author_X frame must be built with index=df.index.
    df = pd.DataFrame(
        {
            "Title": ["Keep A", "Drop", "Keep B"],
            "Author": ["Author One", "Author Two", "Author Three and Author Four"],
        }
    )
    df = df[df["Title"] != "Drop"]  # filtered frame keeps index labels [0, 2]
    result = split_authors(df)
    assert len(result) == 2
    assert list(result.index) == [0, 2]
    assert result.loc[0, "Author_1"] == "Author One"
    assert result.loc[2, "Author_1"] == "Author Three"
    assert result.loc[2, "Author_2"] == "Author Four"


def test_split_authors_ragged_rows_pad_explicitly():
    # pandas 3.x deprecates (Pandas4Warning) and pandas 4 will RAISE on building a DataFrame from
    # rows of unequal length — which is the normal case here (books have 0..n authors). The padding
    # must be ours, not pandas' implicit one, or the ETL breaks on the pandas 4 upgrade.
    df = pd.DataFrame(
        {
            "Title": ["Solo", "Trio", "Anonymous"],
            "Author": ["Author One", "Author Two; Author Three; Author Four", None],
        }
    )
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        result = split_authors(df)

    assert list(result.columns) == ["Title", "Author_1", "Author_2", "Author_3"]
    assert result["Title"].tolist() == ["Solo", "Trio", "Anonymous"]
    assert result.loc[0, "Author_1"] == "Author One"
    assert pd.isna(result.loc[0, "Author_2"]) and pd.isna(result.loc[0, "Author_3"])
    assert result.loc[1, ["Author_1", "Author_2", "Author_3"]].tolist() == [
        "Author Two",
        "Author Three",
        "Author Four",
    ]
    assert result.loc[2, ["Author_1", "Author_2", "Author_3"]].isna().all()


def test_split_authors_all_rows_authorless_adds_no_columns():
    df = pd.DataFrame({"Title": ["A", "B"], "Author": [None, ""]})
    result = split_authors(df)
    assert list(result.columns) == ["Title"]
    assert len(result) == 2


def test_drop_unknown_formats_keeps_only_the_four_and_reindexes(caplog):
    from agentic_librarian.etl.cleaning import drop_unknown_formats

    df = pd.DataFrame(
        {"Title": ["A", "B", "C", "D"], "format": ["hardcover", "Scroll", float("nan"), "audiobook"]},
        index=[3, 5, 7, 9],
    )

    with caplog.at_level("WARNING", logger="agentic_librarian.etl.cleaning"):
        result = drop_unknown_formats(df)

    assert result["Title"].tolist() == ["A", "D"]
    assert result["format"].tolist() == ["hardcover", "audiobook"]
    assert result.index.tolist() == [0, 1]
    assert len(caplog.records) == 2
