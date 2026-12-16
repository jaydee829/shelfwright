"""The eval-database guard must refuse anything that is not a local eval_ database."""

from contextlib import contextmanager

import pytest

from agentic_librarian.evals import guard
from agentic_librarian.evals.guard import NotAnEvalDatabaseError, assert_eval_database

_PASSWORD = "s3cretpw"


def test_guard_accepts_local_eval_urls() -> None:
    assert_eval_database(f"postgresql://u:{_PASSWORD}@localhost:5432/eval_run_ab12", connect=False)
    assert_eval_database(f"postgresql://u:{_PASSWORD}@db:5432/eval_run_ab12", connect=False)


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        (f"postgresql://u:{_PASSWORD}@localhost:5432/agentic_librarian", "eval_"),
        (f"postgresql://u:{_PASSWORD}@localhost:5432/agentic_librarian_test", "eval_"),
        (f"postgresql://u:{_PASSWORD}@prod.example.com:5432/eval_x", "host"),
        (f"postgresql://u:{_PASSWORD}@/eval_x?host=/cloudsql/proj:region:inst", "host"),
        (f"postgresql://u:{_PASSWORD}@localhost:5432/eval_x?hostaddr=203.0.113.5", "hostaddr"),
        (f"postgresql://u:{_PASSWORD}@localhost:5432/eval_x?service=prod", "service"),
        (f"postgresql://u:{_PASSWORD}@localhost:5432/eval_x?dbname=agentic_librarian", "dbname"),
        (f"postgresql://u:{_PASSWORD}@/eval_x", "no host"),
        ("", "empty"),
    ],
)
def test_guard_refuses(url: str, reason: str) -> None:
    with pytest.raises(NotAnEvalDatabaseError) as excinfo:
        assert_eval_database(url, connect=False)
    assert reason in str(excinfo.value)
    assert _PASSWORD not in str(excinfo.value)


class _FakeResult:
    def __init__(self, value: object) -> None:
        self._value = value

    def scalar_one(self) -> object:
        return self._value

    def scalar(self) -> object:
        return self._value


class _FakeConnection:
    def __init__(self, name: str, markers: frozenset[str] = frozenset()) -> None:
        self._name = name
        self._markers = markers
        self.statements: list[str] = []

    def execute(self, statement: object) -> _FakeResult:
        sql = str(statement)
        self.statements.append(sql)
        if "pg_roles" in sql:
            return _FakeResult(1 if "role" in self._markers else None)
        if "pg_settings" in sql:
            return _FakeResult(1 if "setting" in self._markers else None)
        assert "current_database" in sql
        return _FakeResult(self._name)


class _FakeEngine:
    def __init__(self, name: str, markers: frozenset[str] = frozenset()) -> None:
        self._name = name
        self.disposed = False
        self.connection = _FakeConnection(name, markers)

    @contextmanager
    def connect(self):  # noqa: ANN202
        yield self.connection

    def dispose(self) -> None:
        self.disposed = True


def test_guard_checks_the_connected_database_name(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = _FakeEngine("agentic_librarian")
    monkeypatch.setattr(guard, "create_engine", lambda url, **kwargs: engine)
    with pytest.raises(NotAnEvalDatabaseError, match="agentic_librarian"):
        assert_eval_database(f"postgresql://u:{_PASSWORD}@localhost:5432/eval_x")
    assert engine.disposed


def test_guard_passes_when_connected_name_is_eval(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = _FakeEngine("eval_x")
    monkeypatch.setattr(guard, "create_engine", lambda url, **kwargs: engine)
    assert_eval_database(f"postgresql://u:{_PASSWORD}@localhost:5432/eval_x")
    assert engine.disposed
    assert any("pg_roles" in sql for sql in engine.connection.statements)
    assert any("pg_settings" in sql for sql in engine.connection.statements)


@pytest.mark.parametrize("marker", ["role", "setting"])
def test_guard_refuses_a_cloud_sql_server_behind_a_local_url(marker: str, monkeypatch: pytest.MonkeyPatch) -> None:
    # The Cloud SQL proxy listens on 127.0.0.1, so a prod URL looks local; the server gives it away.
    engine = _FakeEngine("eval_x", frozenset({marker}))
    monkeypatch.setattr(guard, "create_engine", lambda url, **kwargs: engine)
    with pytest.raises(NotAnEvalDatabaseError, match="Cloud SQL") as excinfo:
        assert_eval_database(f"postgresql://u:{_PASSWORD}@127.0.0.1:5433/eval_x")
    assert _PASSWORD not in str(excinfo.value)
    assert "127.0.0.1" not in str(excinfo.value)
    assert engine.disposed


@pytest.mark.parametrize("marker", ["role", "setting"])
def test_assert_not_cloud_sql_on_an_open_connection(marker: str) -> None:
    with pytest.raises(NotAnEvalDatabaseError, match="Cloud SQL"):
        guard.assert_not_cloud_sql(_FakeConnection("postgres", frozenset({marker})))
    guard.assert_not_cloud_sql(_FakeConnection("postgres"))
