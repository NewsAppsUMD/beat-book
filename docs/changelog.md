# Beat Book Builder — Changelog

## Session: December 26, 2026 — A hosted demo

- `DEMO_MODE=1` lets the app be opened to people with an invite code. Each browser gets its own workspace, deleted after 7 days without a visit, and each visitor's own Anthropic key pays for Claude. The host pays for embeddings, up to a daily cap. See [hosting.md](hosting.md). Without `DEMO_MODE` the app works as before.
- **The store is now a `Workspace`.** Routes and jobs are handed the one they may use. The local library is the default workspace, still in `output/`. `DATA_DIR` moves `output/` and `.cache/`.
- **Safer web fetching, for every install.** A pasted URL that redirected to a private address was followed; each hop is now checked, and the address checked is the one connected to. Downloads stop at the size limit instead of being measured afterward. Office and epub files that unpack to more than 300 MB are refused.
- **Jina embeddings** (`EMBED_PROVIDER=jina`), and `evals/embedding_check.py` to compare providers on an existing book. The comparison has not been run on real Jina vectors.

## Session: December 26, 2026 — Long documents kept whole at ingest (issue 20)

- Issue 20 reported that nine GAO reports were "too many". There is no limit on the number of files. The problem was length: a file over 100,000 characters was read in overlapping windows, built for files of many short stories, so one long report was cut off at the window's end or broken into fragments.
- In the saved nuclear waste book, three of nine reports ended mid-sentence at about 99,400 characters. An earlier build held 5,000-character stubs and "stories" titled "Appendix V: Image Sources".
- A long file is now sorted first: the model sees its opening, a middle passage and its end, and says whether it is one document or a collection. One document keeps its whole text, with the title, date, author and type read from its opening. That is two model calls for a long report, where the windows took one call each.
- A collection, or a failed sorting call, is read in windows as before.
- One unreadable file no longer ends the upload for the others. A damaged PDF raised an error the ingest step didn't catch.
- Books already built keep their cut-off stories. Re-adding the files is the only way to get the full text.

## Session: December 26, 2026 — The rest of the tidy-up

- **Unused callback removed.** `run_agent` called `on_exploration_done` before the final write; its only caller passed a function that did nothing.
- **Prompts in their own module.** `beatbook/writing/prompts.py` holds the book structure, the style and length rules and the system prompts. `agent.py` drops from 1,571 lines to 1,240. The 23 recorded scripted agent runs, system prompts included, are identical before and after.
- **README split.** Setup, a summary, the tech stack and the project structure stay (566 lines to 216). The Ollama guide is `docs/ollama.md` and the walkthrough of the internals is `docs/architecture.md`. Text moved unchanged; links rewritten and checked.
- **Stylesheet split by area.** `style.css` is now `base.css`, `create.css`, `shell.css` and `reader.css`, cut at its existing banners and loaded in the same order, so the cascade is unchanged.
- **Two parts out of `reader.js`.** `reader-html.js` holds the helpers that keep no state (escaping, the sanitizer, story text) and `build-record.js` the "How this book was made" timeline. `reader.js` drops from 1,614 lines to 1,091.
- **Not split: `app.js`.** Its sections share one set of state variables, so cutting it needs a design for sharing that state, not a move.

## Session: December 26, 2026 — Shared wording must include the outcome word

- A real update of the congressional budget book cited "The annual defense policy bill passed the House but is stalled in the Senate" to a passage about a different bill. The shared words were the beat's common ones (annual, defense, policy, bill, House, Senate); "passed" and "stalled" were missing. The outcome check let it through because the passage reported another approval.
- The wording rule now needs the claim's own outcome word in the passage.
- Weighting words by how rare they are in the stories was tried first and rejected: it dropped a correct citation whose passage said "grew" where the claim said "grown".
- On the five test books the rule now cites 7 claims, all supported.

## Session: December 26, 2026 — One set of sentence rules for every splitter

- Four places cut text into sentences, each with its own rules. The initials fix had reached only the claim splitter.
- New `beatbook/citations/sentences.py` holds the rules: `mask_dots` hides each period that doesn't end a sentence (titles, abbreviations, initials, decimals, "No. 7", "Dec. 12"). The claim splitter, the story-sentence splitter, the name finder and the quote splitter all call it.
- The story-sentence splitter ended a sentence at every decimal: "$63.1 billion" became "$63." and "1 billion". It feeds the outcome and contradiction checks and the numbered sentences given to a local research model. 258 of 734 saved stories split differently now.
- The name finder dropped a surname after an initial ("Matthew J. Fader") and a name after a title ("Gov. Braun"). 44 of 2,473 saved claims gain names.
- The quote splitter cut a web quote after "Sens.", "Rep." and "U.S.". 33 of 167 saved quotes split differently.
- The claim splitter is unchanged: 0 of 2,512 saved lines differ.

## Session: December 26, 2026 — Near matches cited on shared wording

- Asked why a book of long reports on one subject left so many facts unsupported. Most missed the cutoff narrowly: in five saved books, 79 of 136 unsupported claims were within 0.10 of it.
- Lowering the cutoff was tested and rejected. Read by hand, the nearest passage for those claims was wrong about as often as it was right.
- New rule in `add_near_evidence`: a near-cutoff passage is cited when it has at least 75% of the claim's key words (six or more), every number and date in the claim, and any outcome the claim states.
- On the five books it cited 8 more claims; 7 were supported and 1 was wrong.
- The reader says "confirmed by shared wording" for these. The citation carries `near_basis: "wording"`.

