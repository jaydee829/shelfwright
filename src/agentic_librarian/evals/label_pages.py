"""Reading pages for a review queue whose question is asked book by book: one page per case and an index (GH #418).

MLflow 3.18.1's review pane shows a trace's previews and never its tags, and the trace view that does show the tags
shows the judge's verdict beside them, in a card too small to read. So ``librarian-eval label`` also writes, for such a
queue, a static page per case built from the judge's input itself (``labels.BookView``), never from the stored tags:
the question as the owner is asked it, the case and its marked (★) book, then every step with each book's block, the
marked book highlighted with its description directly under it. Each page links to its item in the review queue,
where the owner answers. Nothing of the judge's verdict, reason or score is ever given to this module.

The pages are written under the eval's home (``PAGES_DIR``), never under the repository: they hold conversation text
and titles. Every text from a record is escaped (model output and web descriptions are untrusted). No script, no
style sheet or font from elsewhere: a page reads the same offline.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping, Sequence
from html import escape
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from agentic_librarian.evals import review
from agentic_librarian.evals.constants import REPO_ROOT
from agentic_librarian.evals.errors import EvalInputError
from agentic_librarian.evals.labels import _EXPECTED_REPLY, STAR, BookView, owner_name
from agentic_librarian.evals.rubrics import (
    JudgePick,
    JudgeStep,
    _joined,
    _one_line,
    _styles_text,
    description_text,
    found_for_text,
    not_asked_text,
)

PAGES_DIR = Path.home() / ".shelfwright-eval" / "label-pages"
INDEX_NAME = "index.html"
_CASE_FILE = re.compile(r"case-\d+\.html")
_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]+")

_CSS = """
:root {
  color-scheme: light dark;
  --paper: #f4f1ea; --card: #fffdf8; --ink: #23201b; --quiet: #5f584d; --line: #d9d2c4;
  --accent: #7a3b2e; --on-accent: #fffdf8; --wash: #efe6da; --star: #fff3c4; --star-line: #b8860b;
}
@media (prefers-color-scheme: dark) {
  :root {
    --paper: #1b1916; --card: #25221e; --ink: #ece6da; --quiet: #b0a797; --line: #3b362f;
    --accent: #e0a08c; --on-accent: #231612; --wash: #322b24; --star: #3a3016; --star-line: #e2b84a;
  }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--paper); color: var(--ink); font: 17px/1.55 Georgia, "Iowan Old Style", serif; }
