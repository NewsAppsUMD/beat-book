# Using Ollama

How to run Beat Book Builder on local models. Setup is in the [README](../README.md).

[Ollama](https://ollama.com/) lets you run LLMs locally, keeping your source material off third-party servers. Beat Book supports Ollama for both **chat** (story normalization, cluster labeling, beat-book writing) and **embeddings** (topic clustering, citation matching). You can use Ollama for one or both, mixing with the hosted APIs as needed.

### Installing Ollama

1. **Download and install** from [ollama.com/download](https://ollama.com/download). Available for macOS, Linux, and Windows.

2. **Verify the install:**

   ```bash
   ollama --version
   ```

3. **Pull a chat model.** Deepseek v4.1 cloud is the tested default:

   ```bash
   ollama pull deepseek-v4.1-flash:cloud
   ```

4. **Pull an embedding model** (if you want local embeddings):

   ```bash
   ollama pull qwen3-embedding:0.6b
   ```

5. **Confirm your models are available:**

   ```bash
   ollama list
   ```

   You should see both models listed. Ollama serves on `http://localhost:11434` by default.

### Recommended Models

| Purpose | Model | Pull command | Notes |
|---------|-------|-------------|-------|
| Chat (cloud) | `deepseek-v4.1-flash:cloud` | `ollama pull deepseek-v4.1-flash:cloud` | Fast (writing in 15–30 seconds) but writes 1.5 to 1.9 times the requested length; the trim cuts it back |
| Chat (local) | `qwen3.6:35b-mlx` | `ollama pull qwen3.6:35b-mlx` | A 22 GB model that runs on a laptop with enough memory; a housing book came out at 2,008 words for a 2,000-word target in under two minutes of writing. Leave `OLLAMA_THINK` off |
| Embeddings | `qwen3-embedding:0.6b` | `ollama pull qwen3-embedding:0.6b` | Replaces OpenAI embeddings. The 8b model was 10 times slower at matching citations for little gain |

Models that reason in their answer even with thinking off, such as `glm-5.3:cloud`, leak that reasoning into labels and drafts. The app removes what it can and flags damaged drafts, but they are not recommended for writing.

Other Ollama-compatible models will work — set the model name in your `.env` file. Models with tool-use support will get the best results, since the agent relies on structured tool calls.

### Configuring Ollama in `.env`

Add these variables to your `.env` file. You can enable Ollama for chat, embeddings, or both independently.

**Chat via Ollama** (replaces Anthropic for normalization, labeling, and beat-book writing):

```
CHAT_PROVIDER=ollama
OLLAMA_CHAT_HOST=http://localhost:11434
OLLAMA_CHAT_MODEL=qwen3.6:35b-mlx
```

For [Ollama cloud](https://ollama.com/) instead of a local instance:

```
CHAT_PROVIDER=ollama
OLLAMA_CHAT_HOST=https://ollama.com
OLLAMA_CHAT_MODEL=deepseek-v4.1-flash:cloud
OLLAMA_API_KEY=your-key-here
```

**Embeddings via Ollama** (replaces OpenAI for topic clustering and citation matching):

```
EMBED_PROVIDER=ollama
OLLAMA_HOST=http://localhost:11434
OLLAMA_EMBED_MODEL=qwen3-embedding:0.6b
```

Pointing `OLLAMA_HOST` at Ollama cloud (`https://ollama.com`) instead of a local instance also requires `OLLAMA_EMBED_API_KEY=your-key-here` (separate from the chat `OLLAMA_API_KEY`, since embeddings and chat can point at different hosts).

**Fully local setup** (no OpenAI or Anthropic key; turn off Web research on the topic screen):

```
CHAT_PROVIDER=ollama
OLLAMA_CHAT_HOST=http://localhost:11434
OLLAMA_CHAT_MODEL=qwen3.6:35b-mlx

EMBED_PROVIDER=ollama
OLLAMA_HOST=http://localhost:11434
OLLAMA_EMBED_MODEL=qwen3-embedding:0.6b

# Only needed for scanned-PDF OCR, or web research on Claude
# ANTHROPIC_API_KEY=sk-ant-...
```

Every step then runs on your machine: finding stories, topics, writing, the trim, claim sorting and citations. The "Where your material goes" table on the topic screen shows each step as "This machine".

A variable exported in your shell overrides the same one in `.env`. At startup the app prints the chat, embedding and research models it will use, plus a warning for each `.env` value the shell overrides. Check that log after switching models. If a model is set in the shell, run `unset OLLAMA_CHAT_MODEL` (or the variable the warning names) before `make run`.

**Damaged drafts.** Some models write out their reasoning in the answer, or rewrite the whole book when asked to continue it. After each build the app checks the draft for:

- a missing title
- a length far past the target, when the model was asked to continue or another sign is present
- repeated sections
- lines that read like the model's reasoning

A book that fails gets a ⚠ in the sidebar and the library, and a banner in the reader that explains what was found. The result is saved in the build record. Books built before this check are checked once at startup, and flagged books are checked again at each startup. A book that is only long, written in one pass, gets a note in the build record instead.

**Length.** The writing prompt gives each section a word budget: Overview 12% of the target, Key Topics 30%, Sources 15%, Story Ideas 13%, Background 13%, Tips 9% and Calendar 8%. Some models still run long; DeepSeek wrote 1.5 to 2.8 times the target. When a draft is more than 1.4 times the target, it is cut by selection (`beatbook/writing/trim.py`). The draft is split into numbered units: paragraphs, list items with their sub-items, and table rows. The writing model names the units to remove, least important first, and the app removes them. It stops once the draft is within 5% of the target and never empties a section. The title, subtitle and headings are never removed, and nothing that remains is reworded, so a trimmed book can't say anything the draft didn't. A cut that saves less than 10% isn't made. The build record lists the removed passages and the names, figures and dates that went with them. The untrimmed draft is saved as `<stem>.untrimmed.md`. Research and citation matching run on the result. (Asked to rewrite a draft shorter, DeepSeek cut 1,493 words to 1,470.)

### What stays on Anthropic

Even with `CHAT_PROVIDER=ollama`, two features can still use the Anthropic API:

- **Scanned-PDF OCR** — uses Haiku vision to transcribe page images. Only triggered when a PDF has no extractable text. If you don't upload scanned PDFs, this never runs.
- **Research step** — uses Claude Sonnet 4.6 to add quoted, checked facts from the web, after the writing agent finishes. It can be turned off per book, or run on Ollama (see below).

If you don't need OCR, and research is off or on Ollama, you can omit `ANTHROPIC_API_KEY` entirely.

### How web research works

Web research is optional. The **Web research** toggle on the topic screen turns it off for a book; the browser remembers the choice. With it off, the book comes only from your stories and the writing model, the research step is left out of the "Where your material goes" table, and the build record says research was off. With an Ollama writing model and research off, a build needs no Anthropic key.

The research step (`beatbook/research/research_agent.py`, Claude Sonnet 5.6 by default) adds current context from the web, but it cannot edit the beat book. It reads the draft, searches the web, and fetches pages. For each fact it wants to add, it submits the fact with a verbatim quote from a page it fetched. The app then checks each submission (`beatbook/research/research_facts.py`):

- The quote must appear on that page. Whitespace, quote marks, dashes, Markdown formatting and stray spaces from page extraction are ignored. A quote may join several verbatim passages from the page, with or without "…", the way a reporter excerpts. Each passage must be at least 20 characters and appear on the page, and the reader shows them joined with "…".
- Every figure in the fact, such as dollar amounts, counts and percentages, must be in the quote. A date must be in the quote too, or follow from it. "Thursday", "yesterday" or "today" in the quote is counted back from the page's publication date, taken from the URL, a "Published" line or the byline. When a quote names several days, only the one whose nearby words match the fact counts. "As of" the publication date is also allowed, and so is a bare month and year that match the publication month, as in "in August 2026" in a story published August 13. A date that merely appears somewhere on the page is not enough: a Friday story's dateline is not the date of Thursday's vote.
- Most of the fact's key words must be in the quote, so the fact can't say more than its source. A fact made of figures and names, like a results-table row, passes with fewer matching words, as long as every figure and name is in the quote.

The app inserts accepted facts itself and writes the attribution from the page. A fact goes under the bullet it adds to, after the paragraph it extends, or at the end of its section or subsection. If the model's placement text matches no line, the fact goes at the end of the section and isn't rejected. No existing line changes, so nothing from your stories can be lost. Rejected submissions go back to the model with the reason, so it can fix them. The build record lists every accepted fact with its quote, and every rejection with its reason. The agent has no shell and no file access.

Searches run on Anthropic's servers. Pages are fetched by the app (`beatbook/research/page_fetcher.py`), from your machine, or through Firecrawl when `FIRECRAWL_API_KEY` is set. The agent can only fetch URLs already seen in the run, plus pages on the vetted data portals in its prompt. Each redirect is checked against private and loopback addresses. Repeat requests return a note, not the page again, and pages are cached in `.cache/web_pages/` for seven days. At most 8 new pages are fetched per run, and at most 25 facts are added per book.

**Research on Ollama.** Set `RESEARCH_PROVIDER=ollama` to run research on an Ollama model, `RESEARCH_OLLAMA_MODEL` or else `OLLAMA_CHAT_MODEL`, in place of Claude. `RESEARCH_OLLAMA_HOST` (else `OLLAMA_CHAT_HOST`) sets where it runs, so research can use a model on your own machine (`http://localhost:11434`) while the writing model runs on Ollama's cloud. The draft then stays on your machine; only search queries go to Ollama's search service. Ollama models can't search on their own. The app calls Ollama's search service (`POST https://ollama.com/api/web_search`, authorized by `OLLAMA_API_KEY`) when the model asks, the same way it runs its page fetcher. Without a key, research runs without search and uses only URLs in the book and the vetted portals. Ollama models quote by pointing: pages are shown with each sentence numbered (`[12] …`), and `submit_fact` takes the numbers of the one to three sentences that state the fact. The app copies them as the quote, so a weaker model can't misquote; every other check is the same. Claude still types its quotes. Pages shown to an Ollama model are capped at 16,000 characters, and its earlier prose isn't sent back each turn, so a run fits the provider's 64k-token context. The checks on every fact are the same as on Claude: a weaker model gets more rejections, not more errors. For GLM-5.3 and other models that reason in their answers even with thinking off, set `OLLAMA_THINK=on`. The app then asks Ollama for thinking mode, which puts the reasoning in a separate field that the app discards. Leave it off for Qwen and Gemma: with it on, Qwen spent its whole output budget thinking on short calls and returned nothing. So far no Ollama model has matched Claude, which averages about 8 facts per book on the housing evaluation. GLM-5.3 added none in two runs, because its thinking used up the 16,000-token output limit on most turns. Local Qwen 3.6 added 1 with typed quotes, losing 3 submissions to misquotes, and 2 with pointed quotes, losing none. With `CHAT_PROVIDER=ollama` as well, a book builds without an Anthropic key, except for OCR of scanned PDFs.

To test the research step, run the evaluation. It builds each fixed corpus several times and checks every run against stated targets: every web line quoted, no story claims lost, and every quote re-verified.

```bash
.venv/bin/python evals/research_eval.py --dry-run
```

`--dry-run` uses scripted models and makes no API calls. Without it, the script calls the real models (three corpora, two runs each by default) and writes a report to `evals/results/`. The first run of each corpus writes a draft, and later runs reuse it, so runs differ only in research and each takes about 3.5 minutes. `--drafts-from evals/results/<dir>` reuses an earlier evaluation's drafts for every run. `--new-drafts` writes a fresh draft each time.

### Selecting the embedding model in the UI

When `EMBED_PROVIDER` is set to `ollama` or `openai`, a dropdown appears in the preview toolbar (next to the "Run pipeline" button) showing the available embedding model. For Ollama, this lists models pulled on your instance; for OpenAI, it shows the configured model.

