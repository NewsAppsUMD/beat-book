# Updating a beat book

A finished book can take in new material without being rebuilt. Open the book and choose **Update** in the reader's header.

| Action | What it does | What it costs |
|---|---|---|
| **Add stories** | You upload more files or URLs. They are read the usual way, filed under the book's topics, and the writing agent works what they add into the book. | One read of the new stories only, one writing pass over the whole book, and citation matching. No web research. |
| **Refresh web research** | The research agent looks for what has happened since the book was written and adds facts that check out. | Web research and citation matching. No writing pass. |

The two are separate. Adding stories never searches the web, even for a book built with web research on, and the web facts already in the book are kept with their quotes. To research the new material, run **Refresh web research** afterwards.

Both run on the same queue as new builds, one job at a time.

## What stays the same

**The book's custom instructions still apply.** If the book was built with custom instructions, both kinds of update follow them. They guide what is added; they never permit changing what is already there.

**The book only grows.** Every claim and every heading in the current book must be in the updated one, and the update is refused if any is missing. A claim here is a sentence of six words or more, a list item or a table row. Shorter sentences and the order of the text are not checked. The title is kept however the model words it.

Adding attribution to a sentence does not count as changing it. Rewording does.

If the writing agent's first revision drops something, it is shown the missing sentences once and asked to restore them. A second failure leaves the book as it was. The sentences it lost and its attempted revision are saved in `output/sandboxes/<book id>/update_failed.json`.

## What happens to the new stories

- A story is skipped as a duplicate if the book already has one with the same link, or with the same title and opening.
- New stories are added after the existing ones. `story-0` through `story-N` keep their meaning, so existing citations still point at the same stories.
- Each new story joins the existing topic it is closest to, by embedding similarity. Topics are never relabeled. A story that is close to no topic goes to a new topic called **New material**, and a story can only join a topic the book was built from, not one the reporter left out.
- The writing agent reads only the new stories, each one in full, up to 25. Past 25 it reads a share of each topic in full and the opening of the rest. It is given the whole current book and told to add to its sections, not to append an "Update" section.

## Versions

Before an update replaces a book's files, the old files are copied to `output/versions/<stem>/v<n>/`. The library record's `version` is the number of the files now live (1 for a book that was never updated), and `versions` lists the earlier ones.

After an update the reader shows a **Version N** notice under the title. The passages the update added are highlighted in green in the text, with a count under the notice. **Hide highlighting** turns the color off, and **Go to the next one** steps through them in order. The reader works this out from the update's diff: a passage is new when it is in a line the update added and in none it replaced. Opening it lists the stories added, the skipped duplicates, the new text, and links to the earlier versions' Markdown. The book also shows as unread again in the sidebar.

`GET /books/{id}/versions` lists them, and `GET /books/{id}/versions/{n}/files/{kind}` serves a saved file, using the same file names as `/books/{id}/files/{kind}`.

## When something goes wrong

The book's files are replaced only after every step has succeeded. A failed update leaves the book **ready and unchanged**, with the reason in the record's `update_error`. The reader shows it as a note under the title until the next update succeeds.

A book that is being updated can still be opened. It shows the version it had before.

An update that would change nothing, because every story is a duplicate or the research found nothing new, makes no new version.

A research refresh whose research fails is reported as a failure, not as nothing new.

## Limits

- **The embedding provider must be available.** Citations are rebuilt over the whole corpus, using the embedding model the book was built with. If that model is not available, the update is refused.
- **A book needs its sources file.** A book whose `<stem>_sources.json` is missing cannot be updated.
- **Older books lose their topic names.** A book built before manifests recorded topics is treated as one topic, **All stories**.
- **Older web facts lose their quotes.** Web claims added by the research design before October 2026, which did not save its facts, show as ordinary claims after an update.
- **Style and length stay as they were.** An update allows the book to grow by about a quarter of its length. To change the style or target length, build a new book.
- **A research refresh does not touch the book's text.** It adds verified facts through the same gate as a build and never edits a line. The book's `web_research` setting is unchanged by it.

## Where it lives

| Piece | File |
|---|---|
| Rebuilding the corpus from disk | `beatbook/library/book_loader.py` |
| Merging stories, filing them under topics, the preservation check | `beatbook/jobs/update.py` |
| The update job | `run_update` in `beatbook/jobs/update_job.py` |
| Revise mode for the writing agent | `run_agent(existing_book=...)` in `beatbook/writing/agent.py` |
| Not repeating earlier research facts | `FactDesk(prior=...)` in `beatbook/research/research_agent.py` |
| Versions | `snapshot_version` in `beatbook/library/store.py` |
| Endpoint | `POST /books/{id}/updates` in `beatbook/app.py` |
| Tests | `tests/test_update.py` |