main { max-width: 900px; margin: 0 auto; padding: 16px 20px 48px; }
nav, .ui, dt, summary, .answer, .who, h2, h3, h4 { font-family: system-ui, "Segoe UI", sans-serif; }
nav { display: flex; flex-wrap: wrap; gap: 8px 18px; font-size: 15px; padding: 6px 0 10px; }
nav .spacer { flex: 1; }
a { color: var(--accent); }
h1 { font-size: 26px; line-height: 1.25; margin: 10px 0 4px; }
h2 { font-size: 19px; margin: 0 0 10px; }
h3 { font-size: 16px; margin: 18px 0 10px; color: var(--quiet); }
h4 { font-size: 18px; margin: 0; line-height: 1.3; }
p { margin: 0 0 8px; }
.sub { color: var(--quiet); font-size: 15px; margin-bottom: 14px; }
.box { background: var(--card); border: 1px solid var(--line); border-radius: 10px; padding: 14px 18px; margin: 14px 0; }
.question { border-left: 5px solid var(--accent); }
.question p { font-size: 16.5px; }
.answer {
  display: inline-block; background: var(--accent); color: var(--on-accent); text-decoration: none; font-weight: 600;
  border-radius: 8px; padding: 9px 16px; margin: 4px 0;
}
.warn { font-size: 14.5px; color: var(--quiet); font-family: system-ui, "Segoe UI", sans-serif; }
.step { border-top: 2px solid var(--line); margin-top: 26px; padding-top: 14px; }
.step.context h2 { color: var(--quiet); }
.expected { font-family: system-ui, "Segoe UI", sans-serif; font-size: 15px; color: var(--quiet); }
.msg { background: var(--wash); border-radius: 10px; padding: 10px 14px; margin: 10px 0; }
.who { display: block; font-size: 13px; font-weight: 600; color: var(--quiet); text-transform: uppercase; }
.text { white-space: pre-wrap; overflow-wrap: anywhere; margin: 0; }
.book { background: var(--card); border: 1px solid var(--line); border-radius: 10px; padding: 12px 16px; margin: 12px 0; }
.book.star { background: var(--star); border: 3px solid var(--star-line); }
.mark { font: 600 15px/1.4 system-ui, "Segoe UI", sans-serif; color: var(--ink); margin: 6px 0 0; }
.by { color: var(--quiet); font-size: 15px; margin: 2px 0 6px; }
dl { display: grid; grid-template-columns: max-content 1fr; gap: 4px 14px; margin: 8px 0 0; font-size: 15.5px; }
dt { color: var(--quiet); font-size: 14px; padding-top: 2px; }
dd { margin: 0; overflow-wrap: anywhere; }
dd ul { margin: 2px 0 0; padding-left: 20px; }
.desc { border-top: 1px dashed var(--star-line); margin-top: 10px; padding-top: 8px; }
.desc h5, details summary { font: 600 14px/1.4 system-ui, "Segoe UI", sans-serif; color: var(--quiet); margin: 0 0 4px; }
details { margin-top: 8px; }
details summary { cursor: pointer; color: var(--accent); }
ol.cases { padding-left: 24px; }
ol.cases li { margin: 10px 0; overflow-wrap: anywhere; }
@media (max-width: 640px) {
  body { font-size: 16px; }
  main { padding: 10px 12px 40px; }
  h1 { font-size: 22px; }
  dl { grid-template-columns: 1fr; gap: 0; }
  dt { margin-top: 6px; }
  .box { padding: 12px 14px; }
}
"""


def answer_link(tracking_uri: str, experiment_id: str, queue_id: str, trace_id: str) -> str | None:
    """The trace's item in the review queue in the MLflow UI, or None when the tracking URI is not an HTTP server.

    ``review.queue_link`` with ``&selectedItemId=<trace>``, the route MLflow 3.18.1's review queue page uses for the
    item it shows. A user name and password in the tracking URI are left out: the page is a file on disk.
    """
    parts = urlsplit(tracking_uri)
    if parts.username is not None or parts.password is not None:
        host = parts.hostname or ""
        host = f"[{host}]" if ":" in host else host
        tracking_uri = urlunsplit(parts._replace(netloc=host + (f":{parts.port}" if parts.port else "")))
    queue = review.queue_link(tracking_uri, experiment_id, queue_id)
    return None if queue is None else f"{queue}&selectedItemId={trace_id}"


def page_order(trace_ids: Iterable[str]) -> list[str]:
    """The order of a queue's pages: by trace id, each once.

    A function of the trace ids alone, which are random: never the order the sample was chosen in, which rotates
    over the judge's verdicts (``labels.choose_sample``), so a page's number says nothing of the judge's answer.
    """
    return sorted(set(trace_ids))


def _text(text: str | None, empty: str) -> str:
    return f'<p class="text">{escape(text)}</p>' if text and text.strip() else f'<p class="text"><i>{empty}</i></p>'


def _row(name: str, value: str) -> str:
    return f"<dt>{escape(name)}</dt><dd>{value}</dd>"


def _book(position: int, pick: JudgePick, star: str | None) -> str:
    marked = star is not None and pick.book_id == star
    head = f"{STAR} " if marked else ""
    parts = [f"<h4>{head}{position}. {escape(_one_line(pick.title))}</h4>"]
    if pick.authors:
        parts.append(f'<p class="by">by {escape(_joined(pick.authors, ", "))}</p>')
    if marked:
        parts.append(f'<p class="mark">{STAR} Your answer is about this book.</p>')
    rows = []
    if pick.found_for is not None:
        rows.append(
            _row("Book id", escape(pick.book_id))
            if pick.book_id
            else _row("Not asked about", escape(not_asked_text(pick)))
        )
    for target in pick.found_for or ():
        heading, lines = found_for_text(target)
        items = "".join(f"<li>{escape(line)}</li>" for line in lines)
        rows.append(_row("Found for", f"{escape(heading)}<ul>{items}</ul>"))
    rows += [
        _row("Reasons sent", f'<span class="text">{escape(pick.reasons)}</span>' if pick.reasons else "<i>none</i>"),
        _row("Genres stored", escape(_joined(pick.genres) or "none stored")),
        _row("Tropes stored", escape(_joined(pick.tropes) if pick.tropes else "none stored yet")),
        _row("Style stored", escape(_styles_text(pick.styles))),
    ]
    if pick.because_tropes:
        rows.append(_row("Because of these tropes", escape(_joined(pick.because_tropes))))
    if pick.because_title:
        rows.append(_row("Because of this book from the reader's history", escape(_one_line(pick.because_title))))
    parts.append(f"<dl>{''.join(rows)}</dl>")
    if pick.description is not None:
        described = f'<p class="text">{escape(description_text(pick))}</p>'
        parts.append(
            f'<section class="desc"><h5>Description stored</h5>{described}</section>'
            if marked
            else f"<details><summary>Description stored</summary>{described}</details>"
        )
    anchor = ' id="star"' if marked else ""
    return f'<article class="book{" star" if marked else ""}"{anchor}>{"".join(parts)}</article>'


def _step(step: JudgeStep, star: str | None) -> str:
    if step.kind == "press":
        return (
            f'<section class="step context"><h2>Step {step.number}: a button press (context only)</h2>'
            f"{_text(step.reader_text, '(empty)')}</section>"
        )
    about = "this question is about this step" if step.judged else "context only, not part of this question"
    move = step.expected_move or ""
    parts = [
        f"<h2>Step {step.number}: {about}</h2>",
        f'<p class="expected">Expected reply: {escape(_EXPECTED_REPLY.get(move, move))}</p>',
        f'<div class="msg"><span class="who">Reader</span>{_text(step.reader_text, "(empty)")}</div>',
        f'<div class="msg"><span class="who">Librarian</span>{_text(step.reply, "(no reply)")}</div>',
    ]
    if step.picks:
        parts.append("<h3>Books presented, in the order shown</h3>")
        parts += [_book(position, pick, star) for position, pick in enumerate(step.picks, start=1)]
    else:
        parts.append("<h3>Books presented: none</h3>")
    if step.judge_note:
        parts.append(f"<h3>Case note for this step</h3>{_text(step.judge_note, '(empty)')}")
    kind = "judged" if step.judged else "context"
    return f'<section class="step {kind}">{"".join(parts)}</section>'


def _star_line(view: BookView) -> str:
    """Which book the answer is about, with its title, in words."""
    if view.star is None:
        return "No book of this case is asked about."
    for step in view.data.steps:
        for position, pick in enumerate(step.picks, start=1):
            if pick.book_id == view.star:
                by = f" by {_joined(pick.authors, ', ')}" if pick.authors else ""
                return (
                    f"Your answer is about one book: {STAR} {_one_line(pick.title)}{by} (step {step.number}, book"
                    f" {position}; book id {view.star})."
                )
    return f"Your answer is about book {view.star}."


def _answer(link: str | None) -> str:
    if link is None:
        return '<p class="warn">No link: the tracking store is not an MLflow server. Answer in its review queue.</p>'
    return f'<a class="answer" href="{escape(link)}">Answer in MLflow</a>'


# The question is worded for the trace tags, where the description is in a later part; it stays word for word because
# it is the question the queue asks, and the reader is told where the description is on this page.
_WHERE_DESCRIBED = "On this page the marked book's description is directly under its block, not in a later part."

_WARNING = (
    "Answer in MLflow's review pane only. Before you have answered, do not open “View full trace”,"
    " “Assess” or the Traces list: they show the judge's answer. Answer on a desktop browser; MLflow's review"
    " pane does not fit a phone."
)


def _document(title: str, body: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>{escape(title)}</title>
<link rel="icon" href="data:,">
<style>{_CSS}</style>
</head>
<body>
<main>
{body}
</main>
</body>
</html>
"""


