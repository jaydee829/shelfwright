"""A reply without the web links a model writes from memory (`chat/reply_text.py`)."""

from __future__ import annotations

import time
from uuid import uuid4

import pytest

from agentic_librarian.chat import transcript
from agentic_librarian.chat.reply_text import without_links
from agentic_librarian.core.user_context import as_user
from test.unit.test_chat_turn import _USER, _Conv, _run, store  # noqa: F401 - `store` is a fixture

_OUR_ID = "34f37bf7-fa89-4efb-9bdb-d3d3af5e02e2"


@pytest.mark.parametrize(
    ("reply", "shown"),
    [
        (f"1. **[New]** [Shorefall](https://openlibrary.org/works/OL{_OUR_ID}) by R. J. Bennett", "1. **[New]** Shorefall by R. J. Bennett"),
        ("* **[Shorefall](https://app.thestorygraph.com/books/1)** is next", "* **Shorefall** is next"),
        ("[Fourth Wing (The Empyrean, #1)](https://example.org/a)", "Fourth Wing (The Empyrean, #1)"),
        # an address with brackets of its own, as Wikipedia has them
        ("see [Origin](https://en.wikipedia.org/wiki/Origin_(Brown_novel)), then", "see Origin, then"),
        ("[*Circe*](http://a.org) and [Emma](https://b.org 'Emma')", "*Circe* and Emma"),
        ("[[New] Circe](https://a.org)", "[New] Circe"),
        ("**[New]** *Circe* (a retelling)", "**[New]** *Circe* (a retelling)"),
        ("[Re-read: last read 2022] (worth it)", "[Re-read: last read 2022] (worth it)"),
        ("the address is https://shelfwright.app", "the address is https://shelfwright.app"),
        ("[a note](see below)", "[a note](see below)"),
        ("", ""),
    ],
)  # fmt: skip
def test_a_link_leaves_its_words_and_nothing_else_changes(reply: str, shown: str) -> None:
    assert without_links(reply) == shown


@pytest.mark.parametrize(
    ("reply", "shown"),
    [
        # three replies of the first look at the search by ideas (#347)
        (
            "Hollow Tide ([analysis still running](javascript:void(0)); we go by its description)",
            "Hollow Tide (analysis still running; we go by its description)",
        ),
        ("[write to us](mailto:help@example.org)", "write to us"),
        ("[see above](#ideas) and [her list](/library/list)", "see above and her list"),
        ("[Emma]() is next", "Emma is next"),
        ("an empty [](https://a.org) link", "an empty  link"),
        ("![the cover of Emma](https://covers.example.org/emma.jpg)", "the cover of Emma"),
        ("![](cover.jpg)Emma", "Emma"),
        ("[Emma](emma.html 'Emma')", "Emma"),
        # a link around an image, as a shop's badge is written, and a link inside a link's words
        ("[![cover of Emma](https://c/e.jpg)](https://shop/emma)", "cover of Emma"),
        ("[[a](b)](c)", "a"),
    ],
)  # fmt: skip
def test_any_link_leaves_its_words_whatever_it_points_at(reply: str, shown: str) -> None:
    """The chat draws every link as its raw text, so one that leads nowhere is as wrong as a web link."""
    assert without_links(reply) == shown


def _every_reply() -> list[str]:
    marks = [
        test_a_link_leaves_its_words_and_nothing_else_changes,
        test_any_link_leaves_its_words_whatever_it_points_at,
    ]
    return [reply for test in marks for reply, _shown in test.pytestmark[0].args[1]]


@pytest.mark.parametrize("reply", _every_reply())
def test_a_cleaned_reply_is_cleaned_once_and_for_all(reply: str) -> None:
    """The live reply (`chat/turn.py`) is stored cleaned and cleaned again when the chat is opened (`chat/transcript.py`):
    both must show the same text."""
    assert without_links(without_links(reply)) == without_links(reply)


@pytest.mark.parametrize(
    "text",
    [
        "[" * 20000,
        "[a](https://" * 5000,
        "[a](https://b.org/" + "(" * 20000,
        "[[a]" * 8000,
        "![" * 20000,
        "[a](" * 10000,
        "[a](" + "x" * 50000,
        "[a](javascript:void" + "(0" * 20000,
        "[]" * 20000 + "(",
        "[" * 5000 + "a" + "](b)" * 5000,  # nested deeper than the passes go
        "[[a](b)](c)" * 4000,
    ],
)
def test_a_long_odd_reply_is_cheap_to_read(text: str) -> None:
    started = time.perf_counter()
    without_links(text)
    assert time.perf_counter() - started < 1


def test_the_reader_and_the_store_get_the_reply_without_links(store, monkeypatch) -> None:  # noqa: F811
    async def _asend(self, message: str) -> str:
        return f"Try [Emma](https://openlibrary.org/works/OL{_OUR_ID})."

    monkeypatch.setattr(_Conv, "asend", _asend)
    result = _run(store)
    assert result.reply == "Try Emma."
    assert "https://" not in str(store["messages"]) and "Try Emma." in str(store["messages"])


def test_an_earlier_reply_is_shown_without_them_and_the_readers_words_are_left_alone() -> None:
    link = "[Emma](https://a.org)"
    context = transcript.TurnContext(
        conversation_id=uuid4(),
        history=[{"role": "user", "content": f"what of {link}?"}, {"role": "assistant", "content": f"{link} it is"}],
    )
    with as_user(_USER):
        shown = transcript.messages_with_recommendations(context)
    assert [message["content"] for message in shown] == [f"what of {link}?", "Emma it is"]