## Session: December 26, 2026 — Names with initials kept in one claim

- The sentence splitter cut a claim at an initial: "Nathan J." and "Anderson of the GAO…" were cited separately, and a piece of ten characters or fewer, such as "George W.", was dropped from the book's claims.
- Initials are now kept with the name: one initial before a capitalized word ("Franklin D. Roosevelt", "J. Edgar Hoover") and initials run together ("J.B. Pritzker").
- A sentence can still end in a single letter. "Plan B. The council objected" splits, because the next word is one that usually opens a sentence.
- Case names stay whole ("Loper Bright v. Raimondo").
- "No." is an abbreviation only before a number. "The answer was no. The council…" used to be read as one sentence.
- 13 of 22 books on disk split differently under the new rules. A book picks them up when it is rebuilt or updated.

## Session: December 25, 2026 — The modules grouped into a package

- The 31 Python modules that sat in the repository root are now the `beatbook` package, in seven folders: `providers`, `corpus`, `writing`, `research`, `citations`, `library` and `jobs`. The web server is `beatbook/app.py`.
- `jobs.py` is `beatbook/jobs/worker.py`. Entries below this one name files by their old root paths.
- A small `app.py` stays in the root, so `uvicorn app:app`, `make run` and `make dev` start the server as before.
- The server looks for `.env` in the repository root.
- Files moved with `git mv` and only import lines changed. No change to how the app behaves.

## Session: December 25, 2026 — run_agent broken up

- `run_agent` in `agent.py` was one 606-line function. It is now a short loop that chooses, each turn, between an exploration turn and the final write.
- The parts are separate functions: `_call_model` (heartbeat and retries), `_write_book` (the write, its continuation and the revision check), `_explore_turn`, `_run_tools`, and a small `_Run` object for what they share.
- `tests/test_agent_loop.py` scripts the model through 14 cases that had no test, among them a model that stops without a tool, the `generate_beat_book` tool, retries, and running out of turns.
- 23 scripted runs were recorded before and after the change; every request, event and trace entry is the same.
- No change to how the agent behaves.

## Session: December 25, 2026 — jobs.py split by stage

- `jobs.py` was 1,166 lines doing five jobs. It now holds only the queue and its worker (164 lines).
- `build_job.py` has `run_generation`, `update_job.py` has `run_update`, `stages.py` has the research and citation steps both use, and `build_record.py` has the pieces that write the manifest.
- The build and the update no longer each spell out the Anthropic key rule, the agent's progress callbacks and the provider record; each is one shared function.
- The output folder is read from `store` only. Both jobs call the writing agent as `stages.run_agent`, so a test or an evaluation stands in for it in one place.
- No change to how the app behaves.

## Session: December 25, 2026 — Test helpers and housekeeping

- The stand-ins that test files borrowed from each other (the fake embedder, the fake Anthropic and HTTP clients, the isolated library, a built book) are in `tests/helpers.py`. No test file imports another.
- `make test` runs the suite and `make lint` now works from a fresh checkout: both install pytest and pyflakes from `requirements-dev.txt` on first use. Lint covers the tests and the evals too.
- Lint is clean. The four long-standing warnings (three unused imports, one unused variable) are fixed.
- No change to how the app behaves.

## Session: December 25, 2026 — Story ideas already in the coverage

- Addresses issue 19: a book suggested story ideas that its own stories had already done. The agent reads a share of the stories, so it could not know.
- When asked to write, the agent now gets the date and headline of every story in the selected topics, with a note on which it did not read in full, and is told to check each idea against the list.
- After writing, each idea is compared with the closest stories and a small model says whether one already did it, did part of it, or did not. It must quote the story, and the app verifies the quote.
- The reader marks a covered idea and opens the story at the quote. The text of the idea is never changed.
- Ideas a story answers only in part are listed in the build record and not marked. On a 259-story test the model called six of seven ideas partial, each for the story the idea grew from; the prompt now says that case is open.
- The check never fails a build. The build record lists the verdicts and any that were dropped for lacking a real quote.

## Session: December 25, 2026 — Folders and stacks

- The library can be organized into folders, one level deep. Addresses issue 11. A book's menu has "Move to folder…"; deleting a folder returns its books to Unfiled.
- Books built from the same stories, in the same folder, show as one stack with a count. Each build in an open stack shows its model, style and web research setting.
- A book's group is decided when it is created, from a fingerprint of its stories, and kept through later updates. Existing books are grouped at startup.
- A new build is filed with earlier builds of the same stories when they share a folder. The topic screen offers a folder choice once a folder exists.
- No file moves: folders and groups are fields on the book's record.

## Session: December 25, 2026 — Custom instructions

