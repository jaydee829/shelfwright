import pytest
from sqlalchemy.exc import IntegrityError, OperationalError, PendingRollbackError

from agentic_librarian.etl.persist import _lock_order, _safe_standardize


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
