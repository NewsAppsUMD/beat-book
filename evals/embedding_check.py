"""Compare embedding providers on a book you already have.

    .venv/bin/python evals/embedding_check.py <stem> openai jina

Matches the citations of output/<stem>.md again with each provider and prints
the cutoff each one settles on, how many claims it cites, and how often the
two cite the same story. Nothing in output/ is changed. It calls the
providers' APIs, so it needs their keys and costs a cent or two.

What to look for: a cutoff pinned at the matcher's floor or ceiling means its
fixed bounds don't suit that model, and a book cited far more or less than
with the provider you trust needs reading before you switch."""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

from beatbook.providers.env_settings import load_env   # noqa: E402
load_env(ROOT / ".env")

from beatbook.citations import citation_matcher as cm   # noqa: E402
from beatbook.library import book_loader, store   # noqa: E402
from beatbook.providers.embed_client import get_embed_client   # noqa: E402


def cite(provider: str, stories: list, markdown: str) -> dict:
    os.environ["EMBED_PROVIDER"] = provider
    client = get_embed_client()
    sources = cm.embed_source_stories(stories, client, None)
    result = cm.markdown_to_beatbook_entries(markdown, sources, client, None, draft_markdown=markdown)
    claims = [e for e in result["entries"] if not e.get("passthrough")]
    cited = {i: (e["supports"][0].get("article_id"), e["supports"][0].get("similarity"))
             for i, e in enumerate(claims) if e.get("supports")}
    return {"model": client.model_name, "cutoff": result["calibration"]["threshold"],
            "claims": len(claims), "cited": cited}


def main() -> None:
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    stem, providers = sys.argv[1], sys.argv[2:]
    corpus, _ = book_loader.load_corpus({"stem": stem}, store.OUTPUT_DIR)
    markdown = (store.OUTPUT_DIR / f"{stem}.md").read_text(encoding="utf-8")
    print(f"{stem}: {len(corpus.stories)} stories; the matcher keeps cutoffs between "
          f"{cm.CALIB_ABSOLUTE_FLOOR} and {cm.CALIB_ABSOLUTE_CEILING}")
    runs = []
    for p in providers:
        r = cite(p, corpus.stories, markdown)
        runs.append(r)
        print(f"  {p:8} {r['model']:32} cutoff {r['cutoff']:.2f}  cites {len(r['cited'])} of {r['claims']} claims")
    base = runs[0]
    for p, r in zip(providers[1:], runs[1:]):
        both = base["cited"].keys() & r["cited"].keys()
        same = sum(base["cited"][i][0] == r["cited"][i][0] for i in both)
        print(f"  {p} against {providers[0]}: both cite {len(both)}, the same story for {same}; "
              f"only {providers[0]} {len(base['cited'].keys() - both)}, only {p} {len(r['cited'].keys() - both)}")


if __name__ == "__main__":
    main()
