"""Filling the vocabulary's tag embeddings (GH #72): what a tag is embedded as, that no
embedding call is made while a session is open (GH #123), that a failure stores nothing and
never reaches the caller, and that nothing happens until a work is tagged.

The embedder is always a fake: no test here may reach a model."""

from __future__ import annotations

from contextlib import contextmanager
from uuid import UUID

import pytest

from agentic_librarian.style_vocab import reads, service, tag_embeddings
from agentic_librarian.style_vocab.service import EMBEDDING_DIMENSIONS, StyleStoreError, UnembeddedTag

TAGS = [
    UnembeddedTag(UUID(int=1), "book", "pacing", "Fast-Paced", "Constant forward drive and rapid scene turnover."),
    UnembeddedTag(UUID(int=2), "book", "tone", "Dark", "Dwells on grim or disturbing material."),
]


class _Manager:
    """Counts open sessions, so a test can measure the rule "no session during an embed"."""

    def __init__(self):
        self.open_sessions = 0
        self.sessions_opened = 0

    @contextmanager
    def get_session(self):
        self.open_sessions += 1
        self.sessions_opened += 1
        try:
            yield object()
        finally:
            self.open_sessions -= 1


@pytest.fixture
def wired(monkeypatch):
    """A manager plus fakes for the three database calls; `stored` collects what was written."""
    manager = _Manager()
    state = {"any_tagged": True, "pending": list(TAGS), "stored": []}
    monkeypatch.setattr(reads, "any_tagged_work", lambda session: state["any_tagged"])
    monkeypatch.setattr(service, "tags_without_embedding", lambda session, scope=None: list(state["pending"]))

    def store(session, vectors):
        state["stored"].append(dict(vectors))
        return len(vectors)

    monkeypatch.setattr(service, "store_tag_embeddings", store)
    return manager, state


@pytest.mark.parametrize(
    ("field", "name", "definition", "expected"),
    [
        ("pacing", "Fast-Paced", "Constant forward drive.", "pacing: Fast-Paced — Constant forward drive."),
        ("tone", "Dark", "  Dwells on grim material. ", "tone: Dark — Dwells on grim material."),
        ("tone", "Wry", None, "tone: Wry"),
        ("tone", "Wry", "  ", "tone: Wry"),
    ],
    ids=["with-definition", "definition-trimmed", "no-definition", "blank-definition"],
)
def test_embedding_text(field, name, definition, expected):
    assert tag_embeddings.embedding_text(field, name, definition) == expected


def test_fill_embeds_each_pending_tag_with_no_session_open_and_stores_them_once(wired):
    manager, state = wired
    open_sessions_during_embed = []
    embedded = []

    def embed(text):
        open_sessions_during_embed.append(manager.open_sessions)
        embedded.append(text)
        return [float(len(embedded))] * 3

    assert tag_embeddings.ensure_book_tag_embeddings(manager, embed) == 2

    assert open_sessions_during_embed == [0, 0]
    assert embedded == [
        "pacing: Fast-Paced — Constant forward drive and rapid scene turnover.",
        "tone: Dark — Dwells on grim or disturbing material.",
    ]
    assert state["stored"] == [{UUID(int=1): [1.0] * 3, UUID(int=2): [2.0] * 3}]
    assert manager.sessions_opened == 2 and manager.open_sessions == 0


def test_fill_does_nothing_until_a_work_is_tagged(wired):
    manager, state = wired
    state["any_tagged"] = False

    assert tag_embeddings.ensure_book_tag_embeddings(manager, lambda text: pytest.fail("must not embed")) == 0
    assert state["stored"] == []
    assert manager.sessions_opened == 1


def test_fill_does_nothing_when_every_tag_is_embedded(wired):
    manager, state = wired
    state["pending"] = []

    assert tag_embeddings.ensure_book_tag_embeddings(manager, lambda text: pytest.fail("must not embed")) == 0
    assert state["stored"] == []


def test_fill_reads_book_tags_only(wired, monkeypatch):
    manager, _state = wired
    scopes = []
    monkeypatch.setattr(service, "tags_without_embedding", lambda session, scope=None: scopes.append(scope) or [])

    tag_embeddings.ensure_book_tag_embeddings(manager, lambda text: [0.0])
    assert scopes == ["book"]


def test_a_failed_embed_stores_nothing_and_does_not_raise(wired):
    manager, state = wired
    calls = []

    def embed(text):
        calls.append(text)
        if len(calls) == 2:
            raise RuntimeError("API key not valid")
        return [0.0] * 3

    assert tag_embeddings.ensure_book_tag_embeddings(manager, embed) == 0
    assert state["stored"] == []
    assert manager.open_sessions == 0


