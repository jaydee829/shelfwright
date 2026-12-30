from uuid import uuid4

from agentic_librarian.enrichment import two_phase


def test_run_scouts_forwards_fallback_flag(monkeypatch):
    mgr = type("M", (), {"enrich": lambda self, **k: {"genres": ["x"], "moods": []}})()

    row = two_phase._run_scouts(mgr, title="T", author="A", fmt="ebook", write_fallback_tropes=False)
    assert row["write_fallback_tropes"] is False


def test_enrich_fast_opts_out_of_fallback_tropes(monkeypatch):
    seen = {}

    def fake_run_scouts(manager, *, title, author, fmt, write_fallback_tropes=True):
        seen["wft"] = write_fallback_tropes
        return {"write_fallback_tropes": write_fallback_tropes}

    def fake_persist_row(session, row):
        return type("W", (), {"id": uuid4()})()

    class _Sess:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def flush(self):
            pass

        def get_bind(self):
            # GH #95: enrich_fast's advisory-lock guard checks dialect.name == "postgresql"
            # before locking; this fake isn't postgres, so it takes the no-lock path.
            return type("Bind", (), {"dialect": type("Dialect", (), {"name": "sqlite"})()})()

        def execute(self, *a, **k):
            pass

    monkeypatch.setattr(two_phase, "find_existing_work", lambda session, title, author: None)
    monkeypatch.setattr(two_phase, "_run_scouts", fake_run_scouts)
    monkeypatch.setattr(two_phase, "_persist_row", fake_persist_row)
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: None)
    two_phase.set_db_manager(type("M", (), {"get_session": lambda s: _Sess()})())

    two_phase.enrich_fast("Some Title", "Some Author", "ebook")
    assert seen["wft"] is False


def test_enrich_fast_decodes_an_escape_a_model_wrote_twice(monkeypatch):
    """Eval 2026-12-28: the look-up asked for the author as typed escape sequences ("P. Dj", a
    backslash, "u00e8l", ...). Every side effect of the fast pass sees the decoded title and
    author: the catalog lookup, the scouts, the creation locks and the re-check under them, and the
    row that is stored."""
    typed_title = "Caf~u00e9 Stories".replace("~", chr(92))
    typed_author = "P. Dj~u00e8l~u00e9 Clark".replace("~", chr(92))
    title, author = "Café Stories", "P. Djèlé Clark"
    seen: dict = {"lookups": [], "locks": [], "scouts": None, "stored": None}
    work_id = uuid4()

    def fake_find(session, asked_title, asked_author):
        seen["lookups"].append((asked_title, asked_author))
        return None

    class _Manager:
        def enrich(self, *, title, author, format, **kwargs):
            seen["scouts"] = (title, author)
            return {"genres": ["fantasy"], "moods": []}

    def fake_persist_row(session, row):
        seen["stored"] = (row["Title"], row["Author_1"])
        return type("W", (), {"id": work_id, "metadata_source": None})()

    class _Sess:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get_bind(self):
            return type("Bind", (), {"dialect": type("Dialect", (), {"name": "postgresql"})()})()

        def execute(self, statement, params=None):
            seen["locks"].append(params["k"])

        def flush(self):
            pass

    monkeypatch.setattr(two_phase, "find_existing_work", fake_find)
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: _Manager())
    monkeypatch.setattr(two_phase, "_warm_embeddings", lambda row: None)
    monkeypatch.setattr(two_phase, "_plan_series", lambda row: None)
    monkeypatch.setattr(two_phase, "_persist_row", fake_persist_row)
    monkeypatch.setattr(two_phase.web_fallback, "mark", lambda *a, **k: None)
    two_phase.set_db_manager(type("M", (), {"get_session": lambda s: _Sess()})())

    assert two_phase.enrich_fast(typed_title, typed_author, "ebook") == (work_id, True)

    assert seen == {
        "lookups": [(title, author), (title, author)],  # the first lookup and the re-check under the locks
        "locks": two_phase._creation_lock_keys(title, author),
        "scouts": (title, author),
        "stored": (title, author),
    }
