# How Beat Book Builder works

A walk through each part of the app, from the files you add to the book you read. Setup is in the [README](../README.md).

## Architecture Overview

```
Browser — single-page app (sidebar + library / create / reader)
    │
    ├── POST /ingest/start ──▶ files + URLs in; stories out (preview JSON)
    │        └── ingest.py     extract_text(...) → Firecrawl (PDF/URL) or PyMuPDF+OCR / libs
    │                          normalize(...)    → chat model (Haiku 4.5 or Ollama)
    │
    ├── POST /process ───────▶ streams SSE pipeline progress; returns a session_id
    │        └── pipeline.py   embed (OpenAI or Ollama) → UMAP → HDBSCAN → label (chat model)
    │
    ├── POST /books ─────────▶ enqueue generation for a session_id + topics
    │        ├── store.py      library.json index (one record per book)
    │        └── worker.py     single background worker, one book at a time:
    │                          run_agent (draft) → trim if far over length
    │                          → research (optional; Sonnet 4.6 or Ollama)
    │                          → citation_matcher + claim_evidence → output files + build record
    │
    ├── WS  /ws/books/{id} ──▶ reconnectable progress stream (snapshot + replay + live)
    │
    └── GET/PATCH/DELETE /books[/{id}] ──▶ list / rename / mark-opened / delete
```

The server is **FastAPI** on **Uvicorn**. Ingest and pipeline work run in a thread pool so the async server stays responsive. Generation runs in a single asyncio worker, and progress is streamed over a WebSocket that any number of tabs can attach to (and re-attach to after a refresh).

---

## The App Shell

**Files:** `static/index.html`, `static/app.js`, `static/base.css`, `static/create.css`, `static/shell.css`

A no-framework single-page app with a persistent **sidebar** and a **main panel** that swaps between three views.