def case_file(number: int) -> str:
    """The file name of the ``number``-th case's page (from 1)."""
    return f"case-{number:02d}.html"


def case_page(
    view: BookView,
    question: str,
    *,
    number: int,
    total: int,
    link: str | None,
    queue_name: str,
) -> str:
    """One case's page.

    Args:
        view: What the question shows on the trace.
        question: The owner's question, as the review queue asks it (``labels.OWNER_QUESTIONS``).
        number: The case's place in the queue, from 1.
        total: How many cases the queue's pages hold.
        link: The trace's item in the review queue (``answer_link``), or None.
        queue_name: The queue's name.

    Returns:
        The whole HTML document.
    """
    data = view.data
    previous = f'<a href="{case_file(number - 1)}">&larr; Previous case</a>' if number > 1 else ""
    following = f'<a href="{case_file(number + 1)}">Next case &rarr;</a>' if number < total else ""
    nav = f'<nav><a href="{INDEX_NAME}">All cases</a>{previous}<span class="spacer"></span>{following}</nav>'
    head = [
        nav,
        f"<h1>{escape(owner_name(view.rubric))}: case {number} of {total}</h1>",
        f'<p class="sub">Review queue {escape(queue_name)} &middot; trace {escape(view.trace_id)}</p>',
        f'<section class="box question"><h2>The question</h2><p>{escape(question)}</p>'
        f'<p class="warn">{escape(_WHERE_DESCRIBED)}</p></section>',
        f'<section class="box"><p><b>Case:</b> {escape(_one_line(data.case_id))}</p>'
        f"<p>{escape(_star_line(view))}"
        + (' <a href="#star">Go to the book</a>' if view.star is not None else "")
        + f'</p>{_answer(link)}<p class="warn">{escape(_WARNING)}</p></section>',
    ]
    body = []
    if data.reader_profile is not None:
        body.append(
            f'<section class="box"><h2>The reader\'s profile, as the judge was shown it</h2>'
            f"{_text(data.reader_profile, '(empty)')}</section>"
        )
    body += [_step(step, view.star) for step in data.steps]
    if data.left_out:
        body.append(
            '<section class="box"><h2>Steps left out</h2><p>They errored, were not applicable in this run, or never'
            f" ran; nothing in them was judged: {escape('; '.join(data.left_out))}</p></section>"
        )
    foot = f'<section class="box">{_answer(link)}</section>{nav}'
    return _document(f"Case {number} of {total}: {owner_name(view.rubric)}", "\n".join([*head, *body, foot]))


