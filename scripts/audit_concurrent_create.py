"""Operator CLI: read-only audit of what the GH #137 concurrent-create races left behind.

  python scripts/audit_concurrent_create.py

Prints duplicate (category, name) style rows with their link counts, and the import rows
whose recorded error is the trope-creation race. Runs in a READ ONLY transaction and has no
apply mode — see agentic_librarian/etl/concurrent_create_audit.py for what is and is not
detectable, and why a style merge needs its own plan -> report -> apply tool.
"""

from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl.concurrent_create_audit import collect, format_report


def main() -> None:
    with DatabaseManager().engine.connect() as connection:
        print(format_report(collect(connection)))


if __name__ == "__main__":
    main()
