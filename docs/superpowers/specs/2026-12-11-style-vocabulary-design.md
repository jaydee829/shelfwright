# Style vocabulary: closed scales, seeded tags, and an evidence-first scout

Date: 2026-12-11, revised after the first and second trials. Issues: #72, #82, #178 (milestone 3,
Catalog data quality).

**Revised 2026-12-12 (owner decision).** A book can be written in more than one grammatical
person, so the "disputed person" rule is gone: when evidence and memory name different
persons, both are stored with their own provenance and both are read. No tag is ever hidden
as disputed, and `perspective` now holds up to five tags. The data model was built in the
first implementation PR; where the "Data model" section below and
`docs/superpowers/plans/2026-12-12-style-vocabulary-build.md` differ, the plan and ADR-076
describe what exists.

**Revised 2026-12-13 (owner decisions, PR D, ADR-085).** The digest is weekly. An
accepted tag is live at once (readers and the next classify prompt) and the owner removes
afterwards. `performance_type` is closed to proposals and holds up to four of ten tags
(Multicast, Dramatized, AI Narration and Abridged added; Dual Narration means two narrators).
The discriminator is built as two calls, grounded research then an ungrounded decision; see
ADR-085 for what it is shown and which answers it refuses.

This PR ships the vocabulary seed, the validator, an evidence-first scout (research,
classify, then gated memory for the gaps) and a trial script. It changes no production
behaviour and no data. The migration is a later PR, after the owner has read the third
trial report.

## Intent

Style values are free text written by a language model, and they have drifted into
paragraphs about one book that are then attached to other books. The owner wants each
style value to be a short, clean tag that means the same thing on every book: a fixed
ordered scale for each of the eight radar axes, and a managed list of tags for the fields
where a book can have several. The tags must rest on what the web says about the book,
because the catalog's purpose includes newly released and smaller books the model has
never read.

## The problem, measured

Figures come from a dump of the production `styles` table and its three link tables taken
on 2026-12-10: 1,168 distinct styles (category + name) and 14,382 links.

| Category | Distinct styles | Links | Mean length | Over 80 characters | Three words or fewer, no caveat |
|---|---|---|---|---|---|
| Author | 322 | 7,317 | 117 | 196 | 24 |
| Work | 742 | 6,215 | 173 | 584 | 22 |
| Narrator | 104 | 850 | 32 | 1 | 13 |

- Only 59 of 1,168 stored styles are a clean tag of three words or fewer.
- 209 work styles (1,637 links, 26% of work links) are worded as a comparison with the
  author ("darker than baseline"). The work prompt asks for differences from the author,
  so this is the prompt working as written.
- 404 work styles (2,321 links) contain a proper noun in the middle of the text.
- One book's text sits on many other books. The `perspective` value "3rd person limited,
  five rotating POVs — each chapter anchored to one of five distinct protagonists (Anton,
  Hassan, Jude, Ephyra, Beru)" has 141 links. A `thematic_depth` paragraph naming one
  novel's themes has 551. An `interiority` value "deep character thoughts (for Arthur) …"
  has 158.
- One style row is linked under several fields: 180 of 322 author styles (6,494 of 7,317
  links) and 267 of 742 work styles. "cinematic, vivid, immersive" is the `world_building`
  value on 221 authors and also serves as `style`, `tone`, `prose_density` and
  `emotional_distance`.
- The model invents fields. `genre`, `stakes`, `spice` and `deviates_from_baseline` exist
  as field names, and so do five author names ("James Patterson", "Clive Cussler"): the
  model nested its answer under a co-author's name and `_flatten_style_map` hoisted it.
- Narrator values are the only short ones, and the narrator prompt is the only one with a
  length rule. A shape instruction works when there is one.

### Why the 0.85 embedding match failed

`StyleManager.standardize_style` (`scouts/style_manager.py`) writes a style like this:
exact (name, category) match; else the nearest existing style in the same category with
cosine similarity of 0.85 or more; else a new row. Three things made that unsafe.

1. **It compared paragraphs.** Two 170-character descriptions of two different dark
   fantasy novels are closer to each other than 0.85 because they share most of their
   words. The match says "similar paragraph", not "same style".
2. **It compared across fields.** The search filters by category (Author, Work, Narrator)
   and not by field, so a `pacing` value can match a `tone` row.
3. **It linked on distance alone.** A match was attached to the book at once, with no
   second check and no record that it was a match and not the book's own value.

The new design keeps embeddings but never lets distance decide anything. See "The role of
embedding distance" below.

## What the first trial found (2026-12-11)

The first version of this PR scouted in one step: a prompt listing the tags, sent with the
web-search tool offered. The session lead ran it on 30 works, 20 authors and 15 narrators,
twice each, grounded and ungrounded (138 calls per mode).

| Finding | Evidence | Consequence |
|---|---|---|
| The rules hold | 96% of grounded answers were schema-valid. The only rejections were Title Case (4) and too many tags (3) | Form is now normalised, not rejected (decision 5) |
| Scales are stable, lists wobble | Scales identical across two runs 83–93% of the time; lists 50–63%, with Jaccard overlap about 0.75–0.8 | Three runs per item, and a report of what AND, majority and OR would keep (decision 13) |
| Calibrated radar positions (option C) are unreliable | C put scale steps out of order on 3 of 8 axes | Radar uses even spacing (decision 11) |
| Narrator and edition fields do not discriminate | Expressive and Cross-Gender Voices on 15 of 15 narrators; `production_quality` flipped between runs on 3 of 4 | These fields are tagged only from listener and critic reviews (decision 12) |
| **The search tool never fired** | `grounding_metadata.web_search_queries` was empty for every tag-picking prompt, including two books released after the model's training. The model returned confident tags for both, while a plain factual question about the same books made it search and answer correctly | The scout is redesigned as two steps (decision 12). The grounded-versus-ungrounded comparison measured nothing |

The last finding matters most. Offering a search tool does not make the model use it. A
prompt that looks like a classification task is answered from memory, and for a book the
model has never seen, memory invents.

## What round two found (2026-12-11)

Round two ran the two-step scout on 32 works, 17 audiobook editions, 20 authors and 15
narrators.

| Finding | Evidence | Consequence |
|---|---|---|
| The search fires for a factual question | 28 of 32 works; 4 recorded "search did not fire" | Research is retried, more firmly, when the search does not fire (decision 16) |
| Nothing was invented | Both new releases were verified from 2–3 sources and got zero tags, because their reviews said nothing about style | The evidence gate works |
| Lists are stable once they rest on a note | 86–100% identical across runs, except `tone` 50% and `style` 57% | Two-of-three majority (decision 13) |
| Linear no longer dominates | Down to 25% of works | Kept |
| **Coverage is poor** | Work fields left empty: `dialogue_style` 86%, `interiority` 71%, `lexicon` 71%, `prose_density` 70%, `humor_style` 70%, `perspective` 51%, `pacing` 40% | Memory fills gaps for subjects the model demonstrably knows (decision 15) |
| Evidence is sometimes wrong | A second-person novel lost Second-Person and gained Epistolary | Memory may add a grammatical person the evidence did not name; both are stored and read (decision 15) |
| Proposals are weak | 15 proposals, mostly words like "Tight", "Layered", "Devastating" | A proposal needs two runs to agree; memory may not propose |

Reviews talk about plot, pace and tone. They rarely mention dialogue or vocabulary. So
evidence alone is safe but leaves most of the profile blank, and the blank fields are the
ones the model's own reading would know for a famous book.

## Goals

- Every style value is a tag from a vocabulary: Title Case, one to three words.
- The eight radar axes are closed ordered scales. Each work has at most one position on
  each.
- The pick-several fields are seeded lists that can grow through a controlled process.
- Web evidence comes first. A tag from evidence is stored only when a web search
  demonstrably ran and found the subject.
- The model's memory fills only the fields evidence left empty, and only for a subject
  the model demonstrably knows. Every stored tag records which of the two it came from.
- Form (case, hyphens, spacing) is normalised. Content that breaks a rule is rejected
  whole; nothing is trimmed or split into shape.
- Free text cannot be written as a style, by any code path.
- Every work carries its own values. Author profiles blend a scouted view with the
  author's works.

## Non-goals

- The migration and re-scout (a later PR; outlined here).
- Building the discriminator agent, the digest email or its scheduler (specified here).
- Applying the discriminator to tropes (follow-up; see the end of the approval section).
- Changing `moods`. Moods come from Hardcover and stay as they are. Tone is discovered by
  the scout and stays a separate field.
- A reader-facing use of narrator styles. They are kept for a future chat feature that
  profiles a reader's audiobook preferences.

## Anti-goals

- No tag from memory for a subject that has not passed the memory gate.
- No stored tag without its provenance (`evidence` or `memory`).
- No memory tag may override a tag that rests on evidence.
- No embedding distance may link, merge or alias anything on its own.
- No name of any kind in a stored value: character, author, narrator, series, place, title.
- No scale may gain a step except by an owner-approved vocabulary change.
- No proposed or removed tag may reach matching, the radar, the cloud or the API.
- The trial writes to no database.

## Decisions

Owner decisions of 2026-12-11, including those made after the first trial.

