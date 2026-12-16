"""Exceptions shared across the eval package, in a module light enough for any of them to import.

Every class here is defined in ``agentic_librarian.evals``, so ``cli_db.describe_error``
prints its message: each is raised only with messages written to carry no reader data.
"""

from __future__ import annotations


class EvalInputError(ValueError):
    """The eval package refuses an input: a name, a file, a setting or a record.

    Raised in place of a plain ``ValueError`` throughout the package, always with a message
    written to carry no reader data, so ``cli_db.describe_error`` prints it in full by its
    class alone.
    """


class CasesStillRunningError(RuntimeError):
    """A repeat stopped while cases were still mid-turn and they did not finish in time.

    While this propagates nothing the cases depend on is restored: the app's database
    managers still point at the run database, the enrichment stand-in and the run's settings
    stay installed, the run database is not dropped, and the terminal stays redirected to the
    run log. The process waits for those cases before it exits; the operator drops the run
    database afterwards with ``librarian-eval db drop``.
    """
