# Style vocabulary: closed scales, seeded tags, and a sample trial

Date: 2026-12-11. Issues: #72, #82, #178 (milestone 3, Catalog data quality).

This PR ships the vocabulary seed, the validator, new scout prompts and a trial script.
It changes no production behaviour and no data. The migration is a later PR, after the
owner has read the trial report.

## Intent

Style values are free text written by a language model, and they have drifted into
paragraphs about one book that are then attached to other books. The owner wants each
style value to be a short, clean tag that means the same thing on every book: a fixed
ordered scale for each of the eight radar axes, and a managed list of tags for the fields
where a book can have several.

## The problem, measured

Figures come from a dump of the production `styles` table and its three link tables taken
on 2026-12-10: 1,168 distinct styles (category + name) and 14,382 links.

| Category | Distinct styles | Links | Mean length | Over 80 characters | Pass the shape rules below |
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

## Goals

- Every style value is a tag from a vocabulary: Title Case, one to three words.
- The eight radar axes are closed ordered scales. Each work has exactly one position on
  each.
- The pick-several fields are seeded lists that can grow through a controlled process.
- A value that breaks a rule is rejected whole. Nothing is trimmed, split or re-cased into
  shape.
- Free text cannot be written as a style, by any code path.
- Every work carries its own value on every field. Author profiles are computed from the
  author's works.
- A sample trial produces the evidence for the decisions still open.

## Non-goals

- The migration and re-scout (a later PR; outlined here).
- Building the discriminator agent, the digest email or its scheduler (specified here).
- Applying the discriminator to tropes (follow-up; see the end of the approval section).
- Changing `moods`. Moods come from Hardcover and stay as they are. Tone is discovered by
  the scout and stays a separate field.
- A reader-facing use of narrator styles. They are kept for a future chat feature that
  profiles a reader's audiobook preferences.

## Anti-goals

- No embedding distance may link, merge or alias anything on its own.
- No name of any kind in a stored value: character, author, narrator, series, place, title.
- No scale may gain a step except by an owner-approved vocabulary change.
- No proposed or removed tag may reach matching, the radar, the cloud or the API.
- The trial writes to no database.

## Decisions

Owner decisions of 2026-12-11.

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
5. **Hard rules** for every value, enforced by rejection: Title Case; one to three words;
   no names; no parentheses; no qualifiers or comparisons; no punctuation beyond a hyphen.
   Unknown field names are dropped. Nested JSON is not hoisted.
6. **Dropped tags**: Cozy, Romantic, Hard-Boiled, Polished, Character-Driven,
   Action-Driven. **Kept**: Unreliable Narrator, Ensemble Cast.
7. **Whimsical lives in `humor_style`**, defined as gentle, fanciful, playful comedy. It
   is not a tone tag. The non-comic sense is covered by the tone tag Playful.
8. **Every work gets its own absolute value on every field.** The work prompt does not
   mention the author's other books.
9. **Author profiles are derived from works**, using the median on each axis.
10. **Narrator styles stay.** `consistency` stays on the narrator. `production_quality`
    and `performance_type` describe a recording and attach to the audiobook edition.
11. **Radar scoring**: the owner leans to option C (positions calibrated once by embedding
    projection and stored with the tag), pending the trial's A/B/C comparison.
12. **Migration is a full re-scout.** Every existing style row and link is retired. Not in
    this PR.

## The vocabulary

The seed is `src/agentic_librarian/style_vocab/vocabulary.py`. The prompts, the validator
and later the migration all read it; the tables below are generated from it.

151 seeded tags in all.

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

**`perspective`**: up to 3, 10 seeded tags. Who tells the story and through how many viewpoints. Counted in the style cloud.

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

### Audiobook editions: 9 tags

Closed scales, one tag each, low → high.

| Field | Radar axis | Scale and definitions |
|---|---|---|
| `production_quality` (3) | — | **Rough Audio**: Noticeable noise, edits or level changes. · **Clean Audio**: No distracting technical faults. · **Studio Polish**: High-end recording and mastering. |

**`performance_type`**: up to 3, 6 seeded tags. How this recording is cast and produced.

| Tag | Definition |
|---|---|
| Solo Narration | One narrator for the whole book. |
| Dual Narration | Narrators split sections by viewpoint. |
| Duet Narration | Each narrator voices their own character throughout. |
| Full Cast | A voice actor for each character. |
| Read by Author | The author narrates. |
| Sound Design | Music or sound effects. |