- The topic screen has an optional **Custom instructions** box, up to 2,000 characters. A reporter can say what the material is or what the book should focus on. Addresses issue 6 and replaces the June pull request for it, which no longer merged.
- The writing agent gets the instructions in both of its prompts, after the default structure, length and style, which they may override.
- Trimming is told to remove passages that serve the instructions last. Web research uses them to choose which gaps to look into.
- They are stored on the book's record, so an update follows them: adding stories uses them to decide what to add, without licence to change existing text.
- The text is quoted inside a fixed frame in each prompt, and text over the limit is refused with a message, not cut. The build record and "How this book was made" show it.
- A book with no instructions makes exactly the calls it made before.
- The writer cannot search the web, so it is told who handles a request for outside coverage: the research step when web research is on, nobody when it is off. Before this, it wrote "I could not search for outside material" into a book that research then added web coverage to.

## Session: December 25, 2026 — Claude Sonnet 5.6

- Claude Sonnet 5.6 now writes the book and does web research, in place of Sonnet 4.6. `ANTHROPIC_WRITE_MODEL` and `ANTHROPIC_RESEARCH_MODEL` choose another model; `claude-opus-5-6` and `claude-sonnet-4-6` are supported. The Haiku 4.5 jobs are unchanged.
- The 5.6 models always think. `ANTHROPIC_EFFORT` sets how much and defaults to `low`. `ENABLE_THINKING` now applies to Sonnet 4.6 only.
- `model_caps.py` holds what each model accepts. On the 5.6 models the app sends no `temperature`, no forced tool call (it asks in the prompt and marks the tool strict), adds room for thinking to each output limit, and sends research notes as system messages.
- A request the model declines is retried on an older model by the API (`ANTHROPIC_REFUSAL_FALLBACK=off` turns this off). A refusal that still stands stops the write, or ends research with the facts accepted so far.
- If the model spends its whole output budget thinking, the final write is asked again with a larger budget.
- The build record shows the effort level next to the writing model.
- Web facts land where they belong more often. When research names no line for a fact and the section ends in a list, the app puts the fact under the line it is plainly about (two shared key words, or one in a bullet's bold lead-in). Otherwise it goes at the end of the section, above any closing rule. The prompt now asks for the line and for the section that covers the same subject.
- Narrative style now asks for paragraphs in every section except the calendar. Its old wording allowed bullets for sources, story ideas and the calendar, and Sonnet 5.6 took that literally and bulleted the tips too.
- Citations name the publisher more often. The model's source name is kept when it appears at the start or end of the page, or when its initials are part of the host (`dls.maryland.gov`), not only when the title or host spells it out. The fallback reads HTML entities in titles and skips a title part that names the page ("2027 Session"). The build record keeps the name the model gave.
- Fixed: updating a book built with Ollama embeddings failed with "The embedding provider isn't available". The build record stores the model as `ollama/<model>`, and the update passed that name to Ollama, which returned 404.
- Fixed: the reader's Update button could stay hidden because the update feature changed the scripts without raising their version numbers in `index.html`.
- The reader highlights what the last update added, with a count, a switch to hide the color and a button that steps through the new passages. It reads the update's diff, so it works on books updated before this change.
- Research gets 12 searches and 12 page fetches per run, up from 6 and 8, and the prompt states both limits. Sonnet 5.6 batches searches and used all six in its first two turns.

## Session: October 21, 2026 — Updating a finished book

- A book can now take in new material without a rebuild. The reader has an **Update** menu with two actions: **Add stories** (upload more files or URLs) and **Refresh web research**. See `docs/updating-books.md`.
- The book only grows. The writing agent is given the current book and the newly added stories, and told to work them into the existing sections and keep every existing sentence. The result is checked: every claim (a sentence of six words or more, a list item or a table row) and every heading must still be there. If the first revision drops any, the model is shown them and asked once to restore them; a second failure leaves the book untouched. The title is put back if the model changes it.
- A book's corpus is rebuilt from `<stem>_sources.json` and the manifest, so an update no longer needs the in-memory upload session. New stories are added after the existing ones, so `story-N` ids keep their meaning. A story already in the book (same link, or same title and opening) is skipped. Each new story joins the nearest existing topic by embedding similarity, limited to the topics the book was built from, or a new topic called "New material". Nothing is relabeled.
- Before an update replaces a book's files, the old ones are saved under `output/versions/<stem>/v<n>/`. The reader shows "Version N" under the title; opening it lists the stories added, the new text and links to earlier versions. A failed update leaves the book ready and unchanged, with the reason in `update_error`, and a book being updated can still be read.
- Research on an update is told which facts earlier runs added, so it neither repeats nor reinserts them, and a refresh is told to look for what has happened since. Earlier web claims keep their quotes and pages through the citation step.
- `run_generation`'s research and citation blocks are now `_run_research_step` and `_run_citation_step` in `jobs.py`, shared with the update job. A build behaves as before.
- New: `book_loader.py`, `update.py`, `POST /books/{id}/updates`, `GET /books/{id}/versions`, `tests/test_update.py`.

## Session: October 2, 2026 — Quoting by pointing on Ollama

- Qwen 3.6, run locally, met every hard target in the research evaluation but added 1 fact of 9 submitted. Three were rejected because the quote it typed wasn't on the page, and three because the date wasn't in the quote.
- On Ollama, `fetch_page` now shows each sentence with a number, and `submit_fact` takes `sentences` (up to 3) in place of `quote`. The app copies those sentences from the page as the quote: neighbors joined with a space, others with " … ". A number past the page's last sentence is rejected with the page's sentence count. The figure, date and key-word checks are unchanged. Claude keeps typed quotes.
- Rerun on the same housing draft: 2 facts added, 6 rejected, none for a quote not on the page. The remaining rejections are years or dates the quoted sentences don't state. This time the trim kept the full draft (Qwen's cut would have saved too little), so the run had more to research than the first.

