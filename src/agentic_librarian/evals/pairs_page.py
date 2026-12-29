"""The page on which the owner compares two sets of suggestions (``pairs.py``). Pure: pairs in, HTML out.

One pair at a time: who asks and what they wrote on top, the two sets below, side by side where there is room and one
after the other on a phone, and the question at the foot of the screen, always in reach. It loads nothing from
elsewhere. Nothing in it says which side a set is from: not a class, not a comment, not an order.

Everything that comes from a book, a reader or a model is escaped.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from html import escape

from agentic_librarian.evals.pairs import MAX_NOTE_CHARS, QUESTION, Book, Pair, Portrait

# A long publisher's text is folded: the first lines are enough to begin with.
_FOLD_AFTER_CHARS = 420

_CSS = """
:root {
  color-scheme: light dark;
  --paper: #f4f1ea; --card: #fffdf8; --ink: #23201b; --quiet: #6b6459; --line: #d9d2c4;
  --accent: #7a3b2e; --on-accent: #fffdf8; --wash: #efe6da; --good: #2f6b46;
}
@media (prefers-color-scheme: dark) {
  :root {
    --paper: #1b1916; --card: #25221e; --ink: #ece6da; --quiet: #a89f90; --line: #3b362f;
    --accent: #e0a08c; --on-accent: #231612; --wash: #322b24; --good: #8fcaa4;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0; background: var(--paper); color: var(--ink);
  font: 17px/1.55 Georgia, "Iowan Old Style", "Times New Roman", serif;
}
.ui, button, label, textarea, summary { font-family: system-ui, "Segoe UI", sans-serif; }
main { max-width: 1080px; margin: 0 auto; padding: 20px 20px 210px; }
header.ui {
  display: flex; justify-content: space-between; gap: 16px; align-items: baseline;
  color: var(--quiet); font-size: 14px;
}
h1 { font-size: 27px; line-height: 1.25; margin: 14px 0 4px; font-weight: 600; text-wrap: balance; }
h2 { font: 600 15px/1.3 system-ui, "Segoe UI", sans-serif; margin: 0 0 12px; color: var(--accent); }
h3 { font-size: 20px; line-height: 1.25; margin: 0; font-weight: 600; }
h1:focus { outline: none; }
p { margin: 0; }
.quote { border-left: 4px solid var(--accent); padding: 4px 0 4px 16px; font-size: 21px; margin: 10px 0 18px; }
.who { background: var(--wash); border-radius: 10px; padding: 14px 18px; margin-bottom: 22px; font-size: 16px; }
.who h2 { margin-bottom: 6px; }
.who dl { margin: 10px 0 0; display: grid; grid-template-columns: max-content 1fr; gap: 4px 14px; font-size: 15px; }
.who dt { color: var(--quiet); font-family: system-ui, "Segoe UI", sans-serif; font-size: 14px; padding-top: 1px; }
.who dd { margin: 0; }
.sets { display: grid; grid-template-columns: 1fr 1fr; gap: 22px; align-items: start; }
.set > h2 {
  font-size: 18px; background: var(--accent); color: var(--on-accent); border-radius: 8px; padding: 6px 14px;
}
article { background: var(--card); border: 1px solid var(--line); border-radius: 10px; padding: 16px 18px; }
article + article { margin-top: 14px; }
.by { color: var(--quiet); font-size: 15px; margin-top: 2px; }
.reason { margin-top: 10px; }
.label {
  display: block; color: var(--quiet); font: 600 12.5px/1.6 system-ui, "Segoe UI", sans-serif;
}
.about { margin-top: 10px; font-size: 15.5px; }
.about summary { cursor: pointer; color: var(--accent); font-size: 14px; padding: 4px 0; }
.again {
  display: inline-block; margin-top: 8px; border: 1px solid var(--accent); color: var(--accent);
  border-radius: 99px; padding: 1px 10px; font: 13px/1.6 system-ui, "Segoe UI", sans-serif;
}
.none { color: var(--quiet); font-style: italic; }
form {
  position: fixed; inset: auto 0 0 0; background: var(--card); border-top: 1px solid var(--line);
  box-shadow: 0 -6px 20px rgb(0 0 0 / .12); padding: 12px 20px max(12px, env(safe-area-inset-bottom));
}
fieldset { border: 0; margin: 0 auto; padding: 0; max-width: 1040px; }
legend { font: 600 16px/1.4 system-ui, "Segoe UI", sans-serif; padding: 0; margin-bottom: 8px; }
.choices { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; }
.choices label {
  border: 2px solid var(--line); border-radius: 10px; min-height: 48px; display: flex; align-items: center;
  justify-content: center; cursor: pointer; font-size: 16px; font-weight: 600; text-align: center; padding: 4px 8px;
}
.choices input { position: absolute; opacity: 0; pointer-events: none; }
.choices label:hover { border-color: var(--accent); }
.choices label:has(input:checked) { background: var(--accent); border-color: var(--accent); color: var(--on-accent); }
.choices label:has(input:focus-visible), button:focus-visible, textarea:focus-visible, summary:focus-visible {
  outline: 3px solid var(--accent); outline-offset: 2px;
}
.row { display: flex; gap: 10px; align-items: center; margin-top: 10px; }
textarea {
  flex: 1; min-width: 0; resize: none; height: 44px; border: 1px solid var(--line); border-radius: 8px;
  padding: 9px 12px; font-size: 16px; background: var(--paper); color: var(--ink);
}
button {
  min-height: 44px; border-radius: 8px; border: 1px solid var(--line); background: var(--paper); color: var(--ink);
  padding: 0 16px; font-size: 15px; cursor: pointer; white-space: nowrap;
}
button.next { background: var(--ink); color: var(--paper); border-color: var(--ink); font-weight: 600; }
button:disabled { opacity: .45; cursor: default; }
[role=status] { font-size: 14px; color: var(--good); min-height: 1.4em; margin-top: 6px; max-width: 1040px; margin-inline: auto; }
[role=status].bad { color: var(--accent); font-weight: 600; }
.done { text-align: center; padding: 12vh 0; }
.done h1 { font-size: 32px; }
[hidden] { display: none !important; }
@media (max-width: 720px) {
  body { font-size: 16.5px; }
  main { padding: 14px 14px 260px; }
  .sets { grid-template-columns: 1fr; }
  .set > h2 { position: sticky; top: 0; z-index: 1; }
  .quote { font-size: 19px; }
  h1 { font-size: 23px; }
  .who dl { grid-template-columns: 1fr; gap: 0; }
  .who dt { margin-top: 8px; }
  form { padding: 10px 14px max(10px, env(safe-area-inset-bottom)); }
  .choices { gap: 8px; }
  .choices label { font-size: 15px; }
  .row { flex-wrap: wrap; }
  textarea { flex-basis: 100%; }
  /* The books need the room: the note is asked for once there is a choice to go with it. */
  form:not(:has(input:checked)) textarea { display: none; }
  .row button { flex: 1; }
}
@media (prefers-reduced-motion: no-preference) { .choices label { transition: border-color .12s, background .12s; } }
"""

_JS = """
const pairs = [...document.querySelectorAll('section.pair')];
const form = document.querySelector('form'), done = document.querySelector('.done');
const status = document.querySelector('[role=status]'), note = form.elements.note;
const answers = JSON.parse(document.getElementById('answers').textContent);
let at = 0;
function answered() { return Object.keys(answers).length; }
function show(n, focus = true) {
  at = Math.max(0, Math.min(n, pairs.length));
  const over = at === pairs.length;
  pairs.forEach((p, i) => { p.hidden = i !== at; });
  form.hidden = over; done.hidden = !over;
  document.getElementById('where').textContent = over ? 'The end' : `Pair ${at + 1} of ${pairs.length}`;
  document.getElementById('count').textContent = `${answered()} of ${pairs.length} answered`;
  if (over) {
    const left = pairs.map((_, i) => i + 1).filter((i) => !answers[i]);
    document.getElementById('left').textContent = left.length
      ? `Still open: pair ${left.join(', ')}.` : 'Every pair has an answer. You can close this page.';
    if (focus) done.querySelector('h1').focus();
  } else {
    const given = answers[at + 1];
    for (const r of form.elements.choice) r.checked = !!given && r.value === given.choice;
    note.value = given ? given.note : '';
    form.elements.back.disabled = at === 0;
    form.elements.next.textContent = at === pairs.length - 1 ? 'Finish' : 'Next pair';
    if (focus) pairs[at].querySelector('h1').focus();
  }
  say(''); window.scrollTo(0, 0);
}
function say(text, bad = false) { status.textContent = text; status.classList.toggle('bad', bad); }
// Each save gets the next number; the server keeps the newest, and only the newest may change what the page holds.
let sent = Math.max(0, ...Object.values(answers).map((a) => a.order || 0));
const latest = {};
async function save() {
  const pair = at + 1, choice = form.elements.choice.value;
  if (!choice) {
    if (note.value.trim()) say('Choose one of the three first, so that your note is kept.', true);
    return !note.value.trim();
  }
  const answer = { pair, choice, note: note.value, order: ++sent };
  const order = answer.order;
  latest[pair] = order;
  try {
    const came = await fetch('answer', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(answer) });
    if (!came.ok) throw new Error(came.status);
    if (order !== latest[pair]) return true;
    answers[pair] = answer;
    document.getElementById('count').textContent = `${answered()} of ${pairs.length} answered`;
    if (at + 1 === pair) say('Saved.');
    return true;
  } catch {
    say('Not saved. Is the command still running in the terminal? Start it again, then choose once more.', true);
    return false;
  }
}
for (const r of form.elements.choice) r.addEventListener('change', save);
note.addEventListener('change', save);
form.addEventListener('submit', (e) => e.preventDefault());
// Moves from the pair it was clicked on, once: two quick clicks must not skip a pair.
async function move(by) { const from = at; if (await save() && at === from) show(from + by); }
form.elements.next.addEventListener('click', () => move(1));
form.elements.back.addEventListener('click', () => move(-1));
document.getElementById('again').addEventListener('click', () => {
  const open = pairs.findIndex((_, i) => !answers[i + 1]); show(open < 0 ? 0 : open); });