def test_a_database_failure_does_not_raise(wired, monkeypatch):
    manager, _state = wired

    def boom(session):
        raise RuntimeError("connection refused")

    monkeypatch.setattr(reads, "any_tagged_work", boom)
    assert tag_embeddings.ensure_book_tag_embeddings(manager, lambda text: [0.0]) == 0


def test_a_fill_already_running_is_not_waited_for(wired):
    manager, state = wired
    assert tag_embeddings._fill_lock.acquire(blocking=False)
    try:
        assert tag_embeddings.ensure_book_tag_embeddings(manager, lambda text: pytest.fail("must not embed")) == 0
    finally:
        tag_embeddings._fill_lock.release()
    assert manager.sessions_opened == 0 and state["stored"] == []
    # and the lock is free again afterwards
    assert tag_embeddings.ensure_book_tag_embeddings(manager, lambda text: [0.0] * 3) == 2


class _RecordingSession:
    def __init__(self):
        self.statements = []

    def execute(self, statement):
        self.statements.append(statement)
        return type("R", (), {"rowcount": 1})()


def test_store_refuses_a_vector_of_the_wrong_size_before_writing_anything():
    session = _RecordingSession()
    vectors = {UUID(int=1): [0.0] * EMBEDDING_DIMENSIONS, UUID(int=2): [0.0] * 3}
    with pytest.raises(StyleStoreError, match="3 dimensions, not 1536"):
        service.store_tag_embeddings(session, vectors)
    assert session.statements == []


def test_store_writes_one_guarded_update_per_tag_in_id_order():
    session = _RecordingSession()
    vectors = {UUID(int=2): [0.0] * EMBEDDING_DIMENSIONS, UUID(int=1): [1.0] * EMBEDDING_DIMENSIONS}
    assert service.store_tag_embeddings(session, vectors) == 2
    ids = [statement.compile().params["id_1"] for statement in session.statements]
    assert ids == [UUID(int=1), UUID(int=2)]
    assert all("embedding IS NULL" in str(statement) for statement in session.statements)


def test_a_fill_that_runs_out_of_time_stores_nothing_and_stops_embedding(wired):
    """The fill runs inside a reader's request: past its budget it gives up for this request."""
    manager, state = wired
    now = [0.0]
    embedded = []

    def embed(text):
        embedded.append(text)
        now[0] += 10.0  # each call takes ten seconds
        return [0.0] * 3

    written = tag_embeddings.ensure_book_tag_embeddings(manager, embed, budget_seconds=5.0, clock=lambda: now[0])

    assert written == 0
    assert len(embedded) == 1  # the second tag was never asked for
    assert state["stored"] == []
    assert manager.open_sessions == 0


def test_a_fill_within_its_budget_is_not_cut_short(wired):
    manager, state = wired
    now = [0.0]

    def embed(text):
        now[0] += 1.0
        return [0.0] * 3

    assert tag_embeddings.ensure_book_tag_embeddings(manager, embed, budget_seconds=5.0, clock=lambda: now[0]) == 2
    assert len(state["stored"]) == 1


def test_the_default_budget_is_well_inside_a_request():
    assert 0 < tag_embeddings.FILL_BUDGET_SECONDS <= 30


@pytest.fixture
def pending_by_id(wired, monkeypatch):
    """`wired`, with the pending read honouring the ids filter and recording what it was asked."""
    manager, state = wired
    state["asked"] = []

    def pending(session, scope=None, ids=None):
        state["asked"].append((scope, None if ids is None else list(ids)))
        return [tag for tag in state["pending"] if ids is None or tag.id in ids]

    monkeypatch.setattr(service, "tags_without_embedding", pending)
    return manager, state


def test_fill_missing_embeds_the_stored_rows_with_no_session_open_and_reports_the_count(pending_by_id):
    """The decide paths and the run's safety net all embed through this: the text comes from
    the stored row, exactly as the backfill command builds it."""
    manager, state = pending_by_id
    open_sessions_during_embed = []

    def embed(text):
        open_sessions_during_embed.append(manager.open_sessions)
        return [float(len(open_sessions_during_embed))] * 3

    result = tag_embeddings.fill_missing(manager, embed)

    assert result == tag_embeddings.FillResult(embedded=2, left=(), error=None)
    assert open_sessions_during_embed == [0, 0]
    assert state["asked"] == [(None, None)]
    assert state["stored"] == [{UUID(int=1): [1.0] * 3, UUID(int=2): [2.0] * 3}]
    assert manager.open_sessions == 0