1. **Fields.** Radar axes stay: `pacing`, `prose_density`, `thematic_depth`, `interiority`,
   `humor`, `emotional_distance`, `lexicon`, `world_building`. Cloud fields stay: `tone`,
   `style`, `dialogue_style`, `perspective`. Added: `narrative_structure` (a cloud field)
   and `humor_style` (the kind of humor, up to two). Not added: `lexicon_flavor`,
   `world_building_mode`. Gone: `genre`, `stakes`, `spice` and every invented field.
2. **Scales are closed.** Each radar axis is a fixed ordered list, low to high.
3. **Tag lists are seeded, not frozen.** The vocabulary lives in a database table. Scouts
   see the approved tags and may propose a new one for a pick-several field.
4. **A discriminator agent decides on proposals**, not a person tag by tag. The owner sees
   a periodic digest and can remove a tag afterwards.
5. **Rules for every value.** Form is normalised: a value is compared case-, hyphen- and
   space-insensitively and the canonical tag is stored ("fast paced", "fast-paced" and
   "FAST-PACED" all become Fast-Paced; "3rd Person Limited" becomes Third-Person Limited).
   Content is rejected whole: names, parentheses, qualifiers and comparisons, punctuation
   beyond a hyphen, more than three words, and placeholders ("None", "Unknown", "N/A").
   Unknown field names are dropped. Nested JSON is not hoisted.
6. **Dropped tags**: Cozy, Romantic, Hard-Boiled, Polished, Character-Driven,
   Action-Driven. **Kept**: Unreliable Narrator, Ensemble Cast, and Linear (the owner sees
   it as a useful default; its spread is to be checked on a broader genre mix).
7. **Whimsical lives in `humor_style`**, defined as gentle, fanciful, playful comedy. It
   is not a tone tag. The non-comic sense is covered by the tone tag Playful.
8. **Every work gets its own absolute value.** The scout does not mention the author's
   other books. A field the evidence says nothing about stays empty.
9. **Author profiles** blend a scouted career-wide profile, worth two virtual works, with
   the author's tagged works (confirmed by the owner; the hard-switch alternative is
   described beside it for the record).
10. **Narrator styles stay.** `consistency` stays on the narrator. `production_quality`
    and `performance_type` describe a recording and attach to the audiobook edition.
11. **Radar scoring is even spacing**: scale index ÷ (steps − 1). Calibrated positions
    (option C) are dropped. Today's projection (A) survives only as an optional comparison
    in the trial.
12. **Web search is required, in two steps.** Research: a grounded factual question that
    must search and returns an evidence note with a verdict. Classify: an ungrounded call
    that maps only that note onto the vocabulary. No evidence, no tags. Narrators and
    audiobook editions are researched from listener and critic reviews.
13. **Merge rule: two of three.** Each evidence note is classified three times. A list
    tag is kept if at least two runs give it; a scale takes the median of the runs. Both
    numbers are named constants (`CLASSIFY_RUNS`, `MAJORITY_THRESHOLD`). The trial keeps
    reporting what AND and OR would have kept.
14. **Migration is a full re-scout.** Every existing style row and link is retired. Not in
    this PR.
15. **Evidence first, then memory for the gaps.** After research and classification, the
    model is asked without search for identity facts about the subject; code compares them
    with the research. If the model did not decline and the facts agree, a classification
    from memory fills only the fields evidence left empty. Evidence wins on any field it
    covers, with one exception for the grammatical person in `perspective`, where memory
    may add a person the evidence did not name (a book can be told in more than one). Every stored
    tag carries its provenance. Memory is never used for an audiobook's
    `production_quality`.
16. **Retry when the search does not fire**: up to two more research calls with a firmer
    instruction before recording "search did not fire".
17. **Thin results are re-scouted.** Each work records how many fields rest on evidence
    and when it was scouted; thin works are re-scouted after an interval, because new
    releases gain reviews. Design only in this PR.

## The vocabulary

The seed is `src/agentic_librarian/style_vocab/vocabulary.py`. The prompts, the validator
and later the migration all read it; the tables below are generated from it.

155 tags in all: 151 seeded by migration a7b8c9d0e1f2 and four `performance_type` tags
added by d0e1f2a3b4c5 (ADR-085).

### Works (and, derived, authors): 108 tags

Closed scales, one tag each, low → high.

| Field | Radar axis | Scale and definitions |
|---|---|---|
| `pacing` (4) | pace | **Slow-Burn**: Events build gradually over long stretches. · **Measured**: Steady and unhurried, without rush. · **Brisk**: Moves quickly with little lingering. · **Fast-Paced**: Constant forward drive and rapid scene turnover. |
| `prose_density` (5) | density | **Spare**: Few words and the barest detail. · **Lean**: Economical and clear. · **Balanced**: Neither stripped nor heavy. · **Dense**: Packed sentences that ask for slow reading. · **Ornate**: Elaborate, decorated sentences. |
| `thematic_depth` (4) | depth | **Light**: Written to entertain. · **Moderate**: Themes are present but secondary to the story. · **Weighty**: Serious themes sit at the centre. · **Philosophical**: Ideas and argument drive the book. |
| `interiority` (4) | inner_focus | **Plot-Focused**: External action with little inner life shown. · **Balanced Interiority**: Action and thought share the page. · **Introspective**: Frequent access to the characters' thoughts. · **Deeply Interior**: The narrative lives inside a mind. |
| `humor` (4) | humor | **Serious**: No intended humor. · **Occasional Humor**: Light moments in a serious book. · **Humorous**: Humor is a steady presence. · **Comedic**: Written to be funny throughout. |
| `emotional_distance` (5) | warmth | **Clinical**: Cold and observational. · **Detached**: Emotion is held at arm's length. · **Restrained**: Feeling is present but understated. · **Warm**: Affectionate toward its characters. · **Intimate**: Very close emotional access. |
| `lexicon` (4) | lexicon | **Plain**: Simple, common words. · **Everyday**: Contemporary conversational vocabulary. · **Elevated**: Literary, refined word choice. · **Erudite**: Learned or rare vocabulary that may need a dictionary. |
| `world_building` (4) | world_building | **Minimal**: The setting is barely sketched. · **Light-Touch**: Enough setting to ground the story. · **Immersive**: A richly realised setting. · **Expansive**: Extensive histories, systems and cultures. |

**`humor_style`**: up to 2, 8 seeded tags. The kind of humor, when the book has any. Leave empty for a Serious book.

| Tag | Definition |
|---|---|
| Dry | Understated and deadpan. |
| Witty | Clever wordplay. |
| Satirical | Mocks in order to criticise. |
| Slapstick | Physical and farcical. |
| Dark Humor | Jokes about grim subjects. |
| Snarky | Sarcastic narration or banter. |
| Absurdist | Comedy from the illogical. |
| Whimsical | Gentle, fanciful, playful comedy. |

**`perspective`**: up to 5, 10 seeded tags. Who tells the story and through how many viewpoints. A book told in more than one person gets each. Counted in the style cloud. The maximum is five so that two grammatical persons, one viewpoint count and the two modifiers (Unreliable Narrator, Present Tense) all fit.

| Tag | Definition |
|---|---|
| First-Person | Told as I. |
| Second-Person | Told as you. |
| Third-Person Limited | Third person, confined to one character's view at a time. |
| Third-Person Omniscient | An all-knowing narrator. |
| Single POV | One viewpoint character throughout. |
| Dual POV | Two alternating viewpoint characters. |
| Rotating POVs | Three or more viewpoint characters in turn. |
| Ensemble Cast | Many viewpoints with no single lead. |
| Unreliable Narrator | The narrator's account cannot be fully trusted. |
| Present Tense | Narrated in the present tense. |

**`narrative_structure`**: up to 3, 12 seeded tags. How the book is put together. Counted in the style cloud.

| Tag | Definition |
|---|---|
| Linear | Events in chronological order. |
| Nonlinear Timeline | Events told out of order. |
| Dual Timeline | Two time periods alternate. |
| Frame Story | A story told inside another. |
| Epistolary | Told through letters, diaries or similar. |
| Mixed Media | Includes documents, transcripts, articles or lists. |
| Interludes | Short breaks from the main thread. |
| Short Chapters | Many brief chapters. |
| Episodic | Self-contained episodes in sequence. |
| Braided Storylines | Separate plot lines that converge. |
| Story Collection | Separate stories in one volume. |
| Stream of Consciousness | An unfiltered flow of thought. |

**`tone`**: up to 3, 17 seeded tags. The attitude of the writing. Not the reader's mood, and not the genre. Counted in the style cloud.

| Tag | Definition |
|---|---|
| Dark | Dwells on grim or disturbing material. |
| Grim | Harsh and unsparing. |
| Atmospheric | A strong sense of place and mood. |
| Brooding | Darkly thoughtful. |
| Melancholic | Sadly reflective. |
| Elegiac | Mournful about loss. |
| Suspenseful | Sustained tension about what comes next. |
| Foreboding | A steady sense of coming harm. |
| Gritty | Rough, unglamorous realism. |
| Cynical | Distrustful of motives. |
| Irreverent | Mocks what others hold sacred. |
| Playful | Light and teasing. |
| Hopeful | Expects good outcomes. |
| Heroic | Celebrates courage. |
| Nostalgic | Fond of a past time. |
| Earnest | Sincere, without irony. |
| Emotionally Intense | High emotional pressure. |

**`style`**: up to 3, 18 seeded tags. The manner of the prose. Counted in the style cloud.

