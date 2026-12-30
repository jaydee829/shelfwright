from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from agentic_librarian.api import auth
from agentic_librarian.api import main as api_main
from agentic_librarian.chat import transcript
from agentic_librarian.chat.thread_note import NOTE_FOOTER, build_note, compose_agent_message, date_line
from agentic_librarian.core import budgets
from agentic_librarian.core import usage as usage_mod
from agentic_librarian.core.turn_context import get_today
from agentic_librarian.core.user_context import DEFAULT_USER_EMAIL, DEFAULT_USER_ID
from agentic_librarian.db.models import Conversation, Message, User
from agentic_librarian.db.session import DatabaseManager

pytestmark = pytest.mark.db_integration


def _dated(message: str) -> str:
    """What the agent is sent when the note lists no book: today's date, then the message."""
    return compose_agent_message(build_note([], get_today()), message)


@pytest.fixture
def client(db_url, monkeypatch):
    manager = DatabaseManager(db_url)
    monkeypatch.setattr(api_main, "db_manager", manager)
    monkeypatch.setattr(transcript, "db_manager", manager)  # chat endpoints use the store's manager
    monkeypatch.setattr(usage_mod, "db_manager", manager)  # usage recorder writes to the test DB
    monkeypatch.setattr(budgets, "db_manager", manager)  # chat quota check reads the store's manager
    # Endpoints wrap store calls in as_user(user.id), so a plain user object suffices.
    monkeypatch.setitem(
        api_main.app.dependency_overrides,
        auth.get_current_user,
        lambda: auth.AuthenticatedUser(id=DEFAULT_USER_ID, email=DEFAULT_USER_EMAIL),
    )

    class _FakeConv:
        async def asend(self, message):
            # Answers the reader's words, as the Librarian does: every message has the app note in front.
            note, _, typed = message.partition(f"{NOTE_FOOTER}\n\n")
            assert date_line(get_today()) in note
            return f"echo:{typed}"

        def close(self): ...

    async def _fake_open(request):
        return _FakeConv()

    monkeypatch.setattr(api_main, "_open_conversation", _fake_open)
    yield TestClient(api_main.app)


def test_current_conversation_then_chat_then_resume(client):
    current = client.get("/api/conversations/current").json()
    assert current["messages"] == []
    assert current["resumable"] is None
    cid = current["id"]

    with client.stream("POST", "/api/chat", json={"message": "hi"}) as r:
        body = "".join(r.iter_text())
    assert "echo:hi" in body
    assert body.rstrip().endswith("event: done\ndata: {}")

    resumed = client.get("/api/conversations/current").json()
    assert resumed["id"] == cid
    assert resumed["resumable"] is None
    assert resumed["messages"] == [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "echo:hi"},
    ]


def test_new_conversation_starts_empty(client):
    current = client.get("/api/conversations/current").json()
    fresh = client.post("/api/conversations").json()
    assert fresh["messages"] == []
    assert fresh["id"] != current["id"]  # New chat is a distinct conversation


def test_usage_rows_reference_the_conversation(client, db_url, monkeypatch):
    from uuid import UUID

    from agentic_librarian.core import usage
    from agentic_librarian.db.models import Usage
    from agentic_librarian.db.session import DatabaseManager

    current = client.get("/api/conversations/current").json()
    cid = UUID(current["id"])

    class _UsingConv:
        async def asend(self, message):
            # mirrors agents/metering.UsageMeteringPlugin: meter against the conversation id
            usage.record_llm_call(vendor="gemini", model="test", input_tokens=1, output_tokens=1, conversation_id=cid)
            return "ok"

        def close(self): ...

    async def _using_open(request):
        return _UsingConv()

    monkeypatch.setattr(api_main, "_open_conversation", _using_open)

    with client.stream("POST", "/api/chat", json={"message": "go"}) as r:
        "".join(r.iter_text())

    with DatabaseManager(db_url).get_session() as s:
        row = s.query(Usage).filter(Usage.conversation_id == cid).first()
        assert row is not None  # FK held: the conversation existed when usage was written


def test_conversations_current_payload_is_capped(client, monkeypatch):
    # #113: the endpoint returns the same capped window the mesh seeds — one choke point.
    monkeypatch.setenv("CHAT_HISTORY_SEED_LIMIT", "3")
    ctx = transcript.get_or_create_active_conversation()
    for i in range(1, 6):
        transcript.append_message(ctx.conversation_id, "user", f"m{i}")
    resp = client.get("/api/conversations/current")
    assert resp.status_code == 200
    messages = resp.json()["messages"]
    assert len(messages) == 3
    assert [m["content"] for m in messages] == ["m3", "m4", "m5"]


def test_chat_message_over_length_returns_422(client, monkeypatch):
    # #100: cheap-string cap check — no need for a real 4000-char default here.
    monkeypatch.setenv("CHAT_MESSAGE_MAX_CHARS", "50")
    resp = client.post("/api/chat", json={"message": "x" * 51})
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "message_too_long"


@pytest.mark.parametrize(
    "seeded_today,expect_quota_blocked",
    [
        pytest.param(2, True, id="at_daily_limit_blocked"),
        pytest.param(1, False, id="under_daily_limit_allowed"),
    ],
)
def test_chat_quota_enforced_at_daily_limit(client, db_url, monkeypatch, seeded_today, expect_quota_blocked):
    # #100 / #147 lesson: seed with an explicit, real "today" created_at rather than
    # relying on the row default (avoids the same-timestamp/tie-break flake).
    monkeypatch.setenv("CHAT_TURNS_PER_DAY_FREE", "2")
    today = datetime.now(UTC)
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        convo = Conversation(user_id=DEFAULT_USER_ID)
        session.add(convo)
        session.flush()
        for i in range(seeded_today):
            session.add(Message(conversation_id=convo.id, role="user", content=f"seed-{i}", created_at=today))

    resp = client.post("/api/chat", json={"message": "one more, please"})
    if expect_quota_blocked:
        assert resp.status_code == 429
        assert resp.json()["detail"]["code"] == "chat_quota"
    else:
        assert resp.status_code != 429