## Session: October 1, 2026 — Contradicted outcomes

- A housing book written by Qwen 3.6 on this machine said "Steele won the primary". The stories say she lost to Liz Nicholson. The outcome check accepted three sentences as evidence: "Steele lost reelection…", which says the opposite; "she unseated an incumbent", about her first election years earlier; and "justice prevailed", about her trial. It checked only that a passage reported the same kind of outcome.
- `claim_evidence.check_contradictions` ties an outcome to the person it happens to, with a direction: won or lost, acquitted or convicted. The person can be the subject ("Steele lost") or the object of a defeat ("Nicholson defeated Steele"). A claim that pins one direction on a name, where a story pins the opposite on the same name and no story agrees, loses its citation and is marked `contradicted`. The reader and the Word export quote the story's sentence. Sentences dated to another year, and conditional ones, don't count. Across the saved books, it flags only the Steele claim.
- Election evidence now needs a sentence naming someone the claim names, and "prevailed" counts only with an election word ("prevailed in the primary").
- Sentences for these checks no longer split after a title or initial. "Larry Rogers Jr., won his sixth term in 2024" had been cut at "Jr.".
- The build record's egress table leaves out web research when it was turned off.

## Session: September 30, 2026 — Build timeline

- "How this book was made" is now a timeline, replacing the grouped sections. Each stage is a row with an icon badge, how long it took, its model, and chips with its outcome counts. A row opens to a feed of what the stage's agent did, divided by turn: stories read, searches, pages fetched, facts added (with their quotes, long ones shortened until opened) and facts rejected (with the reason). The writing prompt, what was sent where, token counts and the citation cutoff sit under the stage they belong to. Stages share one neutral color; only the outcome is colored.
- The writing agent's model and tool calls, the research agent's model calls, and the citation matcher's steps now carry a timestamp (`t`). The research trace gains `events`, an ordered log of searches, fetches, submitted facts and the finalize call, each pointing into the list that holds its details.
- Exploring and writing now report tokens separately; the old table showed them as one merged cell.
- Books built before this change still get the timeline, in turn order without step times. Their research steps are grouped by kind.

## Session: September 26, 2026 — Sourcing transparency (Phase 1)

### Reader
- **Sourcing summary** under the title: claims matched to the corpus, added by web research, and unsourced, plus the match cutoff and a toggle that highlights unsourced and web-added claims.
- **Match strength** on every citation chip, banded against the book's own cutoff, and stated in the source panel with a reminder that similarity is not a fact check.
- **Alternate passages**: the source panel lists all (up to five) supporting passages per claim.
- **Key-phrase highlights**: the leave-one-out sub-spans, computed since the embeddings rewrite but never shown, are now painted darker inside the passage.
- **"Web" badge** on claims the research agent added.
- **"How this book was made" panel** reading the new build record.

### Citations
- Bullets and body table rows with at least six words are now citable, one claim each, and are kept out of neighbor context blending. Headings, table headers and short labels still pass through.
- Each claim carries `kind`, `origin` (draft or research, from comparing against the draft) and `provenance` (corpus, web or unsupported). The entries file gains a `stats` block.
- The Word export renders cited bullets and rows as bullets and rows, with their markers.
- `_sources.json` keeps organization, language, content type and metadata.

### Build record
- New `<stem>.manifest.json` per book: models and providers per stage, token usage, stage timings, the egress table, corpus topic assignments, every writing-agent tool call, the stories it read, its system prompts, the research agent's searches, results, fetched pages, cited pages, shell commands, edits and summary, the draft-to-final diff, citation calibration and stats, and any errors.
- `library.json` records `target_words`.

### Fixes
- The writing agent no longer sees deselected topics. `view_topics` used the unfiltered topic list, and `read_story` and `search_stories` reached the whole corpus.
- The read-target text shown to the model now matches the rule the code enforces.
- `output/` is no longer mounted as a static directory; book files are served by id from `/books/{id}/files/{kind}`.
- The research agent's shell runs with a minimal environment (no API keys), a sandbox home directory, and CPU and file-size limits. `RESEARCH_BASH=off` removes it. Server-side web searches and fetches now appear in the progress feed.
- Numeric WordPress author ids are no longer used as bylines. RSS and JSON tag names are kept in story metadata. The detected language is now sent to the pipeline.
- New `GET /api/egress-plan` and a "Where your material goes" table on the topic screen.
- Static assets carry a version query so browsers pick up the new reader.
- Added a pytest suite in `tests/`.

### Follow-ups after the first real runs
- The research agent's turn ceiling was 4. Runs spent three turns reading the file, searched on the last turn, and stopped before editing: research changed only 4 of 13 saved books. The ceiling is now 8, the model is told two turns before the end (and again on the last) to stop researching and write its edits, and it is told not to list the folder or `sleep`.
- If the agent ends without calling `finalize_beat_book`, one extra request forced to that tool records its summary. A failure there loses only the summary.
- Unmatched lines under Reporting Tips are `guidance`, not `unsupported`. Entries carry their `section`.
- All-bold subheads and short lines ending in a colon are no longer counted as claims.

