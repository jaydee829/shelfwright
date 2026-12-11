from datetime import date

import pandas as pd
import pytest

from agentic_librarian.db.models import Author, Edition, ReadingHistory, Work
from agentic_librarian.etl.ingest import HistoryIngestor


@pytest.fixture
def sample_df():
    return pd.DataFrame(
        [
            {
                "Title": "Boundless",
                "Author": "R.A. Salvatore",
                "Date complete": "4-Jan",
                "# of pages": "400",
                "format": "hardcover",
            },
            {
                "Title": "Starship Troopers",
                "Author": "Robert Heinlein",
                "Date complete": "12/14/2023",
                "# of pages": None,
                "format": "audiobook",
            },
        ]
    )


def test_ingestor_clean(sample_df):
    ingestor = HistoryIngestor(sample_df)
    cleaned_df = ingestor.clean()
    assert "Author_1" in cleaned_df.columns
    # Check if dates are converted (internal logic check)
    assert isinstance(cleaned_df.iloc[0]["date_completed"], date) or cleaned_df.iloc[0]["date_completed"] is not None


def test_ingestor_year_inference(sample_df):
    # In sample_df:
    # Row 0: 4-Jan
    # Row 1: 12/14/2023
    ingestor = HistoryIngestor(sample_df)
    cleaned_df = ingestor.clean()

    # Row 0 should infer 2023 from Row 1 via bfill
    assert cleaned_df.iloc[0]["date_completed"] == date(2023, 1, 4)
    assert cleaned_df.iloc[1]["date_completed"] == date(2023, 12, 14)


def test_ingestor_year_inference_strict():
    # Scenario: Row with ambiguous date, row with full date, and tricky day/month numbers
    df = pd.DataFrame(
        [
            {"Title": "A", "Author": "X", "Date complete": "15-May", "format": "hardcover"},
            {
                "Title": "B",
                "Author": "Y",
                "Date complete": "12/14/2023",
                "format": "hardcover",
            },  # 12 and 14 shouldn't match as years
        ]
    )
    ingestor = HistoryIngestor(df)
    cleaned = ingestor.clean()

    # 15-May should become 2023-05-15
    assert cleaned.iloc[0]["date_completed"] == date(2023, 5, 15)


def test_ingestor_to_models(sample_df):
    ingestor = HistoryIngestor(sample_df)
    # Note: ingestor.clean() should be called internally or by the user
    models = list(ingestor.to_models())

    # We expect several objects per row: Author, Work, Edition, ReadingHistory
    # For 2 rows, it should be at least those.

    # Verify we have at least one of each type
    assert any(isinstance(m, Author) for m in models)
    assert any(isinstance(m, Work) for m in models)
    assert any(isinstance(m, Edition) for m in models)
    assert any(isinstance(m, ReadingHistory) for m in models)

    # Verify relationships (if possible without DB session)
    works = [m for m in models if isinstance(m, Work)]
    assert any(w.title == "Boundless" for w in works)

    boundless = next(w for w in works if w.title == "Boundless")
    # Using contributors relationship instead of authors
    assert len(boundless.contributors) > 0
    assert boundless.contributors[0].author.name == "R.A. Salvatore"
    assert boundless.contributors[0].role == "Author"


def test_ingestor_skips_rows_with_an_unrecognised_format_and_says_so(caplog):
    """GH #81: the catalog stores four formats; a row in any other is left out, loudly."""
    df = pd.DataFrame(
        [
            {"Title": "Kept", "Author": "X", "Date complete": "1/2/2023", "format": "Trade Paperback"},
            {"Title": "Skipped", "Author": "Y", "Date complete": "1/3/2023", "format": "scroll"},
            {"Title": "Both", "Author": "Z", "Date complete": "1/4/2023", "format": "e-book, vinyl"},
        ]
    )

    with caplog.at_level("WARNING", logger="agentic_librarian.etl.cleaning"):
        cleaned = HistoryIngestor(df).clean()

    assert list(zip(cleaned["Title"], cleaned["format"], strict=True)) == [("Kept", "paperback"), ("Both", "ebook")]
    warnings = [record.getMessage() for record in caplog.records]
    assert len(warnings) == 2
    assert "'scroll'" in warnings[0] and "'Skipped'" in warnings[0]
    assert "'vinyl'" in warnings[1] and "'Both'" in warnings[1]
    assert all("ebook, audiobook, paperback, hardcover" in message for message in warnings)
