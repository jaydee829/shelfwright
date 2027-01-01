# Work Log (Issues)

This file tracks work history and ticket references.

## Templates

### YYYY-MM-DD - TICKET-ID: Brief Description
- **Status**: Completed / In Progress / Blocked
- **Description**: 1-2 line summary
- **URL**: Link to ticket or PR
- **Notes**: Any important context

## Log

### 2026-12-31 - GH #190 slice 7 S3: the deploy mounts the Claude web chat's two secrets only behind a repo Variable
- **Status**: In review (branch `feat/190-web-deploy-wiring`). Workflow and tests only; no Variable set, no secret
  created, no deploy run.
- **Description**: `deploy.yml` appends the two secrets behind `CLAUDE_WEB_SECRETS == 'enabled'`, and the preset only
  when it is one of the three names (review: an unchecked preset such as `economy,FOO=bar` would have injected a
  setting or a flag); unset, the rendered flags equal the earlier ones (pinned, checked against `origin/main`). Five
  deploy-shape tests now split `--set-env-vars` after taking the opt-in blocks out
  (`test_access_deploy_wiring._env_pairs`). Runbook `docs/runbooks/claude-web-chat-switch-on.md`, the owner's steps,
  after S4 and S5.
- **URL**: https://github.com/jaydee829/shelfwright/issues/190

### 2026-12-30 - GH #433: a refusal only the Analyst wrote, which nobody gave, is not applied
- **Status**: In review (branch `fix/433-invented-refusal`). No paid call, no eval run.
- **Description**: `cycle._without_refusals_nobody_gave` keeps an Analyst refusal only when it shares a word with the
  reader's message, the Librarian's request or the turn's passed-on refusals, not counting refusing words like "no"; a
  profile dislike is no source (GH #258). See bugs.md of the same date for the cause and the residuals (another form
  of the reader's word is dropped when the Librarian did not pass it on; a wished-for or everyday word can keep an
  invented one).
- **URL**: https://github.com/jaydee829/shelfwright/issues/433

### 2026-12-30 - GH #56: generic shorteners are refused before anything is sent
- **Status**: In review (branch `feat/56-refuse-shorteners`). Not wired into the chat; no paid call.
- **Description**: `core/links.SHORTENERS` (ten hosts) is refused by name, with the refusal `shortener`. The owner
  decided this after the trial, which showed a short link is followed and fetched, then dropped as another page.
  ADR-137 records the decision and what the trial left for the wiring slice (hidden text is read by the provider).
- **URL**: https://github.com/jaydee829/shelfwright/issues/56