# --- GH #163: book rows under a reply, and the app note ------------------------------------

import asyncio  # noqa: E402
import json  # noqa: E402
from uuid import UUID, uuid4  # noqa: E402

from sqlalchemy import select  # noqa: E402

from agentic_librarian.db.models import Suggestions, ToRead, Work  # noqa: E402
from agentic_librarian.mcp import server as mcp_server  # noqa: E402
from agentic_librarian.toread import service as toread  # noqa: E402
from test.integration.toread_helpers import make_user, make_work  # noqa: E402


@pytest.fixture
def pitching(client, db_url, monkeypatch):
    """A chat whose Librarian can pitch. `script` is a list of per-turn steps; each step is
    a list of work ids to present (through the real tool, off-thread, as ADK runs it), or
    an Exception to raise AFTER presenting. `received` records what the agent was sent."""
    manager = DatabaseManager(db_url)
    monkeypatch.setattr(mcp_server, "db_manager", manager)
    state = {"script": [], "received": [], "tool_results": []}

    class _PitchingConv:
        async def asend(self, message):
            state["received"].append(message)
            step = state["script"].pop(0) if state["script"] else []
            fail = None
            if step and isinstance(step[-1], Exception):
                fail = step[-1]
                step = step[:-1]
            if step:
                picks = [p if isinstance(p, dict) else _pick(manager, p) for p in step]
                state["tool_results"].append(await asyncio.to_thread(mcp_server.present_recommendations, picks))
            if fail is not None:
                raise fail
            return "Here are some books."

        def close(self): ...

    async def _open(request):
        return _PitchingConv()

    monkeypatch.setattr(api_main, "_open_conversation", _open)
    state["manager"] = manager
    state["client"] = client
    state["monkeypatch"] = monkeypatch
    return state


def _pick(manager, work_id, justification="Fits you.") -> dict:
    """A pick as the Librarian must send it: the work id AND that work's title (ADR-073)."""
    with manager.get_session() as s:
        title = s.get(Work, work_id).title
    return {"work_id": str(work_id), "title": title, "justification": justification}


def _works(manager, *titles):
    with manager.get_session() as s:
        return [make_work(s, title, f"{title} Author") for title in titles]


def _send(client, message="recommend something") -> list[tuple[str, dict]]:
    with client.stream("POST", "/api/chat", json={"message": message}) as r:
        assert r.status_code == 200
        body = "".join(r.iter_text())
    events = []
    for frame in body.strip().split("\n\n"):
        name, data = frame.split("\n", 1)
        events.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    # GH #264: every stream opens by naming the conversation that took the message; the
    # tests below that are about the turn's own events read what follows it.
    assert events[0][0] == "conversation"
    return events[1:]


def _messages(manager) -> list[dict]:
    with manager.get_session() as s:
        rows = s.query(Message).order_by(Message.created_at, Message.role.desc()).all()
        return [{"role": m.role, "content": m.content, "turn_id": m.turn_id} for m in rows]


def test_turn_pitches_become_rows_live_and_on_reload(pitching):
    """The whole thread: the turn id made in the endpoint reaches the tool through the SSE
    driver's context, lands on the pitch rows and on the stored assistant message, and the
    same query serves the live event and the reload."""
    client, manager = pitching["client"], pitching["manager"]
    first, second = _works(manager, "First Pick", "Second Pick")
    pitching["script"] = [[second, first]]  # presented in this order

    events = _send(client)

    assert [name for name, _ in events] == ["text", "recommendations", "done"]
    items = events[1][1]["items"]
    assert [(i["title"], i["authors"], i["state"], i["entry_id"]) for i in items] == [
        ("Second Pick", ["Second Pick Author"], "none", None),
        ("First Pick", ["First Pick Author"], "none", None),
    ]
    assert [i["work_id"] for i in items] == [str(second), str(first)]

    user_row, assistant_row = _messages(manager)
    assert (user_row["role"], user_row["turn_id"]) == ("user", None)
    assert assistant_row["role"] == "assistant" and isinstance(assistant_row["turn_id"], UUID)
    with manager.get_session() as s:
        pitches = s.query(Suggestions).order_by(Suggestions.turn_position).all()
        assert [(p.work_id, p.turn_position) for p in pitches] == [(second, 0), (first, 1)]
        assert {p.turn_id for p in pitches} == {assistant_row["turn_id"]}
        assert {p.conversation_id for p in pitches} == {UUID(client.get("/api/conversations/current").json()["id"])}
        assert {i["pitch_id"] for i in items} == {str(p.id) for p in pitches}
        assert s.query(ToRead).count() == 0  # presenting files nothing

    reloaded = client.get("/api/conversations/current").json()["messages"]
    assert reloaded == [
        {"role": "user", "content": "recommend something"},
        {"role": "assistant", "content": "Here are some books.", "recommendations": items},
    ]


def test_current_conversation_returns_live_recommendations(pitching):
    client, manager = pitching["client"], pitching["manager"]
    (work_id,) = _works(manager, "Kept")
    pitching["script"] = [[work_id]]
    (item,) = _send(client)[1][1]["items"]

    with manager.get_session() as s:
        entry, _ = toread.save(s, user_id=DEFAULT_USER_ID, work_id=work_id, source="chat")
        entry_id = str(entry.id)

    (_, assistant) = client.get("/api/conversations/current").json()["messages"]
    assert assistant["recommendations"] == [{**item, "state": "saved", "entry_id": entry_id}]


