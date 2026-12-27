"""
embed_client.py
---------------
Thin abstraction over embedding providers (OpenAI, Jina, Ollama).
"""

from __future__ import annotations

import os
import time
from typing import Callable, List, Optional, Protocol

import httpx
from openai import OpenAI

# Single source of truth for the Ollama embedding default — app.py's
# /api/embed-config endpoint reports this same constant so the UI's
# reported default never drifts from what get_embed_client() actually uses.
DEFAULT_OLLAMA_EMBED_MODEL = "qwen3-embedding:0.6b"


class EmbedClient(Protocol):
    model_name: str
    dimensions: int
    # Provider-appropriate ceiling on texts per embed() call. Callers should
    # take min(their own desired batch size, this) when chunking — a hosted
    # API can take a large batch in one fast round-trip, but a local/
    # CPU-bound model (Ollama with no GPU) needs a small one so no single
    # call blocks long enough to stall the progress stream it's reported on.
    batch_size: int
    # Provider-appropriate ceiling on concurrent embed() calls in flight.
    # A hosted API is built for this; a single local Ollama process usually
    # serializes inference on one model anyway, so firing several requests
    # at once just means most of them sit queued holding a connection open —
    # more chances to hit a client-side timeout for no throughput benefit.
    max_parallel: int

    def embed(self, texts: List[str]) -> List[List[float]]:
        ...


OPENAI_KNOWN_DIMS = {
    "text-embedding-3-small": 1536,
    "text-embedding-3-large": 3072,
    "text-embedding-ada-002": 1536,
}


class OpenAIEmbedClient:
    # Hosted API, fast per-call — large batches minimize request count/RPM
    # pressure rather than risking a stall.
    batch_size = 256
    max_parallel = 6

    def __init__(self, api_key: str, model: str = "text-embedding-3-small"):
        self._client = OpenAI(api_key=api_key)
        self.model_name = model
        self.dimensions = OPENAI_KNOWN_DIMS.get(model, 1536)

    def embed(self, texts: List[str]) -> List[List[float]]:
        if not texts:
            return []
        cleaned = [t if t.strip() else " " for t in texts]
        resp = self._client.embeddings.create(model=self.model_name, input=cleaned)
        return [item.embedding for item in sorted(resp.data, key=lambda x: x.index)]


DEFAULT_JINA_EMBED_MODEL = "jina-embeddings-v5-text-small"


class JinaEmbedClient:
    """https://api.jina.ai/openapi.json. The default task, text-matching, is
    the one for comparing sentences with passages, and is sent by name so a
    change of default can't make cached vectors incomparable with new ones."""
    batch_size = 128
    max_parallel = 2                 # free keys have a low tokens-per-minute limit
    dimensions = 1024
    URL = "https://api.jina.ai/v1/embeddings"
    WAITS = (5, 15, 30, 60, 60)      # seconds after each rate-limited try

    def __init__(self, api_key: str, model: str = DEFAULT_JINA_EMBED_MODEL):
        self._api_key = api_key
        self.model_name = model

    def embed(self, texts: List[str]) -> List[List[float]]:
        if not texts:
            return []
        body = {"model": self.model_name, "task": "text-matching", "dimensions": self.dimensions,
                "truncate": True, "input": [t if t.strip() else " " for t in texts]}
        for wait in (*self.WAITS, None):
            resp = httpx.post(self.URL, json=body, timeout=120.0,
                              headers={"Authorization": f"Bearer {self._api_key}"})
            if resp.status_code != 429 or wait is None:
                break
            print(f"[embed.jina] rate limited; waiting {wait}s", flush=True)
            time.sleep(wait)
        if resp.status_code >= 400:
            try:
                detail = str(resp.json().get("detail") or "")
            except (ValueError, AttributeError):
                detail = ""
            raise RuntimeError(f"Jina embeddings failed (HTTP {resp.status_code}). {detail}".strip())
        return [item["embedding"] for item in sorted(resp.json()["data"], key=lambda d: d["index"])]