| Tag | Definition |
|---|---|
| Lyrical | Musical, graceful sentences. |
| Flowery Prose | Showy, decorative phrasing. |
| Transparent Prose | Language that does not draw attention to itself. |
| Utilitarian Grammar | Functional sentences that serve the plot. |
| Detailed Imagery | Rich sensory description. |
| Cinematic | Reads like scenes on a screen. |
| Minimalist | Very few words, with much left unsaid. |
| Conversational | Sounds like natural speech. |
| Journalistic | Plain and factual, like reporting. |
| Scholarly | Academic in manner. |
| Aphoristic | Brief, quotable statements. |
| Figurative | Heavy use of metaphor and simile. |
| Rhythmic | A strong cadence. |
| Punchy | Short, forceful sentences. |
| Discursive | Wanders through tangents. |
| Fragmentary | Built from incomplete pieces. |
| Experimental | Breaks conventional form. |
| Formal | Follows conventional, official standards. |

**`dialogue_style`**: up to 2, 9 seeded tags. How the characters talk. Counted in the style cloud.

| Tag | Definition |
|---|---|
| Naturalistic | Sounds like real people talking. |
| Witty Banter | Quick, clever exchanges. |
| Dialogue-Heavy | Much of the book is conversation. |
| Sparse Dialogue | Little conversation; narration carries the book. |
| Terse | Short, clipped exchanges. |
| Formal Dialogue | Characters speak in a formal register. |
| Stylized Dialogue | Deliberately heightened or theatrical speech. |
| Distinct Character Voices | Each character speaks recognisably. |
| Subtext-Heavy | Meaning sits under what is said. |

### Narrators: 34 tags

Closed scales, one tag each, low → high.

| Field | Radar axis | Scale and definitions |
|---|---|---|
| `pacing` (4) | — | **Slow-Paced**: Deliberately slow. · **Measured**: Even and unhurried. · **Brisk**: Quick and energetic. · **Rapid-Fire**: Very fast. |
| `voice_differentiation` (4) | — | **Unvoiced Reading**: One voice for everything. · **Partially Voiced**: Main characters are distinct; the rest sound alike. · **Fully Voiced**: Every character has a distinct voice. · **Diverse Voices**: A very wide cast of clearly different voices. |
| `gender_range` (2) | — | **Own-Gender Focus**: Characters of other genders are lightly differentiated. · **Cross-Gender Voices**: Characters of other genders are performed distinctly. |
| `consistency` (3) | — | **Uneven**: Voices or tone drift within a book. · **Steady**: Voices and tone hold across a book. · **Unwavering**: Voices and tone hold across a long series. |

**`accent_dialect`**: up to 2, 5 seeded tags. How the narrator uses accents. Never name a country, region or language.

| Tag | Definition |
|---|---|
| Neutral Accent | No marked regional accent. |
| Native Accent | Reads in a marked accent of their own. |
| Multiple Accents | Performs several accents. |
| Character Dialects | Gives characters regional dialects. |
| Multilingual | Performs in more than one language. |

**`pitch_tone`**: up to 2, 8 seeded tags. The register and texture of the voice.

| Tag | Definition |
|---|---|
| Deep Voice | A low register. |
| Mid-Range Voice | A middle register. |
| Light Voice | A high or light register. |
| Warm Timbre | Soft and rounded. |
| Gravelly | Rough-textured. |
| Smooth | Silky and even. |
| Crisp | Sharp articulation. |
| Resonant | Full and booming. |

**`emotional_range`**: up to 2, 8 seeded tags. The manner of delivery.

| Tag | Definition |
|---|---|
| Understated | Low-key. |
| Deadpan | Flat, for comic effect. |
| Expressive | Emotion is clearly voiced. |
| Theatrical | Large and dramatic. |
| Intimate | Close and confiding. |
| Conversational | Like talking to a friend. |
| Authoritative | Confident and commanding. |
| Energetic | Lively, with high energy. |

### Audiobook editions: 13 tags

Closed scales, one tag each, low → high.

| Field | Radar axis | Scale and definitions |
|---|---|---|
| `production_quality` (3) | — | **Rough Audio**: Noticeable noise, edits or level changes. · **Clean Audio**: No distracting technical faults. · **Studio Polish**: High-end recording and mastering. |

**`performance_type`**: up to 4, 10 tags, a CLOSED list (no proposals; owner, 2026-12-13). How this recording is cast and produced.

| Tag | Definition |
|---|---|
| Solo Narration | One narrator for the whole book. |
| Dual Narration | Two narrators split sections by viewpoint. |
| Duet Narration | Each narrator voices their own character throughout. |
| Full Cast | A voice actor for each character. |
| Read by Author | The author narrates. |
| Sound Design | Music or sound effects. |
| Multicast | Three or more narrators share the book, without a voice for each character. |
| Dramatized | The book adapted into a script and performed as an audio drama. |
| AI Narration | A synthetic or AI-generated voice. |
| Abridged | A shortened version of the text. |

Notes on the seed:

- `emotional_distance` keeps its name and runs cold to warm, which is what the radar's
  `warmth` axis already assumes.
- A book whose pace changes gets its dominant pace. There is no "variable" step.
- Accent tags are generic on purpose (Native Accent, Multiple Accents) so no place name
  enters a value.
- `humor_style` is not counted in the style cloud in the seed. See open questions.

## The scout: research, classify, then memory for the gaps

Code: `style_vocab/research.py` (research prompts and the evidence gate),
`style_vocab/prompts.py` (classify prompt), `style_vocab/memory.py` (memory probe, gate and
memory prompt), `style_vocab/merge.py` (majority merge, provenance, coverage) and
`style_vocab/scout.py` (`EvidenceStyleScout`, which makes the calls). `StyleScout` in
`scouts/metadata_scout.py`, which production enrichment calls, is not touched by this PR.

The steps for one subject:

1. Research, grounded. Retried while the search does not fire.
2. Evidence gate. Fails: record "not enough evidence" and stop.
3. Classify the note, ungrounded, three times. Merge by majority.
4. Probe memory, ungrounded, for identity facts.
5. Memory gate: compare the probe with the research, in code.
6. If the gate passed, classify from memory the fields evidence left empty.
7. Store every tag with its provenance, and the coverage counts.

### Step one: research (grounded)

A factual question, worded so the search tool fires: "Search the web and report what
reviews, publisher copy and reader discussion say about how this book is written." It asks
the model to confirm identity first (publication date and series) and then to report, line
by line, only what the sources say about point of view, tense, structure, prose, pace,
vocabulary, tone, humor, dialogue, interior thought, emotional closeness, weight of
themes, and setting detail. Where the sources say nothing it must write "not found". It
ends with two fixed lines:

```
VERIFIED: true or false
SOURCES: the number of distinct web pages you actually drew on
```

The prompt contains no tag list and no request for JSON, because a prompt that looks like
a classification task is what stopped the search in the first trial.

The footer also asks for identity facts on fixed lines, which the memory gate compares
later: `YEAR`, `SERIES` and `SERIES_POSITION` for a work; `KNOWN_WORKS` (up to five titles
with years) for an author; `KNOWN_RECORDINGS` for a narrator.

**Retry.** When the provider reports that no search ran, the same prompt is sent again
with a firmer first line ("You MUST run web searches for this request…"), up to
`RESEARCH_RETRIES = 2` more times. Only then is "search did not fire" recorded. The note
keeps the number of calls it took. A provider that cannot report its searches is not
retried, because a retry could not show anything new.

**Narrators and audiobook editions** get a wider aperture. The narrator prompt asks what
listeners and critics say about the narrator across several titles; the edition prompt
asks about the one recording. Both name the places to look: Audible listings and listener
reviews, AudioFile Magazine, Libro.fm, r/audiobooks and similar. `consistency` and
`production_quality` may be reported only when reviews say something about them.

### The evidence gate

`GeminiGroundedLLM.generate_with_grounding(prompt)` is a new, additive method that returns
the text together with the provider's own record of the call: the search queries
(`grounding_metadata.web_search_queries`) and the distinct source URLs
(`grounding_metadata.grounding_chunks[].web.uri`). `generate` is unchanged. Those field
names were checked against the installed google-genai 2.34 types (`GroundingMetadata`,
`GroundingChunk`, `GroundingChunkWeb`); the Context7 documentation confirmed
`Candidate.grounding_metadata` but did not list its fields.

A research note may be classified only when all of these hold:

| Condition | Source of truth |
|---|---|
| A search ran | The provider's query list is not empty |
| The subject was verified | The note's `VERIFIED: true` line. A missing line counts as unverified |
| At least one source was used | The provider's source count; the model's own `SOURCES:` number is used only when the provider reports none |