### Research safeguards
- The research shell runs under an OS sandbox (`sandbox-exec` on macOS, bubblewrap on Linux) that blocks writes outside the book's folder. A startup probe checks it; with no working sandbox the shell is withheld, never run unconfined. A run had left `/tmp/search.py` behind.
- The agent is told its working folder in its first message, and a refused text-editor path now names the folder.
- Topic scans no longer count as story reads. A run had written a 20,000-character book from 2,000-character excerpts without one full read. The build record lists full reads and excerpt-only stories separately.
- Web-added claims carry `web_basis`: the source they name was a page the agent read, only a search snippet, not in its research record, or not named. The reader badge and build record show it.
- Web searches, fetches and results are counted once per block id. Pages the agent read are recorded with titles. Edits the agent makes through shell scripts are now counted.

### Checking web claims against the pages read
- The research agent mostly stopped naming sources inline, so judging web claims by their attributions labeled 13 of 16 "no source" even when they came from pages it read. Fetched page text is now kept in memory for the run, never written to disk, and each web-added claim is matched against it. The check uses the book's citation cutoff, and every figure in the claim must appear on the page. `web_basis` is now `read`, `snippet`, `unconfirmed` or `unattributed`, with `web_support` naming the page.
- An attribution at the end of a paragraph now covers every sentence in that paragraph.
- When an edit adds lines with no source named, the research agent is told which lines and asked to add one. Reporting Tips are exempt. The build record counts the warnings.
- Draft claims that research rewrote or removed are listed as `replaced_draft_claims`, counted in the sourcing summary, and shown in the build record.
- The prompt tells the agent not to re-fetch pages.

### App-side page fetching
- The research agent's `web_fetch` (Anthropic server tool) is replaced by `fetch_page`, run by the app in `page_fetcher.py`. The server tool could not be cached, and its text came back for only some pages. Repeats within a run return a note, and pages are cached on disk for 7 days (`.cache/web_pages/`). Only URLs already seen in the run can be fetched, every redirect hop is checked against private addresses, page text is marked untrusted, and there are at most 8 network fetches per run. The build record lists characters fetched, cached copies, repeat requests and refused fetches.
- A web claim now counts as supported by a page when every figure is present and either the similarity cutoff is met or at least 60% of its key words appear in one passage. Each checked claim records its closest passage and scores (`web_best`).
- "Snippet" now means the named source was only seen in search results. A named source that was read but doesn't back the claim is "unconfirmed".
- Date fragments like "Apr. 20" are no longer read as source names.
- Draft-versus-final comparison ignores inline attributions, so sourcing a draft sentence doesn't make it a research claim or a replaced one.

### Research rebuilt around quoted facts
Six runs showed the same pattern: prompts reduced problems but never ended them. The agent dropped story details, cited pages it never opened, and skipped attributions. So the design changed from asking the model to behave to making those outcomes impossible:
- The research agent no longer edits the beat book and has no shell or text editor. Its tools are `web_search` (at Anthropic), `fetch_page`, `submit_fact` and `finalize_research`.
- `submit_fact` takes a fact, a verbatim quote, the page URL and a placement. `research_facts.check_fact` checks three things: the quote is on the fetched page after normalization, every figure in the fact is in the quote, and most of its key words are. Rejections go back to the model with the reason.
- The app writes each attribution from the page. It keeps the model's source name only if it matches the page, and it uses a stated publication date or labels the retrieval month.
- `insert_facts` adds sub-bullets, paragraphs or section-end lines, and never changes an existing line.
- Web lines map back to their facts (`web_basis: quoted` with the quote). The reader's web badge opens the quote and page. Accepted facts and rejections are in the build record, and `facts.json` sits in the book's sandbox.
- Removed: the shell sandbox (`shell_sandbox.py`), `RESEARCH_BASH`, attribution warnings, and similarity matching of web claims against pages.
- New `evals/research_eval.py` builds fixed corpora several times and checks hard targets. Every book must finish, every web line must be quoted, no draft claims may be lost, every quote must re-verify against the cached page, and research must finalize. It also checks a soft target of at least 2 facts per book. `--dry-run` uses scripted models. A negative control, which slipped an unchecked line into the book and dropped a draft line, failed both targets as intended.

### After the first real evaluation run
- One housing run added 6 checked facts, rejected 13 submissions and lost no story claims. It missed one target: a two-sentence fact placed as a sub-bullet was reported as unverified. The mapping now indexes whole facts as well as their sentences, and all 6 map to their quotes.
- Dates and years in a fact may come from anywhere on the page, not just the quote. Four good facts had been rejected because they took the year from the dateline. Every other figure must still be in the quote.
- Facts made of figures and names pass at a 25% key-word overlap, down from 50%, when every figure and name is in the quote. Results-table rows had been rejected for lacking verbs.
- Rejections now record the submitted quote.
- The evaluation reuses the first run's draft for later runs of the same corpus, or an earlier evaluation's drafts with `--drafts-from`.

