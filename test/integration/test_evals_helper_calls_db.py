"""The cost of a question to a helper, taken from the usage row the app really writes (GH #347, ADR-127).

The unit tests hand rows to the database layer's event by hand. Here a flush on Postgres does it.
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from agentic_librarian.agents.helpers import HelperAnswer
from agentic_librarian.core import turn_context, usage
from agentic_librarian.db.models import Usage
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.evals.helper_calls import recording_helper_calls

pytestmark = pytest.mark.db_integration


def test_a_row_written_while_a_helper_is_asked_is_that_questions_cost_and_no_other_is(db_url: str) -> None:
    manager = DatabaseManager(db_url)
    original = usage.db_manager
    turn = uuid4()

    def provider(_request: object) -> HelperAnswer:
        usage.record_llm_call(vendor="gemini", model="answered-model", input_tokens=2000, output_tokens=300)
        return HelperAnswer(problem="cut_off")

    usage.set_db_manager(manager)
    try:
        with turn_context.as_turn(uuid4(), turn), recording_helper_calls() as recorder:
            # What the agent framework's own plugin writes, before and after: not the helper's.
            usage.record_llm_call(vendor="gemini", model="mesh", input_tokens=1, output_tokens=1)
            recorder.noting(provider)(SimpleNamespace(helper="Explorer", model="asked-model"))
            usage.record_llm_call(vendor="gemini", model="mesh", input_tokens=1, output_tokens=1)
            (asked,) = recorder.take(str(turn))
        usage.record_llm_call(vendor="gemini", model="after", input_tokens=1, output_tokens=1)
    finally:
        usage.set_db_manager(original)

    # (model, input, output, cache reads, cache writes): a Gemini row reports no cache counts, read as 0 here.
    assert asked.rows == [("answered-model", 2000, 300, 0, 0)] and asked.problem == "cut_off"
    with manager.get_session() as session:
        assert session.query(Usage).count() == 4  # noting it changed nothing in the table