Otherwise the item is recorded as **not enough evidence** with the reason ("search did not
fire", "not verified", "no verdict line", "no sources") and nothing is classified or
stored. A confident note with no search behind it is exactly the failure the first trial
found, and it is refused whatever its text says.

The Claude backend has no grounding record today. For it the search state is "unknown",
not "did not fire": the gate then relies on the note's own two lines. This is weaker, and
the trial report counts such notes separately. Running the redesigned scout in production
on the Claude backend should wait for an equivalent record.

### Step two: classify (ungrounded)

The classify prompt contains the rules, the fields with every approved tag and its
definition, and the evidence note. It does not contain the title, the author or the
narrator, so the model cannot tag from reputation. Its first rules are:

- use only the evidence note;
- if the note says nothing about a field, or says "not found", leave the field empty. An
  empty field is a correct answer; a guess is not.

The answer is a raw JSON object, parsed by `_safe_extract_json` and checked by the
validator. Empty fields are expected and are not a failure: a small book with three
reviews will often have nothing said about its lexicon.

### Merging the three runs

`merge.merge_runs`. A list tag is kept when at least `MAJORITY_THRESHOLD = 2` of
`CLASSIFY_RUNS = 3` runs give it, most-agreed first, capped at the field's maximum. A scale
takes the median position of the runs that answered (the lower middle of two), and stays
empty when fewer than two answered. A proposed new tag needs two runs as well, and takes
only the room accepted tags leave. If a run fails to parse, the remaining runs still need
two in agreement, so a single surviving run stores nothing.

### Memory gate

Memory is what invented tags in the first trial, so it is admitted only for a subject the
model demonstrably knows.

**The probe** is an ungrounded question that says "do not search, and do not guess" and
makes declining a valid answer (`KNOWN: false`). It asks for the same fixed lines the
research footer has, plus a free-text `DETAIL` (protagonist or setting). It is not told the
series or the narrators, because those are what is being checked.

**The gate** (`memory.memory_gate`) is code, not a third model call:

| Subject | Passes when |
|---|---|
| Work | The model did not decline; its year is within one of the research year; and the series matches (same name after dropping articles and words like "series" and "trilogy", or both say none). A stated position must match when both give one |
| Author | The model did not decline; at least two of the titles it names appear in the research (in its `KNOWN_WORKS` line or its text); and no shared title's year differs by more than one |
| Narrator | The same, with recordings and no years |
| Audiobook edition | The model did not decline and names at least one of the catalog's narrators for that recording |

It fails closed: no verified research, a failed probe, a missing `KNOWN` line, or a year
or series line missing on either side all fail. Cases from round two, kept as unit tests:
the model declined both new releases (fail); it placed a real book in the wrong series
(fail); a well-known series book and a well-known standalone whose facts agree pass.

Residuals of the gate:

- Agreement on year and series shows the model knows *of* the book. It does not prove it
  remembers how the book is written. That is why memory tags carry their provenance.
- `DETAIL` is shown in the trial report for a human to read; code does not compare it.
- Failing closed costs coverage. A book whose series is named differently by the two
  sources ("Cosmere" against a sub-series name) fails though the model knows it. The
  trial report lists gate failures by reason so this can be seen.
- Two shared titles is a low bar for a famous author or narrator.

### Memory classification

`memory.build_memory_classify_prompt`. It names the subject, offers only the approved tags
of the fields asked about, forbids new tags, and says to leave a field empty when unsure.
In production it is asked only about the fields evidence left empty. In the trial it is
asked about every allowed field, so evidence and memory can be compared where both
answered.

Fields memory may never fill: an edition's `production_quality` and a narrator's
`consistency`. Both are judgements about recordings that only listener and critic reviews
can support. (The owner named `production_quality`; `consistency` is excluded on the same
reasoning and is listed under open questions.)

### Combining evidence and memory

`merge.combine`:

- A field with an approved evidence tag keeps its evidence tags. Memory adds nothing to it.
- A field with no approved evidence tag takes memory's tags, marked `memory`. A proposal
  does not count as covering a field, since nothing reads it yet.
- Memory's tags must be approved tags. Memory cannot propose.

**The one exception: grammatical person.** A book can be written in more than one
grammatical person (one well-known novel alternates first and second person), reviews
often omit the person or get it wrong, and memory is often right about it. So nothing is
settled silently and nothing is hidden:

- If memory names a person (First-Person, Second-Person, Third-Person Limited,
  Third-Person Omniscient) that the evidence did not, it is **added beside** the evidence's
  tags, marked `memory`. Both are stored and both are read. This holds whether the
  evidence named a different person or no person at all.
- If evidence names no tense, memory may add Present Tense.
- Memory's additions take only the room the field maximum leaves, and they come before
  any proposed tag, because a proposal is invisible and must not crowd out a visible fact.
- The rest of the field (Rotating POVs and so on) is evidence's alone.

There is no `disputed` state anywhere. Where the two sources named different persons the
merge records it (`MergedStyle.person_differences`) so the trial report can list those
works, but that list changes nothing about what is stored or read. Round two's
second-person novel is the case in point: under this rule it carries Third-Person Limited
from evidence and Second-Person from memory, and a reader of the provenance can see which
is which.

### Structured output

`GroundedLLM.generate` returns text and has no schema parameter; this PR does not change
it. The classify call is ungrounded, so a schema-constrained call (`response_schema` with
`response_mime_type="application/json"`) is possible there and is a reasonable follow-up.
It would not replace the validator: a schema cannot express the name rule, form
normalisation or proposals.

### Cost shape

Per subject: one grounded research call (up to three when the search has to be demanded),
three ungrounded classification calls, one ungrounded probe, and one ungrounded memory
classification when the gate passes. The research call carries the search cost and most of
the output tokens; the others are short. The trial report separates research, classify,
probe and memory.

## Validation rules

Code: `style_vocab/validation.py`, `validate_scout_output(raw, entity, known_names)`. It
returns accepted tags per field, proposed new tags per field, every rejection with the rule
that rejected it, every value whose form was normalised, and the `provenance` of the
answer it validated (`evidence` or `memory`, passed in by the caller). It is pure: no
database, no network.

### Form is normalised

A value is matched against the field's tags by a comparison key: lower case, hyphens
treated as spaces, runs of spaces collapsed, and "1st", "2nd", "3rd", "4th" and the digits
1 to 4 spelled out. A match stores the vocabulary's canonical spelling.

| Written | Stored |
|---|---|
| `fast paced`, `fast-paced`, `FAST-PACED`, `Fast  Paced` | Fast-Paced |
| `3rd Person Limited`, `3rd-person limited` | Third-Person Limited |
| `1st person` | First-Person |
| `rotating povs` | Rotating POVs |
| `Stream Of Consciousness` | Stream of Consciousness |

A new tag (a proposal) is stored in Title Case with single spaces, whatever case it
arrived in. Digits are spelled out only when the result is a known tag; they never create
a new one, so "5 Rotating POVs" is rejected. A spelling difference is not a form
difference: "Non-Linear Timeline" does not match Nonlinear Timeline and becomes a proposal
for the discriminator to alias.

Normalisation is recorded per value and shown in the trial report. It is not a rejection.

### Content is rejected

Checks on the response and its keys:

| Rule | Rejects | Effect |
|---|---|---|
| `not_an_object` | A response that is not a JSON object | Whole response |
| `unknown_field` | A key outside the entity's field set. Covers `genre`, `stakes`, `spice`, author names used as keys, and a correct field name in the wrong case | The key and everything under it. Nested keys are not hoisted |
| `nested_value` | An object, or a list containing objects or lists, as a field's value | The field |
| `wrong_type` | A number or boolean where a tag belongs | The field |
| `cardinality` | More tags than the field allows (more than one on a scale) | The whole field. Choosing which to keep would be a repair |

Checks on each value that is not a known tag, in this order. The first one broken is the
rule counted in reports; all broken rules are recorded.

| Rule | Rejects | Example |
|---|---|---|
| `placeholder` | A value that means "no answer" | `None`, `Unknown`, `N/A` |
| `parentheses` | Any round, square or curly bracket | `Dark (Mostly)` |
| `digits` | Any digit | `5 Rotating POVs` |
| `punctuation` | Anything other than letters, spaces and hyphens | `Dark, Gritty`; an em dash; an apostrophe |
| `word_count` | Fewer than one or more than three words; a word with more than one hyphen | `One Two Three Four` |
| `qualifier` | A hedge or comparison word: than, usually, somewhat, baseline, mostly, often, sometimes, typical, more, less, very, rather, not, and others in `QUALIFIER_WORDS` | `Somewhat Dark` |
| `name` | A word from the entity's title, series, author or narrator names; a place or nationality word; a "-Focused / -Style / -Esque" compound whose first part is not a vocabulary word | `Erica-Focused`, `British Accent` |
| `not_in_scale` | A well-formed value that is not a step of the scale | `Glacial` for `pacing` |
| `rejected_tag` | A tag that was removed with no alias | |

What happens to a value that passes:

- It matches an approved tag: **accepted**, in canonical spelling.
- It matches a removed tag that has an alias: the alias target is **accepted**.
- The field is pick-several and the value is new: **proposed**.
- The field is a scale: only the first case exists.

What is tolerated, because it carries no content: a one-item list where a single tag is
expected and a bare string where a list is expected; `null`, `""` and `[]` as "no answer";
the same tag twice in a list.

A known tag is not name-checked. A title such as "Dark Matter" must not veto the tone tag
Dark, so words already in the vocabulary are never treated as names.

The seed itself is held to the strict form (Title Case, single spaces) by a unit test, and
another test checks that no two tags of a field share a comparison key.

Real production values and the rule each one breaks first (all are unit tests):

| Value | Rule |
|---|---|
| "3rd person limited, five rotating POVs — each chapter anchored to one of five distinct protagonists (Anton, Hassan, Jude, Ephyra, Beru)" | `parentheses` (also digits, punctuation, word count) |
| "darker than baseline" | `qualifier` |
| "Erica-focused" | `name` |
| "none (or unintentional, not a primary characteristic of thrillers)" | `parentheses` (also punctuation, word count, qualifier) |
| `{"James Patterson": {"pacing": "Fast-Paced"}}` | `unknown_field`; `pacing` stays empty |

**Residual.** Name detection is a heuristic. A character name the catalog does not hold,
with no tell-tale suffix ("Kaladin Chapters"), passes the validator as a proposal. It is
then invisible to every consumer until the discriminator accepts it, and the
discriminator's brief includes refusing names. The place-word list is short and not
exhaustive.

## Approval workflow

### Statuses

A vocabulary row has one status.

| Status | Meaning | Seen by consumers |
|---|---|---|
| `approved` | Seeded, or accepted by the discriminator | Yes |
| `proposed` | Passed the content rules; waiting for the discriminator | No |
| `rejected` | Refused by the discriminator, or removed by the owner. May carry `alias_to` | No. With an alias, the same suggestion resolves to the alias target |

### Stage one: the scout proposes

The classify prompt lists the approved tags of each field with their definitions. For a
pick-several field it may add one tag of its own when the evidence describes a quality no
listed tag fits. The validator applies the content and name rules. A proposal that passes
is stored as a `proposed` vocabulary row (or reuses the existing row for that field and
name) and is linked to the work. The link exists from that moment; it is simply not read.

### Stage two: the discriminator decides

For each `proposed` row the discriminator agent receives:

- the field, its description and its approved tags with definitions;
- the proposal and the titles of up to five works that suggested it;
- an exact and an alias lookup in the vocabulary;
- the proposal's nearest approved tags **in the same field** by embedding, with distances
  (see the next section);
- a web search tool, to check whether the proposal is a recognised term for writing style
  (or narration style, for narrator and edition fields). Given the first trial's finding,
  this check must be worded as a factual question and must confirm from the provider's
  record that the search ran.

It returns one of three decisions with a one-line reason:

| Decision | Effect |
|---|---|
| `accept` | Status becomes `approved`. Existing links become visible at once; no re-scout. The tag is embedded, gets a definition (written by the discriminator, one line), and appears in the next classify prompt |
| `alias` (to an approved tag in the same field) | Status becomes `rejected` with `alias_to` set. Existing links are re-pointed at the target (dropping any that would duplicate one the work already has). The same suggestion resolves automatically next time |
| `reject` | Status becomes `rejected`, no alias. Links stay but are never read. The validator refuses the same suggestion next time |

The discriminator may never add, remove or reorder a scale step, never alias across
fields, and never accept a value that contains a name. Its output is validated: an `alias`
whose target is not an approved tag of the same field is treated as a failure.

### The role of embedding distance

Embedding distance is the first stage of the discriminator's evidence, as it is for
tropes, but it is evidence only.

- It is computed **within one field**. A `tone` proposal is compared with `tone` tags.
- Both sides are short and built the same way: "field: Tag — definition" for approved
  tags, "field: Tag" for a proposal. Paragraphs are never compared.
- A proposal very close to an existing tag is presented to the discriminator as a likely
  alias. One far from everything is presented as likely novel.
- The discriminator makes the decision in every case. Distance alone never links, merges
  or aliases anything, and no threshold triggers an automatic outcome.

Embeddings have one other use, on the read side: mapping a reader's free-text request
("something wry and fast") to tags for search. They are no longer used for the radar.

### Audit fields

Every decision is recorded on the row and in an append-only decisions table:

- `decided_by`: `seed`, `discriminator` or `owner`;
- `decided_at`;
- `decision`: accept, alias, reject, remove;
- `reason`: one line;
- `alias_to`, when set;
- for the discriminator: model name, the nearest tags and distances it was shown, and the
  search queries the provider reports it ran.

### Digest and removal

A periodic digest email goes to the operator address the app already uses for access
requests (the `ACCESS_REQUEST_NOTIFY_TO` setting, sent through the existing Resend SMTP
configuration in `access/mailer.py`; no address is written in the repo). It lists each tag
accepted since the last digest with its field, the discriminator's reason and the number
of distinct works that carry it, and separately the aliases and rejections.

The owner can remove an accepted tag afterwards with an operator command. Removal sets the
status to `rejected`, optionally with an alias, with `decided_by = owner`:

- without an alias the tag's links stop being read at once (they are kept, so a mistaken
  removal can be undone by re-approving);
