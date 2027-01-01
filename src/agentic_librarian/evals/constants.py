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

# Settings the chat path reads at run time that no configuration field names. Here, not in
# suite.py, because config.py checks a configuration's settings against it and suite.py
# imports config. suite.AMBIENT_SETTINGS is the name the rest of the package uses.
AMBIENT_SETTINGS: tuple[str, ...] = (
    "WEB_FALLBACK_MODE",
    "PITCH_COOLDOWN_DAYS",
    "CHAT_HISTORY_SEED_LIMIT",
    "STYLE_SCOUT_MODE",
    "GROUNDED_TRANSPORT",
    "ADK_MAX_LLM_CALLS",
    "CHAT_CRITIC_VERDICT",
    "CHAT_EXPLORER_LIST",
    "CHAT_INTERACTIONS_API",
    "CHAT_READER_PROFILE",
    "CHAT_GENRE_SEARCH",
    "CHAT_SERIES_ORDER",
    "CHAT_IDEAS",
    "ANALYST_IDEAS_MODEL",
    "CHAT_CYCLE_CRITIC",
    "CRITIC_IDEAS_MODEL",
    # The web request for each idea's own model (core/ideas_models.WEB_SETTING, GH #193).
    "EXPLORER_IDEAS_MODEL",
    # The thinking levels of the Critic's step and of the web request (core/ideas_models, ADR-153).
    "CRITIC_IDEAS_THINKING",
    "EXPLORER_IDEAS_THINKING",
    "CHAT_FINDING_SCOUTS",
    # The eval-only Claude route (GH #190, ADR-139): every agent on Claude, read by evals.runner alone.
    "CHAT_PROVIDER",
    "CLAUDE_EXPLORER_MODEL",
    "CLAUDE_THINKING",
    "CLAUDE_MAX_OUTPUT_TOKENS",
    "CLAUDE_PROMPT_CACHE",
    "CLAUDE_DEFAULT_MODEL",
)
