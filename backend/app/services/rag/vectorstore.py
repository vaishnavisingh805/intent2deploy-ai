from __future__ import annotations

from pathlib import Path

from langchain_chroma import Chroma

from app.core.config import settings
from app.services.rag.embeddings import LangChainEmbeddingsAdapter

_embeddings = LangChainEmbeddingsAdapter()


def get_vectorstore(collection_name: str) -> Chroma:
    persist_dir = Path(settings.chroma_persist_dir)
    persist_dir.mkdir(parents=True, exist_ok=True)
    return Chroma(
        collection_name=collection_name,
        embedding_function=_embeddings,
        persist_directory=str(persist_dir),
        collection_metadata={"hnsw:space": "cosine"},
    )


def reset_collection(collection_name: str) -> None:
    """Delete and recreate a collection (used on re-indexing)."""
    store = get_vectorstore(collection_name)
    try:
        store.delete_collection()
    except Exception:
        pass


def collection_stats(collection_name: str) -> dict:
    """Chunk-level statistics read back from the vector store itself.

    Reports what is actually *in* the collection (not what indexing
    believed it wrote), so the Insights view can show real chunking
    evidence. `available` is False when the collection cannot be read —
    callers fall back to the counts persisted on the Repository row
    rather than showing a fabricated number.
    """
    empty = {"available": False, "total_chunks": 0, "by_chunk_type": {}, "by_language": {}, "files": 0}
    try:
        store = get_vectorstore(collection_name)
        got = store.get(include=["metadatas"])
    except Exception:  # unreadable/missing collection — report unavailable, never invent
        return empty

    metadatas = [m for m in (got or {}).get("metadatas") or [] if isinstance(m, dict)]
    if not metadatas:
        return empty

    by_chunk_type: dict[str, int] = {}
    by_language: dict[str, int] = {}
    files: set[str] = set()
    for meta in metadatas:
        chunk_type = str(meta.get("chunk_type") or "other")
        language = str(meta.get("language") or "unknown")
        by_chunk_type[chunk_type] = by_chunk_type.get(chunk_type, 0) + 1
        by_language[language] = by_language.get(language, 0) + 1
        if meta.get("file"):
            files.add(str(meta["file"]))

    return {
        "available": True,
        "total_chunks": len(metadatas),
        "by_chunk_type": dict(sorted(by_chunk_type.items(), key=lambda kv: -kv[1])),
        "by_language": dict(sorted(by_language.items(), key=lambda kv: -kv[1])),
        "files": len(files),
    }