- with an alias the links are re-pointed at the target.

Seeded tags are removed the same way. A removed tag disappears from the next classify
prompt.

### Cost and failure behaviour

- **Cost per proposal** (estimate, not measured): one grounded model call of about 1,500
  input tokens and under 200 output tokens, plus one embedding: on the order of one cent,
  going by the project's working figure of roughly 0.7 cents per chat turn. A tag is
  decided once, however many works suggest it. The trial report gives the number of
  distinct proposals in the sample, from which the full-catalog count can be projected.
- **Discriminator unavailable** (quota, network, malformed output, or its search did not
  fire): the tag stays `proposed` and invisible. Enrichment of the work is not blocked and
  not retried for this reason. A sweep retries `proposed` rows later. Nothing is accepted
  by default.
- **Runaway proposals**: the prompt allows one new tag per field per call. The validator
  does not enforce that number; it enforces the field maximum, which bounds proposals at
  two or three per field. The trial's proposal rate will show whether a hard limit of one
  is needed.

### Follow-up, outside this work: the same discriminator for tropes

The owner wants tropes to get the same second stage, after the existing embedding-distance
check in `TropeManager.standardize_trope` (which today auto-links at 0.85). That is a
separate piece of work. What would be shared: the discriminator agent and its three-way
decision, the statuses and audit fields, the digest, and the removal command. What differs:
tropes have no fields and no closed scales, the trope vocabulary is open, and the existing
automatic link would have to become a suggestion.

## Data model

New tables. Names are proposals for the migration PR.

**`style_vocabulary`**

| Column | Notes |
|---|---|
| `id` | UUID primary key |
| `entity` | `book` (shared by works and authors), `narrator`, or `edition` |
| `field` | e.g. `pacing`, `tone` |
| `name` | The tag, canonical spelling |
| `match_key` | The form-insensitive comparison key of `name` |
| `definition` | One line |
| `kind` | `scale` or `tag` |
| `position` | Scale step, 0-based; NULL for tags. The radar score is `position` ÷ (steps − 1) |
| `status` | `approved`, `proposed`, `rejected` |
| `alias_to` | FK to `style_vocabulary.id`; same entity and field |
| `embedding` | Vector(1536) of "field: Tag — definition" |
| `decided_by`, `decided_at`, `reason` | Audit |

Constraints: unique (`entity`, `field`, `match_key`), so two spellings of one tag cannot
both exist; unique (`entity`, `field`, `position`) where `position` is not NULL; a check
that `name` contains only letters, spaces and hyphens; a check that a `scale` row is never
`proposed`. The unique constraint **supersedes #178**: there is no (category, name) pair
left to constrain, because a tag belongs to a field.

**`style_vocabulary_decisions`**: append-only audit log (vocabulary id, decision,
decided_by, decided_at, reason, alias_to, evidence JSON).

**Link tables**, one per owner, each (owner id, `vocabulary_id`) with both columns in the
primary key and a foreign key to `style_vocabulary`. Every link row also has:

- `provenance`: `evidence` or `memory`, NOT NULL. Memory tags can then be down-weighted in
  matching, shown differently, or deleted in one statement, with no re-scout.

There is no `disputed` column (see "The one exception" above).

The tables:

- `work_style_tags` (`work_id`)
- `narrator_style_tags` (`narrator_id`): pacing, voice differentiation, gender range,
  consistency, accent, pitch and tone, emotional range
- `edition_style_tags` (`edition_id`): `production_quality` and `performance_type`
- `author_scouted_style_tags` (`author_id`): the author's directly scouted profile

There is no free-text column anywhere on these tables, so no code path can write free text
as a style. The field is not repeated on the link: it comes from the vocabulary row, which
ends the "one style row under five fields" problem. A scale field's "one per owner" rule
is enforced in the write path, which replaces an owner's links for a field in one
transaction (re-scouting must replace, not add).

**Evidence record.** One row per scouted entity in `style_evidence`:

| Column | Notes |
|---|---|
| entity type and id | |
| `scouted_at` | When this scout ran |
| `research_attempts`, `search_queries`, `source_count`, `verified` | From the research note |
| `outcome` | `tagged` or `not_enough_evidence`, with the reason |
| `memory_gate` | `passed`, `failed` with the reason, or `not_asked` |
| `evidence_fields`, `memory_fields`, `empty_fields` | The coverage counts |
| note text | Kept for a period, for audit |

**Thin results and re-scouting** (design only; no scheduler in this PR). A scouted entity
is **thin** when fewer than `THIN_EVIDENCE_FIELDS = 5` of its fields rest on web evidence
(of 14 for a work). Memory fills do not make it less thin: thin is a statement about
evidence. A `not_enough_evidence` outcome is the limiting case.

A periodic sweep re-scouts thin entities whose `scouted_at` is older than an interval:

| Case | Interval |
|---|---|
| Thin, and published within the last year | 30 days |
| Thin, older | 180 days |
| `not_enough_evidence` because the search did not fire | 7 days (a provider problem, not a lack of reviews) |
| Not thin | Never, unless the vocabulary changes |

