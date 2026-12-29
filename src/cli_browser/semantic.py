import hashlib
import json
import math
import os

from .workspace import Workspace, WorkspaceError


async def _vectors(client, model: str, texts: list[str]) -> list[list[float]]:
    result = await client.embeddings.create(model=model, input=texts, encoding_format="float")
    return [item.embedding for item in sorted(result.data, key=lambda item: item.index)]


def _cosine(query: list[float], candidate: list[float]) -> float:
    magnitude = math.hypot(*query) * math.hypot(*candidate)
    return sum(a * b for a, b in zip(query, candidate, strict=True)) / magnitude if magnitude else 0.0


async def search_semantic(workspace: Workspace, query: str, limit: int = 10, model: str | None = None) -> dict:
    if not query.strip() or not 1 <= limit <= 50:
        raise WorkspaceError("Enter a semantic query and a result limit from 1 to 50.")
    model = model or os.getenv("OPENAI_EMBEDDING_MODEL") or "text-embedding-3-small"
    notes = workspace.embedding_notes(model)
    if not notes:
        return {"model": model, "entries": []}
    try:
        from openai import APIError, AsyncOpenAI
    except ImportError as exc:
        raise WorkspaceError('Install semantic search with pip install -e ".[agent]".') from exc
    if not os.getenv("OPENAI_API_KEY"):
        raise WorkspaceError("Set OPENAI_API_KEY to use semantic search.")

    built = {}
    missing = {}
    texts = [query]
    for name, content, cached_fingerprint, cached in notes:
        fingerprint = hashlib.sha256(content.encode("utf-8")).hexdigest()
        if cached and fingerprint == cached_fingerprint:
            built[name] = json.loads(cached)
            continue
        start = len(texts)
        texts.extend(f"{name[:200]}\n{content[offset:offset + 2000]}" for offset in range(0, len(content), 2000))
        missing[name] = (content, fingerprint, start, len(texts))

    vectors = []
    try:
        async with AsyncOpenAI(timeout=45, max_retries=0) as client:
            for start in range(0, len(texts), 32):
                batch = texts[start:start + 32]
                received = await _vectors(client, model, batch)
                if len(received) != len(batch):
                    raise WorkspaceError("The embeddings API returned an unexpected number of vectors.")
                vectors.extend(received)
    except APIError as exc:
        raise WorkspaceError(f"Embeddings API request failed ({getattr(exc, 'status_code', None) or type(exc).__name__}).") from exc

    for name, (content, fingerprint, start, stop) in missing.items():
        built[name] = vectors[start:stop]
        workspace.save_note_vectors(model, name, content, fingerprint, built[name])
    entries = [
        {"name": name, "content": content, "score": round(max(_cosine(vectors[0], vector) for vector in built[name]), 6)}
        for name, content, _, _ in notes
    ]
    entries.sort(key=lambda item: item["score"], reverse=True)
    return {"model": model, "entries": entries[:limit]}
