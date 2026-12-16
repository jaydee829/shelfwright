"""Values several eval modules share, in one module that imports nothing from the app.

Kept free of the database models, MLflow and ADK so that any eval module (the pure scorers,
the case loader, the command line) can import it without loading the app's stack.
"""

from __future__ import annotations

from pathlib import Path

# The two consenting real readers. Their titles, authors and case ids stay out of anything
# written down; their prod emails come from the environment (readers.READER_EMAIL_ENV).
REAL_READERS: tuple[str, ...] = ("reader_a", "reader_b")

REPO_ROOT = Path(__file__).resolve().parents[3]
EVALS_DIR = REPO_ROOT / "evals"
DEFAULT_PRICES = EVALS_DIR / "prices.toml"
DEFAULT_PERSONAS = EVALS_DIR / "personas"
DEFAULT_CASES = EVALS_DIR / "cases"

# libpq session option: every transaction on the connection is read-only at the server.
READ_ONLY_SESSION = "-c default_transaction_read_only=on"