### After the full evaluation
- All six runs, three corpora twice each, met every hard target, adding 28 checked facts. But 71 submissions were rejected, and every run used all its turns. All 19 "quote not on the page" rejections turned out to be text that was on the page.
- Quotes may now join several verbatim passages, split on ellipses and then on sentences, as long as each passage is at least 20 characters and appears on the page. Edge punctuation and quote marks are trimmed. Accepted facts store `quote_parts`, and the reader joins them with "…".
- Spaces that page extraction leaves before closing punctuation, as in "the Bears ' board", are ignored.
- Facts can be placed under ### subsections. The first message and placement errors list them.
- A date in the page's URL, such as /2026/03/17/, counts as a date on the page.
- Replaying the evaluation's 71 rejections: 15 are now accepted, 5 now place correctly but fail a content check, and 39 are content failures the checks should catch.

### Facts versus analysis
- A Bears book had 63 unsourced claims. About 10 were interpretive ("one of the most consequential … disputes in Illinois in a generation"), 5 were story ideas, and about 48 were factual claims the embedding match missed.
- New `claim_evidence.py`, run after citation matching:
  - **Anchor evidence.** An unsupported claim is cited when all its names, figures and dates appear in one stretch of a story, about two 100-word passages. At least two anchors must be distinctive: a figure, a date, or a name in no more than 30% of the stories. The stretch must share at least 30% of the claim's other key words, and the best stretch across all stories wins. Supports carry `match_type: anchors` and highlight each anchor. On the Bears book this cites 11 more claims, and each points to a story on the same subject. A first version without the distinctiveness and context rules cited 22, including the wrong "board voted June 5" and matches found in related-link blocks.
  - **Claim sorting.** The remaining unsupported claims go in one batch to the label model, which sorts each into fact, analysis or suggestion. Analysis becomes `provenance: analysis` and suggestions become `guidance`. Facts stay `unsupported`. On any failure, claims stay flagged.
- The reader counts analysis separately and gives it a dotted underline. Anchor citations have a dotted chip, and the panel explains what matched. The build record reports the sorting model and counts. The egress table lists the sorting step.

### Explaining unsourced facts in the book
- `claim_evidence.explain_unsourced` gives each remaining unsupported fact a reason. `outside_stories` means some of its names, figures or dates appear in none of the stories; it lists them as `details_not_in_stories`, with the claim's own spelling. `in_stories` means every detail appears somewhere, but no passage states the claim. `no_details` means there's nothing specific to look up. Only absence is a strong signal: in a single-subject corpus nearly every name turns up somewhere, and even the wrong "board voted June 5" claim passes that test. So `in_stories` is worded as "check it", never as supported.
- The reader's sourcing summary now explains how unsourced facts get into a book and gives the counts by reason. Each unsourced claim shows its reason on hover.
- The Word export adds "About the sourcing", with counts, the explanation and a "Claims to check" list with reasons, before the Sources section. Books without citation stats are unchanged.
- On the Bears book: 3 facts have details in no story ("since 1920", "Giants-Jets", "Guaranteed Rate Field"), 43 use details from the stories that no passage states, and 2 name nothing specific.

### Preamble cut: quoted titles and sketched outlines
- A GLM-5.3 housing draft started with reasoning. The cut had treated a quoted `"# Title"` in GLM's deliberation as the book's title. Past it came a section outline sketched in the reasoning ("# Title / ## subtitle line maybe / ## Beat Overview …"), then the real book.
- A title glued onto a sentence no longer counts after a quote mark or backtick. A candidate title must also be at most 120 characters, and it must reach a prose line of 25 or more characters within three headings, which an outline with nothing under its headings fails. On that draft, the cut now lands on "# Beat Book: Chicago Housing Authority & Cook County Government" and removes 4,573 characters.
- Not handled: a model that restarts the book when asked to continue a draft that hit the length limit. GLM did this, so repeated sections after the title remain.

### Web research on Ollama
- `RESEARCH_PROVIDER=ollama` runs the research step on an Ollama model (`RESEARCH_OLLAMA_MODEL`, else `OLLAMA_CHAT_MODEL`). The research loop now goes through a small backend layer. Anthropic keeps its streamed requests, server-side search and container handling. Ollama goes through the app's Ollama chat provider.
- Ollama models can't search on their own, so `web_search.py` calls Ollama's search service when the model asks. Results feed the fetch allowlist, and snippets stay unquotable. Searches are capped at 6 per run in the app. Without `OLLAMA_API_KEY`, research runs without search.
- On Ollama, each page shown to the model is capped at 16,000 characters, where Claude sees 60,000. The model's earlier prose isn't sent back each turn, because GLM-5.3 writes out its reasoning, which would fill the 64k context. The full page text is still kept for the quote check.
- The Anthropic key is required only when a configured step uses Anthropic. The build record, egress table and evaluation report name the research provider and model.

