"""Errors a catalog source's light requests raise (GH #201). Kept apart so the ISBN cross-check
can tell them apart without importing the scouts module that imports it."""


class SourceUnavailableError(Exception):
    """A source did not answer: a timeout, a refused connection, a 429 or 5xx, a body that is
    not JSON. Not the same as "no record": the ISBN cross-check treats an unavailable source as
    having said nothing, and asks the next one."""


class SourceSkippedError(SourceUnavailableError):
    """The request was never sent: the source's own pacing had no turn soon enough, it is
    paused after a failure, or whoever waits for the answer has no time left (GH #347). The
    cross-check asks no further source about that ISBN, so a busy Open Library does not move
    every lookup onto the Google Books daily quota."""


class RequiredSourceUnavailableError(Exception):
    """A source the caller named as one it cannot do without did not answer
    (`ScoutManager.collect(must_answer=...)`, GH #304).

    Deliberately NOT a `SourceUnavailableError`: a handler of that one reads an unavailable
    source as having said nothing, and that reading is what this error exists to prevent.

    Attributes:
        source_name: The source that did not answer. The cause is the scout's own
            `SourceUnavailableError` (`__cause__`).
    """

    def __init__(self, source_name: str):
        super().__init__(f"{source_name} did not answer")
        self.source_name = source_name