def test_a_turn_with_no_pitches_has_no_event_and_no_key(pitching):
    client = pitching["client"]
    events = _send(client, "just chatting")
    assert [name for name, _ in events] == ["text", "done"]
    messages = client.get("/api/conversations/current").json()["messages"]
    assert all("recommendations" not in m for m in messages)
    assert messages[1] == {"role": "assistant", "content": "Here are some books."}


def test_message_without_turn_id_has_no_recommendations_key(pitching):
    """A reply stored before #163 has no turn id; a pitch with no turn id must not attach
    itself to it (NULL never matches NULL)."""
    client, manager = pitching["client"], pitching["manager"]
    (work_id,) = _works(manager, "Old Pitch")
    cid = UUID(client.get("/api/conversations/current").json()["id"])
    with manager.get_session() as s:
        s.add(Message(conversation_id=cid, role="user", content="old question"))
        s.add(Message(conversation_id=cid, role="assistant", content="old answer", turn_id=None))
        s.add(Suggestions(user_id=DEFAULT_USER_ID, work_id=work_id, status="Suggested", turn_id=None))

    messages = client.get("/api/conversations/current").json()["messages"]
    assert sorted(messages, key=lambda m: m["role"]) == [
        {"role": "assistant", "content": "old answer"},
        {"role": "user", "content": "old question"},
    ]


def test_a_failed_turns_pitches_give_no_rows_and_no_note_lines(pitching):
    """Review Focus 4. The Librarian presented, then the turn failed: nothing is stored,
    so the pitches belong to no reply. They show no rows, are not in the next note, and
    (the accepted residual) still cool down."""
    client, manager = pitching["client"], pitching["manager"]
    (work_id,) = _works(manager, "Orphaned")
    pitching["script"] = [[work_id, RuntimeError("model fell over")], []]

    failed = _send(client)
    assert [name for name, _ in failed] == ["error"]
    assert _messages(manager) == []
    with manager.get_session() as s:
        assert s.query(Suggestions).count() == 1  # the pitch was written before the failure

    assert client.get("/api/conversations/current").json()["messages"] == []
    events = _send(client, "try again")
    assert [name for name, _ in events] == ["text", "done"]
    assert pitching["received"][-1] == _dated("try again")  # the orphan is not in the note
    assert mcp_server.get_excluded_work_ids() == {str(work_id)}


def test_note_reaches_agent_but_is_not_stored(pitching):
    """Review Focus 5: nothing costs a turn. The agent is handed the note; the stored user
    message is exactly what was typed; the note is in no row and no response; the turn
    count rises by one per message sent."""
    client, manager = pitching["client"], pitching["manager"]
    first, second = _works(manager, "First Pick", "Second Pick")
    pitching["script"] = [[first, second], []]
    _send(client, "recommend something")
    assert pitching["received"] == [_dated("recommend something")]  # a new conversation: no books

    with manager.get_session() as s:
        toread.save(s, user_id=DEFAULT_USER_ID, work_id=second, source="chat")
        before = budgets.chat_turns_today(s, DEFAULT_USER_ID)
        rows_before = s.query(Message).count()

    typed = "  save the second one\n(please)  "
    events = _send(client, typed)

    sent = pitching["received"][-1]
    assert sent == (
        "[APP NOTE - written by the app, not by the reader. Never quote or mention it.]\n"
        f"{date_line(get_today())}\n"
        "The titles are the catalog titles of the books that were presented. When the reader names a book,"
        " match it by title, not by position; a book that is not listed here has no work_id here.\n"
        "Books you pitched in this conversation and what the reader did, newest first:\n"
        f'- "First Pick" by First Pick Author | work_id={first} | no response yet\n'
        f'- "Second Pick" by Second Pick Author | work_id={second} | saved to To Read,'
        " changed since your last reply\n"
        "[END APP NOTE]\n\n" + typed
    )
    assert [name for name, _ in events] == ["text", "done"]
    assert "APP NOTE" not in json.dumps(events)

    stored = _messages(manager)
    assert len(stored) == rows_before + 2 == 4
    assert [m["content"] for m in stored if m["role"] == "user"] == ["recommend something", typed]
    assert all("APP NOTE" not in m["content"] for m in stored)
    assert "APP NOTE" not in client.get("/api/conversations/current").text
    with manager.get_session() as s:
        assert budgets.chat_turns_today(s, DEFAULT_USER_ID) == before + 1


def test_the_note_marks_only_what_changed_since_the_last_reply(pitching):
    client, manager = pitching["client"], pitching["manager"]
    (work_id,) = _works(manager, "Tapped Once")
    pitching["script"] = [[work_id], [], []]
    (item,) = _send(client)[1][1]["items"]
    with manager.get_session() as s:
        from agentic_librarian.pitches import service as pitches

        pitches.dismiss(s, user_id=DEFAULT_USER_ID, pitch_id=UUID(item["pitch_id"]))

    _send(client, "second message")
    assert "| marked Not for me, changed since your last reply\n" in pitching["received"][-1]

    _send(client, "third message")
    assert "| marked Not for me\n" in pitching["received"][-1]  # still listed, no longer news


def test_new_conversation_note_is_the_date_alone(pitching):
    client, manager = pitching["client"], pitching["manager"]
    (work_id,) = _works(manager, "Earlier Thread")
    pitching["script"] = [[work_id], []]
    _send(client)

    client.post("/api/conversations")
    _send(client, "fresh start")

    assert pitching["received"][-1] == _dated("fresh start")