const first = pairs.findIndex((_, i) => !answers[i + 1]);
show(first < 0 ? pairs.length : first, false);
"""


def _book(book: Book) -> str:
    by = ", ".join(book.authors) or "Author not known"
    year = f", {book.year}" if book.year else ""
    parts = [f"<h3>{escape(book.title)}</h3>", f'<p class="by">{escape(by)}{year}</p>']
    if book.read_before:
        parts.append('<p class="again">This reader has read it before</p>')
    reason = escape(book.reason) if book.reason else '<span class="none">The Librarian gave no reason.</span>'
    parts.append(f'<p class="reason"><span class="label">Why the Librarian suggests it</span>{reason}</p>')
    text = book.description
    if not text:
        about = '<p class="about none">We have no description of this book.</p>'
    elif len(text) <= _FOLD_AFTER_CHARS:
        about = f'<p class="about"><span class="label">What the book is about</span>{escape(text)}</p>'
    else:
        cut = text.rfind(" ", 0, _FOLD_AFTER_CHARS)
        about = (
            f'<div class="about"><span class="label">What the book is about</span>{escape(text[:cut])}'
            f"<details><summary>Read the rest</summary>{escape(text[cut:].strip())}</details></div>"
        )
    return f"<article>{''.join(parts)}{about}</article>"


def _portrait(who: Portrait) -> str:
    rows = (
        ("Likes", ", ".join(who.likes)),
        ("Does not like", ", ".join(who.dislikes)),
        ("Books they loved", "; ".join(who.loved)),
        ("Books they rated low", "; ".join(who.disliked_books)),
    )
    listed = "".join(f"<dt>{name}</dt><dd>{escape(value)}</dd>" for name, value in rows if value)
    return f'<div class="who"><h2>Who is asking (a made-up reader). Put yourself in their place.</h2><p>{escape(who.description)}</p><dl>{listed}</dl></div>'


def _set(name: str, books: Sequence[Book]) -> str:
    return f'<div class="set"><h2>Set {name}</h2>{"".join(map(_book, books))}</div>'


def _pair(number: int, pair: Pair) -> str:
    return (
        f'<section class="pair" hidden aria-label="Pair {number}">'
        f'<h1 tabindex="-1">A reader writes:</h1><p class="quote">{escape(pair.message)}</p>'
        f'{_portrait(pair.portrait)}<div class="sets">{_set("A", pair.a)}{_set("B", pair.b)}</div></section>'
    )


def _json(answers: Mapping[str, Mapping[str, str]]) -> str:
    """The answers so far, safe inside a script element."""
    import json

    kept = {
        number: {"choice": a.get("choice", ""), "note": a.get("note", ""), "order": a.get("order", 0)}
        for number, a in answers.items()
    }
    return json.dumps(kept).replace("<", "\\u003c")


def page(pairs: Sequence[Pair], answers: Mapping[str, Mapping[str, str]], file_name: str) -> str:
    """The whole page.

    Args:
        pairs: The pairs, in the order to show them.
        answers: The answers given so far, by the number of the pair.
        file_name: The file the answers go to, named at the end.
    """
    choices = "".join(
        f'<label><input type="radio" name="choice" value="{value}">{text}</label>'
        for value, text in (("A", "Set A"), ("same", "No difference"), ("B", "Set B"))
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Two sets of suggestions</title>
<link rel="icon" href="data:,">
<style>{_CSS}</style>
</head>
<body>
<main>
<header class="ui"><span id="where"></span><span id="count"></span></header>
{"".join(_pair(number, pair) for number, pair in enumerate(pairs, start=1))}
<div class="done" hidden>
<h1 tabindex="-1">Thank you.</h1>
<p id="left"></p>
<p class="by">Your answers are in {escape(file_name)} on this computer.</p>
<p style="margin-top:20px"><button type="button" id="again">Go through them again</button></p>
</div>
</main>
<form>
<fieldset>
<legend>{escape(QUESTION)}</legend>
<div class="choices">{choices}</div>
<div class="row">
<textarea name="note" maxlength="{MAX_NOTE_CHARS}" aria-label="Anything you noticed? You can leave this empty."
 placeholder="Anything you noticed? (optional)"></textarea>
<button type="button" name="back">Back</button>
<button type="button" name="next" class="next">Next pair</button>
</div>
</fieldset>
<div role="status" aria-live="polite" class="ui"></div>
</form>
<script type="application/json" id="answers">{_json(answers)}</script>
<script>{_JS}</script>
</body>
</html>
"""