A re-scout replaces the entity's evidence tags. Memory tags on a field are replaced the
moment evidence covers that field. The sweep is bounded per run so it cannot exhaust a daily quota, and it is the
same code path as the first scout. The intervals are proposals (open question).

**Edition-level link.** `production_quality` and `performance_type` describe one
recording: the same narrator appears in solo and full-cast productions, and recording
quality belongs to a release. They link to `editions` rows whose format is an audiobook.
`consistency` stays on the narrator because it describes the performer across recordings.
The edition scout runs where narrator scouting runs today, when an audiobook edition is
completed. The future audiobook-preference feature reads narrator tags through
`edition_narrators` and edition tags directly.

**Author profiles** are stored in two parts so the blend can be recomputed and the parts
compared: the scouted profile in `author_scouted_style_tags`, and the blended result in
`author_style_tags` (`author_id`, `vocabulary_id`), recomputed whenever one of the author's
works changes tags or the scouted profile is refreshed. The works-only values need no
table: they are a function of `work_style_tags`.

The existing `styles`, `author_styles`, `work_styles` and `narrator_styles` tables are
retired by the migration, not altered.

## Consumer changes

All consumers read `approved` vocabulary rows, of either provenance.
Whether memory tags are weighted below evidence tags in matching is open; the
`provenance` column makes either choice a query change.

| Consumer | Today | Change |
|---|---|---|
| Catalog search, style arm (`mcp/server.py`) | Embeds the request, takes the 20 nearest style rows of any category, ranks works by the **minimum distance** of any of their styles | Map the request to approved book tags (nearest tag per field by embedding, or exact tags when the Analyst is given the list), then score each work by **tag overlap**: the sum over matched tags of the match weight. With shared tags, minimum distance ties across hundreds of works and the `LIMIT` cuts arbitrarily; overlap does not. Narrator and edition tags are excluded from this arm. A work with no evidence has no style tags and simply does not score on this arm |
| Negative targets | Minimum distance to `exclude_styles` | Same mapping to tags; a work carrying an excluded tag is penalised |
| To Read ranking (`_vibe_score`) | Dot product with the mean of the work's and author's style embeddings | Same maths over the work's approved tag embeddings |
| `get_work_details` | `{field: one style name}`; work overrides author | `{field: [tags]}`. A scale field is a one-item list. No author overlay: every work has its own values, and an empty field is reported as empty |
| Analysis radar | Projects each stored style embedding onto an anchor pair at page load; needs an API key | Averages `position ÷ (steps − 1)` over the reader's works. No embedding, no API key, deterministic. The anchors and the embedder path in `api/analysis_style.py` can be deleted |
| Analysis style cloud | Counts one value per field per work | Counts **every** tag of `tone`, `style`, `dialogue_style`, `perspective` and `narrative_structure`. Labels need no `.title()` |
| `GET /api/works` | `styles: [{attribute, name}]` | Same shape, one entry per tag |
| Analyst and Critic prompts | Free-text style targets | Optionally given the approved tag list so targets are exact tags (open question) |
| Maintenance tools (`dedup_backfill`, `contributor_dedup`, `concurrent_create_audit`) | Handle the old tables | Updated or have their style paths removed in the migration PR |

### Radar scoring

The radar score of a scale tag is its index divided by (steps − 1): Slow-Burn 0, Measured
⅓, Brisk ⅔, Fast-Paced 1. Every reader's radar will shift at the switch, because today's
values come from projecting paragraphs.

Option C (project each tag's embedding onto the anchor pair once, and store the result)
was tried in the first trial and dropped: it put steps out of order on three of the eight
axes, which contradicts the scale it is meant to calibrate. Option A (today's projection
of the stored text) remains in the trial behind `--radar-a`, only to show old against new
for the sampled works.

## Author profiles

Code: `style_vocab/derive.py`. Confirmed by the owner. The blend reads stored tags of
either provenance.

**The rule: blend, with the scouted profile as a prior.** Every author gets one directly
scouted, career-wide profile (research + classify, same vocabulary). The effective profile
treats it as a prior worth a fixed number of virtual works, `PRIOR_WORKS = 2`, and blends
it with the author's tagged works:

- **Scale fields**: the median over the works' positions plus the scouted position counted
  twice. **Tie rule**: with an even count the median falls between two positions; the lower
  of the two middle positions is used, so the result is always a real step.
- **Pick-several fields**: a tag's share is (works carrying it + 2 if the scouted profile
  has it) ÷ (works + 2). Tags with a share of at least 0.5 are kept, most common first,
  capped at the field's maximum.

A worked example. The scouted profile says Slow-Burn and Hopeful; the author's books in
the catalog are all Fast-Paced and Dark.

| Tagged works | Pace | Tone |
|---|---|---|
| 0 | Slow-Burn | Hopeful |
| 1 | Slow-Burn | Hopeful |
| 2 | Slow-Burn (two against two; lower middle) | Dark, Hopeful |
| 3 | Fast-Paced | Dark |
| 6 | Fast-Paced | Dark |

So a one-book author is mostly the scouted view, and as books arrive the catalog takes
over, with no cliff. The scouted profile and the works' tags are stored separately; the
blend is recomputed when a work's tags change.

**The alternative: a hard switch.** Use the works-only profile, and while an author has
fewer than three tagged works mark it thin and use the scouted profile in its place. It is
simpler to explain, but an author's profile jumps when the third book arrives, and the
scouted view is then discarded entirely even when it rests on far more evidence than three
catalog entries. `derive.author_profile` implements it for comparison.

The trial shows, for every author with a tagged work or a scouted profile, the scouted,
works-only and blended profiles side by side, names what the hard switch would have used,
and flags the fields where scouted and works-only differ by two or more scale steps or
share no list tag. Those flags are where the two sources really disagree, and reading
them is how the owner can judge the prior's weight.

## Migration (later PR): plan → report → apply

Not built here. Shape, following the project's rules for destructive data operations:

1. **Schema**: create the new tables beside the old ones and seed `style_vocabulary` from
   `vocabulary.py`. Nothing reads them yet.
2. **Plan**: list every work, author, narrator and audiobook edition to scout, by id.
   Persist the list.
3. **Re-scout** from the plan with research then classify, writing only to the new tables.
   Each entity is researched once. Rejections and "not enough evidence" outcomes are
   logged with the entity id. This is resumable and idempotent: a re-run replaces an
   entity's links.
4. **Report**: coverage per field, the not-enough-evidence list, rejection counts by rule,
   proposals and discriminator decisions, and a before/after radar for a test reading
   history. This is what the owner approves.
5. **Apply**: switch consumers to the new tables in one release. The old tables are kept,
   unread, for a stated period, then dropped from a persisted id list in a separate step
   that refuses if the counts have drifted from the report.

Old rows are not mapped. Only 59 are clean tags, and mapping cannot repair a link that was
attached to the wrong book. The operator tooling must be rehearsed against the
pre-migration schema (CLAUDE.md rule 11).

Estimated size: about 1,200 works, 700 authors, 110 narrators and the audiobook editions,
one research call and one to three classification calls each. The second trial's token
counts, split by phase, replace the earlier $10–25 guess.

## The sample trial (round three)

`scripts/style_trial.py` (logic in `style_vocab/trial.py`). It reads a JSON file, runs the
two-step scout, validates, and writes `style_trial_<UTC timestamp>.md` and `.json`, so a
later run never overwrites an earlier report. It opens no database session. The
usage-metering hook, which would write a `usage` row, is redirected into the report for
the length of the run.

For each item: one research call (retried if the search does not fire); if the evidence
gate passes, three classification runs of that one note, merged two-of-three; then a
memory probe and the memory gate; and if that passes, one memory classification. In the
trial the memory classification covers every allowed field, so that evidence and memory
can be compared where both answered; what is reported as "stored" still follows the
production rule. For the first five works the research is done a second time and that
second note classified once, to measure how much the research step itself varies.

### Input

```json
{
  "works": [
    {"title": "…", "authors": ["…"], "series": null, "genre": "fantasy", "narrators": ["…"],
     "current_styles": {"pacing": "old stored text", "tone": "…"}}
  ],
  "authors":   [{"name": "…", "current_styles": {"pacing": "…"}}],
  "narrators": [{"name": "…", "current_styles": {"pacing": "…"}}]
}
```

Only `title` (works) and `name` (authors, narrators) are required. **To add a work by
hand**, such as a new release that is not in the catalog, append an object with `title`
and `authors` to `works` (and `narrators` to have its audiobook scouted too). A work that
lists narrators is also scouted as an audiobook edition. Other top-level keys, such as the
`sample_summary` the query adds, are ignored.

### SQL for the input file

Read-only, catalog tables only (`works`, `authors`, `work_contributors`, `editions`,
`edition_narrators`, `narrators`, `styles` and the three style link tables). No reader
table is touched. It returns one row holding the whole JSON document.

How the 30 works are chosen:

- Each styled work gets one genre bucket from its `genres` array, first match wins:
  poetry, non-fiction, horror, young adult, romance, mystery/thriller, science fiction,
  fantasy, literary fiction, other.
- No more than two works per author: a work is a candidate only if it is among the top two
  of every one of its authors (worst stored rows first, then narrated works).