def test_the_note_never_carries_another_readers_pitches(pitching, monkeypatch):
    client, manager = pitching["client"], pitching["manager"]
    (work_id,) = _works(manager, "Mine")
    pitching["script"] = [[work_id], []]
    _send(client)
    with manager.get_session() as s:
        other = make_user(s)
        other_email = "other-reader@example.test"
    monkeypatch.setitem(
        api_main.app.dependency_overrides,
        auth.get_current_user,
        lambda: auth.AuthenticatedUser(id=other, email=other_email),
    )

    _send(client, "hello from someone else")

    assert pitching["received"][-1] == _dated("hello from someone else")
    assert client.get("/api/conversations/current").json()["messages"] == [
        {"role": "user", "content": "hello from someone else"},
        {"role": "assistant", "content": "Here are some books."},
    ]


def test_note_failure_does_not_block_the_turn(pitching, monkeypatch):
    client = pitching["client"]

    def _boom(conversation_id, today):
        raise RuntimeError("note query failed")

    monkeypatch.setattr(transcript, "thread_note", _boom)

    events = _send(client, "still works")

    assert [name for name, _ in events] == ["text", "done"]
    assert pitching["received"] == [compose_agent_message(build_note(None, get_today()), "still works")]


def test_a_refused_pick_in_a_later_turn_adds_no_row(pitching):
    """Review Focus 1 through the real endpoint: the same book presented in the NEXT turn
    without reader_asked is refused, and its row stays under the first reply."""
    client, manager = pitching["client"], pitching["manager"]
    (work_id,) = _works(manager, "Once Only")
    pitching["script"] = [[work_id], [work_id], [{**_pick(manager, work_id), "reader_asked": True}]]

    (item,) = _send(client)[1][1]["items"]
    second = _send(client, "more please")
    assert [name for name, _ in second] == ["text", "done"]
    assert pitching["tool_results"][-1]["refused"][0]["reason"] == "cooldown"

    third = _send(client, "tell me about Once Only again")
    assert [name for name, _ in third] == ["text", "recommendations", "done"]
    assert third[1][1]["items"] == [item]  # the same pitch row, now under the newest reply
    messages = client.get("/api/conversations/current").json()["messages"]
    assert ["recommendations" in m for m in messages] == [False, False, False, False, False, True]


# --- GH #293: a re-pitch moves the card only when its reply is stored -------------------------
#
# The tool commits the pitch in its own transaction; the reply is stored afterwards, in
# another. A row moved by the tool belonged to no reply when the turn died in between, and the
# card the reader already had under the earlier reply was gone on reload.


_ASKED_AGAIN_WHY = "You asked about it again."


def _asked_again(manager, work_id) -> dict:
    """The re-pitch, with words of its own so a test can tell them from the first pitch's."""
    return {**_pick(manager, work_id, _ASKED_AGAIN_WHY), "reader_asked": True}


def _pitch_rows(manager) -> dict:
    """{work_id: the whole pitch row, every column} for every pitch (PR #297 review: the
    tests here say what a turn did to a pitch by naming the columns that changed)."""
    with manager.get_session() as s:
        return {row["work_id"]: dict(row) for row in s.execute(select(Suggestions.__table__)).mappings()}


def _changed(before: dict, after: dict) -> set[str]:
    return {column for column in before if before[column] != after[column]}


def _list_entries(manager) -> list[tuple]:
    with manager.get_session() as s:
        return [(e.id, e.work_id, e.state, e.source, e.suggestion_id) for e in s.query(ToRead).all()]


def test_an_interrupted_repitch_leaves_the_card_under_the_earlier_reply(pitching):
    """The reader asks about a book again; the Librarian presents it (accepted) and the turn
    dies before its reply is stored. The reload must still show that exact book under the
    first reply, beside the other card and with the saved entry untouched. The accepted
    re-pitch still restarts the cooldown, and the next turn's note still lists the book."""
    client, manager = pitching["client"], pitching["manager"]
    bystander, newcomer = _works(manager, "Bystander", "Newcomer")
    with manager.get_session() as s:
        again = make_work(s, "Asked For Again", "Asked For Again Author", tropes=[("Heist", 0.9, None)])
    pitching["script"] = [
        [{**_pick(manager, again), "because_tropes": ["Heist"]}, bystander],
        [newcomer, _asked_again(manager, again), RuntimeError("the stream was cut")],
        [],
    ]

    shown = _send(client)[1][1]["items"]
    assert [i["work_id"] for i in shown] == [str(again), str(bystander)]
    with manager.get_session() as s:
        entry, _created = toread.save(
            s, user_id=DEFAULT_USER_ID, work_id=bystander, source="chat", suggestion_id=UUID(shown[1]["pitch_id"])
        )
        entry_id = str(entry.id)
    entries_before = _list_entries(manager)
    before = _pitch_rows(manager)
    first_turn = _messages(manager)[1]["turn_id"]
    conversation_id = UUID(client.get("/api/conversations/current").json()["id"])
    assert {before[again]["turn_id"], before[bystander]["turn_id"]} == {first_turn}
    assert (before[again]["justification"], before[again]["because_tropes"]) == ("Fits you.", ["Heist"])

    failed = _send(client, "tell me about Asked For Again again")

    assert [name for name, _ in failed] == ["error"]
    accepted = pitching["tool_results"][-1]
    assert accepted["refused"] == []  # the re-pitch was accepted, not refused
    assert [p["work_id"] for p in accepted["presented"]] == [str(newcomer), str(again)]
    assert [m["role"] for m in _messages(manager)] == ["user", "assistant"]  # the failed turn stored nothing

    reloaded = client.get("/api/conversations/current").json()["messages"]
    assert reloaded == [
        {"role": "user", "content": "recommend something"},
        {
            "role": "assistant",
            "content": "Here are some books.",
            "recommendations": [shown[0], {**shown[1], "state": "saved", "entry_id": entry_id}],
        },
    ]
    after = _pitch_rows(manager)
    assert set(after) == {again, bystander, newcomer}
    # Every column of the re-pitched row. It is the same row under the same reply in the same
    # place (id, turn_id, turn_position, conversation_id, status, verdict_at, context did
    # not change). What did change is today's behaviour for an accepted pitch, kept as it
    # was: the cooldown restarts and the latest pitch's words and reasons replace the old.
    assert _changed(before[again], after[again]) == {"suggested_at", "justification", "because_tropes"}
    assert after[again]["suggested_at"] > before[again]["suggested_at"]
    assert (after[again]["justification"], after[again]["because_tropes"]) == (_ASKED_AGAIN_WHY, None)
    assert (after[again]["status"], after[again]["verdict_at"], after[again]["context"]) == ("Suggested", None, "chat")
    assert after[bystander] == before[bystander]
    # the failed turn's new book is the orphan it always was: under a turn no reply carries
    orphan = after[newcomer]
    assert orphan["turn_id"] not in (None, first_turn)
    assert (orphan["turn_position"], orphan["conversation_id"], orphan["status"]) == (0, conversation_id, "Suggested")
    assert (orphan["justification"], orphan["because_tropes"], orphan["because_title"]) == ("Fits you.", None, None)
    assert (orphan["verdict_at"], orphan["context"]) == (None, "chat")
    assert _list_entries(manager) == entries_before
    assert mcp_server.get_excluded_work_ids() == {str(again), str(bystander), str(newcomer)}

    events = _send(client, "anything else?")

    assert [name for name, _ in events] == ["text", "done"]
    note = pitching["received"][-1]
    assert f'"Asked For Again" by Asked For Again Author | work_id={again} |' in note
    assert f'"Bystander" by Bystander Author | work_id={bystander} | saved to To Read' in note
    assert "Newcomer" not in note


