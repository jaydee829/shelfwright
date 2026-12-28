"""``snapshot.clone_database`` executed for real: a throwaway template is cloned and checked.

Builds ``eval_test_tmpl_<random>`` with one table and one row, clones it to
``eval_test_clone_<random>``, reads the row back from the clone, and drops both. The names
are not ``eval_base_*``, so a leftover could never be picked as the newest template.
"""

from __future__ import annotations

import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from agentic_librarian.evals import snapshot

pytestmark = pytest.mark.db_integration


def _server_url(db_name: str) -> str:
    user = os.getenv("POSTGRES_USER", "librarian")
    password = os.getenv("POSTGRES_PASSWORD", "librarian_secret_password")
    host = os.getenv("POSTGRES_HOST", "localhost")
    port = os.getenv("POSTGRES_PORT", "5432")
    return f"postgresql://{user}:{password}@{host}:{port}/{db_name}"


def test_clone_database_copies_the_template_on_a_real_server() -> None:
    suffix = uuid4().hex[:8]
    template, clone = f"eval_test_tmpl_{suffix}", f"eval_test_clone_{suffix}"
    admin_url = _server_url("postgres")
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT", poolclass=NullPool, hide_parameters=True)
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{template}"'))
        source = create_engine(_server_url(template), poolclass=NullPool, hide_parameters=True)
        with source.begin() as conn:
            conn.execute(text("CREATE TABLE shelf (id int PRIMARY KEY, title text)"))
            conn.execute(text("INSERT INTO shelf VALUES (1, 'A Synthetic Book')"))
        # CREATE DATABASE ... TEMPLATE needs the template to have no open connection.
        source.dispose()

        url = snapshot.clone_database(admin_url, template, clone)

        assert url.endswith(f"/{clone}")
        copy = create_engine(url, poolclass=NullPool, hide_parameters=True)
        try:
            with copy.connect() as conn:
                assert conn.execute(text("SELECT id, title FROM shelf")).all() == [(1, "A Synthetic Book")]
                assert conn.execute(text("SELECT current_database()")).scalar_one() == clone
        finally:
            copy.dispose()
        with pytest.raises(snapshot.DatabaseExistsError):
            snapshot.clone_database(admin_url, template, clone)
    finally:
        with admin.connect() as conn:
            for name in (clone, template):
                conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()