- **Sidebar** — a "Beat Book" wordmark, a **New Beat Book** button, a **Search** entry (opens a ⌘K command palette), and the list of past beat books. Each book carries a status dot: a pulsing dot while **generating**, a green dot for **ready-but-unopened** (an "unread" badge that clears when you open it), and a red dot for **failed**.
- **Library view** — the default; a grid of every beat book. Click one to read it.
- **Create view** — the upload → preview → topic-select → generating flow.
- **Reader view** — the finished book rendered inline (see [The Reader](#the-reader)).
- **Search palette** — a floating pane (⌘K / Ctrl-K) to jump to any book by title, or start a new one.

The frontend keeps its book list in sync with the server via `GET /books` on load and window focus, a live `WS /ws/books/{id}` for anything generating, and a light poll while a book is in flight.

---

## Ingest: Files, URLs, and the Preview

**File:** `beatbook/corpus/ingest.py`

Ingest is a two-stage pipeline that converts any supported source into the `{title, content, date?, author?, organization?, link?, content_type, metadata}` shape the rest of the system expects.

### Supported Inputs

| Source | How it's handled |
|--------|------------------|
| `.pdf` | Parsed via [Firecrawl](https://firecrawl.dev) `parse` when `FIRECRAWL_API_KEY` is set (native and scanned PDFs handled uniformly); otherwise PyMuPDF text extraction, with Haiku-vision OCR as a fallback for scanned pages. |
| `.docx`, `.doc`, `.pptx`, `.xlsx`, `.html`, `.rtf`, `.epub` | Parsed locally with format-specific libraries (python-docx, python-pptx, openpyxl, BeautifulSoup, striprtf, ebooklib). |
| `.md`, `.markdown`, `.txt`, `.log`, `.csv` | Read directly as UTF-8 text. |
| `.json`, RSS/Atom feeds | Parsed and rendered as readable markdown (known wrappers unwrapped). |
| URLs (`http`/`https`) | Scraped via [Firecrawl](https://firecrawl.dev) `scrape` when `FIRECRAWL_API_KEY` is set (main-content extraction, JS rendering); otherwise fetched server-side with `httpx`, SSRF-protected — private, loopback, link-local, and unresolvable addresses are refused. |

**Per-file size cap:** 25 MB. No limit on number of files or URLs per request.

### Stage 1 — Extract text

`extract_text(filename, raw_bytes) -> str` dispatches on file extension. PDFs go through Firecrawl's `parse` endpoint (markdown output; handles native and scanned PDFs without a separate OCR path) when `FIRECRAWL_API_KEY` is set — otherwise PyMuPDF extracts native text and scanned pages are rendered to PNG (150 DPI) and transcribed by Haiku vision in batches. Office documents are parsed by format-specific libraries. Text formats are decoded directly; unknown extensions fall back to UTF-8 decoding.

### Stage 2 — LLM normalization

`normalize(text, source_label, anthropic_key) -> list[Story]` makes a single Claude **Haiku 4.5** call with forced tool-use. The model classifies the document type, decides whether it contains news content (returning a `skip_reason` if not), splits it into distinct stories, and for each one extracts title/date/author/organization, a `content_type` with type-specific `metadata`, and **character offsets** that the server uses to slice the body verbatim — the LLM never rewrites story content. When a story has a source link but no explicit publication, the organization is derived from the link's domain (e.g. `chicago.suntimes.com` → "Chicago Sun-Times"). Each story's language is also detected locally (via [langdetect](https://github.com/Mimino666/langdetect)) and shown as a `language` field.

The preview groups detected stories by source; you can edit metadata (including the detected organization and language), deselect stories, then run the pipeline.

---

## Pipeline: Step by Step

The pipeline lives in `beatbook/corpus/pipeline.py` (called by `/process`). It takes the confirmed story list and returns a `PipelineResult` of stories, topics, and lookup structures.

### 1. Embedding

Each story is reduced to its title + a section line + the first 400 words, sent to the **OpenAI Embeddings API** (`text-embedding-3-small`, 1536-d) in batches of 100. Every embedding the app makes (stories for clustering, source passages, the book's sentences and the highlight windows) goes through a disk cache in `.cache/embeddings/`, one SQLite file per model (`beatbook/providers/embed_cache.py`). Each vector is keyed by a hash of the model name and the exact text, so another model or changed text is always embedded fresh. A rebuild from the same stories skips most embedding: on a 73-story corpus with `qwen3-embedding:0.6b`, the citation step went from 80 seconds to under one, with identical citations. The build record shows the cache hits. The cache holds vectors, not story text. Set `EMBED_CACHE=off` to turn it off; `make clean` deletes it.

### 2. Dimensionality Reduction

[UMAP](https://umap-learn.readthedocs.io/) projects the 1536-d vectors down, with parameters adaptive to corpus size `n`: `n_components = min(15, max(5, n//40))`, `n_neighbors = min(30, max(5, int(n**0.55)))`, `min_dist = 0.0`, `metric = cosine`.

### 3. Clustering

[HDBSCAN](https://hdbscan.readthedocs.io/) clusters at **two granularities**, Euclidean on the reduced space. Broad topics start at `min_cluster_size = max(8, n//6)` with `leaf` selection, and the size grows until there are at most `max(3, n//15)` topics. Specific topics use `max(4, n//20)`, `min_samples=2` and `eom` selection. Noise points (`-1`) are reassigned to the nearest cluster centroid so every story belongs to a topic. Only the broad topics are offered on the topic screen.

### 4. Topic Labeling

For each cluster, the stories nearest the centroid (up to 8) are formatted into a prompt and the chat model's label model (**Claude Haiku 4.5** by default) returns a concise 2–5 word topic label (focused on *what*, not *where*). Reasoning a model writes into its answer is removed. Runs once for broad and once for specific clusters.

---

## Library & Background Generation

**Files:** `beatbook/library/store.py`, `beatbook/jobs/worker.py`, `beatbook/jobs/build_job.py`, `beatbook/jobs/update_job.py`, `beatbook/jobs/stages.py`, `beatbook/jobs/build_record.py` (orchestrated from `beatbook/app.py`)

A beat book is a durable, listable thing — not a transient tab session. Two small modules provide that:

### `beatbook/library/store.py` — the library index

A JSON file at `output/library.json`, guarded by a lock and written atomically, with one record per book: `{id, title, stem, style, target_words, web_research, status, warning, created_at, updated_at, error, num_stories, num_topics, selected_topics, opened_at}`. The **stem** (e.g. `city_budget_beat_book`) is the unique filename base for that book's output files; collisions are resolved with a numeric suffix at creation time, so two corpora topping the same topic never overwrite each other. Status flows **`queued` → `generating` → `ready` | `failed`**. On startup, any record left `queued`/`generating` by a crash is marked `failed` (its in-memory state is gone).

### Organizing the library

**Folders.** The sidebar's **+ Folder** button makes a folder, and a book's ⋯ menu has **Move to folder…**. Folders are one level deep and are kept in `output/folders.json`; a book records only a `folder_id`, so no file moves and versions, updates and downloads are unaffected. Deleting a folder returns its books to **Unfiled**. It never deletes a book.

**Stacks.** Two or more books in the same folder that were built from the same stories show as one stack with a count. Opening it lists each build with its model, style and web research setting. `beatbook/library/source_groups.py` decides what "the same stories" means: each story gets a key from its title and text, and a new book joins a group when at least 80% of its stories match the stories the group was founded on. The group is stored on the book when it is created and not recomputed, so **Add stories** leaves a book in its stack. Books made before this are grouped at startup from their saved `_sources.json`.

**New books.** If earlier builds of the same stories all sit in one folder, a new build is filed there. Once a folder exists, the topic screen offers a folder choice that overrides this.

A limit: PDFs and web pages pass through a model at ingest, so two uploads of the same file can differ in text and land in separate stacks.

Endpoints: `GET /folders`, `POST /folders`, `PATCH /folders/{id}` (rename), `DELETE /folders/{id}`; `PATCH /books/{id}` takes `folder_id`, or `null` to unfile.

### `beatbook/jobs/worker.py` — the generation queue

`beatbook/jobs/worker.py` holds only the queue and its worker. The worker hands a build to `run_generation` in `beatbook/jobs/build_job.py` and an update to `run_update` in `beatbook/jobs/update_job.py`. The steps both share (web research, citations) are in `beatbook/jobs/stages.py`, and the pieces that write the build record are in `beatbook/jobs/build_record.py`.

`POST /books` creates a record and enqueues a `BookJob` carrying the corpus and selected topics. A **single background worker** runs one book at a time (so concurrency stays within Anthropic's limits) via `run_generation(...)`, which drives the agent + research + citation pipeline through an `emit(event)` callback. `emit` appends every event to a per-job buffer **and** broadcasts to subscribers, so `WS /ws/books/{id}` can send a connecting tab a status snapshot, replay the buffered events, then stream live ones — with no gap or duplicate, and full re-attach after a refresh. If the job already finished, the socket synthesizes the terminal event from the durable `library.json` record.

### Endpoints

`POST /books` (enqueue), `GET /books` (list, newest first), `GET /books/{id}`, `GET /books/{id}/files/{markdown|draft|untrimmed|entries|sources|manifest}`, `PATCH /books/{id}` (rename / mark-opened), `DELETE /books/{id}` (record + output files + sandbox; refused while actively generating), and `WS /ws/books/{id}` (reconnectable progress).

The `output/` folder is no longer served as a static directory. A book's files are served only through the routes above, by book id. The app has no login, so keep it bound to `127.0.0.1` or put it behind one.

---

## Agent: Beat Book Generation

**File:** `beatbook/writing/agent.py`

The writing agent uses Anthropic [tool use](https://docs.claude.com/en/docs/agents-and-tools/tool-use/overview) to explore the pipeline results and write the book.

### Agent Tools

| Tool | Description |
|------|-------------|
| `view_topics` | Returns all broad and specific topics with story counts |
| `list_stories_in_topic` | Lists the stories in a given topic |
| `read_story` | Reads the full content of one story by index |
| `read_stories_in_topic` | Bulk-reads every story in a topic (excerpts) in one call |
| `search_stories` | Keyword search across story titles and content |
| `generate_beat_book` | Writes the final Markdown beat book and hands it off |

### Agent Loop

1. The agent surveys the topic landscape with `view_topics`, restricted to the topics you selected.
2. It reads representative stories (favoring `read_stories_in_topic` for coverage) until it meets each selected topic's read target. The targets add up to a budget for the whole book: at least a quarter of the stories (and at least 10), at most 20 full reads, shared across topics by size. The cap keeps the reading within an Ollama model's context window. Scans don't count as reads.
3. It calls `generate_beat_book` with a complete Markdown document — which is gated until the read targets are met, pushing the agent to actually ground itself in the corpus.

- **Models:** with the Anthropic provider, `claude-sonnet-5-6` writes, at low effort, and `claude-haiku-4-5` explores (see [Choosing the Claude model](../README.md#choosing-the-claude-model)); with Ollama, `OLLAMA_CHAT_MODEL` does both. The startup log names the models in use.
- A draft more than 1.4 times its target is trimmed by selection (see [Length](ollama.md#configuring-ollama-in-env)), and every draft is checked for damage.
- After the draft, the **research step** (`beatbook/research/research_agent.py`, Claude Sonnet 5.6 by default) submits web facts with verbatim quotes; the app checks and inserts them. See [How web research works](ollama.md#how-web-research-works).
- Finally `beatbook/citations/citation_matcher.py` embeds source passages and beat-book claims (with the configured embedding model) and matches each claim back to its source, and `beatbook/citations/claim_evidence.py` runs the checks beyond similarity. Together they produce the `<stem>.json` + `<stem>_sources.json` the reader uses. Each claim is labeled: matched to the corpus, added by web research, analysis, a tip, or unsourced with a reason.
- **Story ideas already in the coverage.** The agent reads only a share of the stories, so an idea could repeat a story it never opened. Two things guard against that. When it is asked to write, the agent gets the date and headline of every story in the selected topics, up to 400, and is told to drop an idea the coverage has already done or to frame it as a follow-up. After the book is written, `beatbook/citations/idea_check.py` compares each idea in "Story Ideas & Angles" with the closest passages of up to four stories, and the small model (Haiku 4.5, or the Ollama model) says whether a story already did it, did part of it, or did not. For the first two it must quote the story, and the app checks the quote is there; a verdict without one is dropped. The reader marks a covered idea "Already covered" and opens the story at the quote; ideas a story answers only in part are listed in the build record, not marked. The idea's text is never changed, since a follow-up can still be worth doing and the model can be wrong. The build record lists every verdict.
- `beatbook/jobs/build_job.py` writes `<stem>.manifest.json`, the book's build record. See [The Reader](#sourcing-and-transparency).
- **Custom instructions.** The topic screen has an optional box for the reporter's own direction, up to 2,000 characters: what the material is ("these are audit reports, not news stories") or what the book should be ("an evaluation of gaps in this coverage"). The writing agent gets it while exploring and writing, and it takes precedence over the default structure, length and style. Trimming is told to cut what serves it last, and web research uses it to decide which gaps matter. It is kept on the book's record, so **Add stories** and **Refresh web research** follow it too. It cannot change where facts come from: the citation checks, the quote checks on web facts and the rule that an update keeps existing text all still apply. "How this book was made" shows the text. See `beatbook/writing/custom_instructions.py`.
- The writing agent only sees stories in the topics the reporter selected. `view_topics`, `read_story` and `search_stories` are all scoped to them.

---

## The Reader

**Files:** `static/reader.js`, with its helpers in `static/reader-html.js` and the build timeline in `static/build-record.js` (styled in `static/reader.css`)

The reader renders a finished book inline in the main panel. It loads the book's citation entries and source stories from `GET /books/{id}/files/entries` and `/files/sources`, renders the Markdown with [marked](https://marked.js.org/) (vendored at `static/vendor/marked.min.js`), and computes academic-style inline `[N]` citation chips plus a "Sources" footnote list. Hovering a chip previews the source; clicking it opens the source article in a side panel with the matched passage highlighted. A section navigator and reading-progress bar live in the reader's header. The reading column is sized so opening the source panel never reflows the body text.

### Sourcing and transparency

The reader shows how well each part of the book is sourced, so a reporter knows what to check before relying on it.

- **Sourcing summary.** Under the title, a box counts the claims matched to the reporter's stories, the claims added by web research, and the claims with no matching source. It also shows the book's match cutoff. "Highlight unsourced claims" underlines the unsourced ones and shades the web-added ones.
- **Match strength.** Each citation chip's border shows how far its similarity sits above the book's cutoff: solid green for strong, blue for moderate, dashed amber for weak. The source panel states the score, the cutoff, and that a match is text similarity, not a fact check.
- **Alternate passages.** The matcher keeps up to five passages per claim. The source panel lists them all, and clicking one opens it.
- **Key phrases.** Inside the highlighted passage, a darker highlight marks the words that matter most to the match.
- **Web-added facts.** Facts the research step added carry a "web" badge. Clicking it opens the verbatim quote the app checked and a link to the page. Books built before the quoted-facts design show their older labels, such as "snippet" and "unconfirmed". The summary also counts any claims from your stories that research changed. With the current design that count is always zero.
- **Advice and labels.** Unmatched lines under Reporting Tips count as guidance, not as unsourced claims, because advice has no source to match. All-bold subheads and short "Label:" lines are not counted as claims at all.
- **Facts matched on names, figures and dates.** The embedding match misses facts a story states in different words. A factual claim can also be cited when all its names, figures and dates appear together in one short stretch of a story. At least two of them must be distinctive, meaning a figure, a date, or a name found in under 30% of the stories, and the stretch must share some of the claim's other words. These citations have a dotted chip, and the source panel lists and highlights what matched (`beatbook/citations/claim_evidence.py`).
- **Near matches confirmed by a detail.** In a corpus about one subject, a passage just below the cutoff (up to 0.10 under it) is often the right source, but as often it's only about the same subject. After claims are sorted, such a passage is cited for a factual claim only if it contains a distinctive figure or date from the claim, or two distinctive names. "Distinctive" means found in under 30% of the stories. One name alone isn't enough. The reader marks these "just below the cutoff" and highlights the shared details. In a hand check of 48 of these citations across four corpora, the rule kept 22 fully supported, 7 partly supported and 1 wrong, about as accurate as matches above the cutoff. It adds roughly 8 to 26 citations per book.
- **Near matches confirmed by wording.** A near-cutoff passage with no distinctive detail is also cited when it has at least 75% of the claim's key words, every number and date in the claim, and any outcome the claim states. The outcome must be in the claim's own word: a claim that a bill "passed" needs a passage that says "passed", not one that reports another vote nearby. The claim needs six or more key words. The reader marks these "confirmed by shared wording". Run on five saved books, the rule cites 7 of 136 unsupported claims, all supported. Lowering the cutoff itself was tested and rejected: of the claims just under it, about as many nearest passages were wrong as right.
- **Outcomes must be reported.** Embeddings can't tell a preview ("Preckwinkle faces off Tuesday") from a result ("Preckwinkle turned back Reilly"). So a claim that states an outcome, such as won, lost, acquitted, convicted, approved, rejected, fired, appointed, settled or withdrew, keeps a citation only if the cited passage reports that kind of outcome. Some sentences don't count:
  - hypotheticals ("Whoever wins…")
  - sentences dated to a year the claim doesn't name ("last won… in 2022")

  When the matched passages miss an outcome, the app looks for a sentence that reports it and names someone in the claim. It needs one name in a story already cited, or two in any other story. That sentence is then cited and highlighted. Otherwise the claim is unsourced, and the reader names the outcome no story reports. The check looks only at the kind of outcome, not who it happened to, so it narrows false support but doesn't prove a claim.
- **Contradicted outcomes.** An outcome is also tied to the person it happens to, with a direction: won or lost, acquitted or convicted. That person can be the subject ("Steele lost") or the object of a defeat ("Nicholson defeated Steele"). If a claim pins one direction on a name, and a story pins the opposite on the same name with no story agreeing, the claim loses its citation. It is marked contradicted, and the reader quotes the story's sentence. Sentences dated to another year don't count.
- **Analysis is labeled, not flagged.** Claims still unsourced are sorted by a small model into facts, analysis and suggestions. Analysis means interpretation, significance or characterization, such as "one of the most consequential disputes in a generation". It gets its own count and a dotted underline. Suggestions count with reporting tips. Only factual claims with no evidence stay flagged as unsourced.
- **Why facts are unsourced.** The sourcing summary explains how unsourced facts get into a book written from your stories. The writing model joins details, rewords them, or adds background from its own training. The summary then gives this book's counts. Each unsourced claim says why on hover. Either some of its details appear in none of your stories, which are listed and most likely came from the model's general knowledge, or its details appear in your stories but no passage says what it says, or it names nothing specific to look up. The Word download adds an "About the sourcing" section with the same explanation and a "Claims to check" list.
- **Cited bullets and table rows.** Bullets and table rows with at least six words are cited as one claim each. Key Sources, Story Ideas and the Calendar are usually lists, so these sections now get citations.
- **How this book was made.** A panel, opened from the reader header, reads the book's build record. It shows the models and token counts, time per stage, where each stage sent material, the stories the writing agent read, the instructions it was given, the research agent's searches, cited pages and summary, a diff of what research changed, and how the citation cutoff was set. It is laid out as a timeline. Each stage (stories and settings, writing, trimming, web research, citation matching, the outcome) shows how long it took, its model and its outcome counts, and opens to a turn-by-turn feed of what its agent did: stories read, searches, pages fetched, and facts accepted with their quotes or rejected with the reason.

The topic screen also shows, before generation, which provider each stage sends material to under the current `.env` settings (`GET /api/egress-plan`).

> See `docs/inline-citations-embeddings.md` for how citations are matched and calibrated.