def test_a_repitch_whose_reply_is_stored_moves_the_card_to_that_reply(pitching):
    """The control for GH #293: a re-pitch in a turn that succeeds still moves the card to
    the newer reply, live and on reload, in the place it was presented in."""
    client, manager = pitching["client"], pitching["manager"]
    again, bystander, newcomer = _works(manager, "Asked For Again", "Bystander", "Newcomer")
    pitching["script"] = [[again, bystander], [newcomer, _asked_again(manager, again)]]

    shown = _send(client)[1][1]["items"]
    before = _pitch_rows(manager)

    second = _send(client, "tell me about Asked For Again again")

    assert [name for name, _ in second] == ["text", "recommendations", "done"]
    live = second[1][1]["items"]
    assert [i["work_id"] for i in live] == [str(newcomer), str(again)]
    assert live[1] == shown[0]  # the same pitch row, now under the newer reply
    reloaded = client.get("/api/conversations/current").json()["messages"]
    assert [m.get("recommendations") for m in reloaded] == [None, [shown[1]], None, live]
    stored = _messages(manager)
    first_turn, second_turn = stored[1]["turn_id"], stored[3]["turn_id"]
    conversation_id = UUID(client.get("/api/conversations/current").json()["id"])
    after = _pitch_rows(manager)
    # every column: the same row (id, status, context, conversation unchanged), refreshed by
    # the pitch and moved under the reply that now carries it
    assert _changed(before[again], after[again]) == {"suggested_at", "justification", "turn_id", "turn_position"}
    assert (after[again]["turn_id"], after[again]["turn_position"]) == (second_turn, 1)
    assert after[again]["conversation_id"] == conversation_id
    assert after[again]["suggested_at"] > before[again]["suggested_at"]
    assert after[again]["justification"] == _ASKED_AGAIN_WHY
    fresh = after[newcomer]
    assert (fresh["turn_id"], fresh["turn_position"], fresh["conversation_id"]) == (second_turn, 0, conversation_id)
    assert after[bystander] == before[bystander] and before[bystander]["turn_id"] == first_turn
    assert _list_entries(manager) == []


def test_two_turns_repitching_one_book_never_leave_it_without_a_reply(pitching):
    """Two turns in flight (two tabs) both re-pitch the book. Its card stays under the reply
    that shows it until one of them stores a reply, and ends under the reply stored last."""
    from agentic_librarian.core.turn_context import as_turn

    client, manager = pitching["client"], pitching["manager"]
    (work_id,) = _works(manager, "Asked Twice")
    pitching["script"] = [[work_id]]
    (item,) = _send(client)[1][1]["items"]
    conversation_id = UUID(client.get("/api/conversations/current").json()["id"])
    first_turn = _messages(manager)[1]["turn_id"]
    pick = _asked_again(manager, work_id)
    tab_one, tab_two = uuid4(), uuid4()

    def _shown_under() -> tuple:
        (row,) = _pitch_rows(manager).values()
        return row["turn_id"], row["turn_position"], row["conversation_id"]

    with as_turn(conversation_id, tab_one):
        assert mcp_server.present_recommendations([pick])["refused"] == []
        assert _shown_under() == (first_turn, 0, conversation_id)  # tab one has stored no reply yet
        with as_turn(conversation_id, tab_two):
            assert mcp_server.present_recommendations([pick])["refused"] == []
            assert _shown_under() == (first_turn, 0, conversation_id)  # nor has tab two
            transcript.append_message(conversation_id, "assistant", "tab two's reply", turn_id=tab_two)
            assert _shown_under() == (tab_two, 0, conversation_id)
        transcript.append_message(conversation_id, "assistant", "tab one's reply", turn_id=tab_one)
    assert _shown_under() == (tab_one, 0, conversation_id)

    reloaded = client.get("/api/conversations/current").json()["messages"]
    assert [m["content"] for m in reloaded][1:] == ["Here are some books.", "tab two's reply", "tab one's reply"]
    assert [m.get("recommendations") for m in reloaded] == [None, None, None, [item]]