Notes on the seed:

- `emotional_distance` keeps its name and runs cold to warm, which is what the radar's
  `warmth` axis already assumes.
- A book whose pace changes gets its dominant pace. There is no "variable" step.
- Accent tags are generic on purpose (Native Accent, Multiple Accents) so no place name
  enters a value.
- `humor_style` is not counted in the style cloud in the seed. See open questions.

## Validation rules

Code: `style_vocab/validation.py`, `validate_scout_output(raw, entity, known_names)`. It
returns accepted tags per field, proposed new tags per field, and a list of rejections,
each naming the rule that rejected it. It is pure: no database, no network.

Checks on the response and its keys:

| Rule | Rejects | Effect |
|---|---|---|
| `not_an_object` | A response that is not a JSON object | Whole response |
| `unknown_field` | A key outside the entity's field set. Covers `genre`, `stakes`, `spice`, author names used as keys, and a correct field name in the wrong case | The key and everything under it. Nested keys are not hoisted |
| `nested_value` | An object, or a list containing objects or lists, as a field's value | The field |
| `wrong_type` | A number or boolean where a tag belongs | The field |
| `cardinality` | More tags than the field allows (more than one on a scale) | The whole field. Choosing which to keep would be a repair |

Checks on each value, in this order. The first one broken is the rule counted in reports;
all broken rules are recorded.

| Rule | Rejects | Example |
|---|---|---|
| `placeholder` | A value that means "no answer" | `None`, `Unknown`, `N/A` |
| `whitespace` | Doubled or non-space whitespace inside the value | `Dark  Humor` |
| `parentheses` | Any round, square or curly bracket | `Dark (Mostly)` |
| `digits` | Any digit | `3rd Person` |
| `punctuation` | Anything other than letters, spaces and hyphens | `Dark, Gritty`; an em dash; an apostrophe |
| `word_count` | Fewer than one or more than three words; a word with more than one hyphen | `One Two Three Four` |
| `qualifier` | A hedge or comparison word: than, usually, somewhat, baseline, mostly, often, sometimes, typical, more, less, very, rather, not, and others in `QUALIFIER_WORDS` | `Somewhat Dark` |
| `title_case` | Any word not capitalised. `of`, `by`, `and`, `in`, `the`, `to`, `for`, `a` may be lower case after the first word; `POV` and `POVs` are allowed | `dark`, `Slow-burn` |
| `name` | A word from the entity's title, series, author or narrator names; a place or nationality word; a "-Focused / -Style / -Esque" compound whose first part is not a vocabulary word | `Erica-Focused`, `British Accent` |
| `not_in_scale` | A well-formed value that is not a step of the scale | `Glacial` for `pacing` |
| `rejected_tag` | A tag that was removed with no alias | |

What happens to a value that passes:

- It equals an approved tag exactly: **accepted**.
- It equals a removed tag that has an alias: the alias target is **accepted**.
- The field is pick-several and the value is new: **proposed**.
- The field is a scale: only the first case exists.

Matching is exact and case-sensitive. `fast-paced` is rejected under `title_case` even
though `Fast-Paced` is a tag. The trial will show how often this happens; if it is common,
the owner can choose to accept a case-insensitive match, which changes no content. This is
listed under open questions.

What is tolerated, because it carries no content: leading and trailing whitespace; a
one-item list where a single tag is expected and a bare string where a list is expected;
`null`, `""` and `[]` as "no answer"; the same tag twice in a list.

An approved tag is not name-checked. A title such as "Dark Matter" must not veto the tone
tag Dark, so words already in the vocabulary are never treated as names.

Real production values and the rule each one breaks first (all are unit tests):

| Value | Rule |
|---|---|
| "3rd person limited, five rotating POVs — each chapter anchored to one of five distinct protagonists (Anton, Hassan, Jude, Ephyra, Beru)" | `parentheses` (also digits, punctuation, word count, title case) |
| "darker than baseline" | `qualifier` (also title case) |
| "Erica-focused" | `title_case` (also name). Re-cased as "Erica-Focused" it is rejected by `name` |
| "none (or unintentional, not a primary characteristic of thrillers)" | `parentheses` (also punctuation, word count, qualifier, title case) |
| `{"James Patterson": {"pacing": "Fast-Paced"}}` | `unknown_field`; `pacing` stays empty |