def index_page(views: Sequence[BookView], question: str, *, queue_name: str, links: Mapping[str, str | None]) -> str:
    """The index: the question once, then every case in queue order with its page and its answer link.

    Args:
        views: The cases, in queue order.
        question: The owner's question.
        queue_name: The queue's name.
        links: Each trace's answer link (``answer_link``), or None.
    """
    rubric = views[0].rubric if views else ""
    items = []
    for number, view in enumerate(views, start=1):
        answer = links.get(view.trace_id)
        answer_html = f' &middot; <a href="{escape(answer)}">Answer in MLflow</a>' if answer else ""
        star = f" &middot; book {escape(view.star)} {STAR}" if view.star else ""
        items.append(
            f'<li><a href="{case_file(number)}">Case {number}: {escape(_one_line(view.data.case_id))}</a>'
            f'{star} &middot; <span class="trace">{escape(view.trace_id)}</span>{answer_html}</li>'
        )
    body = "\n".join(
        [
            f"<h1>{escape(owner_name(rubric) if rubric else 'Review queue')}: {len(views)} cases to label</h1>",
            f'<p class="sub">Review queue {escape(queue_name)}</p>',
            f'<section class="box question"><h2>The question</h2><p>{escape(question)}</p>'
            f'<p class="warn">{escape(_WHERE_DESCRIBED)}</p></section>',
            f"<section class=\"box\"><p>Read a case's page, then answer it in MLflow through the page's link.</p>"
            f'<p class="warn">{escape(_WARNING)}</p></section>',
            f'<ol class="cases">{"".join(items)}</ol>',
        ]
    )
    return _document(f"{owner_name(rubric) if rubric else 'Review queue'}: cases to label", body)


def queue_folder(queue_name: str, queue_id: str, root: Path | None = None) -> Path:
    """Where a queue's pages go: ``<root>/<queue name>-<queue id>``, made safe for a folder.

    The id is in it because a queue's name repeats across experiments (each has its own ``label-<date>-...``).
    """
    name = _UNSAFE.sub("-", f"{queue_name}-{queue_id}").strip(".-")
    return (PAGES_DIR if root is None else root) / (name or "queue")


def _refuse_inside_a_repository(folder: Path) -> None:
    resolved = folder.resolve()
    repo = REPO_ROOT.resolve()
    if resolved == repo or repo in resolved.parents:
        raise EvalInputError("the label pages hold conversation text: they are never written inside the repository")
    for parent in (resolved, *resolved.parents):
        if (parent / ".git").exists():
            raise EvalInputError(
                "the label pages hold conversation text: they are never written inside a git repository"
            )


def write_pages(
    folder: Path,
    views: Sequence[BookView],
    question: str,
    *,
    queue_name: str,
    links: Mapping[str, str | None],
) -> Path:
    """Write one page per case and the index into ``folder``; returns the index's path.

    Pages of an earlier, longer write (``case-NN.html`` past the last case) are removed; no other file is touched.
    The folder is made private (0o700) where the platform honours modes.

    Args:
        folder: The queue's folder (``queue_folder``).
        views: The cases, in queue order.
        question: The owner's question, as the queue asks it.
        queue_name: The queue's name.
        links: Each trace's answer link, or None.

    Raises:
        EvalInputError: Before anything is written, if ``folder`` is inside the repository or any git repository.
    """
    _refuse_inside_a_repository(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(folder, 0o700)
    written = set()
    for number, view in enumerate(views, start=1):
        name = case_file(number)
        page = case_page(
            view, question, number=number, total=len(views), link=links.get(view.trace_id), queue_name=queue_name
        )
        (folder / name).write_text(page, encoding="utf-8")
        written.add(name)
    for old in folder.iterdir():
        if _CASE_FILE.fullmatch(old.name) and old.name not in written:
            old.unlink()
    index = folder / INDEX_NAME
    index.write_text(index_page(views, question, queue_name=queue_name, links=links), encoding="utf-8")
    return index