class MeteredEmbedClient:
    """Reports about how many tokens each request sends (4 characters to a
    token). It sits inside the cache, so cached texts cost nothing."""

    def __init__(self, inner: EmbedClient, on_tokens: Callable[[int], None]):
        self._inner, self._on_tokens = inner, on_tokens
        self.model_name, self.dimensions = inner.model_name, inner.dimensions
        self.batch_size, self.max_parallel = inner.batch_size, inner.max_parallel

    def embed(self, texts: List[str]) -> List[List[float]]:
        vectors = self._inner.embed(texts)
        self._on_tokens(sum(len(t) for t in texts) // 4 + 1)
        return vectors


class OllamaEmbedClient:
    # Local, usually CPU-bound (no GPU in a Codespace) — small batches keep
    # each call short so progress/heartbeats keep flowing.
    batch_size = 20
    # A single local Ollama process typically serializes inference on one
    # model regardless of how many requests arrive concurrently — cap to 2
    # so the rest aren't just sitting on a held-open connection queued
    # behind it, risking a client-side timeout for no real parallelism.
    max_parallel = 2

    def __init__(self, host: str = "http://localhost:11434",
                 model: str = DEFAULT_OLLAMA_EMBED_MODEL,
                 api_key: str | None = None):
        self._host = host.rstrip("/")
        self.model_name = f"ollama/{model}"
        self._model = model
        self._api_key = api_key or os.environ.get("OLLAMA_EMBED_API_KEY", "")
        self.dimensions = self._probe_dimensions()

    def _headers(self) -> dict[str, str]:
        h: dict[str, str] = {"Content-Type": "application/json"}
        if self._api_key:
            h["Authorization"] = f"Bearer {self._api_key}"
        return h

    def _probe_dimensions(self) -> int:
        resp = httpx.post(
            f"{self._host}/api/embed",
            headers=self._headers(),
            json={"model": self._model, "input": ["dimension probe"]},
            timeout=60.0,
        )
        resp.raise_for_status()
        vecs = resp.json()["embeddings"]
        return len(vecs[0])

    def embed(self, texts: List[str]) -> List[List[float]]:
        if not texts:
            return []
        cleaned = [t if t.strip() else " " for t in texts]
        resp = httpx.post(
            f"{self._host}/api/embed",
            headers=self._headers(),
            json={"model": self._model, "input": cleaned},
            timeout=120.0,
        )
        resp.raise_for_status()
        return resp.json()["embeddings"]


def get_embed_provider() -> str:
    return os.environ.get("EMBED_PROVIDER", "openai").lower()


def jina_embed_model() -> str:
    return (os.environ.get("JINA_EMBED_MODEL") or "").strip() or DEFAULT_JINA_EMBED_MODEL


def get_ollama_host() -> str:
    return os.environ.get("OLLAMA_HOST", "http://localhost:11434")


def list_ollama_models(host: str | None = None) -> list[dict]:
    host = (host or get_ollama_host()).rstrip("/")
    api_key = os.environ.get("OLLAMA_EMBED_API_KEY", "")
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    resp = httpx.get(f"{host}/api/tags", headers=headers, timeout=10.0)
    resp.raise_for_status()
    models = resp.json().get("models", [])
    embed_models = []
    for m in models:
        name = m.get("name", "")
        families = (m.get("details") or {}).get("families") or []
        if "bert" in families or "nomic-bert" in families or "embed" in name.lower():
            embed_models.append({"name": name, "size": m.get("size", 0)})
    return embed_models


def get_embed_client(model_override: str | None = None,
                     on_tokens: Optional[Callable[[int], None]] = None) -> EmbedClient:
    """The configured embedding client, behind the disk cache in
    embed_cache.py unless EMBED_CACHE=off. ``on_tokens`` is told what is sent."""
    client = _make_embed_client(model_override)
    if on_tokens is not None:
        client = MeteredEmbedClient(client, on_tokens)
    from beatbook.providers.embed_cache import CachingEmbedClient, cache_enabled
    return CachingEmbedClient(client) if cache_enabled() else client


def _ollama_model_name(name: str | None) -> str | None:
    """The name Ollama knows a model by. A build record stores a client's
    `model_name`, which for Ollama is "ollama/<model>"; asking Ollama for
    that is a 404. A book built on OpenAI or Jina embeddings names a model
    Ollama doesn't have, so the configured model is used instead."""
    name = (name or "").strip().removeprefix("ollama/")
    return None if not name or name in OPENAI_KNOWN_DIMS or name.startswith("jina-embeddings-") else name


def _make_embed_client(model_override: str | None = None) -> EmbedClient:
    provider = get_embed_provider()
    if provider == "ollama":
        host = get_ollama_host()
        model = _ollama_model_name(model_override) or os.environ.get("OLLAMA_EMBED_MODEL", DEFAULT_OLLAMA_EMBED_MODEL)
        return OllamaEmbedClient(host=host, model=model)  # api_key read from OLLAMA_EMBED_API_KEY
    elif provider == "jina":
        api_key = os.environ.get("JINA_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("JINA_API_KEY is required when EMBED_PROVIDER=jina.")
        return JinaEmbedClient(api_key=api_key, model=jina_embed_model())
    else:
        api_key = os.environ.get("OPENAI_API_KEY", "")
        if not api_key:
            raise RuntimeError(
                "OPENAI_API_KEY is required when EMBED_PROVIDER=openai (the default). "
                "Set EMBED_PROVIDER=ollama to use a local model instead."
            )
        model = os.environ.get("OPENAI_EMBED_MODEL", "text-embedding-3-small")
        return OpenAIEmbedClient(api_key=api_key, model=model)