def test_two_turns_in_flight_keep_their_own_rows(pitching):
    """Two tabs sending at once share the conversation but not the turn: each reply gets
    exactly the books presented in its own turn."""
    manager = pitching["manager"]
    first, second = _works(manager, "Tab One Book", "Tab Two Book")
    turn_one, turn_two = uuid4(), uuid4()
    ctx = transcript.get_or_create_active_conversation()
    gate = asyncio.Event()

    def _conversation(work_id, wait):
        pick = _pick(manager, work_id)

        class _Conv:
            def __init__(self, on_event): ...

            async def asend(self, message):
                if wait:
                    await gate.wait()
                await asyncio.to_thread(mcp_server.present_recommendations, [pick])
                if not wait:
                    gate.set()
                return f"reply about {work_id}"

            def close(self): ...

        return _Conv

    async def _turn(work_id, turn_id, wait):
        from agentic_librarian.chat import stream
        from agentic_librarian.chat.turn import TurnPlan

        async def _open(request):
            return _conversation(work_id, wait)(request.on_event)

        lines = []
        plan = TurnPlan(ctx=ctx, note="", turn_id=turn_id)
        async for line in stream.sse_turn(plan, "go", DEFAULT_USER_ID, open_conversation=_open):
            lines.append(line)
        return "".join(lines)

    async def _both():
        return await asyncio.gather(_turn(first, turn_one, True), _turn(second, turn_two, False))

    body_one, body_two = asyncio.run(_both())

    assert "Tab One Book" in body_one and "Tab Two Book" not in body_one
    assert "Tab Two Book" in body_two and "Tab One Book" not in body_two
    with manager.get_session() as s:
        assert {(p.work_id, p.turn_id) for p in s.query(Suggestions).all()} == {(first, turn_one), (second, turn_two)}


def test_the_note_lists_a_turns_books_in_the_order_the_rows_show_them(pitching):
    """Found by the adversarial pass, through the real endpoint. One turn presents in two
    calls (the second a few moments later, as after a refused pick). The reader sees the
    rows in presented order and says "the third one": the note the Librarian gets next turn
    must list the books in that same order."""
    client, manager = pitching["client"], pitching["manager"]
    first, second, third = _works(manager, "Alpha", "Beta", "Gamma")

    class _TwoCalls:
        async def asend(self, message):
            pitching["received"].append(message)
            if "recommend" in message:
                for batch in ([first, second], [third]):
                    picks = [_pick(manager, w) for w in batch]
                    await asyncio.to_thread(mcp_server.present_recommendations, picks)
                    await asyncio.sleep(0.05)
            return "Here are some books."

        def close(self): ...

    async def _open(request):
        return _TwoCalls()

    pitching["monkeypatch"].setattr(api_main, "_open_conversation", _open)

    rows = [i["title"] for i in _send(client, "recommend something")[1][1]["items"]]
    _send(client, "save the third one")

    note_lines = [line for line in pitching["received"][-1].splitlines() if line.startswith("- ")]
    assert rows == ["Alpha", "Beta", "Gamma"]
    assert [line.split('"')[1] for line in note_lines] == rows


def test_a_turn_that_only_saves_a_book_gives_it_a_row_and_a_reason(pitching):
    """ADR-073, through the real endpoint. The reader asks the Librarian to add a book it
    never presented; the turn's only tool call is save_to_read. The book gets a row under
    the reply in state "saved" (live and on reload), the To Read card carries the reason
    and the kept because-fields, and the next turn's note lists the book as saved."""
    from datetime import date

    from agentic_librarian.api import to_read as to_read_api
    from test.integration.toread_helpers import make_read

    client, manager = pitching["client"], pitching["manager"]
    pitching["monkeypatch"].setattr(to_read_api, "db_manager", manager)
    with manager.get_session() as s:
        work_id = make_work(s, "Cinder", "Marissa Meyer", tropes=[("Fairy Tale Retelling", 0.9, None)])
        make_read(s, make_work(s, "Spinning Silver", "Naomi Novik"), date(2025, 3, 1), rating=5)
    why = "Cinderella as a cyborg mechanic in New Beijing."
    replies = []

    class _SavesOnRequest:
        async def asend(self, message):
            pitching["received"].append(message)
            if "add it" in message:
                replies.append(
                    await asyncio.to_thread(
                        mcp_server.save_to_read,
                        str(work_id),
                        "Cinder",
                        why,
                        ["Fairy Tale Retelling", "Not On This Book"],
                        "Spinning Silver",
                    )
                )
            return "Done."

        def close(self): ...

    async def _open(request):
        return _SavesOnRequest()

    pitching["monkeypatch"].setattr(api_main, "_open_conversation", _open)

    events = _send(client, "add it to my To Read please")

    assert replies == [
        "Saved 'Cinder' to the To Read list. Reasons on its card: tropes ['Fairy Tale Retelling'],"
        " because of 'Spinning Silver'."
    ]
    assert [name for name, _ in events] == ["text", "recommendations", "done"]
    (item,) = events[1][1]["items"]
    with manager.get_session() as s:
        (pitch,) = s.query(Suggestions).all()
        (entry,) = s.query(ToRead).all()
        assert (pitch.work_id, pitch.justification, pitch.turn_position) == (work_id, why, 0)
        assert (entry.work_id, entry.state, entry.source, entry.suggestion_id) == (work_id, "saved", "chat", pitch.id)
        assert item == {
            "pitch_id": str(pitch.id),
            "work_id": str(work_id),
            "title": "Cinder",
            "series": [],
            "authors": ["Marissa Meyer"],
            "state": "saved",
            "entry_id": str(entry.id),
            "finished_on": None,
            "reason": None,
            "reason_choices": [],
        }
    (_, assistant) = client.get("/api/conversations/current").json()["messages"]
    assert assistant["recommendations"] == [item]

    listed = client.get("/api/to-read").json()
    assert listed["reading"] == []
    (card,) = listed["saved"]
    assert (card["title"], card["justification"]) == ("Cinder", why)
    assert (card["because_tropes"], card["because_title"], card["because_kind"]) == (
        ["Fairy Tale Retelling"],
        "Spinning Silver",
        "loved",
    )

    _send(client, "thanks")
    assert f'- "Cinder" by Marissa Meyer | work_id={work_id} | saved to To Read' in pitching["received"][-1]