### GLM-5.3 research: thinking mode
- The first GLM-5.3 evaluation run searched 6 times and read 7 pages. Then turns 6 through 10 each reached the 16,000-token output limit without a tool call, and it added no facts. The forced summary also ran out, at 2,048 tokens. GLM ignores `"think": false` and reasons in its answer. With `"think": true` it puts the reasoning in a separate `thinking` field, leaving the answer clean.
- `OLLAMA_THINK=on` sends `"think": true` on every Ollama call, and the app discards the thinking. A model that rejects thinking is remembered and retried without it. It's off by default.
- A research turn that reaches the output limit without calling a tool now gets a firm nudge to submit facts, instead of "please continue". The forced summary gets 4,096 tokens.
- Tests start from the default provider settings whatever the local `.env` says.
- A second GLM-5.3 run with `OLLAMA_THINK=on` also added no facts. Search and fetching worked: 6 searches, 7 pages. But 7 of 10 turns, and the forced summary, spent their whole output budget on thinking, so no tool was called. Thinking counts against the per-turn limit. GLM stalls at the step that writes facts with exact quotes. Decision (2026-09-28): research stays on Claude. The Ollama path stays available for testing other models; the evaluation measures one in a single run.

### Stale browser tabs
- A Bears book showed a raw `[[PV:analysis]]` marker. The tab had loaded the reader before analysis labels existed, and a single-page app keeps running the scripts it loaded. The current reader rendered the same book correctly.
- The reader now removes any marker it doesn't recognize. The app page is served with `Cache-Control: no-cache`. New `GET /api/version` fingerprints the frontend files, and an open tab checks it on focus, showing "Beat Book has been updated. Reload to use the new version" when it changes.

### Dates tied to the quote
- The next evaluation doubled output (58 facts, 44 rejections), but three facts said the Bears board voted June 5. It voted Thursday, June 4. The pages were published Friday, June 5, and the earlier "date anywhere on the page" rule let the dateline stand in for the event date.
- A date in a fact must now be in the quote, or follow from a weekday, "today" or "yesterday" in the quote, counted from the publication date. The publication date comes from the URL, a "Published" line, or a date right after the byline, never the site header. When a quote names several days, the one whose nearby words best match the fact is used. A fact about two events with one date is refused as ambiguous. "As of" the publication date is allowed. A year must be in the quote, belong to a date the quote pins down, or be the publication year for a pinned date.
- If `after_line` matches no line, the fact is placed at the end of the section, not rejected.
- Replaying that evaluation's 58 accepted facts: 47 still pass, and all three wrong Bears dates are rejected. The other eight carry dates or years their quotes don't give. Two of the nine placement rejections are now accepted.
- The evaluation after that (12:49 run): 6 of 6 runs met every hard target, with 48 facts and 42 rejections. No wrong dates got through; the model resubmitted the Bears vote as "early June 2026". All nine facts with inferred dates were checked by hand, and every one is correct. Of the 19 date and year rejections, 13 were recovered on resubmission. Placement rejections fell from 9 to 0.
- A bare month and year matching the publication month, as in "in August 2026" in a story published August 13, 2026, is now allowed. Replaying that run recovers one fact, submitted twice. Two other August facts now pass the date check but still fail the key-word check.

---

## Session: June 5, 2026 — App shell + background library

### From a linear wizard to a persistent app

- **ChatGPT-style shell** — a persistent sidebar (wordmark, **New Beat Book**, **Search ⌘K**, and the list of past books with live status dots) beside a main panel that swaps between three views: **library**, the **create** wizard, and an inline **reader**. The old `done` screen and the four duplicated per-screen headers are gone.
- **Saved, listable beat books** — new `store.py` keeps a JSON index at `output/library.json` (one record per book: id, title, unique stem, status, counts, timestamps, `opened_at`). Atomic writes; unique stems resolved at creation so two corpora on the same top topic can't overwrite each other.
- **Background generation queue** — new `jobs.py` runs generation server-side in a single asyncio worker (one book at a time), decoupled from the browser. `run_generation` is the old `agent_ws` body, driven by an `emit(event)` callback that buffers + broadcasts. Survives tab refresh/close; interrupted-by-restart jobs are marked `failed` on startup.
- **Reconnectable progress** — `WS /ws/books/{id}` sends a status snapshot, replays the buffered events, then streams live ones (no gap/dupe), and falls back to the durable record once a job has finished. Status dots: pulsing `generating` → green `ready`-unread (clears on open) → red `failed`.
- **New endpoints** — `POST/GET/PATCH/DELETE /books` and `WS /ws/books/{id}`; the per-tab `WS /ws/{session_id}` agent socket and its `select_topics` handshake are removed (topic selection now rides in `POST /books`). `sessions` is a bounded `OrderedDict`.
- **Viewer ported inline** — the standalone `static/viewer/` page is replaced by `static/reader.js` rendering in the main panel, retokenized onto the app's design system (PT Sans + a dedicated `--citation` hue). The reading column is sized so opening the source panel never reflows the body. `marked` is vendored at `static/vendor/marked.min.js` (no CDN dependency).

### Housekeeping

- Removed dead CSS from the old wizard (per-screen `app-header`, the interview form, the done screen); renamed the reused `interview-heading`/`interview-lede` classes to `step-heading`/`step-lede`.
- Cleared unused imports/vars flagged by pyflakes across `pipeline.py`, `ingest.py`, `agent.py`, `research_agent.py`.
- Added missing `feedparser` to `requirements.txt` (RSS ingest dependency) and `.venv/` to `.gitignore`.
- README rewritten around the library app; model references corrected to match code (Haiku 4.5 for normalization/labeling, Sonnet 4.6 for the writing agent, Opus 4.7 for research).

