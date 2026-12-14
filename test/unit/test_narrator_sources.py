"""GH #193 review: which credits are narrators, which names are not people, and whose narrators
win. A catalog record's narrators (Hardcover's edition credits) beat a model's memory
(DirectKnowledgeScout never searched in the 2026-12-14 trial; it named the wrong narrator for
"Assassin's Apprentice" and the author as a narrator of "The Great When")."""

from __future__ import annotations

import pytest

from agentic_librarian.scouts import metadata_scout as md_scout
from agentic_librarian.scouts import narrators


@pytest.mark.parametrize(
    "role",
    ["Narrator", "narrator", "Narrated by", "NARRATION", "Reader", "reader", "Read by", "Performer", "Performed by"],
)
def test_narrator_roles(role):
    assert narrators.is_narrator_role(role)


@pytest.mark.parametrize("role", ["Author", "Illustrator", "Proofreader", "Editor", "Translator", "", None, 3])
def test_roles_that_are_not_narrators(role):
    assert not narrators.is_narrator_role(role)


@pytest.mark.parametrize(
    "name",
    [
        "Various",
        "various",
        "Full Cast",
        "full cast",
        "A Full Cast",
        "Full-Cast",
        "Various Narrators",
        "Unknown",
        "  ",
        "",
    ],
)
def test_placeholder_names_are_not_narrators(name):
    assert narrators.is_placeholder_narrator(name)


@pytest.mark.parametrize("name", ["Jim Dale", "Kobna Holdbrook-Smith", "Ray Porter", "Castle Freeman"])
def test_real_names_are_kept(name):
    assert not narrators.is_placeholder_narrator(name)


def test_usable_narrators_drops_placeholders_and_non_strings_and_repeats():
    names = ["Jim Dale", "Full Cast", None, "jim dale", "Various Narrators", "Stephen Fry", 7]
    assert narrators.usable_narrators(names) == ["Jim Dale", "Stephen Fry"]


def test_usable_narrators_takes_a_single_string_as_one_name():
    assert narrators.usable_narrators("Jim Dale") == ["Jim Dale"]


# --- ScoutManager: catalog narrators win -------------------------------------------------------------


class _Catalog(md_scout.BaseScout):
    narrator_source = narrators.CATALOG

    def __init__(self, names):
        super().__init__()
        self.names = names

    def search(self, title, author, **kwargs):
        return {"genres": ["Fantasy"], "narrator_names": self.names}


class _Model(md_scout.BaseScout):
    narrator_source = narrators.MODEL

    def __init__(self, names):
        super().__init__()
        self.names = names

    def search(self, title, author, **kwargs):
        return {"narrator_names": self.names}


def _merge(*scouts):
    manager = md_scout.ScoutManager()
    for priority, scout in enumerate(scouts, start=1):
        manager.register_scout(scout, priority=priority)
    return manager.enrich("Assassin's Apprentice", "Robin Hobb", format="audiobook")


@pytest.mark.parametrize("model_first", [False, True])
def test_catalog_narrators_replace_model_narrators_whatever_the_order(model_first):
    catalog, model = _Catalog(["Paul Boehmer"]), _Model(["Joe Eyre"])
    merged = _merge(model, catalog) if model_first else _merge(catalog, model)

    assert merged["narrator_names"] == ["Paul Boehmer"]
    assert merged["narrator_source"] == narrators.CATALOG


def test_model_narrators_are_used_when_no_catalog_source_has_any():
    merged = _merge(_Catalog([]), _Model(["Joe Eyre", "Full Cast"]))

    assert merged["narrator_names"] == ["Joe Eyre"]
    assert merged["narrator_source"] == narrators.MODEL


def test_two_catalog_sources_are_merged_one_per_person():
    merged = _merge(_Catalog(["Kobna Holdbrook-Smith"]), _Catalog(["kobna holdbrook smith", "Second Voice"]))

    assert merged["narrator_names"] == ["Kobna Holdbrook-Smith", "Second Voice"]
    assert merged["narrator_source"] == narrators.CATALOG


def test_no_narrators_means_no_source():
    merged = _merge(_Catalog([]))

    assert merged["narrator_names"] == []
    assert merged["narrator_source"] is None


def test_placeholder_catalog_names_do_not_beat_real_model_names():
    merged = _merge(_Catalog(["Various Narrators"]), _Model(["Joe Eyre"]))

    assert merged["narrator_names"] == ["Joe Eyre"]
    assert merged["narrator_source"] == narrators.MODEL


def test_the_shipped_scouts_declare_their_source():
    assert md_scout.HardcoverScout.narrator_source == narrators.CATALOG
    assert md_scout.DirectKnowledgeScout.narrator_source == narrators.MODEL