**Residual.** Name detection is a heuristic. A character name the catalog does not hold,
written in Title Case with no tell-tale suffix ("Kaladin Chapters"), passes the validator
as a proposal. It is then invisible to every consumer until the discriminator accepts it,
and the discriminator's brief includes refusing names. The place-word list is short and
not exhaustive.

## Approval workflow

### Statuses

A vocabulary row has one status.

| Status | Meaning | Seen by consumers |
|---|---|---|
| `approved` | Seeded, or accepted by the discriminator | Yes |
| `proposed` | Passed the shape rules; waiting for the discriminator | No |
| `rejected` | Refused by the discriminator, or removed by the owner. May carry `alias_to` | No. With an alias, the same suggestion resolves to the alias target |

### Stage one: the scout proposes

The scout prompt lists the approved tags of each field with their definitions. For a
pick-several field it may add one tag of its own when nothing fits. The validator applies
the shape and name rules. A proposal that passes is stored as a `proposed` vocabulary row
(or reuses the existing row for that field and name) and is linked to the work. The link
exists from that moment; it is simply not read.

### Stage two: the discriminator decides

For each `proposed` row the discriminator agent receives:

- the field, its description and its approved tags with definitions;
- the proposal and the titles of up to five works that suggested it;
- an exact and an alias lookup in the vocabulary;
- the proposal's nearest approved tags **in the same field** by embedding, with distances
  (see the next section);
- a web search tool, to check whether the proposal is a recognised term for writing style
  (or narration style, for narrator and edition fields).

It returns one of three decisions with a one-line reason:

| Decision | Effect |
|---|---|
| `accept` | Status becomes `approved`. Existing links become visible at once; no re-scout. The tag is embedded, gets a definition (written by the discriminator, one line), and appears in the next scout prompt |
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

Embeddings have two other uses, both on the read side or one-off:

- mapping a reader's free-text request ("something wry and fast") to tags for search;
- the one-time radar calibration of scale tags (option C below).

### Audit fields

Every decision is recorded on the row and in an append-only decisions table:

- `decided_by`: `seed`, `discriminator` or `owner`;
- `decided_at`;
- `decision`: accept, alias, reject, remove;
- `reason`: one line;
- `alias_to`, when set;
- for the discriminator: model name, the nearest tags and distances it was shown, and the
  search queries it ran.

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

Seeded tags are removed the same way. A removed tag disappears from the next scout prompt.

### Cost and failure behaviour

- **Cost per proposal** (estimate, not measured): one grounded model call of about 1,500
  input tokens and under 200 output tokens, plus one embedding: on the order of one cent, going by the
  project's working figure of roughly 0.7 cents per chat turn. A tag is
  decided once, however many works suggest it. The trial report gives the number of
  distinct proposals per 30 works, from which the full-catalog count can be projected.
- **Discriminator unavailable** (quota, network, malformed output): the tag stays
  `proposed` and invisible. Enrichment of the work is not blocked and not retried for this
  reason. A sweep retries `proposed` rows later. Nothing is accepted by default.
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
| `name` | The tag |
| `definition` | One line |
| `kind` | `scale` or `tag` |
| `position` | Scale step, 0-based; NULL for tags |
| `radar_position` | Calibrated 0–1 position (option C); NULL for tags |
| `status` | `approved`, `proposed`, `rejected` |
| `alias_to` | FK to `style_vocabulary.id`; same entity and field |
| `embedding` | Vector(1536) of "field: Tag — definition" |
| `decided_by`, `decided_at`, `reason` | Audit |

Constraints: unique (`entity`, `field`, `name`); unique (`entity`, `field`, `position`)
where `position` is not NULL; a check that `name` contains only letters, spaces and
hyphens; a check that a `scale` row is never `proposed`. The unique constraint **supersedes
#178**: there is no (category, name) pair left to constrain, because a tag belongs to a
field.

**`style_vocabulary_decisions`**: append-only audit log (vocabulary id, decision,
decided_by, decided_at, reason, alias_to, evidence JSON).

**Link tables**, one per owner, each (owner id, `vocabulary_id`) with both columns in the
primary key and a foreign key to `style_vocabulary`:

- `work_style_tags` (`work_id`)
- `narrator_style_tags` (`narrator_id`): pacing, voice differentiation, gender range,
  consistency, accent, pitch and tone, emotional range
- `edition_style_tags` (`edition_id`): `production_quality` and `performance_type`