- The 8 candidates with the worst stored values (most values with parentheses or
  comparison wording, then most text) are taken first.
- The other 22 are dealt round-robin across the genre buckets, narrated works first within
  a bucket, in a repeatable order (`md5(id)`). A bucket that already has works among the
  worst eight starts that many places back, so the total stays even.

The 20 authors are authors of the sampled works, those with two sampled works first. The
15 narrators are narrators of the sampled works. A work's `current_styles` is its own
value per field, else its author's, which is the overlay the Analysis page applies.
`series` is NULL because the catalog has no series column.

The document starts with a `sample_summary`: works per genre in the sample and in the
catalog, how many sampled works have narrators, and how many worst rows were taken.
**Check it before running.** The preference for narrated works makes at least ten likely
but does not guarantee it; if `with_narrators` is under 10, or a genre the catalog holds is
missing, add works by hand. A genre the catalog does not hold cannot appear.

```sql
WITH work_text AS (
    SELECT ws.work_id,
           sum(length(s.name)) AS chars,
           count(*) FILTER (WHERE s.name ~ '[()]')
             + count(*) FILTER (WHERE s.name ~* '\m(than|baseline|usual|usually|typical)\M') AS bad
    FROM work_styles ws
    JOIN styles s ON s.id = ws.style_id
    GROUP BY ws.work_id
),
described AS (
    SELECT wt.work_id,
           wt.chars,
           wt.bad,
           lower(coalesce(array_to_string(w.genres, ' | '), '')) AS g,
           EXISTS (
               SELECT 1
               FROM editions e
               JOIN edition_narrators en ON en.edition_id = e.id
               WHERE e.work_id = wt.work_id) AS has_narrators
    FROM work_text wt
    JOIN works w ON w.id = wt.work_id
),
bucketed AS (
    -- One genre bucket per work; the first matching line wins.
    SELECT d.*,
           CASE
               WHEN g ~ 'poet' THEN 'poetry'
               WHEN g ~ 'non[- ]?fiction|biograph|memoir|true crime|self[- ]help|essays' THEN 'non-fiction'
               WHEN g ~ 'horror' THEN 'horror'
               WHEN g ~ 'young adult|\mya\M|teen' THEN 'young adult'
               WHEN g ~ 'romance|romantic' THEN 'romance'
               WHEN g ~ 'myster|thriller|crime|suspense|detective' THEN 'mystery/thriller'
               WHEN g ~ 'science fiction|sci[- ]?fi|dystopia|space opera|cyberpunk' THEN 'science fiction'
               WHEN g ~ 'fantasy|litrpg' THEN 'fantasy'
               WHEN g ~ 'literary|classic|historical|contemporary|general fiction' THEN 'literary fiction'
               ELSE 'other'
           END AS genre
    FROM described d
),
author_rank AS (
    -- An author's two strongest candidates: worst stored rows first, then narrated works.
    SELECT wc.work_id,
           row_number() OVER (
               PARTITION BY wc.author_id
               ORDER BY b.bad DESC, b.has_narrators DESC, md5(wc.work_id::text)) AS rn
    FROM work_contributors wc
    JOIN bucketed b ON b.work_id = wc.work_id
    WHERE wc.role = 'Author'
),
candidates AS (
    -- No more than two works per author: a work stays only if it is in the top two of
    -- every one of its authors.
    SELECT b.*
    FROM bucketed b
    WHERE NOT EXISTS (SELECT 1 FROM author_rank ar WHERE ar.work_id = b.work_id AND ar.rn > 2)
),
worst AS (
    SELECT work_id, genre
    FROM candidates
    ORDER BY bad DESC, chars DESC, work_id
    LIMIT 8
),
spread AS (
    -- Round-robin across genres, narrated works first within a genre. A genre that already
    -- has works among the worst eight starts that many places back.
    SELECT c.work_id,
           row_number() OVER (PARTITION BY c.genre ORDER BY c.has_narrators DESC, md5(c.work_id::text))
             + (SELECT count(*) FROM worst w WHERE w.genre = c.genre) AS turn
    FROM candidates c
    WHERE c.work_id NOT IN (SELECT work_id FROM worst)
),
sample_works AS (
    SELECT work_id FROM worst
    UNION ALL
    (SELECT work_id FROM spread ORDER BY turn, md5(work_id::text) LIMIT 22)
),
work_current AS (
    -- Today's effective value per field: the work's own value, else its author's
    -- (the same overlay api/analysis.py applies). Longest text wins among duplicates.
    SELECT DISTINCT ON (work_id, attribute_type) work_id, attribute_type, name
    FROM (
        SELECT ws.work_id, ws.attribute_type, s.name, 1 AS pri
        FROM work_styles ws
        JOIN styles s ON s.id = ws.style_id
        UNION ALL
        SELECT wc.work_id, ast.attribute_type, s.name, 2
        FROM work_contributors wc
        JOIN author_styles ast ON ast.author_id = wc.author_id
        JOIN styles s ON s.id = ast.style_id
        WHERE wc.role = 'Author'
    ) x
    WHERE work_id IN (SELECT work_id FROM sample_works)
    ORDER BY work_id, attribute_type, pri, length(name) DESC, name
),
works_json AS (
    SELECT jsonb_agg(
               jsonb_build_object(
                   'title', w.title,
                   'authors', coalesce((
                       SELECT jsonb_agg(a.name ORDER BY a.name)
                       FROM work_contributors wc
                       JOIN authors a ON a.id = wc.author_id
                       WHERE wc.work_id = w.id AND wc.role = 'Author'), '[]'::jsonb),
                   'series', NULL,
                   'genre', b.genre,
                   'narrators', coalesce((
                       SELECT jsonb_agg(DISTINCT n.name)
                       FROM editions e
                       JOIN edition_narrators en ON en.edition_id = e.id
                       JOIN narrators n ON n.id = en.narrator_id
                       WHERE e.work_id = w.id), '[]'::jsonb),
                   'current_styles', coalesce((
                       SELECT jsonb_object_agg(wc2.attribute_type, wc2.name)
                       FROM work_current wc2
                       WHERE wc2.work_id = w.id), '{}'::jsonb)
               ) ORDER BY b.genre, w.title
           ) AS doc
    FROM works w
    JOIN sample_works sw ON sw.work_id = w.id
    JOIN bucketed b ON b.work_id = w.id
),
sampled_authors AS (
    SELECT wc.author_id, count(*) AS n
    FROM work_contributors wc
    JOIN sample_works sw ON sw.work_id = wc.work_id
    WHERE wc.role = 'Author'
    GROUP BY wc.author_id
),
sample_authors AS (
    -- Authors of the sampled works: those with two sampled works first, then the ones
    -- with the most stored style text.
    SELECT a.id, a.name
    FROM authors a
    JOIN sampled_authors sa ON sa.author_id = a.id
    LEFT JOIN (
        SELECT ast.author_id, sum(length(s.name)) AS chars
        FROM author_styles ast
        JOIN styles s ON s.id = ast.style_id
        GROUP BY ast.author_id
    ) t ON t.author_id = a.id
    ORDER BY sa.n DESC, coalesce(t.chars, 0) DESC, a.id
    LIMIT 20
),
authors_json AS (
    SELECT jsonb_agg(
               jsonb_build_object(
                   'name', sa.name,
                   'current_styles', coalesce((
                       SELECT jsonb_object_agg(d.attribute_type, d.name)
                       FROM (
                           SELECT DISTINCT ON (ast.attribute_type) ast.attribute_type, s.name
                           FROM author_styles ast
                           JOIN styles s ON s.id = ast.style_id
                           WHERE ast.author_id = sa.id
                           ORDER BY ast.attribute_type, length(s.name) DESC, s.name
                       ) d), '{}'::jsonb)
               ) ORDER BY sa.name
           ) AS doc
    FROM sample_authors sa
),
sample_narrators AS (
    -- Narrators of the sampled works, most stored style text first.
    SELECT n.id, n.name
    FROM narrators n
    LEFT JOIN (
        SELECT ns.narrator_id, sum(length(s.name)) AS chars
        FROM narrator_styles ns
        JOIN styles s ON s.id = ns.style_id
        GROUP BY ns.narrator_id
    ) t ON t.narrator_id = n.id
    WHERE EXISTS (
        SELECT 1
        FROM edition_narrators en
        JOIN editions e ON e.id = en.edition_id
        JOIN sample_works sw ON sw.work_id = e.work_id
        WHERE en.narrator_id = n.id)
    ORDER BY coalesce(t.chars, 0) DESC, n.id
    LIMIT 15
),
narrators_json AS (
    SELECT jsonb_agg(
               jsonb_build_object(
                   'name', sn.name,
                   'current_styles', coalesce((
                       SELECT jsonb_object_agg(d.attribute_type, d.name)
                       FROM (
                           SELECT DISTINCT ON (ns.attribute_type) ns.attribute_type, s.name
                           FROM narrator_styles ns
                           JOIN styles s ON s.id = ns.style_id
                           WHERE ns.narrator_id = sn.id
                           ORDER BY ns.attribute_type, length(s.name) DESC, s.name
                       ) d), '{}'::jsonb)
               ) ORDER BY sn.name
           ) AS doc
    FROM sample_narrators sn
),
summary AS (
    -- Check this before spending money: genre spread, and how many works have narrators.
    SELECT jsonb_build_object(
               'works', (SELECT count(*) FROM sample_works),
               'with_narrators', (
                   SELECT count(*) FROM sample_works sw JOIN bucketed b ON b.work_id = sw.work_id WHERE b.has_narrators),
               'worst_rows', (SELECT count(*) FROM worst),
               'by_genre', coalesce((
                   SELECT jsonb_object_agg(genre, n)
                   FROM (
                       SELECT b.genre, count(*) AS n
                       FROM sample_works sw
                       JOIN bucketed b ON b.work_id = sw.work_id
                       GROUP BY b.genre
                   ) x), '{}'::jsonb),
               'catalog_by_genre', coalesce((
                   SELECT jsonb_object_agg(genre, n)
                   FROM (SELECT genre, count(*) AS n FROM bucketed GROUP BY genre) y), '{}'::jsonb)
           ) AS doc
)
SELECT jsonb_pretty(jsonb_build_object(
           'sample_summary', (SELECT doc FROM summary),
           'works', coalesce((SELECT doc FROM works_json), '[]'::jsonb),
           'authors', coalesce((SELECT doc FROM authors_json), '[]'::jsonb),
           'narrators', coalesce((SELECT doc FROM narrators_json), '[]'::jsonb)));
```

