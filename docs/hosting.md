# Hosting a demo

With `DEMO_MODE=1` the app can be opened to people who have an invite code. Each visitor gets a private workspace and pays for their own Claude use with their own Anthropic key. You pay for the server and for embeddings. Without `DEMO_MODE`, nothing on this page applies and the app is the single-user tool it has always been; don't put it on the internet that way, because it has no sign-in.

## What visitors get

- **An invite code.** It gives their browser a workspace and a cookie. Another browser, or the same one after its cookies are cleared, starts an empty workspace.
- **Their own key.** Kept in the browser tab, sent with requests that use Claude, and held in the server's memory while a book is made. It is never written to disk or logged.
- **A week.** A workspace is deleted after 7 days without a visit, or at once with "Delete everything now".

## Deploy to Fly.io

You need a [Fly.io](https://fly.io) account with billing set up and the `fly` command. Check [Fly's prices](https://docs.fly.io/about/pricing); in December 2026 the machine in `fly.toml` was about $13.40 a month and the 3 GB volume about 45 cents.

Pick an app name, change `app` in `fly.toml` to it, and create the app:

```bash
fly apps create your-app-name
```

Set the secrets. Separate several invite codes with commas, and make them hard to guess:

```bash
fly secrets set --stage OPENAI_API_KEY=sk-... INVITE_CODES=first-code,second-code
```

Deploy one machine. `--ha=false` matters: the queue lives in one machine's memory.

```bash
fly deploy --ha=false
```

Put a spending limit on the OpenAI key you use here.

Other hosts that run a Dockerfile work too, if they give you a disk mounted at `/data`, WebSockets, and one instance that is always on. The app needs about 2 GB of memory. PythonAnywhere doesn't suit it, because a book is a job of several minutes with a live connection.

## Settings

Change these with `fly secrets set` or under `[env]` in `fly.toml`.

| Setting | Default | |
|---|---|---|
| `INVITE_CODES` | none | Comma-separated. With none set, nobody gets in |
| `OPENAI_API_KEY` | none | Pays for embeddings |
| `SESSION_SECRET` | made once, kept on the volume | Signs the cookies. Changing it locks every visitor out of their workspace |
| `DEMO_MAX_FILE_MB` | 5 | Per file or web page |
| `DEMO_MAX_UPLOAD_MB` | 20 | One upload in all |
| `DEMO_MAX_FILES`, `DEMO_MAX_URLS` | 25, 10 | Per upload |
| `DEMO_MAX_STORIES` | 150 | Per book, counting stories added later |
| `DEMO_MAX_STORY_CHARS` | 2,000,000 | The text of those stories together |
| `DEMO_MAX_OCR_PAGES` | 20 | Per scanned PDF |
| `DEMO_MAX_BOOKS` | 3 | Per workspace |
| `DEMO_MAX_QUEUE` | 8 | Books waiting or running, everyone's |
| `DEMO_MAX_WORKSPACES` | 300 | |
| `DEMO_WORKSPACE_DAYS` | 7 | Days without a visit before deletion |
| `DEMO_EMBED_TOKENS_PER_WORKSPACE` | 3,000,000 | A day |
| `DEMO_EMBED_TOKENS_PER_DAY` | 20,000,000 | Everyone's. Work already started finishes, so a day can run a little over |

`ANTHROPIC_API_KEY`, `FIRECRAWL_API_KEY` and the Ollama keys are ignored in the demo, so a visitor's work can't be billed to them.

## Running it

- **One book at a time.** Visitors see their place in line. With a class, expect a wait.
- **A deploy or restart fails the book being made** and any waiting. Their makers have to start again, since their keys are gone from memory. Finished books are safe.
- **Closing an invite code** (removing it from `INVITE_CODES`) stops new workspaces. People already in stay until their workspace expires.
- **No backups.** `fly.toml` turns off volume snapshots, which would keep visitors' stories for days after they were deleted.
- **The logs** name uploaded files and web addresses when something goes wrong, but not keys.

## Try it on your own computer

```bash
make demo
```

The invite code is `test`. It takes `OPENAI_API_KEY` from your `.env`, asks for an Anthropic key in the browser, and keeps its data in `/tmp/beatbook-demo`, away from your own books. Without an OpenAI key, `make demo DEMO_EMBED=ollama` uses local embeddings instead. Open it in a second browser to see that the two can't see each other's books.

## Jina instead of OpenAI

Set `EMBED_PROVIDER=jina` and `JINA_API_KEY` to use [Jina's embeddings](https://jina.ai/embeddings/). New Jina keys come with 10 million free tokens. Before you do:

- **Compare the two on one of your books.** Similarity scores differ from model to model. The citation matcher finds its cutoff for each book, but within fixed bounds chosen on other models. This prints how many claims each provider cites and how often they agree:

  ```bash
  .venv/bin/python evals/embedding_check.py your_book_name openai jina
  ```

- **Check the license.** Jina's current models are published under a non-commercial license (CC-BY-NC-4.0). Its pages don't say plainly how that applies to the hosted API.
- **Expect waits on a free key**, which has a limit on tokens per minute.

Changing provider affects books made or updated afterward.