There is no free-text column anywhere on these tables, so no code path can write free text
as a style. The field is not repeated on the link: it comes from the vocabulary row, which
ends the "one style row under five fields" problem. A scale field's "one per owner" rule
is enforced in the write path, which replaces an owner's links for a field in one
transaction (re-scouting must replace, not add).

**Edition-level link.** `production_quality` and `performance_type` describe one
recording: the same narrator appears in solo and full-cast productions, and recording
quality belongs to a release. They link to `editions` rows whose format is an audiobook.
`consistency` stays on the narrator because it describes the performer across recordings.
The edition scout runs where narrator scouting runs today, when an audiobook edition is
completed. The future audiobook-preference feature reads narrator tags through
`edition_narrators` and edition tags directly.

**Authors have no link table.** Their profile is derived (below). Whether it is computed
at read time or stored in a small `author_style_profile` table refreshed when a work's
tags change is left to the migration PR; the catalog is small enough for either.

The existing `styles`, `author_styles`, `work_styles` and `narrator_styles` tables are
retired by the migration, not altered.

## Consumer changes

All consumers read `approved` rows only.

| Consumer | Today | Change |
|---|---|---|
| Catalog search, style arm (`mcp/server.py`) | Embeds the request, takes the 20 nearest style rows of any category, ranks works by the **minimum distance** of any of their styles | Map the request to approved book tags (nearest tag per field by embedding, or exact tags when the Analyst is given the list), then score each work by **tag overlap**: the sum over matched tags of the match weight. With shared tags, minimum distance ties across hundreds of works and the `LIMIT` cuts arbitrarily; overlap does not. Narrator and edition tags are excluded from this arm |
| Negative targets | Minimum distance to `exclude_styles` | Same mapping to tags; a work carrying an excluded tag is penalised |
| To Read ranking (`_vibe_score`) | Dot product with the mean of the work's and author's style embeddings | Same maths over the work's approved tag embeddings |
| `get_work_details` | `{field: one style name}`; work overrides author | `{field: [tags]}`. A scale field is a one-item list. No author overlay: every work has its own values |
| Analysis radar | Projects each stored style embedding onto an anchor pair at page load | Reads a stored position per scale tag. No embedding call at page load under B or C |
| Analysis style cloud | Counts one value per field per work | Counts **every** tag of `tone`, `style`, `dialogue_style`, `perspective` and `narrative_structure`. Labels need no `.title()` |
| `GET /api/works` | `styles: [{attribute, name}]` | Same shape, one entry per tag |
| Analyst and Critic prompts | Free-text style targets | Optionally given the approved tag list so targets are exact tags (open question) |
| Maintenance tools (`dedup_backfill`, `contributor_dedup`, `concurrent_create_audit`) | Handle the old tables | Updated or have their style paths removed in the migration PR |

### Radar scoring: A, B and C

