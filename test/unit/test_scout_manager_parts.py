"""GH #304: ScoutManager asks (`collect`) and merges (`merge`) in two steps, so the completion
pass can ask the catalog sources under each of a work's Author credits, choose one
(`supporting`), and ask the model scouts once. `enrich` is the two steps in a row."""

from __future__ import annotations

import pytest

from agentic_librarian.scouts import metadata_scout as md_scout

TITLE = "Cinder"
AUTHOR = "Marissa Meyer"
PUBLISHER = "Perfection Learning Corporation"


class _Scout(md_scout.BaseScout):
    """Answers by the author asked under, and records every call."""

    def __init__(self, name: str, answers: dict, *, catalog: bool = True):
        super().__init__(api_key=None)
        self.source_name = name
        self.catalog_record = catalog
        self._answers = answers
        self.calls: list[tuple] = []

    def search(self, title: str, author: str, **kwargs) -> dict:
        self.calls.append((title, author, kwargs))
        answer = self._answers.get(author, {})
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)


def _record(author: str | None = AUTHOR, title: str = TITLE, **more) -> dict:
    contributors = [{"name": author, "role": "Author"}] if author else []
    return {"title": title, "contributors": contributors, **more}


def _manager(*scouts: _Scout) -> md_scout.ScoutManager:
    manager = md_scout.ScoutManager()
    for priority, scout in enumerate(scouts, start=1):
        manager.register_scout(scout, priority=priority)
    return manager


def _three() -> tuple[_Scout, _Scout, _Scout]:
    hardcover = _Scout("Hardcover", {AUTHOR: _record(isbn_13="9781427215000", publication_date="2012-01-01")})
    google = _Scout("GoogleBooks", {AUTHOR: _record(page_count=400), PUBLISHER: _record(PUBLISHER, page_count=390)})
    model = _Scout("Model", {AUTHOR: {"narrator_names": ["Rebecca Soler"], "audio_minutes": 606}}, catalog=False)
    return hardcover, google, model


@pytest.mark.parametrize(
    ("catalog", "asked"),
    [(True, ["Hardcover", "GoogleBooks"]), (False, ["Model"]), (None, ["Hardcover", "GoogleBooks", "Model"])],
    ids=["catalog_sources_only", "the_others_only", "every_scout"],
)
def test_collect_asks_the_scouts_it_is_told_to_with_the_callers_arguments(catalog, asked):
    scouts = _three()
    manager = _manager(*scouts)

    found = manager.collect(TITLE, AUTHOR, "audiobook", catalog=catalog, edition_only=True)

    assert [scout.source_name for scout, _answer in found] == asked
    assert [scout.source_name for scout in scouts if scout.calls] == asked
    for scout in scouts:
        assert scout.calls in ([], [(TITLE, AUTHOR, {"format": "audiobook", "edition_only": True})])


def test_collect_leaves_out_a_scout_that_failed_or_found_nothing(capsys):
    failing = _Scout("Failing", {AUTHOR: RuntimeError("429 boom")})
    empty = _Scout("Empty", {})
    good = _Scout("Good", {AUTHOR: _record(page_count=400)})

    found = _manager(failing, empty, good).collect(TITLE, AUTHOR)

    assert [(scout.source_name, answer) for scout, answer in found] == [("Good", _record(page_count=400))]
    assert "Failing scout failed" in capsys.readouterr().out


def test_answers_collected_apart_merge_to_what_enrich_returns_whatever_order_they_come_in():
    whole = _manager(*_three()).enrich(TITLE, AUTHOR, format="audiobook", edition_only=True)

    manager = _manager(*_three())
    catalog = manager.collect(TITLE, AUTHOR, "audiobook", catalog=True, edition_only=True)
    others = manager.collect(TITLE, AUTHOR, "audiobook", catalog=False, edition_only=True)
    merged = manager.merge([*others, *reversed(catalog)], title=TITLE, author=AUTHOR, format="audiobook")

    assert merged == whole
    assert merged["source_priority"] == ["Hardcover", "GoogleBooks", "Model"]
    assert (merged["isbn_13"], merged["page_count"], merged["audio_minutes"]) == ("9781427215000", 400, 606)
    assert "catalog_sources" not in merged  # the row carries no key of this change


def test_merging_nothing_gives_nothing():
    assert _manager(*_three()).merge([], title=TITLE, author=AUTHOR) == {}


def test_supporting_names_the_catalog_sources_whose_record_lists_the_credit_in_priority_order():
    manager = _manager(*_three())

    def support(author: str) -> list[tuple[int, str]]:
        return manager.supporting(manager.collect(TITLE, author, "audiobook"), title=TITLE, author=author)

    # The model's answer is merged, and is no evidence of a credit.
    assert support(AUTHOR) == [(0, "Hardcover"), (1, "GoogleBooks")]
    assert support(PUBLISHER) == [(1, "GoogleBooks")]
    assert support("Nobody At All") == []


def test_a_record_that_lists_no_contributors_stands_behind_no_credit():
    """Review of PR #318: the record guard accepts such a record under ANY author (there is
    nothing to compare), so it is merged, and it says nothing about who wrote the book."""
    nameless = _Scout("Nameless", {PUBLISHER: _record(None, page_count=390)})
    manager = _manager(nameless)
    found = manager.collect(TITLE, PUBLISHER)

    assert manager.merge(found, title=TITLE, author=PUBLISHER)["source_priority"] == ["Nameless"]
    assert manager.supporting(found, title=TITLE, author=PUBLISHER) == []


def test_a_refused_record_stands_behind_no_credit():
    another_book = _Scout("AnotherBook", {AUTHOR: _record(title="Scarlet")})
    another_author = _Scout("AnotherAuthor", {PUBLISHER: _record(AUTHOR)})
    manager = _manager(another_book, another_author)

    assert manager.supporting(manager.collect(TITLE, AUTHOR), title=TITLE, author=AUTHOR) == []
    assert manager.supporting(manager.collect(TITLE, PUBLISHER), title=TITLE, author=PUBLISHER) == []


def test_two_scouts_of_one_source_count_once_at_the_better_place():
    first = _Scout("Hardcover", {AUTHOR: _record()})
    between = _Scout("GoogleBooks", {AUTHOR: _record()})
    second = _Scout("Hardcover", {AUTHOR: _record()})
    manager = _manager(first, between, second)

    found = manager.collect(TITLE, AUTHOR)

    assert manager.supporting(found, title=TITLE, author=AUTHOR) == [(0, "Hardcover"), (1, "GoogleBooks")]


def test_a_model_answer_stands_behind_no_credit_even_when_it_names_the_author():
    # A model repeats the author it was asked under: that is no second source.
    model = _Scout("Model", {PUBLISHER: _record(PUBLISHER, narrator_names=["Rebecca Soler"])}, catalog=False)
    manager = _manager(model)
    found = manager.collect(TITLE, PUBLISHER, "audiobook")

    assert [scout.source_name for scout, _answer in found] == ["Model"]
    assert manager.supporting(found, title=TITLE, author=PUBLISHER) == []