def test_fill_missing_for_one_tag_asks_for_that_tag_only(pending_by_id):
    manager, state = pending_by_id
    embedded = []

    result = tag_embeddings.fill_missing(manager, lambda text: embedded.append(text) or [0.0] * 3, ids=[UUID(int=2)])

    assert result.embedded == 1 and result.left == ()
    assert state["asked"] == [(None, [UUID(int=2)])]
    assert embedded == ["tone: Dark — Dwells on grim or disturbing material."]
    assert state["stored"] == [{UUID(int=2): [0.0] * 3}]


def test_fill_missing_with_nothing_pending_makes_no_call_and_opens_no_write(pending_by_id):
    manager, state = pending_by_id
    state["pending"] = []

    result = tag_embeddings.fill_missing(manager, lambda text: pytest.fail("must not embed"))

    assert result == tag_embeddings.FillResult(embedded=0, left=(), error=None)
    assert state["stored"] == [] and manager.sessions_opened == 1


def test_a_failed_embed_stops_the_fill_keeps_what_was_embedded_and_warns_without_raising(pending_by_id, caplog):
    """Approve-and-warn (ADR-085 amendment): the approval is already committed, so a failed
    embedding must be reported, never raised, and never retried call after call."""
    import logging

    manager, state = pending_by_id
    state["pending"] = [*TAGS, UnembeddedTag(UUID(int=3), "edition", "performance_type", "Multicast", "Three.")]
    calls = []

    def embed(text):
        calls.append(text)
        if len(calls) == 2:
            raise RuntimeError("quota exhausted")
        return [0.0] * 3

    with caplog.at_level(logging.WARNING):
        result = tag_embeddings.fill_missing(manager, embed)

    assert len(calls) == 2  # the third tag was never asked for
    assert result.embedded == 1
    assert result.left == ("book/tone: Dark", "edition/performance_type: Multicast")
    assert result.error == "RuntimeError: quota exhausted"
    assert state["stored"] == [{UUID(int=1): [0.0] * 3}]
    assert manager.open_sessions == 0
    assert "2 approved style tag(s) left without an embedding" in caplog.text
    assert "embed_style_vocabulary.py --apply" in caplog.text


def test_a_failed_first_embed_writes_nothing(pending_by_id):
    manager, state = pending_by_id

    def embed(text):
        raise RuntimeError("API key not valid")

    result = tag_embeddings.fill_missing(manager, embed)

    assert result.embedded == 0 and len(result.left) == 2
    assert state["stored"] == [] and manager.sessions_opened == 1


def test_a_failed_store_leaves_every_tag_listed_and_does_not_raise(pending_by_id, monkeypatch):
    manager, state = pending_by_id

    def boom(session, vectors):
        raise StyleStoreError("embedding has 3 dimensions, not 1536")

    monkeypatch.setattr(service, "store_tag_embeddings", boom)
    result = tag_embeddings.fill_missing(manager, lambda text: [0.0] * 3)

    assert result.embedded == 0
    assert result.left == ("book/pacing: Fast-Paced", "book/tone: Dark")
    assert result.error == "StyleStoreError: embedding has 3 dimensions, not 1536"


def test_a_failed_read_does_not_raise(pending_by_id, monkeypatch):
    manager, _state = pending_by_id

    def boom(session, scope=None, ids=None):
        raise RuntimeError("connection refused")

    monkeypatch.setattr(service, "tags_without_embedding", boom)
    result = tag_embeddings.fill_missing(manager, lambda text: pytest.fail("must not embed"))

    assert result == tag_embeddings.FillResult(embedded=0, left=(), error="RuntimeError: connection refused")


def test_the_operator_command_meters_nothing_and_logs_no_warning_without_a_user(wired, caplog):
    """The prod run in 2026-12 printed a metering warning with a traceback for every one of its
    151 embedding calls: an operator run has no signed-in user to write a usage row for."""
    import logging

    from agentic_librarian.core.user_context import current_user_id
    from agentic_librarian.scouts import utils as scout_utils

    manager, state = wired
    real_store = service.store_tag_embeddings

    def store_and_clear(session, vectors):
        state["pending"] = []
        return real_store(session, vectors)

    def embed(text):
        # The real embedder meters through scouts.utils.record_llm_call; resolve it at call time.
        scout_utils.record_llm_call("gemini", "embed-model", len(text) // 4, 0)
        return [0.0] * EMBEDDING_DIMENSIONS

    service.store_tag_embeddings = store_and_clear
    token = current_user_id.set(None)
    try:
        with caplog.at_level(logging.WARNING):
            assert tag_embeddings.main(["--apply"], db_manager=manager, embed=embed) == 0
    finally:
        current_user_id.reset(token)
        service.store_tag_embeddings = real_store
    assert len(state["stored"]) == 1 and len(state["stored"][0]) == len(TAGS)
    assert "usage metering" not in caplog.text