### 2026-12-30 - GH #56 slice 1: a pasted link can be checked and read, not yet wired into the chat
- **Status**: In review (branch `feat/56-read-a-link`). No switch, no chat wiring, no paid call made.
- **Description**: `ideas/page.check_link` (the design's refusals from the address alone, fixed site list),
  `read_page` through the helper interface with Gemini's URL context only, kept only on a reported read of exactly
  that link; `scripts/read_link.py` for an operator (ADR-137).
- **URL**: https://github.com/jaydee829/shelfwright/issues/56
- **Notes**: Next is slice 2, the paid trial (under $1) with our own pages in a public bucket: both need the owner's
  go-ahead by name and price. No site's terms were read for the refused list.

### 2026-12-29 - GH #347: a look-up in the chat asks its sources at the same time
- **Status**: In review (branch `feat/347-sources-at-once`). `CHAT_IDEAS` stays off; no new switch.
- **Description**: `ScoutManager.collect(at_once=True)`, passed only by `ideas/finds._look_up` through `look_up_book` and
  `enrich_fast`: Hardcover, Google Books and Open Library at once, under the look-up's time limit; every other caller in
  turn (ADR-124, dated paragraph).
- **URL**: https://github.com/jaydee829/shelfwright/issues/347
- **Notes**: The second look (run `d5377e5d`) took 16.2 s a reply against the mark of 14; expected 1.2 to 1.8 s less
  [estimated]. Measure the next look with `OPEN_LIBRARY_CONTACT` set: the second ran Open Library at the slow pace.

### 2026-12-29 - GH #347, GH #378: three mends before the comparison of the search by ideas
- **Status**: In review (branch `fix/347-look-mends`). Every chat switch stays off.
- **Description**: An idea's look-ups get 12 s (a search 30, a turn 42; with the Critic 37 and 56); any markdown link in
  a reply becomes its words; the search tells a later volume from a copy of volume 1 by the bare title's series links.
- **Notes**: From the first look (run `ffa30e06`): look-ups late in 6 of 6 searches, a `javascript:` link in three replies.

### 2026-12-28 - GH #347: the search by ideas can be measured (the eval's side of ADR-124)
- **Status**: In review (branch `feat/347-eval`, on top of `feat/347-cycle`). The switch stays off. No run has been made
  or paid for; it needs the owner's go-ahead.
- **Description**: The eval knows `CHAT_IDEAS`, charges and counts the calls behind `find_books`, has a measure for each
  part of keeping a refusal, the design's counts, 22 tagged cases (five new) and ten side-by-side pairs for the owner.
  All eight places where "not in our catalog" counted against a book are settled (ADR-127).
- **URL**: https://github.com/jaydee829/shelfwright/issues/347
- **Notes**: Steps and cost in key_facts.md, "Measuring the search by ideas": $14.60 with the first look.

### 2026-12-28 - GH #193: judge and label clean-up
- **Status**: In review (branch `feat/193-judge-clean-up`). Nothing for readers changes, and no judge call was made.
- **Description**: The preference queue and the judge question `customized` are gone; `stays_on_task` counts as checked
  on seven answers; `justification_supported` has a second version that also sees the book's description (ADR-126).
- **URL**: https://github.com/jaydee829/shelfwright/issues/193
- **Notes**: The owner labels about 13 conversations for the new version, after the comparison of slice 1 (#347).

### 2026-12-28 - GH #300: the refusal of later volumes can be measured (the eval's side of ADR-118)
- **Status**: In review (branch `feat/300-measure-series-order`). The switch stays off in production. No run has
  been made or paid for; it needs a new catalog snapshot first, and the owner's go-ahead for both.
- **Description**: The eval knows `CHAT_SERIES_ORDER`, has a check for later volumes that does not ask the
  product's own rule, one for books held back wrongly, one for readers left with fewer books, eight tagged
  cases, and `librarian-eval db series`; the deploy takes the switch from a repo Variable (ADR-123).
- **URL**: https://github.com/jaydee829/shelfwright/issues/300
- **Notes**: Steps and cost in key_facts.md, "Measuring the refusal of later volumes".

### 2026-12-28 - GH #334: easy rating
- **Status**: Merged (PR #358) and live since 2026-12-28. Four small leftovers in the browser follow in a
  PR of their own: an undone skip is asked about again, Enter held on "Hide", the focus after "Try again"
  in History, and a word about a rating whose book was deleted elsewhere.
- **Description**: Stars to tap in each History row, and "Rate past books", a screen that asks about the
  unrated books one at a time; skips are remembered on every device (ADR-121).
- **URL**: https://github.com/jaydee829/shelfwright/issues/334
- **Notes**: Firefox clicks a link at each repeat of a held Enter key, Chromium only once: check held keys
  in both.

### 2026-12-26 - GH #334: genres in the catalog search (slice 1)
- **Status**: Merged (PR #336), off by default. Next: the eval's own PR and its comparison; switching it
  on is the owner's separate decision.
- **Description**: With `CHAT_GENRE_SEARCH` and `CHAT_READER_PROFILE` on, the Analyst names genres from
  the reader's rated genres, and the search moves books of those genres up without removing any
  (ADR-112).
- **URL**: https://github.com/jaydee829/shelfwright/issues/334
- **Notes**: Design on PR #335. Slice 2 (the Critic judges fit to the reader) is not started.

### 2026-12-25 - GH #230: rebuild a work's details from a fresh scout (first piece)
- **Status**: PR open; NOT REHEARSED. The rehearsal, the prod dry run, the apply and the queue
  step each wait for the owner. The issue stays open: finding the affected works (its audit) is
  not part of this.
- **Description**: Operator tool for works that hold another book's details: a read-only dry
  run that scouts each named work under its own Author credits, an apply pinned to the
  report's SHA-256 that replaces the details, clears tropes, style rows and edition details,
  and a paced `--queue` of fills and deep passes (ADR-109).
- **URL**: https://github.com/jaydee829/shelfwright/issues/230
- **Notes**: Runbook `docs/runbooks/work-rebuild-230.md`. Contributors are never changed by it
  (the author-credit repair owns that).

### 2026-12-25 - GH #322: alerts for a refused Hardcover key and for an edition fill given up on Hardcover
- **Status**: PR open; applying the metrics and policies to prod (`infra/10-monitoring.sh`)
  waits for the owner. The issue stays open: its other items (pacing imports, `Retry-After`,
  the fast pass reading an outage as "no record") are not part of this.
- **Description**: One JSON line per failed Hardcover request or Google Books search
  (`scout_request_failed`: source, kind, status), two log-based metrics and two alert policies, `hardcover-key-refused` and
  `hardcover-fill-gave-up` (ADR-107).
- **URL**: https://github.com/jaydee829/shelfwright/issues/322
- **Notes**: Runbook `docs/runbooks/monitoring-alerts.md` ("The Hardcover alerts", and one
  section per alert). Found and not fixed: a failed Google Books request prints its URL,
  which carries that key.

### 2026-12-28 - GH #300: the reader's place in a series, and later volumes refused as picks (part of slice (b))
- **Status**: In review (branch `feat/300-later-volume`). Behind `CHAT_SERIES_ORDER`, off in production. No
  run has been made or paid for.
- **Description**: One function says what a reader has read of a series, which volume is next and what is
  ahead, for any number of books at once. The presenting tool uses it to refuse a later volume (ADR-118). It
  would have refused 18% of the recorded picks of the made-up readers.
- **URL**: https://github.com/jaydee829/shelfwright/issues/300
- **Notes**: Left to the redesign (`2026-12-28-agent-jobs-design.md`): the candidate search and the agents'
  tools. Next is the eval's side, in a PR of its own: the switch, the scorer and the cases. Before it is
  switched on: volumes without a series link are linked in production, and PR #353 is deployed (ADR-118).

### 2026-12-24 - GH #300: store a book's series and its position (slice 1, first PR)
- **Status**: PR open; the prod migration (`e1f2a3b4c5d6`) and the merge each wait for the owner.
- **Description**: Two new tables (`series`, `work_series`) and their one writer; the scouts
  keep the series data they fetch; a book added by the fast pass gets its links, a label that
  disagrees with Hardcover is settled two-of-three with Open Library; the works merge moves or
  drops a loser's links and never merges two volumes (ADR-104).
- **URL**: https://github.com/jaydee829/shelfwright/issues/300
- **Notes**: Next PRs of slice 1: the links backfill tool and its runbook, the series merge,
  the "order matters" decision. Rollout: `docs/runbooks/series-store-rollout.md`.

### 2026-12-13 - GH #72, #82, #178: legacy style system retired (archive, tags only)
- **Status**: PR open (merges after #218 and #221; its migration is re-pointed onto #221's head).
- **Description**: Every reader reads style tags only (an untagged work has no style); the
  legacy write path (free-text `StyleScout`, `StyleManager`, persist's legacy rows) is gone;
  the maintenance tools no longer touch legacy rows and refuse an apply that would trip a
  live legacy foreign key; `STYLE_SCOUT_MODE` is `tags` or `off` (`legacy`/`both` refused at
  startup). Migration `7178d520873c` moves the four legacy tables to schema `archive`
  (post-deploy; ADR-087). #178 is moot (no live `styles` table).
- **Retention**: until 2027-06-15, then drop only with the owner's approval:
  https://github.com/jaydee829/shelfwright/issues/223
- **Runbook**: `docs/runbooks/style-rescout.md`, "Retiring the legacy style tables" (Tuesday order).

### 2026-12-11 - Milestone "2. Picks and recommendations" complete
- **Status**: Completed. Issues #88, #128, #129, #160, #163, #68 closed.
- **Description**: The Picks tab became the To Read list (#185), the Librarian stopped
  auto-filing and gained Save / Not for me rows and a 60-day pitch memory (#186), cards show
  why a book was recommended (#188), and the pitch and save tools refuse a title that does
  not match the work id (#194). Design, mock-up and plans: `docs/superpowers/specs/
  2026-12-10-to-read-list-design.md` and `docs/superpowers/plans/2026-12-10-to-read-list-pr*.md`
  (#183).
- **URL**: https://github.com/jaydee829/shelfwright/milestone/3
- **Notes**:
  - #88 was closed without code: both halves had shipped in July (#124/#126, #148).
  - Incident 2026-12-11 (~01:35 UTC): the Gemini API key ran out of prepaid credits (402
    RESOURCE_EXHAUSTED). Deep enrichment answered 503 and gave up after 8 retries per work,
    which tripped the 5xx alert. The owner topped up; the two affected works were re-queued
    by hand and enriched. Follow-up #187 (treat out-of-credits as an outage, defer and alert).
    Operator slip during the re-queue: two Cloud Tasks were created without the work id in
    the URL (the WSL `$VAR` stripping gotcha) and were deleted after 16 405 responses.
  - Not exercised against a live model after #188 and #194 deployed. Things only real use
    will show: whether the Librarian presents a row for a book discussed by name, saves only
    what was asked, and fills `because_tropes` from the tools' `tropes` lists.
  - Rows from the 2026-12-11 test conversation were left as they were: a Cress pitch carrying
    Cinder's justification, an unrequested Cress entry on the owner's list, and a Cinder
    entry with no reason.
  - `PITCH_COOLDOWN_DAYS` (default 60) is not in `deploy.yml`; a hand-set value is lost at
    the next deploy.
  - Follow-up issues filed: #182 (structured per-conversation state), #187, #189 to #192
    (provider-neutral backend, Claude and OpenAI providers, reader-owned access), #193
    (review which model each agent uses).
  - NEXT: milestone "3. Catalog data quality" (#145, #82, #81, #72, #178).

### 2026-12-11 - Pitch identity: the Librarian can only present or save the book it names
- **Status**: Completed. PR #194 merged 2026-12-11 (`f765a11`) and deployed. Not exercised
  against a live model: the owner chose to verify through normal use.
- **Description**: Title check on `present_recommendations` and `save_to_read` (the title
  the Librarian uses must name the work id it sends), catalog title echoed back, prompts
  tightened on both backends, and a chat-directed save now carries its reason and records
  the pitch when the book was never presented.
- **URL**: branch `fix/pitch-identity`; bug entry 2026-12-11 in bugs.md; ADR-073.
- **Notes**: Found in the first live conversation after PR #186. Existing wrong rows from
  that conversation are untouched: the reader can remove the unrequested Cress entry in the
  app, and asking the Librarian to add Cinder again with this fix deployed fills in its
  reason (`save_to_read` on a listed book with no pitch records one). `title` is a required
  argument, so a model call without it is refused; the first chat turns after deploy are
  the smoke test (rollout note in ADR-073).

### 2026-12-10 - GH #128: cleanup tool for the pre-fix group justifications
- **Status**: Completed. PR #184 merged 2026-12-11 (`bd8e1d3`). Length mode selected 0 rows
  on prod; ids mode applied to an owner-reviewed list on 2026-12-11: 14 active justifications
  set to NULL (a 15th had been removed from the list by its reader between review and run,
  which the dry run refused until it was dropped). 11 active justifications kept.
- **Description**: `scripts/cleanup_long_justifications.py` sets `justification = NULL` on
  selected active picks. Two selection modes: by length (over `MAX_JUSTIFICATION_CHARS`,
  500) or by a reviewed list (`--ids-file`, one suggestion UUID per line). Dry run writes a
  JSON report (full text + SHA-256 per row); `--apply --report` writes exactly those ids in
  one transaction and refuses on any drift.
- **URL**: https://github.com/jaydee829/shelfwright/issues/128
- **Notes**: Runbook `docs/runbooks/justification-cleanup-128.md`. The length rule found
  nothing in prod: every active justification is 500 characters or shorter (longest 332),
  and the damage is short group-style reasons (one reason shared by several picks, or about
  another book) that no rule on the row can tell from good ones. Ids mode was added so a
  person's reviewed list is applied with the same report and drift gate. Column-explicit SQL
  so it runs on either side of the `to_read` migration that adds columns to `suggestions`. The
  old text is not recoverable as a per-book reason; the report keeps it for restore-by-id.

### 2026-12-10 - GH #160, #129: To Read list and Reading now (PR 1 of 3)
- **Status**: Completed. Prod migrated to `e5f6a7b8c9d0` on 2026-12-11 (224 suggestions
  unchanged; 205 active picks copied to 205 entries: 28 chat, 176 import saved, 1 import
  reading; 0 users with differing counts; 0 window drift), then PR #185 merged (`d343285`)
  and deployed. #129 closed after the owner exercised Start reading and Finished on prod.
- **Description**: New `to_read` table and `toread.service`; `/api/to-read` routes; To Read tab
  replaces Picks (Reading now / On the list, Start reading, Finished, I read this, Put back,
  Remove with Undo, Add a book); History lists in-progress books first; imports of to-read and
  currently-reading shelves land on the list; works-merge handles `to_read`.
- **URL**: https://github.com/jaydee829/shelfwright/issues/160 ,
  https://github.com/jaydee829/shelfwright/issues/129
- **Notes**: ADR-070, runbook `docs/runbooks/to-read-rollout.md` (migrate prod BEFORE merge).
  `/api/recommendations` and the Picks view are gone; `/recommendations` redirects to
  `/to-read`. Two transitional writes are removed by PR 2 (#163). PR 3 is #68.

### 2026-12-10 - GH #128: per-book recommendation justifications
- **Status**: Completed. PR #181 merged 2026-12-10 (`be3544c`) and deployed; #128 closed.
- **Description**: `log_suggestion` contract (one call per book, one-or-two-sentence rationale
  about that book) stated in the tool description and both Librarian prompts; justifications
  over 500 characters are not stored; one-shot Critic returns structured picks.
- **URL**: https://github.com/jaydee829/shelfwright/issues/128
- **Notes**: ADR-069, bugs.md 2026-12-10. Backend/prompt only — no frontend change. Existing
  prod rows keep their old text; the repair proposal is in the PR description (not run).

### 2026-12-10 - Milestone "1. Ready for new users" complete; issues regrouped into milestones
- **Status**: Completed (milestone closed 2026-12-10).
- **Description**: All open issues were sorted into GitHub milestones on 2026-12-09:
  1 Ready for new users (#104, #105, #106, #114, #137) / 2 Picks and recommendations (#88,
  #128, #129, #160, #163, #68) / 3 Catalog data quality (#145, #82, #81, #72, #178) /
  4 Librarian and library views (#84, #56, #107, #71, #14) / 5 Platform upkeep (#171, #172,
  #173, #115, #152) / 6 Mobile app (#162, #161) / Monetization (parked: #156, #157, #158).
- **URL**: https://github.com/jaydee829/shelfwright/milestones
- **Notes**: Milestone 1 shipped as five PRs merged one at a time with a deploy check between
  each: #176, #177, #175, #159, #174. Small deferred cleanups are listed on GH #152.

### 2026-12-10 - GH #105 (+ ChatView half of #104): frontend races and chat error states
- **Status**: Completed. PR #174 merged + deployed 2026-12-10.
- **Description**: Chat Send / New chat wait for the initial load or its retry (a late history
  load can no longer clobber a sent message); failed load shows a retry banner; failed New chat
  shows an inline error. Library search uses a latest-request token. History Delete and Load
  more take turns.
- **URL**: https://github.com/jaydee829/shelfwright/pull/174
- **Notes**: Blocking the send was chosen over merging late history under the optimistic
  message because messages have no ids (a merge could show a turn twice). ChatView still uses a
  local error banner, not the shared `LoadError` (GH #152). Open: `RecommendationsView` `busy`
  holds one card id.

### 2026-12-10 - GH #104: shared load/error/retry for every view, recoverable auth gate
- **Status**: Completed. PR #159 merged + deployed 2026-12-10 (ChatView items in PR #174).
- **Description**: `lib/useLoad.ts`, `lib/retry.ts`, `components/LoadError` and
  `components/AccessRetry`; History, Picks, Analysis and Libraries resolve to content, empty
  state or an error card with retry; the access probe retries then shows a retry screen;
  Libraries cannot be saved before the saved list has loaded.
- **URL**: https://github.com/jaydee829/shelfwright/pull/159
- **Notes**: bugs.md 2026-12-09. New views should use `useLoad` + `LoadError`.

### 2026-12-10 - GH #106: import resilience
- **Status**: Completed. PR #175 merged + deployed 2026-12-10.
- **Description**: New user-scoped `GET /api/import/active` (shares one query with the commit
  gate) lets the Import page resume a running job after reload; a validated local pointer keeps
  a finished report reachable; status polling backs off 4s-30s and stops after 5 failures with a
  "Check again" action; file input guarded; server refusal messages surfaced.
- **URL**: https://github.com/jaydee829/shelfwright/pull/175
- **Notes**: A finished import now stays on the page until "Import another file". Polling does
  not pause in a hidden tab (GH #152).

### 2026-12-10 - Request-access mail moved to Resend (sender access@shelfwright.app)
- **Status**: Completed. PR #179 merged + deployed 2026-12-10; verified live by the operator.
- **Description**: A Gmail security hold blocked creating an app password for a week, and the
  operator chose a transactional mail service permanently. Mail goes through Resend's SMTP
  relay; DNS for shelfwright.app is hosted at Cloudflare (Resend DKIM + `send` SPF/MX records,
  and a `_dmarc` TXT `v=DMARC1; p=none;` added 2026-12-10).
- **URL**: https://github.com/jaydee829/shelfwright/pull/179
- **Notes**: ADR-065 addendum. The approval link is the credential: the decision page is not
  sign-in gated (operator's choice; notices go only to the ops mailbox).

### 2026-12-09 - Dependencies locked; mcp 2.x; automated Claude PR review
- **Status**: Completed. PRs #166, #167, #170 merged + deployed 2026-12-09.
- **Description**: #167 migrated to `mcp` 2.x after an unpinned major release turned CI red and
  blocked deploys; #170 committed `uv.lock` and made CI, the deploy gate and both images install
  it; #166 added the `review` check (Claude Code GitHub Action) that replaced the sunset Gemini
  reviewer.
- **URL**: https://github.com/jaydee829/shelfwright/pull/170
- **Notes**: ADR-064, ADR-066; bugs.md 2026-12-09. Follow-ups: GH #171 (ADK `SequentialAgent`
  deprecation), #172 (Starlette 1.x / FastAPI compatibility read), #173 (automated upgrades;
  nothing upgrades on its own any more). Local venvs must be re-synced:
  `uv sync --locked --extra dev --extra claude`.

### 2026-12-09 - Product direction: Shelfwright stays free; Support link only
- **Status**: Completed. PRs #164 and #168 merged + deployed 2026-12-09.
- **Description**: Owner decision 2026-12-09: no paid tier until the product and user feedback
  are further along. A thank-you Support link (top bar, opens buymeacoffee.com/shelfwright) is
  the only monetization surface; there is no entitlement behind it. #168 also made the theme
  toggle a bare glyph on phones and repaired the visual-QC harness for the `/api` prefix.
- **URL**: https://github.com/jaydee829/shelfwright/pull/164
- **Notes**: Paid-tier work is parked under the Monetization milestone: #156 (BMC webhook +
  entitlements, closed unmerged), #157 (BYOK), #158 (monetization ADR — its "ADR-064" number is
  now taken on main and must be renumbered). Both parked migrations must be re-pointed onto
  `d4e5f6a7b8c9`. #155's free-tier limits stay in force as cost protection. A BMC webhook is
  registered at /webhooks/bmc but that route is not deployed.

### 2026-12-09 - GH #137: Concurrent trope/style creation — loser adopts the winner's row
- **Status**: Completed. PR #177 merged + deployed 2026-12-10. The read-only audit ran against
  prod 2026-12-10: 0 duplicate style groups, 0 race-marked import rows.
- **Description**: Trope get-or-create now recovers from a lost creation race inside a
  SAVEPOINT; style creation is serialized by a transaction-scoped advisory lock (no unique
  constraint exists to lean on); `_safe_standardize` no longer swallows database errors.
- **URL**: https://github.com/jaydee829/shelfwright/issues/137
- **Notes**: ADR-068; bugs.md 2026-12-09. The issue's "silently dropped link" premise was
  disproved on real Postgres (whole-transaction abort + retry instead). Follow-ups for the
  operator: run `python scripts/audit_concurrent_create.py` (read-only) against prod; if it
  lists duplicate styles, a merge tool + `uq_styles_category_name` migration is the durable
  fix (not built here). Audit came back clean, so the constraint can go straight in: GH #178.

### 2026-12-09 - GH #114: Monitoring, alerts, rollback runbook, min-instances decision
- **Status**: Completed. PR #176 merged + deployed 2026-12-10 (first live run of the
  rollback-aware deploy steps: green, rollback step skipped). `infra/10-monitoring.sh` APPLIED to
  prod 2026-12-10: 1 email channel (ops mailbox), 1 uptime check, 11 policies, all accepted by
  the Monitoring API on the first apply. Email delivery confirmed with a temporary always-true
  policy (since deleted); the console has no "send test notification" for email channels.
  Still unobserved: the two log-match policies matching a real event; rollback/restore unrehearsed.
- **Description**: `infra/10-monitoring.sh` + 11 alert-policy files (uptime, 5xx ratio, memory,
  instance terminated, revision failed, Cloud Tasks depth/failures, Cloud SQL disk/connections/
  CPU), deploy.yml auto-rollback on a failed live smoke, runbooks `monitoring-alerts.md` and
  `rollback.md`, min-instances kept at 0 with the cost worked out.
- **URL**: https://github.com/jaydee829/shelfwright/issues/114
- **Notes**: ADR-067. Metric types, flags and prices were read from Google's docs on the day and
  are cited in the runbook; nothing was run against GCP, and the runbook lists exactly what only
  the first apply can confirm. `test/unit/test_monitoring_wiring.py` drives the script against a
  stub gcloud (create / update-in-place / dry-run / refuse-on-duplicate / abort-on-failed-lookup).

### 2026-12-09 - GH #165: Request-access sign-up (name form + one-click operator approval)
- **Status**: Completed and LIVE. PR #169 merged 2026-12-09; prod migrated to `d4e5f6a7b8c9`
  2026-12-10 UTC after an on-demand backup; email switched on 2026-12-10 via Resend (PR #179,
  sender `access@shelfwright.app`, repo Variable `ACCESS_REQUEST_SECRETS=enabled`). Operator
  verified the whole flow on prod the same day (form -> notice -> Approve link -> "you're in"
  email -> new account signs in); both emails landed in the inbox.
- **Description**: The not-invited page is now a request form (first/last name; email =
  verified Google address). Requests land in a new `access_requests` table; the operator is
  emailed signed Approve/Decline links (confirm page on GET, decision on POST) or uses
  `librarian access list|approve|decline`. Approval creates the `users` row. Gate unchanged
  (`SIGNUP_MODE=invite`).
- **URL**: https://github.com/jaydee829/shelfwright/issues/165
- **Notes**: ADR-065; security.md "Request-access sign-up"; operator steps in
  `docs/runbooks/request-access-rollout.md` (migrate BEFORE merge — ADR-058; secrets are
  opt-in via repo Variable `ACCESS_REQUEST_SECRETS`). Two issue premises were corrected in
  the build: code does NOT go live before the migration (the guard fails the revision), and
  an out-of-band `--update-secrets` does not survive the next deploy.

### 2026-07-13 - PHASE 6.1–6.3 COMPLETE: scaling hardening groupings 1–3 — 19 of 27 issues closed
- **Status**: Completed — all shipped, deployed, and issue-closed with evidence; prod schema
  migrated and dedup-gated sequence executed live.
- **Description**: Three spec→plan→subagent-driven cycles closed #89–#99, #101–#103,
  #108–#112 (+#123; #88 root-cause-fixed, frontend half open). 6.1 (PR #120): deploy.yml 2Gi
  pin, durable squash fix, SQL backups+PITR, ADR-058 startup migration guard, stranded-import
  retry. 6.2 (PRs #121/#122, ADR-059): working embedding cache, outbound timeouts, pool
  hygiene + consolidation, all mesh tools/auth/enqueues off the event loop, sessions never
  span external calls, chat add-book re-routed two-phase with the Librarian announcing
  background analysis. 6.3 (PRs #124/#126, ADR-060): contributor-merge data-loss fix +
  SAWarning-as-error, shared trope predicate, garbage-title gate, honest reading dates,
  cache upsert, embeds warmed out of sessions; migration `48e3762d6c0c` (5 uniques, 9 FK
  indexes, 13 timestamptz, `deep_enriched_at` backfilled 454/454) applied via the operator-
  gated sequence in `docs/runbooks/phase6-3-schema-rollout.md` — snapshot → dry-run →
  operator approval → drift-refusing apply (3 duplicate suggestions deleted, prod otherwise
  clean) → alembic → merge → deploy (rev 00032-lqq).
- **URL**: PRs #120, #121, #122, #124, #126; ADRs 058–060; CLAUDE.md (verification mentality).
- **Notes**:
  - Remaining Phase 6: **6.4 cost guards (#100 — contains the paid-tier decision — and
    #113)**, 6.5 frontend resilience (#104–#107), 6.6 ops maturity (#114, #115).
  - Open follow-ups: 3 duplicate work pairs (report-only, operator triage — ids in the
    2026-07-13 dedup report); first `--requeue-unenriched` post-check not yet run; operator
    chat smoke recommended; watch pool 5+2 during the next bulk import and deep-scout
    latency vs the 120s Gemini timeout.
  - Process note: the review layering (per-task → whole-branch on the most capable model →
    adversarial pass) caught real bugs at EVERY layer that all previous layers missed —
    incl. a cold-start auth race, a review-gate bypass, cross-class dedup row loss, and a
    pre-migration-schema crash found only by running the gate tool against live prod.

### 2026-07-12 - LAUNCH: Shelfwright rebrand + canonical domain (GH #79) — SHIPPED; issue scrub
- **Status**: Completed — live and verified.
- **Description**: Product renamed **Shelfwright**; https://shelfwright.app is the canonical host
  (Cloud Run apex domain mapping, ADR-057; `www` 301s to apex at Cloudflare). Repo renamed to
  `jaydee829/shelfwright` (WIF provider condition + deployer-SA binding updated — GitHub's rename
  redirect does NOT cover OIDC claims; post-rename deploy verified green). PyPI name claimed
  (`shelfwright` 0.0.1 stub from `packaging/pypi-stub/`). UI branding = Shelfwright; "the Librarian"
  stays as the chat persona. Fresh-user sign-in verified on the new domain — a single canonical host
  permanently closes the #116 redirect_uri_mismatch bug class.
- **URL**: PRs #117 (launch) + #118 (rename follow-ups); operator runbook `docs/runbooks/shelfwright-launch.md`
- **Notes**: Issue scrub done the same day: closed #79 (this launch), #13 (Phase 4 web/analysis —
  shipped via #43/#44/#74/#86/#59), #8 (Phase 1 infra, long complete). Verified still open before
  keeping: #89 (deploy.yml still pins 512Mi) and #90 (squash-merge setting still `COMMIT_MESSAGES`).
  All 27 scaling-review issues (#89–#115) remain open — Phase 6 not started.

### 2026-07-02 - REVIEW: full-codebase scaling review (beta → dozens of users) — 27 issues filed (#89–#115)
- **Status**: Review completed; all findings filed as GitHub issues; fixes not yet started.
- **Description**: Five-track review (backend API, DB/core, enrichment pipeline, frontend, infra/CI) of
  `origin/main` (`96d1000`) focused on bugs, architecture, and handful→dozens scaling. 27 issues filed
  (#89–#115) + a root-cause comment on #88 (duplicate Picks = `log_suggestion` never dedups). Roadmap:
  new "Phase 6 — Scaling Hardening" section in `plan.md` prioritizes them.
- **URL**: https://github.com/jaydee829/shelfwright/issues (filter `created:2026-07-02`)
- **Notes**:
  - **Act first (prod risk)**: #89 deploy.yml still pins 512Mi — every deploy reverts the OOM fix (verify
    live memory NOW); #91 no Cloud SQL automated backups; #90 durable `[skip ci]` squash fix (repo setting).
  - **Scaling blockers**: #93 event-loop blocking (sync MCP tools inline in chat — one enrichment freezes
    the instance for all users); #94 sessions held across LLM calls; #95 no unique constraints behind
    get-or-create (dup works/authors under concurrent import); #102 pool config vs db-f1-micro (~25 conns).
  - **Verified bugs**: #96 contributor-drop on existing works (SAWarning repro); #98 ScoutManager never
    returns falsy → garbage titles become communal Works (the 404 path is dead code); #99 import rows
    stranded `pending` after failed enqueue; #97 deep pass returns success on total failure (extends DEBT-035).
  - **Cost/quota**: #100 enrichment is unmetered on the shared Gemini key, no per-user caps; deep-queue
    drain math ≈ 3-5 works/min → 3000-task backlog ≈ 10-17 h; paid tier is a prerequisite for dozens of users.
  - **Frontend**: #104 systemic missing error/retry (eternal "Loading…" on cold start; Settings can wipe
    saved libraries); #105 races; #106 import-view resilience; #107 history search.
  - **DB hygiene**: #108 tz-naive datetimes, #109 FK indexes, #110 availability_cache race/eviction,
    #111 `has_real_trope` reuses the unsafe `justification` distinguisher #69 corrected, #112/#113 MCP-tool
    data-quality fixes; #114 monitoring/alerts/rollback; #115 low-severity checklist.
  - Reviewer calibration: multi-tenancy discipline, `/internal` OIDC gate, SSE lifecycle, import state
    machine, and WIF/deploy gating were all verified **solid** — the gaps are concentrated in blocking-I/O
    architecture, config drift, and missing enforcement (constraints/quotas/alerts), not in auth or tenancy.
  - Note: the CD anomaly root cause (#90) was independently re-derived by the review; bugs.md had already
    diagnosed it 2026-06-22 — key_facts.md's stale OPEN note (fixed in this PR) caused the false "unsolved" state.

### 2026-06-26 - Safari-mobile sign-in fix: same-origin Firebase auth helper (#78) — SHIPPED + DEPLOYED
- **Status**: Completed — merged + deployed; prod proxy verified live. (Remaining: a human Safari-device sign-in test.)
- **Description**: Safari-mobile users couldn't load the app (Firebase Auth "missing initial state" — storage partitioning, because `authDomain` `firebaseapp.com` ≠ the same-origin Cloud Run app host). Fix = reverse-proxy Firebase's `/__/auth/*` helper through FastAPI + runtime `authDomain = window.location.host`, so the helper is first-party. Option A of the brainstorm. Implemented via subagent-driven execution (backend + frontend each spec+quality reviewed + final whole-branch review).
- **URL**: PR #85 (`4fa31b1`); bug #78; future-evolution enhancement #79; ADR-055; spec `docs/superpowers/specs/2026-06-26-safari-mobile-auth-fix-design.md`; runbook `docs/runbooks/safari-auth-fix-rollout.md`
- **Notes**:
  - No Google OAuth client edits and no pipeline change; the serving host is already in Firebase Authorized domains. New `api/firebase_auth_proxy.py` (async httpx, fixed upstream + `/__/auth/` prefix, registered before the SPA catch-all, relaxes `X-Frame-Options`→`SAMEORIGIN`, path-traversal guard, forwards UA/XFF for anti-abuse). `httpx` promoted to a runtime dependency.
  - **Gemini review** addressed (`50980de`): the HIGH `X-Frame-Options` case-insensitivity flag was a non-issue (httpx lowercases header keys — verified on 0.28.1; added a mixed-case test); UA/XFF forwarding + path-traversal guard added.
  - **Deployed** 2026-06-26 (CD auto-fired on `4fa31b1`, no anomaly); prod proxy verified: `GET https://librarian-api-…run.app/__/auth/iframe.js` → 200 `text/javascript` (first-party, not the SPA shell).
  - **#79** captures the deliberate future path (custom domain + CDN, optionally Firebase Hosting). Option A is forward-compatible — runtime `authDomain` carries onto a custom domain/Hosting unchanged; under Hosting the proxy can be retired.
  - Root cause is industry-wide (Firefox TCP, Chrome Privacy Sandbox), not Safari-only — this is best practice, not a band-aid. See bugs.md 2026-06-26.

### 2026-06-26 - Line-ending normalization (`.gitattributes` `* text=auto eol=lf`)
- **Status**: Completed — PR #80 (`4f239fc`) merged.
- **Description**: `core.autocrlf=true` on Windows produced persistent CRLF-vs-LF churn (every text file showing as modified in `git status`). Added `* text=auto eol=lf` + binary rules and renormalized the 5 files that had CRLF committed in the index (line-ending-only). Kept separate from the Safari fix PR to keep that diff focused.
- **URL**: PR #80

### 2026-06-25 - Library Links + Live Availability (#57) — SHIPPED + DEPLOYED
- **Status**: Merged + deployed; migration applied on prod; working live.
- **Description**: "Where to get it" for recommended books — a live Libby/OverDrive availability badge for the user's saved libraries, free→local→retail links (Libby/Hoopla/Bookshop/Amazon), a `check_availability` chat MCP tool, and a Settings library picker. Subagent-driven (10 TDD tasks + per-task spec/quality review + final whole-branch review).
- **URL**: PR #73 (`3039e75`), search-fix PR #76 (`06d3660`); enhancement #75; ADR-053
- **Notes**:
  - Architecture: one isolated unofficial-Thunder client (`availability/overdrive.py`, `x-client-id=dewey`, swappable for the official partner API) + read-through `availability_cache` (4h TTL) shared by the recs REST endpoint AND the MCP tool + pure `links.py` (links never depend on Thunder → outage degrades to links-only) + `user_libraries` table (public slugs, not the keyring). Migration `c4f81a2d9b6e` (applied on prod). Spec/plan/runbook under `docs/superpowers/...2026-06-25-library-links-availability*` + `docs/runbooks/library-links-rollout.md`.
  - **#76 (search fix):** Thunder's `/v2/libraries?query=` **ignores the query param** — returns all ~12,963 libraries for any input (even gibberish); Libby's autocomplete host is 403-gated. So the picker only ever showed the first 24 of everything. Fix = a committed `{slug,name}` snapshot (`scripts/fetch_library_directory.py` → `availability/library_directory.json`) filtered server-side (`availability/directory.py`). Also moved the Settings Save button into the header. ADR-053; live-fetch alternative = #75.
  - Gemini-reviewed both PRs (non-blocking; logging + `requests` `params=` + single-pass sort applied). A CI-only `DetachedInstanceError` in the MCP-tool db_integration tests was caught + fixed (bugs.md 2026-06-25).
  - **Deferred (separate future issues):** checkout/holds + a Hoopla availability badge → need an OverDrive/Hoopla **partnership** (business gate, not engineering); #75 (live-fetch+cache directory); #56 (inbound web-link reading).

### 2026-06-24 - Catalog QC: contributor dedup + trope-name cleaning + fallback prune
- **Status**: Code merged; operator backfills partially applied (see Notes)
- **Description**: A run of backend catalog-quality cleanups on the bench (off `main`), all subagent-driven + Gemini-reviewed.
- **URL**: PRs #63, #64, #67, #69; enhancement #70
- **Notes**:
  - **#63** (`fix/author-trope-cleanup`) — dedup duplicate `Author`/`Narrator` rows (case/whitespace variants, role-preserving) + `clean_trope_name` + 3 persist guards + `scripts/clean_catalog.py` (`--contributors`/`--tropes` + `is_prod_url`/`--yes`). In-flight fixes: trope-split link fan-out P0, CLI dry-run ordering, deterministic survivor (CI flake), in-place re-points. **Operator applied `--contributors` on prod.**
  - **#64** (`ae0bc45`) — `clean_trope_name` preserves genuine free-text tropes **verbatim** (only genre/mood slugs are canonicalized/dropped); the genre pipeline was mangling real tropes (`/` split, casing). Dirty-trope set dropped 506→35, embedding calls 308→16. Perf nit: merged maps hoisted to module constants.
  - **#67** — two-phase fallback layer fix, "Shape B" + `--prune-fallbacks` (bugs.md 2026-06-23 / ADR-052).
  - **#69** (OPEN, dry-run validated) — corrected the prune distinguisher to genre/mood membership after a prod dry-run caught it deleting real tropes (bugs.md 2026-06-24). **✅ Operator APPLIED `--prune-fallbacks` + `--tropes` on prod 2026-06-24 (run from the #69 branch). ⚠️ Still MERGE #69 — `main`'s prune is still #67's unsafe `justification IS NULL` version until it lands.**
  - **#70** — enhancement: semantic over-collapse of tropes (the ~14 attractor canonicals). The real recommendation-quality lever; deferred.

### 2026-06-23 - FRONTEND-NEXT: frontend backlog / next directions
- **Status**: Open (backlog — picked from a "what's next" review; frontend is visually in a good place after Visual Identity v2 + nav/import polish)
- **Description**: Candidate next frontend work, split by whether it needs the backend bench.
- **URL**: GitHub issues #13, #57, #68, #56
- **Notes**:
  - **Frontend-only (no bench dependency):**
    - **Analysis viz upgrade (GH #13 "Phase 4: Web Interface and Analysis")** — `/analysis` already returns `top_tropes`/`genres`/`moods`/`formats`/`authors`/`narrators`; build a **Trope Cloud + charted genres/moods/formats** with these. (Adds Recharts, or do it CSS/SVG to stay dependency-light — a design choice.) Recommended starting point.
    - **"Links to works" MVP (GH #57)** — "Find on Amazon/Libby/Hoopla" buttons on rec/history cards generated from title+author search URLs (no backend). Deep links via ISBN need the bench later.
    - **GenreIcon regex tightening** — newly unblocked now that the bench standardized genres (tag-cleaning PRs #60/#61/#63/#64); ensure every canonical genre maps to an icon. See memory `genreicon-regex-revisit`.
    - **Visual Identity v2 small fast-follows** — `NewMarker kind="enriched"` (teal) variant; font `<link rel=preload>` + weight subsetting.
  - **Frontend + a small bench ask (coordinate):**
    - **"Why this rec" highlight + trope chips on Recommendations (GH #68)** — the reserved `.chip--special` glow tier (designed in VI v2 PR #59, currently unused) wired to real data; needs `tropes` + a "why"/driver flag in the `GET /recommendations` payload (additive, same precedent as the `genres` field). See memory `visual-identity-v2-design`.
    - **Author-Style radar (part of GH #13)** — needs `/analysis` to expose author/narrator style attributes (in the DB, not in the payload yet).
  - **Backend-heavy (NOT frontend):** GH #56 (read a URL in chat → enrich the listed books) — explorer/scout work for the bench.

### 2026-06-15..17 - BETA-FEEDBACK: ship + deploy operator's beta feedback (A1–E1)
- **Status**: Completed + deployed
- **Description**: Triaged the operator's friends-and-family beta feedback into 8 items and shipped each
  via its own brainstorm→spec→plan→subagent-driven PR (all Gemini-reviewed, squash-merged):
  #49 A2 default-3 recs + D1a Librarian `check_reading_history`; #50 A1 ≥1-new novelty guarantee +
  A3 re-read labels; #51 B1 chat activity trail; #52 C1/C2 enrichment visibility + tropes in History;
  #53 D1b history edit/delete; #54 E1 dark mode.
- **URL**: specs/plans under `docs/superpowers/{specs,plans}/2026-06-{10,15,16,17}-*`
- **Notes**: Deployed to prod 2026-06-17 — image `librarian-api:3d2dafe` via manual `workflow_dispatch`
  (see bugs.md CD anomaly). No migrations/new secrets for #50–#54. Follow-ons: DEBT-035 (below);
  "Visual Identity v2" redesign (extends the ADR-049 token layer).

### 2026-06-16 - DEBT-035: Detect stuck/failed background enrichment
- **Status**: Open (deferred from C1/C2 enrichment-visibility by decision)
- **Description**: Enrichment status is DERIVED from trope presence (no enriched_at/status column), so a deep pass that failed, found no tropes, or whose Cloud Task never fired is indistinguishable from one still in flight — History shows "Enriching…" indefinitely.
- **URL**: spec `docs/superpowers/specs/2026-06-16-enrichment-visibility-design.md` (D5)
- **Notes**: Future fix needs a creation/enqueue timestamp (Work has no created_at) + a timeout sweep or explicit status to flag long-pending works as failed/retryable; pairs with a retry action alongside D1b (history edit/delete).

### 2026-01-27 - MEM-001: Initialize Project Memory
- **Status**: Completed
- **Description**: Setting up `docs/project_notes/` and memory protocols.
- **URL**: N/A

### 2026-01-30 - ST-002: Phase 1 Step 3 - DVC & Orchestration Refactor
- **Status**: Completed
- **Description**: Fixed DVC tracking, refactored Dagster orchestration, and added unit tests for sensors.
- **URL**: [walkthrough.md](file:///C:/Users/Justin.Merrick/.gemini/antigravity/brain/49c17630-e020-4fd4-b696-bf6db697431f/walkthrough.md)

### 2026-01-30 - ETL-003: Phase 2 Step 1 - Ingest Refactoring
- **Status**: Completed
- **Description**: Refactored CSV cleaning, implemented `HistoryIngestor` class for model mapping, and updated Dagster orchestration.
- **URL**: [walkthrough.md](file:///C:/Users/Justin.Merrick/.gemini/antigravity/brain/5ce3f9cf-5c02-4fc9-b36b-dfd010ef9c9c/walkthrough.md)

### 2026-01-30 - ETL-004: Phase 2 Step 2 - MultiSourceScout Implementation
- **Status**: Completed
- **Description**: Implemented `MultiSourceScout` with dual-pathway audiobook scouting (Audible Scraping vs Direct LLM Knowledge) and MLFlow logging.
- **URL**: [walkthrough.md](file:///C:/Users/Justin.Merrick/.gemini/antigravity/brain/0e68aa32-bb55-4a26-824f-540a33780cf3/walkthrough.md)
- **Efficacy Test Plan**:
    1. Run `test_efficacy.py` in an environment with valid `GOOGLE_SEARCH_API_KEY` and `HARDCOVER_API_KEY`.
    2. Review MLFlow experiment `audiobook_scouting_comparison`.
    3. Metrics to compare: `pathway_a_latency` vs `pathway_b_latency`, `pathway_a_minutes` accuracy vs `pathway_b_minutes`.
    4. Goal: Determine if Direct LLM Knowledge (B) is reliable enough to replace Scraping (A).

### 2026-02-06 - ETL-005: Robust Metadata Year Parsing
- **Status**: Completed
- **Description**: Refactored `metadata_scout.py` to use regex for year extraction, improving robustness against various date formats.
- **URL**: [walkthrough.md](file:///C:/Users/Justin.Merrick/.gemini/antigravity/brain/d22419e7-1275-4f93-9170-efa7436e44cf/walkthrough.md)

### 2026-02-06 - ETL-006: Phase 2 Step 3 - TropeManager Implementation
- **Status**: Completed
- **Description**: Implemented `TropeManager` for semantic tag deduplication and embedding using TDD. Achieved 100% test coverage.
- **URL**: N/A

### 2026-02-06 - ETL-007: Phase 2 Step 4 - Dagster Orchestration
- **Status**: Completed
- **Description**: Orchestrated the ETL flow with Dagster using modular assets (`raw_history`, `enriched_metadata`, `vectorized_tropes`). Integrated `MultiSourceScout` and `TropeManager`.
- **URL**: N/A

### 2026-02-06 - ARC-008: Coarse-Grained MCP Strategy
- **Status**: Completed
- **Description**: Refined Phase 3 architecture to use a Hybrid Data Access model and Coarse-Grained MCP tools to handle complex transactions in Flow 2.
- **URL**: N/A

### 2026-02-06 - ARC-009: Phase 2.5 - Abstract Scout Refactor
- **Status**: Completed
- **Description**: Refactored metadata scouting into a hierarchical abstract architecture (`BaseScout` -> `APIScout`/`LLMScout`).

### 2026-02-13 - REC-010: Phase 3 Step 1 - MCP Server Core
- **Status**: Completed
- **Description**: Initialized FastMCP server with `find_recommendations` and `log_suggestion`. Implemented Dual-Verification Pattern with shared JSON fixtures.

### 2026-02-13 - REC-011: Phase 3 Step 2 - Agent Mesh Foundation
- **Status**: Completed
- **Description**: Refactored the Agent Mesh to use the Google ADK "Reasoning Dispatcher" pattern. Librarian now delegates to Analyst, Explorer, and Critic via `AgentTool`. Integrated coarse-grained MCP tools as specialist capabilities.
- **URL**: N/A

### 2026-02-17 - ARC-012: Phase 2.6 - ETL Hardening & Style Enrichment
- **Status**: Completed
- **Description**: Refactored contributor roles, implemented structured Style/Trope models with vectorization, and added "Informed Scouting" context.
- **URL**: N/A
- **Notes**: Includes `LLMTropeScout` and `StyleScout` with 9 author attributes.

### 2026-02-17 - REC-013: Phase 3 - Recommendation Engine Completion
- **Status**: Completed
- **Description**: Implemented temporal re-read logic, hybrid trope/style search, unacted suggestion persistence, and Trope-RAG justifications.
- **URL**: N/A
- **Notes**: Completed the full Specialist Mesh feedback loop (Librarian, Analyst, Explorer, Critic).

### 2026-05-30 - ENV-014: Centralize Dev to WSL2 + Compose Devcontainer
- **Status**: In Progress
- **Description**: Wired the dev container to `docker-compose.yml` (app + db + mlflow on one network), completed `.env.example`, added `.dockerignore`, and ignored `mlruns/`. Centralizing development onto a single machine under Claude Code.
- **URL**: https://github.com/jaydee829/agentic_librarian/pull/15
- **Notes**: Prior machine used a Conda env + a non-Docker agent harness; this machine uses the compose-based devcontainer (deps installed `--system` in-container, no conda). `key_facts.md` Local Development updated accordingly.

### 2026-05-30 - ENV-015: MVP Wiring Gaps (Deep-Dive Findings)
- **Status**: In Progress
- **Description**: Repository deep dive found two "implemented-but-not-wired" gaps to close for a working MVP.
- **URL**: N/A
- **Notes**:
    1. **[Resolved]** `StyleScout` and `LLMTropeScout` were implemented + unit-tested but never registered in `create_scout_manager()`, so live enrichment produced empty styles and no curated tropes (`vectorized_tropes` fell back to genres/moods). Now registered at priorities 5/6 (StyleScout after the audiobook scouts so `narrator_names` is populated first). Covered by mock unit tests + an `api_dependent` live smoke test.
    2. **[Resolved]** `ExplorerAgent` (`agents/services.py`) had no search tool wired. Spec 2 (PR #20) added `GoogleSearchTool(bypass_multi_tools_limit=True)` + its own `EXPLORER_MODEL` (gemini-2.5-flash) + an anti-hallucination instruction; grounded web discovery verified live (real 2024 titles). `search_strategies.py` left as-is.

### 2026-05-31 - REC-017: Audiobook Smoke Coverage Under Free-Tier Quota Constraint
- **Status**: Open (Spec 5 or later)
- **Description**: The Flow 1 smoke test cannot include an audiobook row without risking `429 RESOURCE_EXHAUSTED` on the free-tier Gemini API (20 requests/day). The audiobook path (AudiobookScout + DirectKnowledgeScout + StyleScout + LLMTropeScout) fires 4+ LLM calls per row, exhausting the daily budget on active dev days.
- **URL**: N/A
- **Notes**: Two options: (a) upgrade to a paid Gemini tier; (b) add a separate fixture-driven audiobook smoke that pre-seeds Audible HTML and only exercises the scraping + JSON extraction path (no quota-consuming generate_content calls). The physical-book smoke in `test_flow1_etl_live.py` covers the happy path end-to-end; audiobook is left for a future tier upgrade or fixture-based approach. See bugs.md for the rate-limit failure details.

### 2026-05-31 - REC-016: Spec 4 Requirements Surfaced by Spec 2 Live Runs
- **Status**: Resolved in Spec 4 (ADR-040)
- **Description**: Live Librarian→Explorer runs confirmed the Explorer's grounded discovery works and surfaced recommendation-flow work for Spec 4.
- **URL**: N/A
- **Notes**:
    1. **Web-candidate de-dup (Case 1)**: when the Explorer surfaces a title already in the DB (a prior suggestion or read book), resolve it to the existing `Work` (title/author match) and prefer the DB entry over the bare discovery.
    2. **Scout-enrichment of new discoveries (Case 2)**: a web-discovered book not in the DB has no tropes/styles; enrich it via the `ScoutManager` (Flow 1) so the Critic can rank/justify it — new machinery (e.g. an `enrich_work` tool, or a discover→enrich→persist→rank step).
    3. **Librarian one-shot orchestration**: `run_recommendation` is one *call*, not a forced answer; the conversational Librarian sometimes asks a clarifying question or delegates non-deterministically. Tune so a one-shot recommendation request commits to a best-effort recommendation.
    4. **Multi-agent final-response extraction**: in some delegation runs the Librarian ends on a tool/transfer event with no text, so `asend` returned "(no response)". Harden the runtime's final-text extraction for multi-agent chains.
    - Interim safety net shipped in Spec 2: `get_work_details` guards non-UUID ids (see bugs.md).
    - Items 1 (web-candidate de-dup) and 2 (scout-enrichment of discoveries) are handled by `enrich_and_persist_work`; items 3 (one-shot determinism) and 4 (final-response extraction) are handled by the fixed-order SequentialAgent pipeline returning `state['recommendation']` (ADR-040).
    - **[2026-06-01]** Item 3 (one-shot commitment) addressed: the SequentialAgent already enforces step
      order, and CRITIC_INSTRUCTION now tells the Critic to always commit to a best-effort recommendation
      (never ask a clarifying question / never return empty). Item 4 (multi-agent final-text extraction)
      remains open — re-evaluate after a post-enrichment-hardening e2e.

### 2026-05-31 - REC-018: Spec 4 Follow-ups (Critic ranking + live e2e verification)
- **Status**: Item 2 **Resolved (2026-06-02)** — the full live chain ran end-to-end: the ADK backend (`test_recommendation_e2e`) and the Claude backend (`test_claude_e2e`) each produced a justified recommendation and logged a Suggestion (verified in the DB). Item 1 (explicit candidate ranking) remains **Open** as a recommendation-quality refinement.
- **Description**: Refinements surfaced by the Spec 4 final review.
- **URL**: N/A
- **Notes**:
    1. **Explicit candidate ranking**: the pipeline gathers `state["candidate_ids"]` (internal + enriched discoveries) but the `CriticAgent` re-derives candidates via its own `search_internal_database`. Enriched discoveries are still rankable because they are persisted with embeddings (the Critic's vector search surfaces them), but ranking is not *guaranteed* to include a specific discovery. Refinement: feed `candidate_ids`/`targets` into the pipeline Critic (without disturbing the shared conversational Critic) and have it `get_work_details` each id. Pairs with the LoggerAgent TODO (log the Critic's ranked top pick, not gather-order `candidate_ids[0]`).
    2. **Live e2e verification pending**: `test_recommendation_e2e.py` (api_dependent) could not be live-verified during Spec 4 — Gemini free-tier quota was exhausted (429). Each pipeline piece is covered by deterministic offline tests, and the critical `CriticAgent` `output_key="recommendation"` wiring is asserted offline (`test_pipeline_assembly.py`), but the full live chain (real Analyst/Explorer/Critic) must be run once when quota is available to confirm a justified recommendation is produced and logged.

### 2026-06-01 - REC-019: Verify Claude Explorer web-search tool name on first live run
- **Status**: Resolved (2026-06-01) — first live `test_claude_e2e` PASSED. `allowed_tools=["WebSearch"]` is correct: Claude's Explorer performed real web searches and surfaced live titles (e.g. *A Taste of Gold and Iron*, *The Shadows Between Us*); the Critic produced a full Trope-RAG report and `log_suggestion` persisted it. Run on the Max subscription via the in-container `claude` CLI (auth persisted in the `claude_auth` volume + `CLAUDE_CONFIG_DIR`). Gemini enrichment sub-step hit the 2.5 daily cap and degraded gracefully (didn't fail the run).
- **Description**: The Claude backend's Explorer step passes `allowed_tools=["WebSearch"]` (Claude Code's built-in web-search tool; `allowed_tools` uses PascalCase CLI tool names, cf. `["Read", "Grep"]`). This cannot be verified without an authenticated `claude` CLI.
- **URL**: N/A
- **Notes**: On the first live `test_claude_e2e` run (after `claude` auth), confirm the Explorer actually performs a web search. If it does not, the correct identifier may be the server-tool name `"web_search"` — change `agents/backends/claude.py` accordingly. The shared `EXPLORER_INSTRUCTION` was made tool-agnostic ("use your web search tool") so it reads correctly for both the ADK (`google_search`) and Claude (`WebSearch`) backends.

### 2026-06-01 - REC-020: Pipeline should tolerate transient LLM 5xx (live e2e finding)
- **Status**: Resolved (2026-06-01) — shared `HttpRetryOptions` (5 attempts, exp backoff, codes 429/500/502/503/504) applied to every Gemini call: ADK agents via `Gemini(retry_options=...)` (ADK plumbs it into the genai client's `HttpOptions`, google_llm.py) and scout/embedding `genai.Client(http_options=...)`. Paired with model routing (ADR-042): non-grounding mesh on gemini-3.1-flash-lite, grounding on gemini-2.5-flash — two separate 15-RPM free buckets instead of one. Google Books enrichment-burst backoff is the remaining piece (tracked under REC-016).
- **Description**: The first full live recommendation e2e (ADK backend) ran the whole chain (Analyst → Explorer found real 2024 romance titles → enrichment → Critic) but crashed when a Gemini call returned `503 UNAVAILABLE` ("model experiencing high demand"). The error propagated uncaught from `LlmAgent` through `run_recommendation`. Google Books also 429'd from rapid enrichment calls (degrades gracefully — discoveries skipped).
- **URL**: N/A
- **Notes**: A transient 5xx from one agent's LLM call should not crash the whole recommendation. Add retry-with-backoff on transient 5xx (ADK retry config or a wrapper) for the mesh/pipeline LLM calls; consider light rate-limiting / backoff for the per-discovery Google Books enrichment burst. Re-running when Gemini is not under load should succeed. (The array-truthiness bug surfaced in the same run is fixed + regression-tested.)

### 2026-06-01 - REC-021: Style "name" can be a dict — enrich_and_persist_work crashes on persist (live e2e finding)
- **Status**: Resolved (2026-06-01) — StyleScout output normalized to {attr: str} (_flatten_style_map hoists one nested level, drops non-strings) and persist_enriched_work guards every style loop via _iter_style_items (skips+warns on non-string values). Unit + db_integration regression tests.
- **Description**: During the successful PR #22 live e2e, `enrich_and_persist_work` for one discovered book failed with `psycopg2.ProgrammingError: can't adapt type 'dict'`. A Style was looked up/created with `styles.name` = a nested analysis dict (`{'prose_density': '…', …}`) instead of a string label. The StyleScout's structured style analysis is being passed through as the Style *name*. Caught by the `except Exception` in `enrich_and_persist_work` (degrades gracefully — that work's styles aren't persisted; the run continued and still produced a recommendation).
- **URL**: N/A
- **Notes**: Fix in `persist_enriched_work` / the StyleScout→Style mapping (mcp/server.py + scouts): a Style needs a scalar string name; the prose-density-style analysis object should map to `Style.description` or be decomposed into named style rows, not used as the name. Add a regression test that persists a discovered work whose StyleScout output is a dict-shaped style.

### 2026-06-01 - REC-022: Hardcover enrichment silently returns nothing — over-strict `_eq` filters (live e2e finding)
- **Status**: Resolved (2026-06-01) — HardcoverScout rewritten as a 2-step fuzzy search->books-by-id lookup with author-matched, read-count-ranked hit selection (companion titles excluded); format/country preference applied in Python. ADR-043. Live-verified for a known title.
- **Description**: Verifying the PR #22 e2e, HardcoverScout (priority 1, the *primary* physical/ebook + audiobook-length/mood source) contributed nothing for every web-discovered book. The token is valid (HTTP 200), but the GraphQL query filters editions with three exact-match `_eq` clauses — `book.title _eq $title` AND `edition_format _eq $format` ("ebook") AND `country.name _eq "United States of America"` — which almost never all match real data: e.g. "The Spanish Love Deception" *exists* (8 editions) but their `edition_format` values are `""`/`null`/`"Paperback"` (never lowercase "ebook") and most lack the US country row; "The Serpent & The Wings of Night" returns 0 on exact title (the `&`/article differs from Hardcover's stored title). `_make_request` swallows non-200s, so failures are invisible. Note: Hardcover blocks `_ilike` ("not permitted on this server"), so fuzzy title matching needs another approach (normalized exact title, or `book` lookup then editions).
- **URL**: N/A
- **Notes**: Loosen the query in `HardcoverScout.search` (metadata_scout.py:195): drop/relax the `edition_format` and `country` `_eq` filters (select editions, then prefer a format/country match in Python — the scout already loops editions for format selection); normalize the title or query `books` by title then fetch editions. Add a test asserting a known title returns a non-empty result. Until fixed, ebook/physical discoveries rely on Google Books (rate-limited, REC-016) + LLM scouts only.

### 2026-06-01 - REC-023: A single scout's exception aborts the whole multi-scout enrichment (e2e verification finding)
- **Status**: Resolved (2026-06-01) — `ScoutManager.enrich` now wraps each `scout.search(...)` in try/except (warn + continue), so one scout raising no longer discards metadata already gathered by earlier scouts. Unit test `test_enrich_isolates_a_failing_scout`. **Verified end-to-end on the Claude backend:** with the Gemini grounding scouts (StyleScout/LLMTropeScout) hitting the daily 429 cap, four web-discovered works (Divine Rivals, Things We Left Behind, Cover Story, Kiln Me Softly) persisted with **Hardcover-sourced descriptions + page counts** (which were empty before this branch).
- **Description**: Verifying REC-021/REC-022 via a Claude-backend recommendation e2e, every `enrich_and_persist_work` aborted with `enrich_and_persist_work error: 429 RESOURCE_EXHAUSTED (gemini-2.5-flash)`. The REST scouts swallow errors (`_make_request` → `{}`), but the LLM scouts let `generate_content` exceptions propagate; `enrich()` had no per-scout isolation, so a grounding-scout 429 propagated out and the caller discarded the ENTIRE book — including the priority-1 Hardcover data gathered first.
- **URL**: N/A
- **Notes**: This is the defensive fix. The deeper issue (the Claude backend still depending on Gemini `generate_content` for enrichment) is REC-024.

### 2026-06-01 - REC-024: Claude backend's enrichment scouts still use Gemini (next spec)
- **Status**: Resolved (2026-06-02) — GroundedLLM seam (scouts/grounded_llm.py): GeminiGroundedLLM + ClaudeGroundedLLM chosen by AGENT_BACKEND, injected into LLMScout. All four LLM scouts route through it; AGENT_BACKEND=claude runs the scouts (recommendation + Flow-1 ETL) on the Max subscription. Embeddings stay Gemini. ADR-044.
- **Description**: PR #23 / ADR-041 abstracted only the recommendation MESH (Analyst/Explorer/Critic) to Claude + shared MCP DB tools. The per-discovery `enrich_and_persist_work` still runs the shared Flow-1 `ScoutManager`, whose LLM scouts (StyleScout/LLMTropeScout/DirectKnowledgeScout) do **Gemini-native grounding** (`gemini-2.5-flash` via `GROUNDING_MODEL`) and whose trope/style dedup uses Gemini embeddings. So a Claude-backend run is NOT free of the Gemini `generate_content` free-tier daily cap — under that cap the grounding scouts 429 and contribute nothing (REC-023 keeps Hardcover/REST data; styles/tropes are still lost).
- **URL**: N/A
- **Notes**: Next spec: give StyleScout/LLMTropeScout/DirectKnowledgeScout backend-selectable **Claude variants** (Claude + WebSearch for grounding) so a Claude run's enrichment is off Gemini `generate_content`. Embeddings (`gemini-embedding-001`, separate low-volume quota) may stay on Gemini initially. Mirror the `RecommendationBackend` strategy seam (ADR-041) at the scout layer.

### 2026-06-05 - PRS-025: Review + merge the 4 production-build fix PRs
- **Status**: Completed
- **Description**: Addressed Gemini Code Assist review findings on the open PRs from the production DB build, then squash-merged all four to main (in order #29 → #30 → #31 → #32). All fixes TDD'd (red→green) and verified with the full fast suite (198 passed) on merged main.
- **URL**: https://github.com/jaydee829/agentic_librarian/pulls?q=is%3Apr+29..32
- **Notes**:
    1. **#29** (embed throttle): also fixed lock-held-during-`time.sleep()` — slot now reserved atomically inside `_embed_lock`, sleep outside (Gemini suggestion taken verbatim). `test/unit/test_embed_throttle.py`.
    2. **#30** (null contributor name): also strip/validate `role` — whitespace-only or non-string roles fall back to "Author".
    3. **#31** (gitignore db dumps): merged as-is, no findings.
    4. **#32** (cleaning non-unique index): also fixed the latent `split_authors` misalignment — Author_X frame now built with `index=df.index` (see bugs.md 2026-06-05).
    - Gemini Code Assist consumer code review sunsets 2026-07-17 (new installs blocked 2026-06-18) — PR review automation will need a replacement (e.g. /code-review). **Replaced 2026-12-09 by the Claude PR Review workflow (ADR-064).**

### 2026-06-05 - CLI-026: librarian CLI chat harness (ADR-045, PR #33)
- **Status**: Merged (d82f0cb); live verification pending
- **Description**: `librarian` console-script REPL with multi-turn conversations on BOTH backends — ADK wraps LibrarianConversation (+ event callback); Claude gains a true conversational mode (persistent ClaudeSDKClient session delegating to the analyst/explorer/critic specialist mesh via SDK subagents/Task tool). MLflow conversation capture (`librarian_conversations` experiment) with never-block degradation. Built spec→plan→subagent-driven TDD; 206 offline tests pass.
- **URL**: https://github.com/jaydee829/agentic_librarian/pull/33
- **Notes**:
    - **Live verification (updated 2026-06-05, same day)**: item (1) **resolved positive** — subagents DO see the in-process librarian MCP server; the first live test instead surfaced a permission-layer bug (`AgentDefinition.tools` scopes but doesn't grant — see bugs.md 2026-06-05) fixed in the follow-up PR, with a live re-probe returning the user's real 20-trope profile via `agent: analyst` delegation. Still pending: (2) explorer's `WebSearch` live exercise; (3) the full 2-turn smoke per backend (`test/integration/test_cli_chat_live.py`, api_dependent); (4) MLflow connect speed at CLI startup (escape hatch `--no-mlflow`).
    - Invocation in the app container: `python -m agentic_librarian.cli` always works; the `librarian` script is installed at `/home/appuser/.local/bin/librarian` (not on default exec PATH — add to PATH in Dockerfile/compose as a follow-up, or rebuild the image so the build-time editable install picks up [project.scripts]).
    - Known minor follow-ups from final review: no banner on `--once`; consider MLFLOW_HTTP_REQUEST_TIMEOUT in compose.

### 2026-06-05 - INF-029: Unify /history and /works pagination contract (Lift 2)
- **Status**: Open
- **Description**: `/history` endpoint is unpaginated while `/works` paginates (limit 1-200); unify the API contract during Lift 2 front-end work. Tracked per Lift 0 / ADR-047.
- **URL**: N/A
- **Notes**: Consciously deferred from Lift 0; address alongside the front-end API-contract work in Lift 2.

### 2026-06-05 - IMP-028: Single-title import (spec/single-title-import)
- **Status**: Merged pending live verification
- **Description**: `add_book_to_history` MCP tool (new-row-per-read model: re-reads
  insert read events; same-date duplicate guard; read count derived from row count) +
  conversational IMPORT flow on both Librarians + `librarian add` CLI subcommand.
  date_completed defaults to today. Spec: docs/superpowers/specs/2026-06-05-single-title-import-design.md.
- **URL**: N/A (PR pending)
- **Notes**:
    - **Phase-4 front end (logged per user decision)**: the web UI's add form must
      AUTO-FILL the completion-date field with today (visible + editable) rather than
      hiding the default — the default stays explicit to the user.
    - CSV drift accepted: DB is the history source of truth as of 2026-06-05 (see
      key_facts.md); bulk imports remain CSV/Dagster.

### 2026-06-05 - TUNE-027: Conversation tuning round (spec/conversation-tuning)
- **Status**: In Progress (live verification pending)
- **Description**: Explorer search budget (prompt) + maxTurns=25 guard; verification-by-enrichment (enrich_and_persist_work exposed to BOTH conversational Librarians; null = drop candidate, continue); internal-first routing with novelty triggers; series rule in critic+librarians; analyst on haiku; elapsed-seconds event trace. Spec: docs/superpowers/specs/2026-06-05-conversation-tuning-design.md.
- **URL**: N/A (PR pending)
- **Notes**:
    - **Tracked follow-up (schema, ask-first)**: add `series_name`/`series_position` to `works`, populated from Hardcover `featured_series` + a backfill pass over the existing catalog — makes the series rule deterministic instead of model-knowledge-based.

### 2026-06-09 - INF-030: Move per-turn chat DB writes off the event loop (Lift 2 Stage 4)
- **Status**: Open (deferred from Lift 2 Stage 1, PR #43)
- **Description**: The SSE chat turn (`chat/stream.py` `sse_turn`) issues synchronous INSERTs on the asyncio event loop — both `transcript.append_message` calls (`on_persist`) AND the `usage.record_llm_call` write in `runtime._record_event_usage`. Under concurrent `/chat` load this blocks the loop. Gemini flagged the transcript write HIGH on PR #43; the fix must cover BOTH writes coherently via `asyncio.to_thread(...)`.
- **URL**: PR #43 (review reply discussion_r3383988870); see also the `core/usage.py` latency note.
- **Notes**: Do alongside the Stage 4 DatabaseManager pool consolidation. `asyncio.to_thread` copies the current context, so verify `as_user`/`current_user_id` still resolves inside the worker thread. No live impact until the service deploys against Cloud SQL (Stage 4 opens the IAM gate).

### 2026-06-09 - DOC-031: Consolidated developer setup documentation
- **Status**: Open
- **Description**: Write one dev-setup doc covering the dual-checkout (C:\dev Windows clone vs the WSL clone mounted into the app container), the throwaway-`docker run` test command, Node-on-the-Windows-host for the frontend, `frontend/.env.local` Firebase config, and "pre-commit is the authoritative linter." `frontend/README.md` already covers frontend basics; this is the consolidated guide.
- **URL**: PR #44
- **Notes**: Target Lift 2 wrap-up (alongside the Stage 4 runbook); expand as we go.

### 2026-06-10 - ENR-033: Lift 2 Stage 3 — async two-phase enrichment (PR #45)
- **Status**: Completed (merged `bf986b7`, squash)
- **Description**: Two-phase book enrichment + add-book frontend. Fast pass: `POST /books` (Firebase-gated) runs API-only scouts (Hardcover/Google, ~secs), persists the Work + read-event immediately, then enqueues a Cloud Task. Deep pass: queue-OIDC-gated `POST /internal/enrich/{work_id}` runs the slow LLM scouts (idempotent via shared `persist_enriched_work`). Frontend: AddBookView (`/add` + nav) and the Recommendations "I read this" → prefilled add-book → mark-Read flow.
- **URL**: https://github.com/jaydee829/agentic_librarian/pull/45
- **Notes**:
    - Subagent-driven, 10 tasks TDD + final holistic review (ready-to-merge). Tests: backend 381 passed / 2 skipped (3 `api_dependent` live tests fail without real keys — not regressions); frontend 29 passed + build + lint.
    - New: `orchestration/definitions.py` fast/deep scout factories; `enrichment/two_phase.py`; `enrichment/tasks.py` (`enqueue_enrichment`, `tasks_v2` import contained to `_client()`); `api/books.py` (+ bool-rating reject, user-scoped read-event per ADR-048); `api/internal.py` (fail-closed OIDC gate, **hard-requires `ENRICH_OIDC_AUDIENCE`**); `recommendations.py` allows `Read`. Adds `google-cloud-tasks`.
    - Gemini review: one suggestion (`HttpMethod.POST` enum) declined with rationale — using the enum would pull `tasks_v2` into `enqueue_enrichment` and break the import-containment + hermetic unit test; the `"POST"` string is proto-plus-coerced. Documented at the call site (`63b15db`).
    - Test gotcha hit & fixed: see bugs.md 2026-06-10 (vitest persistent-mock override leak → use `...Once` variants).
    - **Stage 4 backlog (deferred from this stage):** open the Cloud Run IAM gate; provision the live Cloud Tasks queue + invoker SA + grant and set prod `ENRICH_*` env (receiver mandates the audience); wire prod deep-scout API keys; multi-stage Docker to serve the SPA same-origin; security.md + runbook; Playwright live e2e. Already-ticketed: INF-030 (off-loop writes + pool consolidation), INF-029 (`/history` pagination), DOC-031 (dev docs).
    - Follow-ups (non-blocking): `enrich_fast` read-then-insert dedup race (benign, mirrors `enrich_and_persist_work`); pre-existing SAWarning at `persist.py:173` & `:94`.

### 2026-06-09 - DEBT-032: Modernize ruff (version bump + known-first-party)
- **Status**: Resolved (2026-06-09, main `5ce82cc`) — committed straight to main (no PR; direct commit + `[skip ci]`, no deploy, to avoid spinning the deploy pipeline for a lint-only chore).
- **Description**: Two drift axes between the dev image and CI: (1) `.pre-commit-config.yaml` pins ruff **v0.4.4** but `[dev]` installs **ruff>=0.14.14** (version drift); (2) `agentic_librarian` is classified first-party by ruff in the editable-install image (separate import group) but third-party in CI's isolated pre-commit env (one group) — the recurring I001 mismatch.
- **URL**: N/A (direct-to-main, `5ce82cc`)
- **Notes**: Fixed as planned — added `[tool.ruff.lint.isort] known-first-party = ["agentic_librarian"]` so the image ruff and CI's isolated pre-commit env classify the package the same; bumped the pre-commit ruff pin 0.4.4 → 0.15.16; applied the one-time repo-wide reformat. The recurring I001 import-order mismatch is gone. See memory `ruff-firstparty-precommit`. (PR #44 had worked around it by hand-reordering two files under pinned ruff 0.4.4 — no longer needed.)

### 2026-06-10 - TEST-034: Stand up a Playwright e2e harness before open signups (Lift 3)
- **Status**: Open (deferred from Lift 2 Stage 4 by decision)
- **Description**: Spec `2026-06-09-lift2-front-end-design.md` §5 calls for Playwright happy-path e2e ("a couple of end-to-end happy-paths against a running stack"). Stage 4 consciously did NOT build it — Playwright is only *transitively* present (`@vitest/browser-playwright` in `package-lock.json`; no `@playwright/test`, no config, no browsers), and the costly part is automating the **Google-only Firebase sign-in** (real OAuth trips bot-detection/2FA → needs an Admin-SDK custom-token injection harness). Deep enrichment is also slow (~2m30s)/token-spending/non-deterministic, a poor automated-assertion fit.
- **URL**: N/A (Lift 2 Stage 4 brainstorm decision)
- **Notes**: Stage 4 instead shipped (a) a cheap CI guard — an unauthenticated **`GET /` serves the SPA shell** assertion added to `deploy.yml`'s live smoke (catches the same-origin static-serving regression with no browser/Firebase) — and (b) a documented **manual** live-verification checklist in the Stage 4 rollout runbook (sign-in → streamed chat turn → add-book → tropes appear ~2 min later → a metered usage row). **Do this before open signups (Lift 3):** install `@playwright/test` + config + browsers; build a Firebase-token-injection sign-in helper (Admin SDK custom token → app auth state, since there's no email/password path); cover the sign-in gate, a streamed chat turn, and add-book; keep it **operator-run, never CI** (real Firebase/LLM keys), per the live-test discipline rule. Pairs with the Lift 3 security posture re-review (open signup raises the stakes on regressions).

### 2026-06-25 - GH #13: Analysis viz upgrade (style radar + clouds + charts)
- **Status**: PR #74 CI-green, both Gemini review rounds addressed — awaiting merge
- **Description**: Single-scroll Analysis dashboard — snapshot + format **proportion bar**, an 8-axis **style radar**, **trope + style word clouds**, **genre/mood bar charts**. Adds **Recharts** + a `--cat-1..6` categorical CSS palette. Backend adds two **additive** `/analysis` fields (`style_radar`, `style_cloud`) — no schema/migration. design-work did both sides (operator-authorized).
- **URL**: PR #74; deferred → #71 (per-author comparison radar), #72 (`Style.name` canonicalization)
- **Notes**: Key technique = **embedding-projection style binning** (ADR-054). CI bug: an *invalid* `GOOGLE_SEARCH_API_KEY` in CI → unhandled anchor-embed 400 → `/analysis` 500'd all 5 db_integration tests; fixed by degrading to null on any embed failure (bugs.md 2026-06-25). Built brainstorm→spec→plan→subagent-driven (8 TDD tasks, each spec+quality reviewed + final whole-branch review) + 2 Gemini rounds (thread-safety; defensive None-guards). ⚠️ shares `frontend/src/api/client.ts` append with bench PR #73 — second merger resolves a trivial conflict.

### 2026-06-26 - GH #83: Word cloud improvements (packed/rotated/frequency-accentuated)
- **Status**: Merged to `main` via squash (#86); CI green. Frontend-only — no deploy/migration needed (the new cloud renders client-side from the existing `/analysis` payload).
- **Description**: Rebuilt the Analysis word clouds (signature tropes + style) from a `flex-wrap` list into a packed/rotated/frequency-accentuated cloud on `@isoterik/react-word-cloud`'s `useWordCloud` hook (own SVG render → `--cat` palette + Literata + theme via CSS). Cloud-local split `/` + strip articles + merge-sum; width-responsive font max (≈38px mobile / 60px desktop). Frontend-only — no backend/schema.
- **URL**: PR #86 (closes #83)
- **Notes**: ADR-056. Two findings (bugs.md 2026-06-26): `useWordCloud@1.3.0` silently ignores `random` (dead seed → removed); layout stability/no-loop = memoising the hook inputs. Built brainstorm→spec→plan→subagent-driven (5 tasks, each spec+quality reviewed + final whole-branch review, which caught the `random` gotcha). QC at mobile+desktop both themes via the harness (jsdom can't run d3-cloud's canvas). Gemini: applied round-width / `computedWords=[]` / clamp size `norm` (NaN guard) + test; declined an `Array.isArray` guard (typed input, consistent w/ sibling components). The predicted `docs/project_notes/*` append-overlap with Safari-auth PR #85 (which merged first, ADR-055) was resolved by merging `origin/main` into the branch — kept both ADR-055 + ADR-056 (`439a57f`).

### 2026-07-19 - GH #130: Picks neutral removal ("Not right now") + history→picks auto-resolution
- **Status**: Completed (PR pending merge)
- **Description**: New neutral 'Removed' suggestion status (third Picks button) + automatic
  pick-resolution in add_read_event covering add-a-book, chat, and CSV-import paths;
  POST /books reports pick_resolved and the add-book UI mentions the cleared pick.
- **URL**: https://github.com/jaydee829/shelfwright/issues/130
- **Notes**: ADR-062. Spec docs/superpowers/specs/2026-07-19-picks-neutral-removal-design.md.
  Dismissed-row history intentionally not reclassified.

### 2026-07-18 - History format edit (spec 2026-07-18, ADR-061)
- **Status**: MERGED 2026-07-19 (PR #147 squash `1e95517`; ALL CI GREEN incl. 26 db_integration
  tests with both autoflush regressions). NOTE: the squash landed without the branch's final
  project-notes commit — ADR-061 + the 3 bugs.md 2026-07-19 entries were restored on the
  GH #130 branch (this file's sibling docs).
- **Description**: PATCH /history accepts format (vocab-validated); repoints to sibling
  (work_id, format) Edition; 409 on uq_reading_history collisions (incl. the pre-existing
  date-edit 500 hole); async /internal/complete-edition pass fills ISBN/pages/audio +
  narrators/styles for audiobooks — never the paid trope/style deep pass.
- **URL**: https://github.com/jaydee829/shelfwright/pull/147
- **Notes**: merge_edition_and_narrators extracted from persist_enriched_work (shared).
  Built spec→plan→subagent-driven (8 tasks, per-task spec+quality reviews); the final
  whole-branch adversarial pass caught the autoflush 409/500 Critical every per-task
  review missed (bugs.md 2026-07-19 ×3: autoflush reorder, UUID tie-break test flake,
  TS1294 erasableSyntaxOnly). Gemini's one high comment rebutted with schema evidence
  (date_completed is NOT NULL; its "nullable" proof was a MagicMock artifact).
  Leave-as-is residuals: repoint-path N+1 (bounded), no null-format "—" frontend test,
  legacy non-vocab formats display wrong in the edit select (GH #81's bulk-normalization
  scope). Follow-up moment: "details filling in" affordance when narrators surface in UI.

### 2026-12-10 - Save from chat and the Librarian's pitch memory (GH #163, completes #160; ADR-071)
- **Status**: Completed. PR #186 merged 2026-12-11 (`d2cee11`) and deployed; #163 closed.
  No migration (the columns shipped in `e5f6a7b8c9d0`). Chat rows were reworked in review:
  one-line titles with ellipsis, "On your list", a single 46px line on desktop, two lines on
  phones with the author under the title and Not for me beside Save. The first live
  conversation exposed the pitch-identity bug fixed in #194.
- **Description**: The Librarian presents books with `present_recommendations` instead of
  filing them; each reply gets Save / Not for me rows; pitched books are held back for
  `PITCH_COOLDOWN_DAYS` (60) and dismissed books for good; `recall_pitches`,
  `save_to_read`, `get_to_read_list`; an app note tells the Librarian what the reader did
  with the books of the conversation. Both transitional writes from #160 removed.
- **URL**: https://github.com/jaydee829/shelfwright/issues/163
- **Notes**: Plan `docs/superpowers/plans/2026-12-10-to-read-list-pr2.md`. Rollout steps in
  `docs/runbooks/to-read-rollout.md` ("Save from chat"), including a smoke turn against a
  real model before merge: nothing in this PR was run against one. Residuals in ADR-071.

### 2026-12-10 - Why this rec: highlighted tropes and the "because" line on To Read cards (GH #68; ADR-072)
- **Status**: Completed. PR #188 merged 2026-12-11 (`0021eae`) and deployed; #68 closed. No
  migration. Added in review: candidate, To Read and recall tool results carry each book's
  top catalog trope names; the because line is clamped to two lines.
- **Description**: `present_recommendations` picks may carry `because_tropes` and
  `because_title`; both are validated for existence and stored on the pitch. To Read cards
  highlight those tropes (first, `.chip--special`) and show "Because you loved <title>"
  (4-5 stars) or "Because you read <title>" (unrated or 3 stars); no line for 1-2 stars.
  The wording is computed from the reader's current rating on every read.
- **URL**: https://github.com/jaydee829/shelfwright/issues/68
- **Notes**: Plan `docs/superpowers/plans/2026-12-10-to-read-list-pr3.md`. Not run against a
  live model: how often the Librarian fills the fields, and how often its trope names and
  titles survive validation, is unknown until a real chat turn. Residuals in ADR-072.

### 2026-12-11 - GH #81: four canonical book formats and a cleanup tool for the stored ones (ADR-074)
- **Status**: Merged (PR #198) and deployed; the production cleanup ran 2026-12-11
  (`docs/runbooks/format-cleanup-81.md`). #81 closes with the CHECK constraint entry below.
- **Description**: `core/formats.py` holds the four formats and the one function that
  collapses variants; every path that writes a format uses it. `scripts/cleanup_formats.py`
  renames variant editions, merges a work's editions that collapse to the same format
  (history and narrators repointed, duplicate reads resolved), and renames variants in
  `to_read.format` and `import_rows.raw_format`. Dry run writes a report; apply refuses unless
  a fresh plan equals it.
- **URL**: https://github.com/jaydee829/shelfwright/issues/81
- **Notes**: No migration. Every writer refuses a format outside the four (the CSV import
  keeps its `ebook` default), and the cleanup will not apply while a stored format cannot be
  mapped. Follow-up after the production cleanup: a CHECK constraint on `editions.format` and
  `to_read.format`.

### 2026-12-11 - GH #81: CHECK constraints on `editions.format` and `to_read.format` (ADR-074)
- **Status**: PR open. Production must be migrated to `f6a7b8c9d0e1` BEFORE the merge
  (ADR-058); steps in `docs/runbooks/format-cleanup-81.md`, "Follow-up: the CHECK
  constraint". The merge closes #81.
- **Description**: The production cleanup ran 2026-12-11 (editions: 888 ebook, 129
  audiobook, 114 hardcover, 87 paperback, no NULL; no variant in `to_read.format`). Migration
  `f6a7b8c9d0e1` adds `ck_editions_format_canonical` and `ck_to_read_format_canonical`, and
  the models declare them. The migration refuses, naming values and counts, if a row is
  outside the four.
- **URL**: https://github.com/jaydee829/shelfwright/issues/81
- **Notes**: No row is changed. `import_rows.raw_format` has no constraint. A new format
  needs a migration as well as a `core/formats.py` change.

### 2026-12-11 - Wrong ISBNs: writer guard and repair tool (GH #145; ADR-075)
- **Status**: Code in review (PR refs #145). The prod repair is an operator step after merge
  and deploy; the issue stays open until it has run.
- **Description**: A Hardcover or Google Books record is merged only when it is the book
  asked for (direct title match, or a guarded subtitle match; author where listed);
  otherwise the whole record is discarded.
  Result selection in both prefers the asked-for title. `scripts/repair_shared_isbns.py` blanks every ISBN that is on
  more than one work (dry run, reviewed report, apply). No migration.
- **URL**: https://github.com/jaydee829/shelfwright/issues/145
- **Notes**: Runbook `docs/runbooks/isbn-repair-145.md`. Checked against the live APIs with
  `scripts/scout_smoke.py` on 2026-12-11 (35 titles: 35 found, 29 with an ISBN; before the
  change 31 found, with translations' ISBNs and a study guide). Responses recorded in
  `test/data/scout_live`. Residuals in ADR-075: a title the sources spell differently is
  "not found", the ISBN is blank when no English edition of the format has one, blanked
  editions refill only through the completion pass.

### 2026-12-12 - Style vocabulary, PR A of four: tag tables and the service (GH #72, #82, #178; ADR-076)
- **Status**: PR open. Production must be migrated to `a7b8c9d0e1f2` BEFORE the merge
  (ADR-058); steps in `docs/runbooks/style-tags-rollout.md`. The issues stay open until the
  later PRs.
- **Description**: Migration `a7b8c9d0e1f2` creates the vocabulary (23 fields, 151 seeded
  tags), tag link tables for works, authors, narrators and audiobook editions, the blended
  author profile and a per-entity scout record. `style_vocab/service.py` is the only writer:
  it stores a merged scout result as a whole, replacing what was there, under an advisory
  lock. The disputed-person rule is removed (a book can be told in more than one person;
  both are stored and read) and `perspective` holds up to five tags.
- **URL**: https://github.com/jaydee829/shelfwright/issues/72
- **Notes**: Additive; no reader, enrichment path or prompt uses the new tables yet. Build
  order and the owner's approvals: `docs/superpowers/plans/2026-12-12-style-vocabulary-build.md`.
  Supersedes the constraint #178 asked for on legacy `styles`. `format_cleanup` now
  tolerates the two new foreign keys to `editions`.

### 2026-12-12 - Style vocabulary, PR B of four: readers (GH #72, #82, #178; ADR-077)
- **Status**: PR #206 open (PR A, #205, is merged). No migration. After deploy the owner runs
  `scripts/embed_style_vocabulary.py --apply` (runbook `style-tags-rollout.md`).
- **Description**: Search (style arm and exclusions), To Read ranking, `get_work_details`,
  `GET /api/works`, the Analysis radar and the style cloud read a work's tags when it is
  tagged and its legacy styles otherwise (`style_vocab/reads.py`). The Analyst prompt lists
  the approved book tags. Long word-cloud labels are shrunk to fit.
- **URL**: https://github.com/jaydee829/shelfwright/issues/72
- **Notes**: Nothing is tagged on prod, so behaviour is unchanged there;
  `test_style_readers_untagged_baseline.py` compares every reader with a recording from the
  previous commit. Weights: evidence 1.0, memory 0.6, author profile 0.3.

### 2026-12-12 - Style vocabulary, PR C of four: writers, the re-scout and the maintenance tools (GH #72, #82, #178; ADR-078)
- **Status**: PR open (PRs #205 and #206 merged). No migration. Production is unchanged after
  the merge: `STYLE_SCOUT_MODE` defaults to `legacy`. Every paid or prod step (the mode
  switch, the pilot, the batches, a sweep schedule) needs the owner's approval; procedure in
  `docs/runbooks/style-rescout.md`.
- **Description**: The evidence scout runs for new books as its own Cloud Tasks request after
  the deep pass (`enrichment/style_scout.py`, `POST /internal/style-scout/{work_id}`), for
  the work, its audiobook editions, its unscouted authors and narrators. The re-scout tool
  (`scripts/rescout_styles.py`) plans, reports and applies under call budgets, resumably,
  with a `--sweep` mode for thin books; `scripts/rollback_style_tags.py` takes back a window
  of scouts. The works merge, contributor dedup and constraint dedup gate carry or drop tags
  and recompute author blends. Research and classify models are set separately.
- **URL**: https://github.com/jaydee829/shelfwright/issues/72
- **Notes**: Legacy retirement and the reader fallback removal are later steps (build plan).
  Deferred: a similarity floor for mapping free-text requests to tags, until real data
  exists. #178 closes with the retirement.

### 2026-12-12 - Style scout prompts as versioned files; scout records name their prompt versions (GH #14, style scout only; ADR-079)
- **Status**: PR open, stacked on #209. Migration `b8c9d0e1f2a3` must be applied to prod
  before the merge (ADR-058; `docs/runbooks/style-rescout.md`, "Prompt files and versions").
- **Description**: The twelve style scout prompts moved to `style_vocab/prompt_files/*.md`
  with a version each, loaded through importlib.resources; the rendered text is
  byte-identical (golden test). A manifest of sha256 per (file, version) makes a text change
  without a version bump fail the unit suite. `style_scout_records.prompt_versions` records
  which versions produced each record; the re-scout tool reports them.
- **URL**: https://github.com/jaydee829/shelfwright/issues/14
- **Notes**: The other agents' prompts stay in code (rest of #14, milestone 4). No backfill:
  existing records stay NULL.

### 2026-12-12 - Style research JSON parser and prompts preserved (inactive), missed-search diagnostics (PR #211; ADR-080)
- **Status**: PR open. No migration. The scout's research prompts are unchanged (the line
  format, `research_*` version 1).
- **Description**: `parse_research_note` reads a JSON research answer first (`ResearchAnswer`,
  Pydantic) and falls back to the unchanged line parser. The classifier and the memory gate
  read `note.evidence_text`, which renders a JSON answer in the line format. The JSON prompts
  are kept as their own prompt files (`research_work_json`, `research_author_json`,
  `research_narrator_json`, `research_edition_json`, version 1, no URLs requested), pinned and
  golden-tested but not used by the scout. Retired prompt versions live in
  `prompt_files/history/`. Each research call whose search did not fire records a
  `MissedSearch` (grounding record absent or empty, answer format, redirect-link and URL
  counts, length; no text). Each one is logged, and the re-scout apply prints it per entity
  and tallies it by kind.
- **URL**: https://github.com/jaydee829/shelfwright/pull/211
- **Notes**: Two capped live trials on gemini-2.5-flash (15 + 8 grounded calls) showed that a
  JSON answer comes back with no `grounding_metadata` at all, though it cites real pages
  through redirect links, so it cannot pass the evidence gate. JSON research is deferred to
  #193.

### 2026-12-12 - #193 must test whether JSON research keeps the grounding record (ADR-080)
- **Status**: Open; part of the model upgrade review, GH #193.
- **Description**: On the Gemini 3/4 candidate, call the preserved JSON research prompts
  (`research.RESEARCH_JSON_PROMPTS`; `build_*_research_prompt(..., as_json=True)`) with an
  enforced `response_json_schema` (built from `research.ResearchAnswer`) together with the
  `google_search` tool. Check whether `candidates[0].grounding_metadata` survives, with
  `web_search_queries` and `grounding_chunks`. That decides whether JSON research can pass the
  evidence gate, which trusts only the provider's record. Also count missed searches with the
  line prompts on the same subjects.
- **URL**: https://github.com/jaydee829/shelfwright/issues/193
- **Notes**: On 2.5 Flash the record was absent on all 6 JSON calls and present on both
  line-format controls (ADR-080 has the trial tables and the raw-metadata method). An optional
  2.5 question is still untested: does unfenced JSON ("no code fence") keep the record? About
  2 grounded calls would answer it.

### 2026-12-13 - Style re-scout as Cloud Run jobs, reports in Cloud Storage (GH #72; ADR-081)
- **Status**: PR open. Nothing changes in GCP until the owner runs
  `infra/11-style-rescout-jobs.sh`; both triggers are created paused.
- **Description**: `--report`/`--ids` accept `gs://` URIs (`etl/report_store.py`), the apply
  can be pinned to the approved report's SHA-256, `{stamp}` names a plan's report, and
  `--accept-report-database` lets the job apply a report planned through the proxy. Setup
  script for the bucket, two SAs, two jobs and two paused triggers; deploy.yml keeps the jobs
  on the deployed image. Runbook `docs/runbooks/style-rescout.md` §8.
- **Notes**: Motivated by the 2026-12-13 gate-pilot run killed on the owner's PC by low
  memory (21 of 50 entities stored). Still needs owner approval: merge, running the setup
  script, the gate pilot and each catalog batch, resuming a trigger.

### 2026-12-13 - Author credits from the wrong record or stored joined: audit and repair tool (GH #203; ADR-082)
- **Status**: PR open. The prod audit is read-only; the apply needs the owner's approval of
  the reviewed report and waits until the running catalog style re-scout has finished.
- **Description**: `scripts/repair_author_credits.py` (dry run = audit, then `--apply
  --report`): splits combined author rows whose every part names an existing author ("James
  Patterson & Candice Fox"), merges near-duplicate authors linked to the same work ("Edward
  Robertson" / "Edward W. Robertson"), and removes contributor links the operator names in a
  `--remove-links` file (no stored evidence says where a contributor came from; the dry run
  lists one-work contributors as report-only candidates). Every dependent table is handled by
  name; a combined credit's style data is deleted, never moved. No migration.
- **URL**: https://github.com/jaydee829/shelfwright/issues/203
- **Notes**: Runbook `docs/runbooks/author-credit-repair-203.md` (audit SQL included).
  Residuals in ADR-082: a merge moves all of the loser's works; a split can reveal a new
  near-duplicate pair (re-run the audit until clean); deleted style rows are only in the
  backup.

### 2026-12-13 - Open Library scout and ISBN cross-check (GH #201 parts 1-2; ADR-083)
- **Status**: PR open (refs #201; part 3, the web-search fallback, is a separate PR).
- **Description**: Open Library as the third catalog source behind the record guard, paced
  at 1 request/s per process with pauses on failure; every ISBN about to be stored is
  checked at a second source (agreed / confirmed stored, refuted dropped, unconfirmed kept).
  No migration, no new dependency.
- **URL**: https://github.com/jaydee829/shelfwright/issues/201
- **Notes**: Owner questions: a contact email in the Open Library User-Agent (3/s instead of
  1/s); whether unconfirmed ISBNs should ever be dropped. Follow-up not built: an operator
  tool that re-checks existing catalog ISBNs with the same lookup (plan -> report -> apply).

### 2026-12-13 - Owner's personal email removed from the public repo
- **Status**: PR open.
- **Description**: The owner's address (61 lines in 14 files: a migration, a constant, tests,
  a token script, runbooks, plans) is replaced by placeholders. `DEFAULT_USER_EMAIL` is now
  `owner@example.invalid`; migration `c804d02d6fbb` seeds `OWNER_EMAIL` from the environment
  on a brand-new database (placeholder when unset); docs use `you@example.com`. A unit guard
  (`test/unit/test_no_owner_email_in_repo.py`) fails if the address reappears in a tracked
  file, matching it by SHA-256.
- **Notes**: Prod is unaffected (the owner row is matched by `firebase_uid`, and the
  migration does not re-run there). Git history still contains the address; the owner
  decided against a history rewrite. See key_facts.md, Security Guidelines.

### 2026-12-13 - Style vocabulary PR D: the discriminator, decisions log and weekly digest (GH #72; ADR-085)
- **Status**: PR open. Migrations `c9d0e1f2a3b4` and `d0e1f2a3b4c5` must reach prod before the
  merge; nothing changes in GCP until the owner runs `infra/12-style-vocabulary-jobs.sh`; both
  triggers are created paused.
- **Description**: `service.decide` / `remove` with an append-only decisions log;
  `style_vocab/discriminator.py` (grounded research + ungrounded decision, checked in code);
  operator tool `scripts/style_vocabulary.py` (list, run, trial, decide, remove, digest); the
  weekly digest; classify and memory prompts read the database's vocabulary;
  `performance_type` closed and completed (Multicast, Dramatized, AI Narration, Abridged;
  max 4). Runbook `docs/runbooks/style-rescout.md` §9.
- **Notes**: Owner approvals still needed: the migration, the merge, the first trial run on
  the 43 proposals, running infra/12, resuming each trigger. Trope reuse (#204) is designed
  for, not built.

### 2026-12-13 - Narration sources for narrator and edition research (GH #214; ADR-086)
- **Status**: Merged as #222 (2026-12-14). #214 CLOSED: a 20-entity live trial left every
  entity thin (thin 20/20 before and after); the full thin re-scout was skipped (owner).
  Follow-ups parked in #226.
- **Description**: `research_narrator` / `research_edition` v2 open with an exact Kirkus
  search (AudioFile's archive moved to kirkusreviews.com) plus a general review search, and
  ask for quotes; narrator and edition retries name an exact search
  (`research_retry_narration` v1); re-scout reason `thin_older_prompt` targets thin entities
  scouted with an older research prompt. No migration.
- **URL**: https://github.com/jaydee829/shelfwright/issues/214
- **Notes**: Run after #218's migration. The live trial and the full thin re-scout need the
  owner's approval (runbook `style-rescout.md`, "Thin narrators and editions on the GH #214
  prompts").

### 2026-12-13 - Web-search fallback (GH #201 part 3; ADR-084)
- **Status**: Merged as #221 (2026-12-14) after migration `6878bf489d84` on prod; #201
  CLOSED. Ships switched off (`WEB_FALLBACK_MODE`). Live trial 2026-12-13 (5 searches):
  misspelled, old and control titles verified; a made-up title failed only for lack of a
  search, so one retry was added.
- **Description**: when every catalog source misses, one grounded search identifies the book
  and corrects its names; the catalog sources are retried with them; only a record passing a
  structural verification bar creates a book (marked `metadata_source = 'web_search'`).
  Own daily cap (25) logged in `web_fallback_searches`.
- **URL**: https://github.com/jaydee829/shelfwright/issues/201
- **Notes**: no live model call was made; a live trial needs owner approval (1 grounded
  search plus 1 ungrounded call per title tried).

### 2026-12-14 - Trope discriminator (GH #204; ADR-088)
- **Status**: Merged as #229 (2026-12-14) after migration `a4ff97e8b8da` (879 tropes
  approved); infra/13 run; both trope schedules ENABLED; #204 CLOSED. Trials on 20 existing
  tropes: v1 decided 8 (search fired 10/46); research v2 searches compound names by their
  parts and decided 16 (17/29).
- **Description**: new scout tropes are `proposed` (invisible to readers and matching) until a
  sibling of the style discriminator (`trope_vocab/`) accepts, aliases or rejects them;
  structural screens (spelling variant, genre/mood fallback) decide without a model call;
  append-only `trope_decisions`, weekly trope digest, owner `decide`/`remove`, read-only trial.
- **URL**: https://github.com/jaydee829/shelfwright/issues/204
- **Notes**: no live model call was made; runbook `docs/runbooks/trope-vocabulary.md`.

### 2026-12-14 - Milestone 3 (Catalog data quality) rollout and close
- **Status**: Completed; milestone closed on GitHub (11 of 11 issues).
- **Description**: the catalog style re-scout finished (daily trigger paused). In order, each
  step owner-approved:
  - #217 author-credit repair applied: 51 combined credits split, 46 duplicate merges, plus an
    M. J. Rose follow-up; final audit clean; #203 closed;
  - #218 migrated and merged, infra/12, schedules on;
  - tags mode on;
  - #222, #221 and #227 merged;
  - #225 legacy archive (archive row counts matched exactly);
  - #229 trope discriminator.
- **Owner decisions**: Whimsical, Gothic and Cozy approved by hand; about 29% thin works and
  57 works with no style accepted at the switch; weekly thin sweep on.
- **URL**: https://github.com/jaydee829/shelfwright/milestone/4?closed=1
- **Notes**: parked in "Later: after the mobile app": #224 content-health admin dashboard,
  #226 thin rule for narration and cited domains, #230 catalog-wide ISBN audit. Next is
  milestone 4, starting with #193 (model upgrade: 2.5 Flash is closed to new users, which
  also blocks moving the Gemini key to prod; see key_facts "API keys and GCP projects").

### 2026-12-14 - Works with no tropes re-enriched (GH #187 symptom)
- **Status**: Completed; 0 works without tropes.
- **Description**: 10 works had a deep pass marked done with no tropes. Flowbreaker's pass ran
  during the 2026-12-10 credit outage (#187, which stays in milestone 5). Re-queued with
  `gcloud tasks create-http-task`, using the live service's queue settings: the Windows venv
  has no Google credentials for `clean_catalog --requeue-unenriched --apply`. 8 recovered.
  The other 2 had wrong-record pollution (see bugs.md 2026-12-14), were fixed and recovered.
- **URL**: https://github.com/jaydee829/shelfwright/issues/187

### 2026-12-14 - Books API key moved to agentic-librarian-prod
- **Status**: Books done; Gemini blocked until #193.
- **Description**: Books key re-created in prod (restricted) as `librarian-google-books-key`
  v2 and redeployed; the old project's leaked/unused keys deleted, its service account
  disabled. The Gemini key could not move (2.5 Flash 404 for new users), and was rolled back
  within about 40 s with no instance affected.
- **URL**: https://github.com/jaydee829/shelfwright/issues/193#issuecomment-7710723248

### 2026-12-14 - Custom Search dropped; Hardcover supplies audiobook narrators (GH #193 part A; ADR-090)
- **Status**: PR open (merge, then deploy, then retire the old key and secret).
- **Description**: `AudiobookScout` (Custom Search + Audible page download) removed ahead of
  Google's 2027-01-01 shutdown; `google-api-python-client` and `beautifulsoup4` dropped.
  HardcoverScout reads narrators from the audiobook edition's credits (no extra request) and
  never stores a narrator as a work credit. Service and jobs stop mounting
  `GOOGLE_SEARCH_API_KEY`; the Gemini fallback to it is deprecated. Review fixes: catalog
  narrators win over the model's within and across passes (`narrator_source`), Reader /
  Performer roles, placeholder names dropped, dramatisations skipped in the fallback, a refused
  audio query retried without the audio fields. DirectKnowledgeScout's memory answers stay for
  part B.
- **URL**: https://github.com/jaydee829/shelfwright/issues/193

### 2026-12-14 - Audiobook edition choice skips dramatisations; narrator spellings resolve to one row (GH #236, #193)
- **Status**: PR open. The repair of existing rows is the follow-up narrator repair tool (PR 2).
- **Description**: With no ISBN match, `HardcoverScout._pick_edition` no longer selects a
  dramatisation, full-cast or radio production or an abridgement for an audiobook (the narrator
  fallback's test, `is_other_production`) unless nothing else exists; an edition with the ISBN
  asked for (new `isbn=` search argument) still wins outright. Live: Good Omens now selects
  Martin Jarvis's reading (ISBN 9781481525497, 752 min) over the BBC Radio 4 dramatisation.
  Persist resolves an incoming narrator to the existing row with the same words in order
  (`persist.find_person`, `narrators.name_words`), so "Kobna Holdbrook Smith" reuses "Kobna
  Holdbrook-Smith"; authors keep case-only matching. Review fixes: an ISBN-matched edition
  never borrows another recording's narrators, records carry narrator provenance, and a
  Hardcover transport failure raises instead of reading as "no record".
- **URL**: https://github.com/jaydee829/shelfwright/issues/236

### 2026-12-14 - Narrator repair tool: name-variant merge and Hardcover backfill (GH #193, #236; ADR-091)
- **Status**: Merged (#237, #238) and APPLIED on prod 2026-12-15 (owner-approved).
  - Dry run: 260 Hardcover requests; 128 found, 2 refused by the record guard (Tomorrow, and
    Tomorrow, and Tomorrow; Teaching with AI), 0 failed. 0 merge groups (prod had no
    name-variant narrators).
  - Owner approved 2 `fill_unverified` (Whispers Under Ground, Broken Homes: Kobna
    Holdbrook-Smith). Owner kept the stored narrators on the 6 disagreements, which are mostly
    real alternate recordings: Elric, Starship Troopers, Ghost Story, Soul Music, Who Fears
    Death, Cibola Burn.
  - Fairy Tale and Lessons in Chemistry list their authors as narrators on purpose: the authors
    read a portion.
  - Applied 5 operations: report sha256 `2d41bd09…cae0`; backup `1797300729698` taken first.
    Audiobook editions with narrators went 123 → 126 of 130, with lengths 125 → 126.
  - Reports were kept in the operator scratchpad, not in GCS.
- **Description**: `etl/narrator_repair.py` plans, in one report, merges of narrator rows that
  are the same words in order (catalog-wide), or a looser match on one audiobook edition, and
  a Hardcover backfill of every audiobook edition's narrators (a verified fill automatically;
  `fill_unverified`/`add`/`replace` only with a digest-bound approval) and NULL lengths. Built
  on `etl/merge_repair.py`, now shared with the author repair.
- **URL**: https://github.com/jaydee829/shelfwright/issues/236

### 2026-12-15 - Meter the chat Librarian's sub-agent model calls (GH #193; ADR-092)
- **Status**: Completed (merged f6e7c25, PR #246).
- **Description**: Usage metering moved from the outer runner's event loop to an ADK runner
  plugin inherited by AgentTool's nested runners; Analyst/Critic/Explorer calls in chat now get
  one usage row each, the one-shot pipeline still exactly one per call.

### 2026-12-15 - Grounded scouts on an enforced schema with search, over the Interactions API (GH #193 part B, project 1; ADR-093)
- **Status**: Completed (merged e70cc2d, PR #248). Follow-ups (not confirmed done): revisit the
  `gemini-search-queries-daily` alert threshold at rollout (about 2 searches per grounded call
  now counted); remove `GROUNDED_TRANSPORT` and the `generateContent` path after a few stable
  days on Interactions; move web identification's search and the ADK Explorer off the blind
  `generateContent` record; collapse the discriminators' two-call split (ADR-080).
- **Description**: `GroundedLLM.generate_json` (enforced pydantic schema, search record,
  one retry, `SchemaUnsupportedError`); the scouts' Gemini provider on the Interactions API
  (`store=False`, bounded retry, rollback setting). `DirectKnowledgeScout` uses the schema and
  drops an answer with no search; `LLMTropeScout` uses the schema without requiring a search;
  web identification extracts with a schema. Trials: Trial 1 and the post-cutoff trial showed
  the `generateContent` record hides uncited searches; the Interactions parity trial gave the
  same answers with 30/30 calls searched (1.87 per call); billing shows about 2.04 billed
  searches per search-offering request.
- **URL**: https://github.com/jaydee829/shelfwright/issues/193

### 2026-12-15 - GH #193: a model setting per chat agent; one turn driver for chat and eval
- **Status**: Completed (merged 4b403d5, PR #249; merged 080da60, PR #250).
- **Description**: `model_for(agent)` reads `LIBRARIAN_MODEL`, `ANALYST_MODEL` or `CRITIC_MODEL`,
  then `GEMINI_MODEL`, then `gemini-3.1-flash-lite`; unset means no change. Separately, the
  chat endpoint and the eval runner now share one turn implementation (`chat/turn.py`,
  behaviour-preserving).
- **URL**: https://github.com/jaydee829/shelfwright/issues/193

### 2026-12-15 - GH #71: compare your top authors on the style radar
- **Status**: Completed (merged 183e103, PR #254).
- **Description**: The Analysis radar can overlay two or three of the reader's most-read authors
  on the same 0 to 1 axes, told apart by colour, line style and marker. Style data is tags only
  (ADR-087).
- **URL**: https://github.com/jaydee829/shelfwright/issues/71

### 2026-12-15 - GH #255: word clouds cut off on phones (first fix)
- **Status**: Completed (merged 377d2aa, PR #256). Superseded in part by #265 (PR #272).
- **Description**: The word cloud library ignores new inputs while a layout runs, so a 600 px
  layout could be drawn into a phone-width view box and clipped. Fixed by laying out only at the
  measured width.
- **URL**: https://github.com/jaydee829/shelfwright/issues/255

### 2026-12-15 - GH #14: chat and scout prompts move to versioned files (ADR-096)
- **Status**: Completed (merged bab79ed, PR #261; merged 2c7bc14, PR #262).
- **Description**: The chat agents' instructions (and the scouts' metadata and web-identification
  prompts) are versioned files in the style scout's format (ADR-079): front matter version,
  sha256 manifest, retired versions in `history/`. The Librarian's two copies became one file.
- **URL**: https://github.com/jaydee829/shelfwright/issues/14

### 2026-12-16 - GH #265: word clouds on phones keep every word, sized by count
- **Status**: Completed (merged 69e8792, PR #272).
- **Description**: Sizes proportional to count; on phones a square layout trimmed to its
  words, every word flat; long labels flat everywhere; an area budget on the cap; bold
  words measured bold. QC harness shapes `?reader=runaway|flat|long` and
  `frontend/qc-cloud-check.mjs` (no word dropped at 360/390/412 px); unit tests on a packing model.
- **URL**: https://github.com/jaydee829/shelfwright/issues/265

### 2026-12-16 - GH #263: New chat and the message box stay in reach
- **Status**: Completed (merged 07345a7, PR #266).
- **Description**: New chat moved into the message bar; on phones the bar pins above the fixed
  tab bar instead of behind it. See bugs.md 2026-12-15.
- **URL**: https://github.com/jaydee829/shelfwright/issues/263

### 2026-12-16 - GH #264: chat conversations go dormant after 12 hours (ADR-097)
- **Status**: Completed (merged 0cd2790, PR #273).
- **Description**: Idle under 12 hours stays active; 12 hours to 7 days opens blank with a
  "Continue your earlier chat" offer; later conversations are not offered. Judged from the
  newest message, no stored flag.
- **URL**: https://github.com/jaydee829/shelfwright/issues/264

### 2026-12-16 - GH #271: the Librarian sees its earlier replies as its own turns
- **Status**: Completed (merged 99e1362, PR #274).
- **Description**: Seeded replies carry the runner's agent name instead of `"librarian"`. See
  bugs.md 2026-12-16.
- **URL**: https://github.com/jaydee829/shelfwright/issues/271

### 2026-12-16 - GH #189, #190, #192: design for a reader's own Claude API key
- **Status**: Completed as design only (merged aad40a1, PR #270; corrections merged 43cb88d, PR #276, and 6d50f2d, PR #278). Nothing is built beyond #189 stage 1.
- **Description**: Provider-neutral chat backend, Claude on the Messages API, then a reader's key.
  Staged: eval baseline, interface, Claude adapter for eval only, comparison, Claude in web chat,
  reader's key last. #276 records the probe result and the kinds of key; #278 corrects a wrong
  line (Gemini does accept a schema with search; the chat Explorer is plain text because ADK
  enforces `output_schema` through function calling).
- **URL**: docs/superpowers/specs/2026-12-16-own-claude-key-design.md

### 2026-12-16 - GH #193: a saved book counts as a reason for a pick
- **Status**: Completed (merged a7514ab, PR #277).
- **Description**: `because_title` is kept when the title is in the reader's history or on their
  To Read list (saved or reading), never the pitched book; history decides when the book is in
  it. Worded "Because you saved ...".
- **URL**: https://github.com/jaydee829/shelfwright/issues/193

### 2026-12-16 - GH #193: Librarian eval suite, part 1 (ADR-095)
- **Status**: Completed (merged b3aa98f, PR #253); plan merged in PR #247.
- **Description**: `librarian-eval` CLI: local catalog snapshot and throwaway reader copies, a
  runner through the real web turn driver, code scorers, a report and the first baseline, under
  spend caps per run and per month. How to run it is in key_facts.md.
- **URL**: https://github.com/jaydee829/shelfwright/issues/193

### 2026-12-16 - GH #193: plans for eval part 2 and the chat backend interface
- **Status**: Completed (docs only; merged 36e783e, PR #280; merged 717e3bd, PR #281).
- **Description**: The eval part 2 plan (Claude judges, comparison report, candidate
  configurations) and the plan for #189 stage 1. Plans are in `docs/superpowers/plans/`.
- **URL**: https://github.com/jaydee829/shelfwright/issues/193

### 2026-12-16 - GH #193: presenting a recently read book is refused (ADR-098)
- **Status**: Completed (merged 216912a, PR #251).
- **Description**: `present_recommendations` refuses a pick finished less than 2 years ago with
  reason `already_read` (also a duplicate work of it); `reader_asked` lifts the refusal (tightened
  by ADR-100, see PR #289).
- **URL**: https://github.com/jaydee829/shelfwright/issues/193

### 2026-12-16 - GH #220: the chat agents read the approved style tags from the database (ADR-094)
- **Status**: Completed (merged ebeea21, PR #252).
- **Description**: The Analyst's `{style_tags}` is filled from the database's tags through a
  per-process cache (five-minute lifetime) instead of the seed list. No prompt version change.
- **URL**: https://github.com/jaydee829/shelfwright/issues/220

### 2026-12-16 - GH #279: a chat turn survives a specialist that answers outside its schema (ADR-099)
- **Status**: Completed (merged a438567, PR #288).
- **Description**: The Librarian's `on_tool_error_callback` turns a specialist's schema failure
  into a short error result instead of a failed turn. See bugs.md 2026-12-16.
- **URL**: https://github.com/jaydee829/shelfwright/issues/279

### 2026-12-16 - GH #193: the Librarian runs on gemini-3.5-flash-lite
- **Status**: Completed (merged 2c95e52, PR #283).
- **Description**: `deploy.yml` sets `LIBRARIAN_MODEL=gemini-3.5-flash-lite`; the Analyst and
  Critic stay on `GEMINI_MODEL`. Removing the setting is the rollback. Chosen on the eval
  comparison (details on #193). Deployed to prod 2026-12-16 (deploy run for 2c95e52 succeeded).
- **URL**: https://github.com/jaydee829/shelfwright/issues/193

### 2026-12-17 - GH #189: the chat backend interface, stage 1 of the Claude backend (ADR-101)
- **Status**: Completed (merged 66e945c, PR #284 tests; merged 92671d2, PR #291).
- **Description**: #284 pinned today's Gemini turn and ADK's tool declarations with
  characterization tests. #291 put a provider-neutral interface (`chat/backend.py`, a lazy
  registry) between a turn and the backend and moved ADK/Gemini behind it. No live behaviour
  change. Stage 2 adds the Claude backend.
- **URL**: https://github.com/jaydee829/shelfwright/issues/189

### 2026-12-17 - GH #282: a re-read is marked on the book's row (ADR-100)
- **Status**: Completed (merged a592cb5, PR #289).
- **Description**: The row states "Re-read, finished <year>" from the reader's history, and
  `reader_asked` lifts `already_read` only when the reader wrote the book's title. Librarian
  prompt version 4. See bugs.md 2026-12-17.
- **URL**: https://github.com/jaydee829/shelfwright/issues/282

### 2026-12-17 - GH #193: Librarian eval suite, part 2 (ADR-102, ADR-106)
- **Status**: PR #290 (branch `feat/193-eval-part2`) ready for the owner's merge decision since
  2026-12-25.
- **Description**: An LLM judge (Claude, through the owner's subscription, no API key) with five
  rubrics and a trust rule against the owner's labels; paired-bootstrap comparisons; hold-out
  readers; three off-by-default switches for candidate changes (Critic verdict, Explorer list,
  Interactions API).
- **URL**: https://github.com/jaydee829/shelfwright/issues/193
- **Notes**: First comparison (2026-12-17): neither the Critic verdict nor the Explorer list is
  adopted. Judge agreement (2026-12-25): two judges checked (`matches_move`,
  `meets_case_note`), two under the 80% bar (`customized`, `justification_supported`), one
  with too few labels (`stays_on_task`). Not done: new versions of the two rubrics under the
  bar; a usable preference queue.

### 2026-12-24 - GH #300: series links backfill tool and link corrections (ADR-105)
- **Status**: In review (branch `feat/300-links-backfill`). Second PR of slice 1; the first
  (PR #317, tables and the write path) is merged and live.
- **Description**: `scripts/backfill_series_links.py` gives existing works their series links
  through a reviewed report (Hardcover under every Author credit, the title's label, Open
  Library on a disagreement; answers checkpointed), and corrects or removes one work's link
  through the same gate. No migration. The prod dry run and apply are separate owner
  approvals (`docs/runbooks/series-links-backfill.md`). Next: series merge and the rulings
  file; then "does order matter".
- **URL**: https://github.com/jaydee829/shelfwright/issues/300

### 2026-12-25 - GH #258: the Analyst's rating-aware reader profile, and the eval's side of it (ADR-103, ADR-108)
- **Status**: Both PRs merged (#316, #324) and the paid comparison is done. On 2026-12-27 the owner
  decided to switch it on for readers, knowing pass mark 1 is not met (ADR-108). The switch stays in
  the code until genre search (GH #334) is settled.
- **Description**: Behind `CHAT_READER_PROFILE` the Analyst reads one profile built from what
  the reader read and how they rated it. The eval now knows the switch, has a candidate
  configuration, eight made-up readers, fifteen more cases, four more scorers and a free look
  at a reader before a paid run (`librarian-eval readers preflight`).
- **URL**: https://github.com/jaydee829/shelfwright/issues/258
- **Notes**: The result is in ADR-108 and the switch in key_facts.md ("Reader profile for the
  Analyst"). A reader whose liked kind is rare in the catalog is not helped; that is GH #334's part.

### 2026-12-27 - GH #182: the Critic can open a book by its title (step 0 of the conversation-state design)
- **Status**: In review (branch `fix/182-critic-lookups`). No switch.
- **Description**: `get_work_details` opens the one book found in this turn that has the title it is
  given, and says so when it opens nothing. See bugs.md, 2026-12-27.
- **URL**: https://github.com/jaydee829/shelfwright/issues/182
- **Notes**: The design is on draft PR #269. Slice 1 is the next entry; slice 2 is not started.

### 2026-12-28 - GH #182: every helper agent is told the turn's facts by code (slice 1 of the conversation-state design)
- **Status**: In review (branch `feat/182-agent-brief`, on top of the entry above). Behind
  `CHAT_AGENT_BRIEF`, off in production. No run has been made or paid for.
- **Description**: A block of the turn's own records follows every request the Librarian writes for the
  Critic, the Explorer or the Analyst; the Critic's searches also leave out what the Librarian's left
  out; genre search does not move up a kind the search is told to avoid (ADR-116).
- **URL**: https://github.com/jaydee829/shelfwright/issues/182
- **Notes**: Next is the eval's side, in a PR of its own: the switch and a configuration, the step
  record with `TurnResult.brief`, the new counts, and the block's header for `no_note_leak`. Then the
  comparison (the design estimates about $5), and the owner decides.

### 2026-12-27 - GH #334: genres in the catalog search, and the eval's side of it (ADR-112, ADR-113)
- **Status**: The search merged behind `CHAT_GENRE_SEARCH`, off in production (#336). The eval's side
  is in review (branch `feat/334-eval-genre-search`). No run has been made or paid for.
- **Description**: The eval knows the switch and refuses it without the reader profile, has a
  configuration whose base is the reader profile, three more cases, two checks for the kind a reader
  wants, three counts of genres reaching the search, and shows the rated genres in the preflight.
- **URL**: https://github.com/jaydee829/shelfwright/issues/334
- **Notes**: What the comparison can show was worked out first (ADR-113), and corrected after an
  independent review. Two limits of the search came out of it: in a search that also names styles,
  genres do not bring in a kind that is rare among the books with those styles, and for one made-up
  reader they also lift a kind that reader rated low. Open with the owner: whether the search changes
  first, and which check says a `rare_kind` case passed.
- **Then** (2026-12-27, owner: "334: improve first"): at least half of a genre search's list comes from
  the wanted genres (ADR-114, PR #342). A kind that is rare among exact style matches now appears when
  it is asked for by itself. Beside a common kind ("a funny mystery") it still stays out: the share
  counts both together. The reader-aware Critic is the next step.

### 2026-12-28 - GH #300: a new series gets its order decision by itself (slice 1, last PR)
- **Status**: In review (branch `feat/300-new-series-order`). No migration, no new cloud setup, no switch.
- **Description**: The pass that stores a new book queues one task for each of its series with no answer;
  the task asks the data rule and the scout once and stores what they say, or keeps both answers for the
  owner (ADR-119). The order report lists what was decided that way.
- **URL**: https://github.com/jaydee829/shelfwright/issues/300
- **Notes**: Nothing a reader sees changes: no agent reads the flag yet (slice (b)). Runbook
  `docs/runbooks/series-order.md` section 9.
### 2026-12-28 - GH #344: a reader's main kind of book could count as one they did not enjoy
- **Status**: In review (branch `fix/344-dislike-rule`). It changes the live Analyst's instruction
  (`CHAT_READER_PROFILE` is on). No model has run with it.
- **Description**: Code decides which entries of the reader profile are a dislike, now with the average
  rating as well, and marks them; the Analyst's two profile prompts (version 2) read the mark (ADR-117).
- **URL**: https://github.com/jaydee829/shelfwright/issues/344
- **Notes**: PR #343 has the same rule in `record.py` and is to use `ranking.is_disliked` instead.

### 2026-12-28 - GH #300: works at the same volume of one series are listed (slice (a), identity)
- **Status**: In review (branch `feat/300-duplicates`, on top of #353). No migration, no switch; the live lookup is
  unchanged.
- **Description**: The works-merge plan lists works of one author at the same volume of one series, for the
  owner to promote or leave (ADR-120).
- **URL**: https://github.com/jaydee829/shelfwright/issues/300
- **Notes**: The slice's second half, using the held work for a lookup under another title, was built and taken out
  after review: `parked/300-reuse-under-other-title`. ADR-120 says why, and what it would need first.

### 2026-12-28 - GH #300: a book's series on screen (slice (c), what the reader sees)
- **Status**: In review (PR #365, branch `feat/300-series-line`). No migration, no switch, no change to stored data.
- **Description**: "City Watch #1 · Discworld #8" under the author in History, To Read, the rows under a chat reply,
  the edit form and the rating screen; titles shown without the series they carry; the History search also finds a
  book by its series (ADR-125).
- **URL**: https://github.com/jaydee829/shelfwright/issues/300
- **Notes**: In the same PR: `RatingsProvider` left a timer running after it was unmounted, which failed Frontend CI
  now and then with "window is not defined". Still to do in slice (c): bare titles for new works, the retitle.

### 2026-12-29 - GH #300: stored titles without their series (slice (c), the last step)
- **Status**: In review (branch `feat/300-bare-titles`). No migration, no switch. Production's titles are not changed
  yet: that is the tool's apply, after the owner has read the list.
- **Description**: New books are stored without the series label their links carry; `scripts/retitle_works.py` does it
  for the books that are there, with a report, an apply and an undo; every reader of a label works without it (ADR-129).
- **URL**: https://github.com/jaydee829/shelfwright/issues/300
- **Notes**: Local copy, 2026-12-29: 278 labels go, 22 titles lose a space, 8 labels stay for the owner, no two works
  compete. `CHAT_SERIES_ORDER` is on in production since 2026-12-29. "Mistborn" stays (see issue 373).

### 2026-12-28 - GH #347: three ideas from the Analyst and a catalog search for each (slice 1 of the agents' design, first PR)
- **Status**: In review (branch `feat/347-ideas`, PR #359). Nothing in the chat uses it.
- **Description**: The Analyst's new answer, its instruction and its call through a provider-neutral function; one
  catalog search per idea that says whether we hold a good match (ADR-122).
- **URL**: https://github.com/jaydee829/shelfwright/issues/347
- **Notes**: Next: the cycle, `find_books`, the web for every idea (the owner, 2026-12-28) and `CHAT_IDEAS`. No model
  has run with the instruction as it stands; it differs in five places from the one tried. An independent review
  found twelve faults before anything was merged, most in how refusals and wishes were read; ADR-122 has the
  principles they were settled by.

### 2026-12-28 - GH #347: the chat finds books by way of ideas, behind CHAT_IDEAS (slice 1 of the agents' design, second PR)
- **Status**: In review (branch `feat/347-cycle`, PR #364). The switch is off and not deployed.
- **Description**: One tool for the Librarian, `find_books`, whose steps code runs: three ideas, the catalog and the web
  for each, the look-up of what the web named, one answer (ADR-124).
- **URL**: https://github.com/jaydee829/shelfwright/issues/347
- **Notes**: No model has run with it. An independent review found thirteen faults, most in how refusals hold and in
  finds that were paid for and never told; ADR-124 says how it is since. Next: the eval's pull request (ADR-124 lists
  what it has to learn), the comparison, and the owner's ten pairs. The Critic as a fixed step and the rounds are #360.

### 2026-12-29 - GH #360: the Critic as a fixed step of the search, behind CHAT_CYCLE_CRITIC (slice 2 of the agents' design)
- **Status**: In review (branch `feat/360-cycle-critic`). The switch is off, not deployed, and counts only with `CHAT_IDEAS`.
- **Description**: `find_books` has every set checked and ranked by one model call before the Librarian gets it: five
  reasons to leave a book out, read by plain rules; the spread over the ideas stays code's (ADR-130).
- **URL**: https://github.com/jaydee829/shelfwright/issues/360
- **Notes**: No model has run with it. A trial with planted faults is ready (`scripts/critic_trial.py`, about 5 cents a run) and
  waits for the owner. An independent review found eleven points, settled in the same PR. The counted dislike comes from the closed PR #343; its branch can go once this is merged. Next:
  the eval learns the switch, the comparison, then the two rounds (Rethink, Substitute), which this does not build.

### 2026-12-29 - GH #360: Hardcover and Open Library find books for the ideas, behind CHAT_FINDING_SCOUTS (slice 3 of the agents' design)
- **Status**: In review (branch `feat/360-finding-scouts`). The switch is off, not deployed, counts only with `CHAT_IDEAS`,
  and must not go on before the app shows a credit line for Hardcover.
- **Description**: each idea is also looked for at Hardcover (by the Analyst's search words, or for new releases by exact
  date) and Open Library (by subjects); the finds of the three sources become one list per idea, looked up as the web's
  were (ADR-131).
- **URL**: https://github.com/jaydee829/shelfwright/issues/360
- **Notes**: No model has run with the new instruction; whether the Analyst's words are good is for the eval to measure. The
  credit line is a visual change of its own, for the owner to place.

### 2026-12-29 - GH #360: the eval measures the Critic's step and the finding scouts
- **Status**: In review (branch `feat/360-eval-critic-scouts`). Nothing is paid for; every run needs the owner's go-ahead.
- **Description**: `CHAT_FINDING_SCOUTS` is a setting the eval knows; two configurations (`ideas-critic.toml`, the candidate
  of the main comparison against `series-order.toml`, and `ideas-critic-scouts.toml`); the Critic's call charged at its
  own size; sections "The Critic's step" and "The finding scouts" in the report; two report lines that misread mended;
  eight cases tagged `critic_step` and `scouts` beside the unchanged `ideas` set (ADR-133).
- **URL**: https://github.com/jaydee829/shelfwright/issues/360
- **Notes**: The plan, its prices ($14.84 for the main comparison, $7.87 for the scouts') and the marks the owner still
  has to set are in key_facts.md, "Measuring the Critic's step and the finding scouts".

### 2026-12-29 - GH #190: Dagster retired, the CSV script runs the three steps itself
- **Status**: In review (branch `chore/190-retire-dagster`); changes the production image, needs the owner's merge word.
- **Description**: `dagster` and `dagster-webserver` removed (17 packages leave the lock, 19 leave production, nothing moves); the assets are
  plain functions run by `scripts/run_etl_partition.py`; `uvicorn[standard]` declared so the server keeps uvloop and
  httptools (ADR-134). Clears the watchdog clash for the ADK 2.17.1 upgrade, which follows as its own PR.
- **URL**: https://github.com/jaydee829/shelfwright/issues/190
- **Notes**: Follow-up for GH #383: whether production needs the whole `standard` extra (watchfiles is only for
  `--reload`, which nothing of ours uses) or only uvloop and httptools.

### 2026-12-29 - GH #190: ADK 2.17.1 and the anthropic package (slice 1)
- **Status**: In review (branch `chore/190-adk-anthropic`); changes the production image, needs the owner's merge word.
- **Description**: `google-adk` 2.14.1 -> 2.17.1, `watchdog` 6 -> 7 (ADK is its only user), `anthropic` 2.25.0 added as a
  base dependency; production also gains `jiter` and `docstring-parser`. Nothing else moves; `google-genai` stays 2.34.0.
  No Claude code path; the pinned mesh snapshots and the golden turn pass unchanged.
- **URL**: https://github.com/jaydee829/shelfwright/issues/190
- **Notes**: For slice 2 (a reader's key), from offline probes on anthropic 2.25.0 (2026-12-29):
  - A keyless `AsyncAnthropic()` does not raise: it reads 15 `ANTHROPIC_*` variables and tries profile files on disk
    (`~/.config/anthropic/...`, `%APPDATA%\Anthropic\...`). `AnthropicLlm(model=...)` reads nothing at construction
    and runs that chain at first use.
  - With an explicit key, `ANTHROPIC_BASE_URL` and `ANTHROPIC_CUSTOM_HEADERS` from the environment still take effect
    (the explicit key does win over `ANTHROPIC_API_KEY`).
  - The key sits in `client.api_key` and is sent as `authorization: Bearer`; `repr()` of the client and of
    `AnthropicLlm`, and error strings, do not show it, but `vars(client)` and `exc.request.headers` hold it.
  - The client has OpenTelemetry tracing on by default, with trace-context propagation to Anthropic on and content
    off (`anthropic/_tracing.py` ~224-240); our eval tracing uses OpenTelemetry.
  - So slice 2 must: always pass an explicit credential; pass `base_url` and `default_headers` explicitly so no
    process-wide variable can redirect or add to a reader's request; keep clients out of logs and `vars()` dumps and
    scrub `exc.request.headers`; decide `open_telemetry=` explicitly; import `anthropic_llm` lazily (it is not imported
    at start-up today and must stay so).
  - **Correction (slice 2, 2026-12-29):** an explicit `default_headers` does NOT keep `ANTHROPIC_CUSTOM_HEADERS` out:
    the SDK merges the variable under it, and an `Authorization` line there replaces the explicit key. Only an
    explicit `base_url` beats its variable.

### 2026-12-29 - GH #190: the offline proof that the mesh runs on Claude through ADK (slice 2)
- **Status**: In review (branch `feat/190-claude-offline-proof`); tests and notes only, no source change.
- **Description**: `test/unit/test_claude_offline_proof.py` drives the real mesh through the real runner on ADK's
  `AnthropicLlm` around a real `AsyncAnthropic` whose HTTP is scripted (`test/unit/claude_wire.py`); snapshot
  `test/data/chat/claude_wire_requests.json`; `test_service_dependencies.py` now checks no entry point imports
  `anthropic`. What each of the nine points showed is in key_facts.md ("The mesh on Claude, proven offline").
- **URL**: https://github.com/jaydee829/shelfwright/issues/190
- **Notes**: What slice 3 must handle (pinned as `test_known_gap_*`, most serious first):
  1. Refuse to build a Claude client while `ANTHROPIC_CUSTOM_HEADERS` is set (or rebuild the headers itself): it can
     replace a reader's key. Check the other `ANTHROPIC_*` variables the same way.
  2. Raise a `ChatBackendError` `from None` for every SDK error, sorted into its kinds (401 key_invalid, 429
     rate_limited, 529 provider_busy): the SDK exception holds the key in `exc.request.headers` (a traceback, even with locals, did not show it).
  3. Leave thought parts out of the reader's reply (`runtime.LibrarianConversation.asend`) before thinking is turned on.
  4. Metering: vendor and key source per call; cache reads and writes as their own counts.
  5. Retries: set `max_retries` and cap the server's `retry-after` (the SDK sleeps it uncapped) within the turn's deadline.
  6. Thinking: set `thinking_budget=-1` (adaptive) on the Claude agents; `max_tokens` is AnthropicLlm's 8192 unless set.
  For slice 4: the Explorer cannot run on Claude as it is (ADK raises at its first call and the turn fails); it needs
  the helper over the Messages API. The eval's `CHAT_EXPLORER_LIST` schema would be ignored by AnthropicLlm.

### 2026-12-29 - GH #190: a Claude helper for web search and structured answers (slice 4)
- **Status**: In review (branch `feat/190-claude-helper`); nothing selects it, production unchanged.
- **Description**: `agents/claude_helper.py` runs a `helpers.HelperRequest` on the Messages API (schema enforced,
  adaptive thinking, optional web search, `pause_turn` continued in time, errors as `chat.backend` kinds, one retry);
  `agents/claude_explorer.py` is the Explorer as a function tool; `ideas/web.ask_the_web` takes a `model`. Offline
  tests through a real client on an `httpx2.MockTransport`.
- **URL**: https://github.com/jaydee829/shelfwright/issues/190
- **Notes**: Corrects the slice 1 note above: `default_headers` does not keep `ANTHROPIC_CUSTOM_HEADERS` out (an
  `Authorization` line in it replaces the key; `make_client` empties the merged headers), and the SDK logs request
  bodies at DEBUG (filtered). For slice 3: a `_PROVIDERS` entry or a per-turn client, the models in the `MODELS` maps,
  a meter that writes cache reads, cache writes, searches and the key source, and the eval's recording of helper calls
  (it wraps `helpers._registered`, so a `run=` passed in is not recorded). Also for slice 3, from the PR's review:
  - a spent credit balance comes as a 400 and reads `provider_error 400`; tell it apart (its error message) as
    `no_credit`;
  - httpx's timeout is per phase (connect, each read), so the helper's thread can outlive the turn by several
    seconds and a server that drips bytes has no upper limit: needs a deadline on the whole request;
  - if `max_uses` is not carried across `pause_turn` continuations, one call can run up to 9 billed searches
    (3 requests x 3); the docs say it is, unverified against the real API;
  - ADK's `AnthropicLlm` logs the full Claude response at DEBUG on the ADK route: production must not run ADK at DEBUG.
  `make_client` now also refuses an HTTP client that reads the environment (proxies, certificates, key log), checks
  the built client's credential, headers, address and transport, and forbids `copy()`/`with_options()` (they merge
  `ANTHROPIC_CUSTOM_HEADERS` anew). How a request is asked and read: key_facts.md.

### 2026-12-30 - GH #190: thinking and prompt caching on the Claude route (slice 3, step 5)
- **Status**: In review (branch `feat/190-claude-thinking-caching`, stacked on #425 and #423); eval only, production unchanged.
- **Description**: thinking kept out of the reply and everything stored; `disabled` sent to models that accept it,
  `CLAUDE_THINKING=on` to let them think; output-limit floor 8,192 / 16,384; prompt caching (ADK's breakpoints) on
  unless `CLAUDE_PROMPT_CACHE=off`; only five model ids accepted, default `CLAUDE_DEFAULT_MODEL` (Haiku 5.5) (ADR-139).
- **URL**: https://github.com/jaydee829/shelfwright/issues/190
- **Notes**: Next: usage columns for cache counts and searches (step 6, a migration on the owner's word). The PR text
  lists what only the paid smoke turn (slice 6) can confirm.

### 2026-12-30 - GH #190: one whole turn on Claude, offline (slice 3, step 4)
- **Status**: In review (branch `feat/190-claude-turn`, stacked on `feat/190-claude-via-adk`); eval only, production unchanged.
- **Description**: `agents/claude_chat.py`: `ClaudeChatBackend` (one async and one sync client per turn, closed however
  the turn ends; the mesh on a model factory; the Claude Explorer as a function tool; usage rows `anthropic` with the
  key source; `ChatBackendError` with `tools_ran`). Selected only by the eval's `CHAT_PROVIDER=claude` (ADR-139).
- **URL**: https://github.com/jaydee829/shelfwright/issues/190
- **Notes**: Next: thinking kept out of the reply, the thinking token budget, prompt caching (step 5); usage columns
  for cache counts and searches (step 6, a migration on the owner's word); Claude prices and an eval configuration
  (slice 5); the paid smoke turn (slice 6, the owner's word).

### 2026-12-30 - GH #190: the new cycle on the Claude route (eval only)
- **Status**: In review (branch `feat/190-claude-new-cycle`); nothing a reader sees changes, nothing was run.
- **Description**: `find_books`'s helpers ask Claude on a Claude eval run through the turn's own client (ADR-141); both
  refusals lifted; the search in the Claude estimate; `evals/configs/claude-ideas-critic.toml` (smoke estimate $0.15).
- **URL**: https://github.com/jaydee829/shelfwright/issues/190
- **Notes**: Next: its smoke run on the owner's word, then the comparison of Claude against Gemini on the new cycle.

### 2026-12-30 - GH #190: the ADK route's pinned async Claude client (slice 3, first part)
- **Status**: In review (branch `feat/190-claude-via-adk`); nothing builds the client, production unchanged.
- **Description**: `agents/claude_client.py`: `make_async_client` (pinned like the helper's client, no copy, one guarded
  door), every error wrapped as `ClaudeCallError` with no link back, sorted kinds (spent credit and spend limit apart
  from other 400s), one capped retry, a deadline for the whole call, no stream, `ANTHROPIC_LOG` refused and the
  content-bearing DEBUG lines of the SDK and ADK filtered. The helper's two open findings settled (ADR-139).
- **URL**: https://github.com/jaydee829/shelfwright/issues/190
- **Notes**: Next: one client per turn closed after it, the mesh on a provider, the Claude Explorer wired, metering
  with vendor and key source (a whole offline turn). Then thinking and caching; then usage columns (migration, owner).

### 2026-12-29 - GH #377: a tool takes tropes out of use as one reviewed list
- **Status**: In review (branch `feat/377-trope-cleanup-tool`). Nothing is applied anywhere; the owner approves a list first.
- **Description**: `plan` (the genre-and-mood rule or the owner's list), `apply` exactly the reviewed rows through the
  owner's removal, `undo` through the owner's re-approval, each refusing on any drift (ADR-135). Three readers of a trope
  mended on the way (bugs.md 2026-12-29).
- **URL**: https://github.com/jaydee829/shelfwright/issues/377
- **Notes**: the local plan selects the same 46 tropes as the measurement. Next: production's plan, the owner's reading,
  backup, apply; then lists for the 34 rarer words and the 29 joined slash tropes.

### 2026-12-30 - GH #373 slice 1: a book known under two titles is found under either
- **Status**: In review (branch `feat/373-alternative-titles`). Needs the owner's word for the migration on production
  (before the merge), then for the two-line Mistborn list (dry run, his reading, backup, apply).
- **Description**: table `work_alternative_titles` (migration `b4c5d6e7f8a9`); the catalog lookup reads it under its one
  rule, a stored-title match first, one `alternative_title_match` log line per match; `other_works_titled` and the
  rename tool's refusals count it; "also" lines and their undo in the rename tool, which takes the titles' creation
  locks before it plans again (ADR-136).
- **URL**: https://github.com/jaydee829/shelfwright/issues/373
- **Notes**: Next: slice 2 (chat checks, "because" match, ideas copies, library search), slice 3 (merge moves titles,
  renames keep the old title, record guard), slice 4 ("Title, or Another Title" by rule), slice 5 (proposal list).
  Until slice 3, a works merge whose loser holds an alternative title fails at the delete and rolls back.

### 2026-12-30 - GH #190: what a second Claude smoke turn needs, built and not run
- **Status**: In review (PR #441, branch `feat/190-second-smoke`, against main). No paid call made; the runs wait for the
  owner.
- **Description**: `record_llm_call` drops a count that is no whole number and still writes the row; dollars under $1
  show four decimals (`evals/money.py`); on a Claude run the report labels `models.explorer` as the scouts' model and
  names the Claude Explorer's; `--keep-database` records `kept_database`; `librarian-eval usage-rows` holds each traced
  call against the kept database's usage rows (read-only, `eval_run_*` only); configs `claude-smoke2` (Haiku, est.
  $0.16, cap $0.50) and `claude-smoke2-sonnet` (est. $1.09, cap $2) on the cases tagged `claude_smoke`, a tag that a
  run without --cases leaves out (`cases.APART_TAGS`), so the default case set and its hash are as on main.
- **URL**: https://github.com/jaydee829/shelfwright/issues/190
- **Notes**: the Claude route still refuses the new cycle (`CHAT_IDEAS`): the eval's turn plan keeps Gemini's route,
  so `find_books`' helpers would ask Gemini; lifting it is its own slice.
### 2026-12-31 - GH #190 slice 7, S1: the web chat's route from an allow-list, dark
- **Status**: In review (branch `feat/190-claude-web-chat`). Nothing enabled; no secret, Variable or setting created.
- **Description**: `chat/routing.py::web_route`; `Route.models`; `claude` in the registry; the Claude backend on a
  route's own models with `claude_models.serving_models`; `plan_turn(route=, fallback=, unavailable=)`; the start-up
  warm-up when a list and a key are set (ADR-144). Plan: `docs/superpowers/plans/2026-12-31-claude-web-chat.md`.
- **URL**: https://github.com/jaydee829/shelfwright/issues/190
- **Notes**: S2 (fallback, typed errors, ceilings), S3 (deploy wiring), S4 (message columns, a migration), S5
  (frontend, screenshots), S6 (the owner's enablement) follow.
### 2026-12-31 - GH #190 slice 7, S2: fallback, typed errors and ceilings on the web's Claude route
- **Status**: In review (branch `feat/190-web-fallback`, stacked on `feat/190-claude-web-chat`, PR #448). Nothing
  enabled.
- **Description**: fallback to Gemini with a `notice` event before any tool; `unavailable`; 30 model calls and 240 s on
  the web route as `call_ceiling`; `refused`; the error event's `kind` off Gemini; the conformance suite on Claude with
  items 11 and 12 (ADR-145).
- **URL**: https://github.com/jaydee829/shelfwright/issues/190
### 2026-12-31 - GH #190 slice 7, S4: who answered a stored reply (migration e8f9a0b1c2d3)
- **Status**: In review (branch `feat/190-web-answered-by`, stacked on `feat/190-web-fallback`). The migration waits for
  the owner's word and runs before the merge.
- **Description**: four nullable `messages` columns, written only for a non-plain turn; `answered_by` stored, streamed
  and returned (ADR-146).
- **URL**: https://github.com/jaydee829/shelfwright/issues/190
### 2026-12-31 - GH #192 slice 3: a turn on the reader's own Claude key
- **Status**: In review (branch `feat/192-own-key-turn`, stacked on `feat/192-key-endpoints`). Dark: nothing runs
  without `CLAUDE_OWN_KEYS=enabled` (slice 6). No migration.
- **Description**: routing to the reader's key (marked key, cap and bound of 200 stop at routing with the offer; kind
  `daily_cap`); the key opened last by the Claude backend; the mark on key findings; `usage.turn_id`; the free limit
  leaves own-key turns out (ADR-151).
### 2027-01-01 - GH #192 slice 6: the own-key switch in the deploy, and its runbook
- **Status**: In review (branch `feat/192-own-key-switch`, from main; merges after slices 3 and 5). Changes nothing in
  production by itself: with the Variable unset the deploy's flags are today's.
- **Description**: repo Variable `CLAUDE_OWN_KEYS` adds `CLAUDE_OWN_KEYS=enabled` and `KMS_KEY_NAME` (ADR-152);
  `docs/runbooks/own-claude-key-switch-on.md` holds the owner's steps O3 to O7.
- **URL**: https://github.com/jaydee829/shelfwright/issues/192
### 2027-01-01 - GH #193: a timing trial for the web request per idea on a Gemini model
- **Status**: In review (branch `feat/193-gemini-web-timing`). Not run: operator-run, paid.
- **Description**: `scripts/gemini_web_timing_trial.py` sends the cycle's own web request (`ask_the_web`, the Gemini
  helper) for six invented ideas with a 60 s limit on `--model`, capped; no database, no reader data. Its worst case is
  $0.1014 a try on `gemini-helium`, so the default $0.15 cap sends no round of 3: the operator picks the cap.
- **URL**: https://github.com/jaydee829/shelfwright/issues/193
