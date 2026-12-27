# Beat Book Builder

A web application that turns a collection of news articles into an interactive **beat book** — a practical reporting guide for journalists covering a specific topic area. Add source articles in any common format (Word, PDF, HTML, markdown, plain text, JSON, RSS) or paste URLs, review the detected stories, pick the topics you care about, and the app generates a tailored, fully-cited beat book in the background while you keep working.

It's built as a persistent, ChatGPT-style app: a sidebar lists every beat book you've made with a live status dot, and the main panel is your library, the creation flow, or the finished book rendered inline with clickable source citations.

Originally built around [Chicago Public Media](https://chicago.suntimes.com/) story data; works with any news corpus regardless of source format.

---

## Setup & Running

> **Running this in a class?** See [docs/student-guide.md](docs/student-guide.md) for the GitHub Codespaces path — no local install required, with a choice of Anthropic+OpenAI (fully hosted) or Anthropic+Ollama (Ollama Cloud chat, local embeddings) setups. First-time Codespace creation takes about 10 minutes either way, since it also installs Ollama and downloads a local embedding model. Instructors, see [docs/instructor-checklist.md](docs/instructor-checklist.md).

### Prerequisites

- **Python 3.11–3.13.** (3.14 is not yet recommended — `umap-learn`'s `numba`/`llvmlite` dependency has no prebuilt wheels for it and must compile from source, which often fails.)
- An [OpenAI API key](https://platform.openai.com/api-keys) — used for embeddings (`text-embedding-3-small`) unless you switch to Ollama embeddings. (Anthropic has no embedding API.)
- An [Anthropic API key](https://console.anthropic.com/) — used for the beat-book writing agent, story normalization and topic labels with the default Anthropic chat provider; for web research (`claude-sonnet-4-6`), unless it's turned off or runs on Ollama; and for OCR of scanned PDFs. With an Ollama writing model and research off, no Anthropic key is needed.
- *(Optional)* A [Firecrawl API key](https://firecrawl.dev) — when set, PDFs and pasted URLs are parsed/scraped via Firecrawl (native + scanned PDFs and JS-rendered pages handled uniformly). Without it, the app falls back to local PyMuPDF + Haiku-vision OCR for PDFs and an SSRF-protected `httpx` fetch for URLs, so a Firecrawl account is not required.

Both API providers can be partially or fully replaced by [Ollama](docs/ollama.md) for local/private inference.

### Install

```bash
make install        # creates .venv and installs requirements.txt (with uv if installed, else pip)
```

Or manually (forcing prebuilt wheels avoids slow/failing native builds):

```bash
python3.12 -m venv .venv
.venv/bin/pip install --only-binary=:all: -r requirements.txt
```

### Configure

Create a `.env` file in the project root (see `.env.example`):

```
OPENAI_API_KEY=sk-...
ANTHROPIC_API_KEY=sk-ant-...

# Optional — enables Firecrawl for PDF parsing and URL scraping.
# Without it, PDFs use local PyMuPDF + Haiku-vision OCR and URLs use httpx.
# FIRECRAWL_API_KEY=fc-...

# Optional — which Claude model writes the book and does web research.
# Default: claude-sonnet-5-6 for both. claude-opus-5-6 and claude-sonnet-4-6
# also work. Opus 5.6 needs 30-day data retention on the Anthropic account.
# ANTHROPIC_WRITE_MODEL=claude-sonnet-5-6
# ANTHROPIC_RESEARCH_MODEL=claude-sonnet-5-6

# Optional — how hard the 5.6 models think: low (default), medium, high,
# xhigh or max. They cannot run without thinking; low keeps it short.
# ANTHROPIC_EFFORT=low

# Optional — extended thinking on Claude Sonnet 4.6 only (slower, higher
# quality). Default: off. It has no effect on the 5.6 models.
# ENABLE_THINKING=true
```

To use Ollama instead of the hosted APIs, see [Using Ollama](docs/ollama.md) below.

### Choosing the Claude model

Claude Sonnet 5.6 writes the book and does the web research. Set `ANTHROPIC_WRITE_MODEL` or `ANTHROPIC_RESEARCH_MODEL` in `.env` to use `claude-opus-5-6` or `claude-sonnet-4-6` instead. Exploring, topic labels, story clean-up and OCR stay on Claude Haiku 4.5.

The 5.6 models always think; there is no off switch. `ANTHROPIC_EFFORT` sets how much, and the default is `low`. Thinking is billed as output and counts against each request's output limit, so the app adds room for it on these models. Each book's build record names the model and effort used.

Two other things differ on the 5.6 models. They refuse a forced tool call, so the trimming step and the research summary ask for the call in the prompt and keep the draft, or skip the summary, if it doesn't come. And if the model's safety checks decline a request, the API retries it on an older model in the same call; set `ANTHROPIC_REFUSAL_FALLBACK=off` to see the refusal instead. Opus 5.6 needs 30-day data retention on the Anthropic account.

### Test

```bash
make test           # the test suite; makes no API calls
```

```bash
make lint           # pyflakes on the code, the tests and the evals
```

Both install pytest and pyflakes into `.venv` on first use, from `requirements-dev.txt`.

### Run

```bash
make run            # production-style, single worker
```

or directly:

```bash
.venv/bin/uvicorn app:app --host 127.0.0.1 --port 8000
```

Then open [http://127.0.0.1:8000](http://127.0.0.1:8000).

> **Run as a single process.** Beat-book generation runs in an in-process background queue (see [Library & Background Generation](docs/architecture.md#library--background-generation)). Do **not** use `--workers N` (each worker would get its own queue) and avoid `--reload` outside development (a reload restarts the process and marks any in-flight book as failed). `make run` is the safe path; `make dev` adds `--reload` for frontend iteration.

---

## Documentation

- [How it works](docs/architecture.md): each part of the app, from ingest to the reader
- [Using Ollama](docs/ollama.md): running on local models
- [Updating books](docs/updating-books.md)
- [The research agent](docs/research-agent.md)
- [Inline citations and embeddings](docs/inline-citations-embeddings.md)
- [Story extraction](docs/story-extraction.md)
- [Student guide](docs/student-guide.md) and [instructor checklist](docs/instructor-checklist.md)
- [Hosting a demo](docs/hosting.md): opening the app to people with an invite code, on their own Anthropic keys
- [Changelog](docs/changelog.md)

---

## How It Works

1. **Add sources** — In **New Beat Book**, upload files (Word, PDF, HTML, markdown, plain text, JSON, RTF, RSS) or paste URLs.
2. **Review stories** — The server extracts text from each source. Story-shaped JSON and RSS are read directly; other documents go to the chat model (Claude Haiku 4.5 by default) to split them into distinct stories and infer missing metadata. You review the detected stories on the preview screen and can edit titles/dates/authors/type or deselect anything.
3. **Analyze** — Each confirmed story runs through an NLP pipeline: embed (OpenAI `text-embedding-3-small` or an Ollama model), reduce dimensions (UMAP), cluster into topics at two granularities (HDBSCAN), and label each cluster with the chat model.
4. **Choose topics** — Pick the topics to cover, the style and length, and whether to run web research. The topic screen shows where each step sends your material. The writing agent sees only the topics you select.
5. **Generate (in the background)** — The book is queued and built server-side. The writing agent reads within a budget and drafts to section word budgets, and a draft far over length is trimmed. Web research, when on, adds facts it quoted from pages the app checked. Then every claim is matched back to a source passage and labeled. A live status dot in the sidebar tracks progress, and because generation is decoupled from the browser, you can navigate around (or refresh) while it runs.
6. **Read** — When it's ready, the book opens in an inline reader with academic-style inline citations and a sourcing summary; clicking a citation opens the matched source passage in a side panel. "How this book was made" shows the build as a timeline.

---

## Tech Stack

| Component | Technology | Purpose |
|-----------|-----------|---------|
| **Web server** | [FastAPI](https://fastapi.tiangolo.com/) + [Uvicorn](https://www.uvicorn.org/) | Async HTTP + WebSocket server |
| **PDF parsing & URL scraping (preferred)** | [Firecrawl](https://firecrawl.dev) | Parse PDFs (native + scanned) and scrape URLs to markdown when `FIRECRAWL_API_KEY` is set |
| **File extraction (fallback + office)** | [PyMuPDF](https://pymupdf.readthedocs.io/), python-docx, python-pptx, openpyxl, BeautifulSoup, striprtf, ebooklib | Local PDF text + OCR page render; docx/pptx/xlsx/html/rtf/epub → text |
| **Feeds & URL fetch (fallback)** | [feedparser](https://feedparser.readthedocs.io/), [httpx](https://www.python-httpx.org/) | RSS/Atom parsing; SSRF-protected URL fetch |
| **Normalization & labeling** | [Anthropic API](https://docs.claude.com/) (`claude-haiku-4-5`) or [Ollama](https://ollama.com/) | Split documents into stories; label topic clusters |
| **Embeddings** | [OpenAI API](https://platform.openai.com/docs/guides/embeddings) (`text-embedding-3-small`) or Ollama (`qwen3-embedding`) | Vectors for clustering and citation matching, cached on disk |
| **Dimensionality reduction** | [UMAP](https://umap-learn.readthedocs.io/) | Project embeddings for clustering |
| **Clustering** | [HDBSCAN](https://hdbscan.readthedocs.io/) | Density-based topic discovery at two granularities |
| **Writing agent** | [Anthropic API](https://docs.claude.com/) (`claude-sonnet-4-6`) or Ollama | Tool-using agent that writes the beat book |
| **Research step** | [Anthropic API](https://docs.claude.com/) (`claude-sonnet-4-6`) or Ollama | Web search plus quoted facts the app checks and inserts |
| **Numerical** | [NumPy](https://numpy.org/), [SciPy](https://scipy.org/), [scikit-learn](https://scikit-learn.org/) | Vector math, distances, preprocessing |
| **Frontend** | Vanilla HTML/CSS/JS | No-framework single-page app |

---

## Project Structure

```
beat-book/
├── app.py                      # Keeps `uvicorn app:app` working; the server is beatbook/app.py
├── beatbook/
│   ├── demo.py                 # The hosted demo: invite gate, visitors' keys, limits, expiry
│   ├── paths.py                # Where data lives (DATA_DIR)
│   ├── app.py                  # FastAPI server — ingest, process, /books, WS, lifespan worker
│   ├── corpus/
│   │   ├── ingest.py           # Multi-format extraction + LLM normalization
│   │   └── pipeline.py         # NLP pipeline — embedding, UMAP, HDBSCAN, LLM labeling
│   ├── writing/
│   │   ├── agent.py            # Writing agent — tool definitions, agent loop
│   │   ├── prompts.py          # Its prompts: book structure, style and length rules, system prompts
│   │   ├── trim.py             # Trims drafts far over length by removing whole units
│   │   ├── draft_check.py      # Flags damaged drafts
│   │   └── custom_instructions.py  # The reporter's own direction, and how each step is told
│   ├── research/
│   │   ├── research_agent.py   # Research step: search, fetch, submit quoted facts
│   │   ├── research_facts.py   # Checks quotes against pages; inserts accepted facts
│   │   └── page_fetcher.py     # App-side page fetching: allowlist, redirects, cache
│   ├── citations/
│   │   ├── citation_matcher.py # Matches beat-book claims back to source sentences
│   │   ├── claim_evidence.py   # Checks beyond similarity: anchors, near matches, outcomes, contradictions
│   │   ├── sentences.py        # Which periods end a sentence; shared by every splitter
│   │   └── idea_check.py       # Marks story ideas the coverage has already done
│   ├── jobs/
│   │   ├── worker.py           # Background generation queue — BookJob and the worker
│   │   ├── build_job.py        # run_generation: write, trim, research, cite, record
│   │   ├── update_job.py       # run_update: add stories or refresh web research
│   │   ├── update.py           # Merging new stories, filing them, the preservation check
│   │   ├── stages.py           # Steps a build and an update share: research, citations
│   │   ├── build_record.py     # Filling in and writing the build record (manifest)
│   │   └── egress.py           # What each stage sends off the machine, from config
│   ├── library/
│   │   ├── store.py            # A library's index and files, one per Workspace — CRUD + unique stems
│   │   ├── source_groups.py    # Which books were built from the same stories
│   │   └── book_loader.py      # Rebuilds a book's stories and topics from disk, for updates
│   └── providers/
│       ├── chat_provider.py    # Anthropic and Ollama chat providers behind one interface
│       ├── claude_client.py    # Shared Anthropic config — models, timeouts, rate-limit backoff
│       ├── model_caps.py       # What each Claude model accepts: effort, thinking, forced tools
│       ├── embed_client.py     # OpenAI, Jina and Ollama embedding clients
│       ├── embed_cache.py      # Disk cache for embeddings, keyed by model and text
│       ├── web_search.py       # Ollama search, for research on Ollama models
│       └── env_settings.py     # Loads .env and records shell overrides
├── static/
│   ├── index.html              # App shell — sidebar + library / create / reader + search palette
│   ├── app.js                  # Shell logic — router, book store, ingest/preview/pipeline, WS
│   ├── reader.js               # Inline beat-book reader (citations, source panel, section nav)
│   ├── reader-html.js          # Reader helpers with no state: escaping, the HTML sanitizer, story text
│   ├── build-record.js         # The "How this book was made" timeline
│   ├── demo.js, demo.css       # The hosted demo's screens
│   ├── base.css                # Design tokens in :root, reset
│   ├── create.css              # The New Beat Book screens
│   ├── shell.css               # Sidebar, library, search
│   ├── reader.css              # The reader
│   └── vendor/marked.min.js    # Vendored Markdown renderer
├── tests/                      # pytest suite, no API calls: `make test`. Shared stand-ins are in tests/helpers.py
├── evals/research_eval.py      # Evaluation: fixed corpora, repeated runs, targets
├── evals/embedding_check.py    # Compares embedding providers on a book you have
├── Dockerfile, fly.toml        # The hosted demo (docs/hosting.md)
├── docs/                       # Architecture deep-dives
├── requirements.txt            # Python dependencies
├── requirements-dev.txt        # pytest and pyflakes, for `make test` and `make lint`
├── Makefile                    # install, run, dev, demo, test, lint, clean
├── .env.example                # Template for required API keys
├── output/                     # Generated beat books + library.json + sandboxes/ (gitignored)
└── .cache/                     # Embedding and web page caches (auto-generated)
```

---

## Authors

- [Clay Ludwig](https://clayludwig.com/)
- [Cat Murphy](https://github.com/catelizabethmurphy)
- [Derek Willis](https://thescoop.org/)