---

## Session: May 13, 2026 (uncommitted)

### Ingest overhaul

- **Replaced gpt-4o-mini with Claude Haiku** for all normalization — OpenAI is no longer used at any ingest stage (only for `text-embedding-3-small` embeddings)
- **Removed the PDF fast path** — all PDFs now go through the LLM for proper type-specific metadata extraction
- **Added OCR for scanned PDFs** — PyMuPDF renders pages to PNG at 150 DPI; Haiku vision transcribes in batches of 4 pages, capped at 100 pages per document
- **Filename-based type hints** — keywords in the filename (e.g. `suspension`, `minutes`, `newsletter`) are passed to the LLM as a hint before it classifies the document
- **Fixed OCR sentinel bug** — `__SCANNED_PDF__` was being swallowed by the extractor's exception wrapper; changed to a substring check

### Content type system

- New `content_type` field: `article`, `document`, `dataset`, `report`, `transcript`, `press_release`, `post`, `other`
- New `organization` field (institution) separate from `author` (individual)
- Type-specific `metadata` dict — the LLM classifies the document type first, then extracts the matching schema:
  - `document` (legal order/action) → `docket_number`, `action_type`, `subject_name`, `jurisdiction`
  - `document` (license) → `license_number`, `license_status`, `state`, `expiry_date`
  - `dataset` → `source_organization`, `date_range`, `fields`, `row_count`
  - `report` → `issuing_organization`, `report_number`
  - `transcript` → `body_name`, `meeting_format`, `key_attendees`
  - `press_release` → `contact_name`, `contact_email`
  - `post` → `platform`, `handle`
- Preview UI updated: two-row field layout (title + type / org + date + author), metadata chips in story footer, editable type dropdown per story

### Rate limiting fixes

- **Global semaphore** (`threading.Semaphore(3)`) in `claude_client.py` caps all concurrent batch Anthropic calls system-wide — prevents the 4 files × 4 chunks = 16 simultaneous calls storm that was triggering 429s
- **Exponential backoff with jitter** replaces the fixed 60-second sleep; uses the `Retry-After` header when Anthropic provides it (15s → 30s → 60s)
- **`NORMALIZE_MAX_TOKENS`** reduced from 32768 → 4096 — marker JSON is compact; the old value burned ~8× excess TPM budget
- **`_label_cluster` now has retry logic** — previously a single 429 during cluster labeling would silently crash the whole pipeline
- **Pipeline thread pool** capped at `MAX_ANTHROPIC_CONCURRENT` (3) instead of 8, so threads don't idle-spin waiting on the semaphore
- **`agent.py`** updated to use exponential backoff instead of fixed waits

### Interview stage removed

- Removed the Q&A interview between pipeline completion and beat book generation — the agent now goes straight from exploring topics to writing
- Removed: `interview_user` tool, `InterviewCallback`, `on_interview` callback, `interview_log` from agent, app server, and research agent
- Removed interview screen from frontend JS and HTML
- Research agent system prompt no longer references reporter answers

### Performance improvements

- **`read_stories_in_topic` bulk tool** added to the agent — returns all stories in a topic with 2000-char excerpts in one API call instead of one call per story
- **Cluster labeling switched from Sonnet to Haiku** (~10× faster per label call)
- **Research agent switched from Opus 4.7 to Sonnet 4.6** (~3–5× faster per turn)
- **`_INGEST_CONCURRENCY = 4`** — files are processed in parallel at the HTTP level
- **Reload guard** — `beforeunload` event prompts the user before navigating away during active processing

### Housekeeping

- **`Makefile` added** — `make install`, `make dev`, `make run`, `make lint`, `make clean`
- `requirements.txt` updated with all new dependencies (PyMuPDF, python-docx, python-pptx, openpyxl, xlrd, beautifulsoup4, striprtf, ebooklib)
- All OpenAI references removed from the normalization path

---

## Prior commits (from git log)

| Commit | Summary |
|--------|---------|
| `5f5d739` | Surface every Anthropic rate-limit retry instead of waiting silently |
| `ad9e958` | Make ingest schema-agnostic, no-drop, and rate-limit tolerant |
| `c4d65ec` | Switch chat-model slots from Qwen on Ollama to Claude Sonnet 4.6 |
| `ed8e35b` | Guard story-array parsing against non-dict entries |
| `6155dd0` | Add ENABLE_THINKING toggle and surface ingest errors faster |
| `661aa56` | Guard JSON title field against non-string values |
| `9611031` | Raise per-file cap to 25 MB and add example files |
| `aab7f65` | Tie the read-count gate to the reporter's selected topics |
| `b831447` | Gate generate_beat_book on per-topic read-count targets |
| `7b98ccc` | Force the beat-book agent to read more of the corpus before generating |
| `dcf698a` | Push the beat-book agent toward prose, not bullet outlines |
| `3a6c4f8` | Drop serif; use Instrument Sans for body everywhere |
| `306b937` | Cap story body at next story's start to prevent bleed-through |
| `1f576bb` | Sticky preview toolbar with confidence-filter chips |
| `e9fb62e` | Chunked normalization: drop the 120k-character cap |
| `8f1c496` | Initial commit: Beat Book Builder |