Run it with `psql -At -f query.sql -o style_trial_input.json` through the usual read-only
prod access. The query was executed against a local Postgres at the current migration head with 60 synthetic works across ten genres (inside a rolled-back transaction): it returned 30 works, three per genre, eight worst rows, at most two per author, and its output loaded cleanly into the trial. It has not been run against production, whose genre strings will be messier than the synthetic ones.

### Running it

```
uv sync --locked --extra dev
uv run python scripts/style_trial.py style_trial_input.json --dry-run
uv run python scripts/style_trial.py style_trial_input.json --limit 2 --out-dir style_trial_out/smoke
uv run python scripts/style_trial.py style_trial_input.json --radar-a
```

Run the `--limit 2` smoke test first and read its evidence and memory-gate tables. If
"Search fired" is not "yes" for the works, stop. If the memory gate fails for a famous
book, read the reason before the full run: a missing `YEAR` or `SERIES` line means the
model is not writing the footer the gate reads.

| Option | Meaning |
|---|---|
| `--dry-run` | No API calls. Prints the number of research, classification, memory and embedding calls, one sample research prompt per entity, a sample classify prompt and a sample memory probe. Writes nothing |
| `--limit N` | Caps works, authors and narrators at N each |
| `--runs N` | Classification runs per research note, default 3 |
| `--repeat-research N` | Research the first N works a second time, default 5; 0 to skip |
| `--radar-a` | Also embed each work's old text for radar option A (16 anchor embeddings plus up to 8 per work) |
| `--share X` | Minimum blended share for an author's list tag, default 0.5 |
| `--workers N` | Items scouted concurrently, default 4 |
| `--out-dir` | Default `style_trial_out/` (git-ignored) |

Environment: `GOOGLE_SEARCH_API_KEY`, and the default Gemini backend (`AGENT_BACKEND`
unset or `adk`). The evidence gate needs Gemini's grounding record; on the Claude backend
every item would show search "unknown". `GROUNDING_MODEL` selects the Gemini model as it
does in production. No database variable is needed.

Size of the full sample, taking round two's 84 items (32 works, 17 editions, 20 authors,
15 narrators): 89 grounded research calls (84 plus 5 repeats) before any retries, at most
168 more if every search had to be demanded twice; at most 257 classification calls
(84 × 3 plus 5); and at most 168 memory calls (one probe and one classification each).

### What the report contains

- **Evidence**: per entity, how often the search fired, did not fire or is unknown; how
  many subjects were verified; how many items were classified and how many had not enough
  evidence, with the reasons; mean sources and queries.
- **Cost**: calls and tokens split into research (grounded), classify, probe, memory and
  embedding, and wall time.
- **Memory gate**: per entity, how many were probed, declined, passed and failed, with the
  failure reasons.
- **Coverage before and after memory**: per entity, the mean number of fields from
  evidence, from memory and empty, and how many items are thin; per field, the share
  filled before and after memory.
- **Where evidence and memory both answered**: per field, how often they differ (and by
  how many scale steps), with examples; and the works where the two named different
  grammatical persons (both are stored).
- **Classification calls**: parse rate, schema-valid rate, and the number of values whose
  form was normalised.
- Rejection counts by rule, and by field.
- Per field: the empty rate, the most-used tag and its share (flagged above 60%), unused
  tags, and agreement between runs of one note (share of items where every run was
  identical, mean pairwise overlap, and for scales the mean number of steps apart).
- **Merging runs**: for each pick-several field, what AND, 2-of-3 majority and OR would
  each keep (mean tags kept, share of items left empty, items over the field maximum under
  OR), with examples where the rules differ.
- **Repeated research**: for the works researched twice, how often the two notes led to
  the same tags, and whether the evidence verdict changed.
- Proposed new tags with the number of distinct items that suggested each.
- **Author profiles**: scouted, works-only and blended side by side, with divergent fields
  flagged.
- Radar: each work's position score, and A beside it with `--radar-a`.
- **Per item**: whether the search fired and how many research calls it took, the
  queries, the source count and the verdict; the memory gate's verdict with what memory
  said; the counts of fields from evidence, from memory and empty; the old stored value
  beside each run's tags, what memory said, and what would be stored with its provenance;
  every rejection and every normalisation. The JSON report also holds each research note
  and each probe in full.

### What round three should settle

1. Does the retry recover the works whose search did not fire?
2. Does the memory gate pass the books the model knows and fail the ones it does not
   (both new releases must fail)? Which failure reasons are false alarms?
3. How much does memory raise coverage, field by field?
4. Where both answered, how often does memory disagree with evidence, and on which
   fields? A field where they often differ is one where memory fills deserve less trust.
5. Where evidence and memory named different grammatical persons, is the book really
   told in both, or was one source wrong?
6. How many works are thin at a threshold of five evidence fields?
7. What does a full re-scout cost, by phase?

## Delivery

This PR: the spec, the seed, the validator, the research, classify and memory prompts, the
gates, the merge rules, `EvidenceStyleScout`, the additive
`GeminiGroundedLLM.generate_with_grounding`, the trial script and their unit tests.
Production enrichment still calls the old prompts: `scouts/metadata_scout.py` is not
changed by this PR, and `GroundedLLM.generate` is unchanged.

Later, each its own PR: schema and seed migration; write path and edition scout;
discriminator, digest and removal command; consumer switch; retirement of the old tables.

## Open questions

1. **Should memory tags weigh less than evidence tags** in matching and in the radar, and
   should the reader ever see the difference?
2. **Narrator `consistency`** is closed to memory on the same reasoning as
   `production_quality`. Confirm, or open it.
3. **Re-scout intervals** (30 days for a thin recent book, 180 for an older one, 7 after
   a search that did not fire) and the thin threshold of five evidence fields.
4. ~~Who settles a disputed grammatical person.~~ Closed 2026-12-12: nothing is disputed;
   both persons are stored with their provenance.
5. **One memory classification, not three.** Evidence is merged from three runs; memory
   is asked once. Round three's disagreement table will show whether that is enough.
6. **`humor_style` in the style cloud?** The seed leaves it out; only `narrative_structure`
   was named as a new cloud field.
7. **Scale wording for `consistency` and `production_quality`.** Proposed: Uneven · Steady
   · Unwavering, and Rough Audio · Clean Audio · Studio Polish. `gender_range` is a
   two-step scale (Own-Gender Focus · Cross-Gender Voices). If these still do not
   discriminate once they rest on reviews, they may need to go.
8. ~~`performance_type` maximum of three, and open to proposals?~~ Closed 2026-12-13: a
   closed list of ten, maximum four (ADR-085).
9. **What a reader sees for a book with not enough evidence**, and how often such a book
   is retried.
10. **Should the Analyst be given the tag list** so reader requests become exact tags?
11. **How long are the old tables kept** after the switch, and how long is a research note
    kept?
12. ~~Digest frequency, and whether an accepted tag waits for the digest.~~ Closed
    2026-12-13: weekly; accepted tags are live at once (ADR-085).
13. **The Claude backend** has no grounding record. Is Gemini-only acceptable for the
    style scout, or must an equivalent record be built first?

## Known residuals

- The memory gate shows the model knows of a subject, not that it remembers the prose.
  A famous title with a forgettable style can pass and be tagged from a vague impression.
- A memory tag on a field evidence never covers is never checked against anything.
- The evidence gate proves that a search ran and returned sources. It does not prove that
  each line of the note came from those sources; the model can still mix in memory. The
  "not found" instruction and the per-item report are the checks on that.
- The gate trusts the model's `VERIFIED` line for identity. A wrong book with the same
  title could be verified in error; asking for publication date and series first is the
  mitigation.
- The validator cannot recognise a name the catalog does not hold.
- The place-word list is a short, hand-made list.
- A scale has no "varies" step; a book with deliberately uneven pace is forced to one step.
- The genre buckets in the sampling query are regular expressions over free-text genres
  and will misfile some works.
- Cost figures for the discriminator and the re-scout are estimates until round three's
  per-phase token counts are in.
- The trial measures search behaviour, obedience and stability, not whether a tag is
  *right* for a book. That is the owner's read of the per-item section.
