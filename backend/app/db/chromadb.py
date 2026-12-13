from typing import Any

import chromadb
from chromadb.config import Settings as ChromaSettings
from app.config.settings import settings

_chroma_client: Any | None = None


async def init_chromadb():
    global _chroma_client
    _chroma_client = chromadb.PersistentClient(
        path=settings.CHROMA_PERSIST_DIR,
        settings=ChromaSettings(anonymized_telemetry=False),
    )
    print(f"ChromaDB initialized at {settings.CHROMA_PERSIST_DIR}")


def get_chroma_client() -> Any:
    if _chroma_client is None:
        raise RuntimeError("ChromaDB not initialized.")
    return _chroma_client


def get_embedding_model() -> Any:
    from app.services.onnx_models import get_embedder
    return get_embedder()


def get_user_collection(user_id: str):
    """Get or create a ChromaDB collection for a specific user."""
    client = get_chroma_client()
    collection_name = f"{settings.CHROMA_COLLECTION_PREFIX}{user_id}"
    return client.get_or_create_collection(
        name=collection_name,
        metadata={"hnsw:space": "cosine"},
    )


def delete_user_collection(user_id: str):
    """Delete user's vector collection."""
    client = get_chroma_client()
    collection_name = f"{settings.CHROMA_COLLECTION_PREFIX}{user_id}"
    try:
        client.delete_collection(collection_name)
    except Exception:
        pass


def embed_texts(texts: list[str]) -> list[list[float]]:
    """Generate normalized all-MiniLM-L6-v2 embeddings (ONNX Runtime, no PyTorch)."""
    from app.services.onnx_models import embed
    return embed(texts)


async def embed_texts_async(texts: list[str]) -> list[list[float]]:
    """Embed in a worker thread so the event loop (and health checks) stay responsive."""
    import asyncio
    return await asyncio.to_thread(embed_texts, texts)