# --- GH #264: dormant conversations, through the endpoints ------------------------------------
#
# HTTP cannot carry an injected clock, so these seed rows relative to the real time, well away
# from the boundaries (the boundaries are tested at the store with `now=`).

_OTHER_READER = UUID("00000000-0000-4000-8000-0000000000ee")


def _seed_idle(db_url, *, idle: timedelta, user_id=DEFAULT_USER_ID) -> UUID:
    newest = datetime.now(UTC) - idle
    with DatabaseManager(db_url).get_session() as s:
        if user_id != DEFAULT_USER_ID:
            s.merge(User(id=user_id, email="someone-else@example.test"))
            s.flush()  # no ORM relationship orders the user before the conversation
        conv = Conversation(user_id=user_id, created_at=newest - timedelta(hours=1), updated_at=newest)
        s.add(conv)
        s.flush()
        s.add(Message(conversation_id=conv.id, role="user", content="an earlier question", created_at=newest - _MIN))
        s.add(Message(conversation_id=conv.id, role="assistant", content="an earlier answer", created_at=newest))
        return conv.id


_MIN = timedelta(minutes=1)
_EARLIER = [
    {"role": "user", "content": "an earlier question"},
    {"role": "assistant", "content": "an earlier answer"},
]


def _stream(client, body: dict) -> list[tuple[str, dict]]:
    with client.stream("POST", "/api/chat", json=body) as r:
        assert r.status_code == 200
        text = "".join(r.iter_text())
    events = []
    for frame in text.strip().split("\n\n"):
        name, data = frame.split("\n", 1)
        events.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return events


def _rows(db_url, user_id=DEFAULT_USER_ID) -> dict[UUID, list[str]]:
    """Every conversation the reader has, with its messages' text in order."""
    with DatabaseManager(db_url).get_session() as s:
        out: dict[UUID, list[str]] = {}
        for conv in s.query(Conversation).filter(Conversation.user_id == user_id).all():
            out[conv.id] = [
                m.content
                for m in s.query(Message)
                .filter(Message.conversation_id == conv.id)
                .order_by(Message.created_at, Message.role.desc())
                .all()
            ]
        return out


def test_dormant_chat_opens_blank_with_an_offer_and_writes_nothing(client, db_url):
    earlier = _seed_idle(db_url, idle=timedelta(days=2))

    body = client.get("/api/conversations/current").json()

    assert body["id"] is None
    assert body["messages"] == []
    assert body["resumable"]["id"] == str(earlier)
    assert body["resumable"]["messages"] == _EARLIER
    last = datetime.fromisoformat(body["resumable"]["last_active_at"])
    assert timedelta(days=2) - _MIN < datetime.now(UTC) - last < timedelta(days=2) + _MIN
    assert _rows(db_url) == {earlier: ["an earlier question", "an earlier answer"]}


def test_continuing_puts_the_message_in_the_earlier_conversation(client, db_url):
    earlier = _seed_idle(db_url, idle=timedelta(days=2))

    events = _stream(client, {"message": "back again", "conversation_id": str(earlier)})

    assert events[0] == ("conversation", {"id": str(earlier), "started_new": False, "moved": False})
    assert [name for name, _ in events] == ["conversation", "text", "done"]
    assert _rows(db_url) == {earlier: ["an earlier question", "an earlier answer", "back again", "echo:back again"]}
    reopened = client.get("/api/conversations/current").json()
    assert reopened["id"] == str(earlier)
    assert reopened["resumable"] is None
    assert [m["content"] for m in reopened["messages"]] == [
        "an earlier question",
        "an earlier answer",
        "back again",
        "echo:back again",
    ]


def test_a_message_in_the_blank_chat_starts_a_new_conversation(client, db_url):
    earlier = _seed_idle(db_url, idle=timedelta(days=2))

    events = _stream(client, {"message": "something new"})

    (name, frame) = events[0]
    assert name == "conversation" and frame["started_new"] is True
    fresh = UUID(frame["id"])
    assert fresh != earlier
    assert _rows(db_url) == {
        earlier: ["an earlier question", "an earlier answer"],  # kept, never deleted
        fresh: ["something new", "echo:something new"],
    }
    reopened = client.get("/api/conversations/current").json()
    assert reopened["id"] == str(fresh)
    assert reopened["resumable"] is None  # the earlier one can no longer be resumed


def test_expired_chat_opens_blank_with_no_offer(client, db_url):
    earlier = _seed_idle(db_url, idle=timedelta(days=8))
    body = client.get("/api/conversations/current").json()
    assert body == {"id": None, "messages": [], "resumable": None}
    assert _rows(db_url) == {earlier: ["an earlier question", "an earlier answer"]}