| | A, today | B, position | C, calibrated (owner's lean) |
|---|---|---|---|
| Score | Projection of the stored text's embedding onto the axis's anchor pair | Scale index ÷ (steps − 1) | Projection of the tag's embedding ("field: Tag — definition") onto the same anchor pair, computed once and stored in `radar_position` |
| Embedding call at page load | Anchors, once per process | None | None |
| Spacing between steps | Whatever the text projects to | Even | Uneven, set by meaning |
| Risk | Paragraphs project poorly; needs an API key at page load | Treats "Measured → Brisk" as the same distance as "Brisk → Fast-Paced" | A calibration can come out in the wrong order for a scale; it must be checked and, if wrong, fall back to B for that scale |

The trial report shows, for each scale, every tag's B and C position side by side, whether
C preserves the scale's order, and the mean absolute difference between methods across the
sampled works. A is included with `--radar-a`, which embeds each sampled work's old text.

## Derived author profiles

Code: `style_vocab/derive.py`.

- **Scale fields**: the median position across the author's works that have a value.
  **Tie rule**: with an even number of works the median falls between two positions; the
  lower of the two middle positions is used, so the result is always a real step. With two
  works at Slow-Burn and Fast-Paced the profile is Slow-Burn.
- **Pick-several fields**: a tag is kept when at least half of the author's works carry it
  and at least two do, most common first, capped at the field's maximum. The denominator
  is all of the author's works, not only those that answered the field.
- An author with one work has that work's scale values and no pick-several tags under the
  two-work minimum.

Both thresholds are parameters (`--share` in the trial). The trial shows the derived
profile beside a directly scouted one for every author with two or more sampled works, so
the owner can judge the thresholds and whether deriving loses anything.

## Migration (later PR): plan → report → apply

Not built here. Shape, following the project's rules for destructive data operations:

1. **Schema**: create the new tables beside the old ones and seed `style_vocabulary` from
   `vocabulary.py`. Nothing reads them yet.
2. **Plan**: list every work, narrator and audiobook edition to scout, by id. Authors are
   not scouted. Persist the list.
3. **Re-scout** from the plan with the new prompts, writing only to the new tables. Each
   work is scouted once. Rejections are logged with the entity id. This is resumable and
   idempotent: a re-run replaces an entity's links.
4. **Report**: coverage per field, rejection counts by rule, proposals and discriminator
   decisions, empty fields, and a before/after radar for a test reading history. This is
   what the owner approves.
5. **Apply**: switch consumers to the new tables in one release. The old tables are kept,
   unread, for a stated period, then dropped from a persisted id list in a separate step
   that refuses if the counts have drifted from the report.

Old rows are not mapped. Only 59 pass the shape rules, and mapping cannot repair a link
that was attached to the wrong book. The operator tooling must be rehearsed against the
pre-migration schema (CLAUDE.md rule 11).

Estimated size: about 1,200 works, 110 narrators and the audiobook editions, one call
each. The trial's token counts replace the earlier $10–25 guess.

## The sample trial

`scripts/style_trial.py` (logic in `style_vocab/trial.py`). It reads a JSON file, calls the
new prompts, validates, and writes `style_trial_<mode>_<UTC timestamp>.md` and `.json`, so a later run never
overwrites an earlier report. It opens no
database session. The usage-metering hook, which would write a `usage` row, is redirected
into the report for the length of the run.

### How structured output is requested

The scouts go through `GroundedLLM.generate(prompt, grounded) -> str`
(`scouts/grounded_llm.py`), which returns text for both the Gemini and the Claude backend.
It has no schema parameter. This PR does not change it: the prompt asks for a raw JSON
object, `_safe_extract_json` parses it, and the validator is the enforcement. The google-genai
SDK does offer `response_schema` with `response_mime_type="application/json"`; the docs I
could fetch do not say whether that can be combined with the `google_search` tool, and
this project's earlier finding was that built-in tools and structured output conflicted.
If the trial shows ungrounded calls are good enough, a schema-constrained ungrounded call
becomes possible and is worth a follow-up; it would not remove the validator, because a
schema cannot express the name rule or proposals.

### Input

```json
{
  "works": [
    {"title": "…", "authors": ["…"], "series": null, "narrators": ["…"],
     "current_styles": {"pacing": "old stored text", "tone": "…"}}
  ],
  "authors":   [{"name": "…", "current_styles": {"pacing": "…"}}],
  "narrators": [{"name": "…", "current_styles": {"pacing": "…"}}]
}
```

`series`, `narrators` and `current_styles` are optional. A work that lists narrators is
also scouted as an audiobook edition (`production_quality`, `performance_type`).

### SQL for the input file

Read-only, catalog tables only (`works`, `authors`, `work_contributors`, `editions`,
`edition_narrators`, `narrators`, `styles` and the three style link tables). No reader
table is touched. It returns one row holding the whole JSON document.

The 30 works are: the 14 with the worst stored values (most values with parentheses or
comparison wording, then most text); three each from the four authors with the most styled
works, so that derived profiles can be compared; and a pseudo-random fill ordered by
`md5(id)` so the pick is repeatable. The 20 authors are those with two or more sampled
works first, then those with the most stored text. The 15 narrators are those of sampled
works first, then those with the most stored text. A work's `current_styles` is its own
value per field, else its author's, which is the overlay the Analysis page applies.
`series` is NULL because the catalog has no series column.

```sql
WITH work_text AS (
    SELECT ws.work_id,
           sum(length(s.name)) AS chars,
           count(*) FILTER (WHERE s.name ~ '[()]') AS with_parens,
           count(*) FILTER (WHERE s.name ~* '\m(than|baseline|usual|usually|typical)\M') AS with_compare
    FROM work_styles ws
    JOIN styles s ON s.id = ws.style_id
    GROUP BY ws.work_id
),
author_works AS (
    SELECT wc.author_id,
           wc.work_id,
           count(*) OVER (PARTITION BY wc.author_id) AS n_works,
           row_number() OVER (PARTITION BY wc.author_id ORDER BY md5(wc.work_id::text)) AS rn
    FROM work_contributors wc
    JOIN work_text wt ON wt.work_id = wc.work_id
    WHERE wc.role = 'Author'
),
prolific AS (
    SELECT author_id
    FROM author_works
    GROUP BY author_id, n_works
    ORDER BY n_works DESC, author_id
    LIMIT 4
),
picked AS (
    -- 1: the worst current rows. 2: three books each from four prolific authors, so the
    -- derived author profile has something to derive from. 3: pseudo-random fill.
    SELECT work_id, 1 AS bucket,
           row_number() OVER (ORDER BY with_parens + with_compare DESC, chars DESC, work_id) AS rn
    FROM work_text
    UNION ALL
    SELECT aw.work_id, 2, aw.rn + 100 * dense_rank() OVER (ORDER BY aw.author_id)
    FROM author_works aw
    JOIN prolific p ON p.author_id = aw.author_id
    WHERE aw.rn <= 3
    UNION ALL
    SELECT work_id, 3, row_number() OVER (ORDER BY md5(work_id::text))
    FROM work_text
),
ranked AS (
    SELECT DISTINCT ON (work_id) work_id, bucket, rn
    FROM picked
    WHERE bucket <> 1 OR rn <= 14
    ORDER BY work_id, bucket, rn
),
sample_works AS (
    SELECT work_id FROM ranked ORDER BY bucket, rn LIMIT 30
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
               ) ORDER BY w.title
           ) AS doc
    FROM works w
    JOIN sample_works sw ON sw.work_id = w.id
),
author_text AS (
    SELECT ast.author_id, sum(length(s.name)) AS chars
    FROM author_styles ast
    JOIN styles s ON s.id = ast.style_id
    GROUP BY ast.author_id
),
sample_authors AS (
    -- Authors with two or more sampled works first (they get the derived-versus-scouted
    -- comparison), then the authors with the most stored style text.
    SELECT a.id, a.name
    FROM authors a
    JOIN author_text t ON t.author_id = a.id
    LEFT JOIN (
        SELECT wc.author_id, count(*) AS n
        FROM work_contributors wc
        JOIN sample_works sw ON sw.work_id = wc.work_id
        WHERE wc.role = 'Author'
        GROUP BY wc.author_id
    ) sampled ON sampled.author_id = a.id
    ORDER BY (coalesce(sampled.n, 0) >= 2) DESC, t.chars DESC, a.id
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
narrator_text AS (
    SELECT ns.narrator_id, sum(length(s.name)) AS chars
    FROM narrator_styles ns
    JOIN styles s ON s.id = ns.style_id
    GROUP BY ns.narrator_id
),
sample_narrators AS (
    SELECT n.id, n.name
    FROM narrators n
    JOIN narrator_text t ON t.narrator_id = n.id
    ORDER BY EXISTS (
                 SELECT 1
                 FROM edition_narrators en
                 JOIN editions e ON e.id = en.edition_id
                 JOIN sample_works sw ON sw.work_id = e.work_id
                 WHERE en.narrator_id = n.id) DESC,
             t.chars DESC, n.id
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
)
SELECT jsonb_pretty(jsonb_build_object(
           'works', coalesce((SELECT doc FROM works_json), '[]'::jsonb),
           'authors', coalesce((SELECT doc FROM authors_json), '[]'::jsonb),
           'narrators', coalesce((SELECT doc FROM narrators_json), '[]'::jsonb)));
```

Run it with `psql -At -f query.sql -o style_trial_input.json` through the usual read-only
prod access. The query was executed against a local Postgres at the current migration head with a handful of synthetic rows (inside a rolled-back transaction), and its output loaded cleanly into the trial. It has not been run against production.

### Running it

```
uv sync --locked --extra dev
uv run python scripts/style_trial.py style_trial_input.json --dry-run
uv run python scripts/style_trial.py style_trial_input.json --limit 2 --out-dir style_trial_out/smoke
uv run python scripts/style_trial.py style_trial_input.json --grounded --radar-a
uv run python scripts/style_trial.py style_trial_input.json --ungrounded
```

| Option | Meaning |
|---|---|
| `--dry-run` | No API calls. Prints the number of scout and embedding calls and one sample prompt per entity. Writes nothing |
| `--limit N` | Caps works, authors and narrators at N each |
| `--grounded` / `--ungrounded` | With web search (default) or from model knowledge only. Each mode writes its own report files, so run both to compare |
| `--runs N` | Calls per item, default 2, to measure stability |
| `--radar-a` | Also embed each work's old text for radar option A (up to 8 embeddings per work) |
| `--no-radar-c` | Skip calibrating the scale tags (saves 50 embeddings) |
| `--share X` | Share of an author's works a tag needs for the derived profile, default 0.5 |
| `--workers N` | Concurrent scout calls, default 4 |
| `--out-dir` | Default `style_trial_out/` (git-ignored) |

Environment: `GOOGLE_SEARCH_API_KEY` (scout on the Gemini backend, and all embeddings).
`AGENT_BACKEND=claude` runs the scout on the Claude backend instead (needs the `claude`
extra and an authenticated CLI); embeddings still need the Google key. `GROUNDING_MODEL`
selects the Gemini model as it does in production. No database variable is needed.

Size of the full sample: 30 works, their audiobook editions (at most 30), 20 authors and
15 narrators, twice each: at most 190 scout calls per mode, plus 50 embeddings for C and up
to 240 for A.

### What the report contains

- Calls, errors, parse rate and schema-valid rate per entity. Schema-valid means a JSON
  object with nothing rejected.
- Token usage by model, when the client reports it, and wall time.
- Rejection counts by rule, and by field.
- Per field: the empty rate, the most-used tag and its share (flagged above 60%), unused
  tags, and run-to-run agreement (share of items identical in both runs, mean set overlap,
  and for scales the mean number of steps apart).
- Proposed new tags with the number of distinct items that suggested each.
- Derived versus scouted author profile for authors with two or more sampled works.
- Radar: each scale's tags with their B and C positions, whether C keeps the scale order,
  mean absolute differences between A, B and C, and the three scores per work.
- Per item: the old stored value beside the new tags from each run, with every rejection.

### What the trial should settle

1. Are closed lists workable? (schema-valid rate, rejection counts, empty fields)
2. Is grounding needed for a closed-choice question? (compare the two modes on agreement,
   empty fields and cost)
3. Are the lists the right size? (unused tags, dominated fields, proposals)
4. Are answers stable? (run-to-run agreement)
5. Radar A, B or C?
6. Do derived author profiles match scouted ones, and at what threshold?
7. What does a full re-scout cost? (tokens per call × entity counts)

## Delivery

This PR: the spec, the seed, the validator, the prompts, the additive `StyleScout`
methods, the trial script and their unit tests. Production enrichment still calls the old
prompts; `StyleScout.search` is unchanged.

Later, each its own PR: schema and seed migration; write path and edition scout;
discriminator, digest and removal command; consumer switch; retirement of the old tables.

## Open questions

1. **Case-insensitive match.** Should `fast-paced` resolve to `Fast-Paced`? It changes no
   content, but the owner's rule says Title Case is enforced by rejection. Built strict;
   the trial will show the cost.
2. **`humor_style` in the style cloud?** The seed leaves it out; only `narrative_structure`
   was named as a new cloud field.
3. **Scale wording for `consistency` and `production_quality`.** Proposed: Uneven · Steady
   · Unwavering, and Rough Audio · Clean Audio · Studio Polish. `gender_range` is a
   two-step scale (Own-Gender Focus · Cross-Gender Voices).
4. **`performance_type` maximum of three** (a casting tag plus Read by Author plus Sound
   Design). Should it be open to proposals at all, or closed like a scale?
5. **Derived-profile thresholds**: half of works and at least two; lower median on ties.
6. **Do authors need `perspective` and `narrative_structure`?** They are derived like any
   other field today.
7. **Should the Analyst be given the tag list** so reader requests become exact tags?
8. **How long are the old tables kept** after the switch?
9. **Digest frequency**, and whether an accepted tag should wait for the first digest
   before appearing in scout prompts.
10. **Name check for accepted proposals.** The validator's name heuristic has the residual
    described above; is the discriminator's check enough, or should proposals with any
    word outside a general dictionary be held for the owner?

## Known residuals

- The validator cannot recognise a name the catalog does not hold.
- The place-word list is a short, hand-made list.
- A scale has no "varies" step; a book with deliberately uneven pace is forced to one step.
- Cost figures for the discriminator and the re-scout are estimates until the trial runs.
- The trial measures the model's obedience and stability, not whether a tag is *right* for
  a book. That is the owner's read of the per-item section.
