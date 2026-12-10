import pytest
from sqlalchemy.exc import IntegrityError, OperationalError, PendingRollbackError

from agentic_librarian.etl.persist import _iter_style_items, _lock_order, _safe_standardize


def test_iter_style_items_keeps_strings_skips_nonstrings(capsys):
    data = {"perspective": "1st person", "blank": "", "bad": {"nested": "x"}, "missing": None}
    assert list(_iter_style_items(data, "Work 'X'")) == [("perspective", "1st person")]
    # Only the dict value warns; falsy values ("" / None) are dropped silently.
    out = capsys.readouterr().out
    assert "skipping non-string style 'bad'" in out
    assert "'blank'" not in out and "'missing'" not in out


def test_iter_style_items_handles_none():
    assert list(_iter_style_items(None, "Work 'X'")) == []


def test_iter_style_items_handles_non_dict():
    # A non-dict (e.g. a list/str from a malformed response) must not crash on .items().
    assert list(_iter_style_items(["not", "a", "dict"], "Work 'X'")) == []
    assert list(_iter_style_items("a string", "Work 'X'")) == []


def test_iter_style_items_yields_in_one_global_order():
    """GH #137: creating a style takes a lock held to end of transaction; two persists
    creating the same styles in opposite orders would deadlock. Order must not depend on
    the scout's dict order."""
    forward = {"tone": "Wry", "pacing": "Breakneck", "humor": "Dry"}
    backward = dict(reversed(list(forward.items())))
    expected = [("pacing", "Breakneck"), ("humor", "Dry"), ("tone", "Wry")]
    assert list(_iter_style_items(forward, "Work 'X'")) == expected
    assert list(_iter_style_items(backward, "Work 'X'")) == expected


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(IntegrityError("INSERT", {}, Exception("dup")), id="integrity"),
        pytest.param(OperationalError("INSERT", {}, Exception("deadlock detected")), id="deadlock"),
        pytest.param(PendingRollbackError("transaction already rolled back"), id="pending-rollback"),
    ],
)
def test_safe_standardize_never_swallows_a_database_error(error):
    """GH #137: once the database raised, the transaction is dead — 'skip this item' is not
    an available outcome, and swallowing it only hides the cause behind later failures."""

    def _boom(_name):
        raise error

    with pytest.raises(type(error)):
        _safe_standardize(_boom, "Found Family", label="trope 'Found Family'")


def test_safe_standardize_still_degrades_on_an_embedding_failure():
    def _boom(_name):
        raise RuntimeError("429 from the embedding API")

    assert _safe_standardize(_boom, "Found Family", label="trope 'Found Family'") is None


@pytest.mark.parametrize("names", [["b", "a", "c"], {"c", "a", "b"}, ("c", "b", "a")])
def test_lock_order_is_independent_of_input_order(names):
    assert _lock_order(names) == ["a", "b", "c"]