def test_a_continue_that_arrives_after_expiry_starts_a_new_conversation(client, db_url):
    earlier = _seed_idle(db_url, idle=timedelta(days=8))

    events = _stream(client, {"message": "too late", "conversation_id": str(earlier)})

    (name, frame) = events[0]
    assert name == "conversation" and frame["started_new"] is True
    fresh = UUID(frame["id"])
    assert _rows(db_url) == {
        earlier: ["an earlier question", "an earlier answer"],
        fresh: ["too late", "echo:too late"],
    }


def test_a_continue_naming_another_readers_conversation_never_writes_there(client, db_url):
    theirs = _seed_idle(db_url, idle=timedelta(days=1), user_id=_OTHER_READER)

    events = _stream(client, {"message": "hello", "conversation_id": str(theirs)})

    (name, frame) = events[0]
    assert name == "conversation" and frame["started_new"] is True
    mine = UUID(frame["id"])
    assert mine != theirs
    assert _rows(db_url) == {mine: ["hello", "echo:hello"]}
    assert _rows(db_url, _OTHER_READER) == {theirs: ["an earlier question", "an earlier answer"]}
    assert client.get("/api/conversations/current").json()["id"] == str(mine)


def test_another_readers_dormant_conversation_is_never_offered(client, db_url):
    _seed_idle(db_url, idle=timedelta(days=1), user_id=_OTHER_READER)
    body = client.get("/api/conversations/current").json()
    assert body["resumable"] is None
    assert body["messages"] == []
    assert body["id"] is not None  # a reader with none gets a fresh one of their own, as before
    assert set(_rows(db_url)) == {UUID(body["id"])}


def test_an_active_chat_streams_its_own_id(client, db_url):
    active = _seed_idle(db_url, idle=timedelta(hours=1))
    events = _stream(client, {"message": "still here", "conversation_id": str(active)})
    assert events[0] == ("conversation", {"id": str(active), "started_new": False, "moved": False})
    assert _rows(db_url) == {active: ["an earlier question", "an earlier answer", "still here", "echo:still here"]}


def test_a_malformed_conversation_id_is_rejected_before_the_turn(client, db_url):
    resp = client.post("/api/chat", json={"message": "hi", "conversation_id": "not-a-uuid"})
    assert resp.status_code == 422
    assert _rows(db_url) == {}


# --- review F1: two devices showing different conversations -----------------------------------


def test_two_devices_alternating_keep_writing_into_one_conversation(client, db_url):
    """Laptop left on X, phone opens the blank chat next day, then four alternating sends."""
    x = _seed_idle(db_url, idle=timedelta(days=1))
    assert client.get("/api/conversations/current").json()["resumable"]["id"] == str(x)

    phone_1 = _stream(client, {"message": "phone one"})
    (name, frame) = phone_1[0]
    assert name == "conversation" and frame["started_new"] is True and frame["moved"] is False
    p = frame["id"]

    laptop_1 = _stream(client, {"message": "laptop one", "conversation_id": str(x)})
    assert laptop_1[0] == (
        "conversation",
        {
            "id": p,
            "started_new": False,
            "moved": True,
            # the thread it was moved into, as it stood before this turn
            "messages": [{"role": "user", "content": "phone one"}, {"role": "assistant", "content": "echo:phone one"}],
        },
    )

    phone_2 = _stream(client, {"message": "phone two", "conversation_id": p})
    assert phone_2[0] == ("conversation", {"id": p, "started_new": False, "moved": False})
    laptop_2 = _stream(client, {"message": "laptop two", "conversation_id": p})
    assert laptop_2[0] == ("conversation", {"id": p, "started_new": False, "moved": False})

    assert _rows(db_url) == {
        x: ["an earlier question", "an earlier answer"],
        UUID(p): [
            "phone one",
            "echo:phone one",
            "laptop one",
            "echo:laptop one",
            "phone two",
            "echo:phone two",
            "laptop two",
            "echo:laptop two",
        ],
    }


def test_new_chat_in_another_tab_moves_the_next_message_into_it(client, db_url):
    shown = _seed_idle(db_url, idle=timedelta(hours=1))
    fresh = client.post("/api/conversations").json()["id"]

    events = _stream(client, {"message": "still on the old tab", "conversation_id": str(shown)})

    assert events[0] == ("conversation", {"id": fresh, "started_new": False, "moved": True, "messages": []})
    assert _rows(db_url) == {
        shown: ["an earlier question", "an earlier answer"],
        UUID(fresh): ["still on the old tab", "echo:still on the old tab"],
    }


def test_an_unknown_id_beside_an_active_conversation_starts_a_new_one(client, db_url):
    active = _seed_idle(db_url, idle=timedelta(hours=1))
    events = _stream(client, {"message": "hi", "conversation_id": str(uuid4())})
    (name, frame) = events[0]
    assert name == "conversation" and frame["started_new"] is True and frame["moved"] is False
    assert "messages" not in frame
    assert set(_rows(db_url)) == {active, UUID(frame["id"])}


def test_another_readers_id_beside_an_active_conversation_starts_a_new_one(client, db_url):
    active = _seed_idle(db_url, idle=timedelta(hours=1))
    theirs = _seed_idle(db_url, idle=timedelta(hours=2), user_id=_OTHER_READER)

    events = _stream(client, {"message": "hi", "conversation_id": str(theirs)})

    (name, frame) = events[0]
    assert name == "conversation" and frame["started_new"] is True and frame["moved"] is False
    assert "messages" not in frame
    mine = UUID(frame["id"])
    assert mine not in (active, theirs)
    assert _rows(db_url) == {active: ["an earlier question", "an earlier answer"], mine: ["hi", "echo:hi"]}
    assert _rows(db_url, _OTHER_READER) == {theirs: ["an earlier question", "an earlier answer"]}
