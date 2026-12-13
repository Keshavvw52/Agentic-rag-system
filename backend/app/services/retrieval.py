import asyncio
from typing import Optional
from rank_bm25 import BM25Okapi

from app.config.settings import settings
from app.db.chromadb import get_user_collection, embed_texts_async
from app.schemas.schemas import RetrievalStrategy
from app.services.onnx_models import get_reranker


def _looks_like_memory_query(query: str) -> bool:
    normalized = " ".join(query.lower().split())

    direct_markers = (
        "previous question",
        "previous questions",
        "previous query",
        "previous queries",
        "last query",
        "last queries",
        "earlier query",
        "earlier queries",
        "conversation history",
        "what did i ask",
        "what was my last",
        "what were my last",
        "questions i asked",
        "queries i asked",
    )
    if any(marker in normalized for marker in direct_markers):
        return True

    has_last_or_previous = any(word in normalized for word in ("last", "previous", "earlier"))
    has_question_or_query = any(word in normalized for word in ("question", "questions", "query", "queries"))
    has_first_person = any(phrase in normalized for phrase in ("i asked", "have i asked", "my"))

    return has_last_or_previous and has_question_or_query and has_first_person


async def retrieve(
    query: str,
    user_id: str,
    strategy: RetrievalStrategy,
    top_k: int = None,
    conversation_history: list[dict] = None,
) -> list[dict]:
    """Route to the appropriate retrieval strategy."""
    top_k = top_k or settings.TOP_K_RETRIEVAL

    if strategy == RetrievalStrategy.HYBRID_RERANK:
        chunks = await hybrid_search(query, user_id, top_k)
        return await rerank(query, chunks, settings.TOP_K_RERANK)

    elif strategy == RetrievalStrategy.MULTI_QUERY:
        return await multi_query_retrieval(query, user_id, top_k)

    elif strategy == RetrievalStrategy.SECTION_BASED:
        return await section_based_retrieval(query, user_id, top_k)

    elif strategy == RetrievalStrategy.CONVERSATIONAL:
        return await conversational_retrieval(query, user_id, top_k, conversation_history)

    else:  # FALLBACK — basic semantic
        return await semantic_search(query, user_id, top_k)


async def semantic_search(query: str, user_id: str, top_k: int) -> list[dict]:
    """Pure vector similarity search."""
    collection = get_user_collection(user_id)
    query_emb = (await embed_texts_async([query]))[0]

    results = collection.query(
        query_embeddings=[query_emb],
        n_results=min(top_k, collection.count() or 1),
        include=["documents", "metadatas", "distances"],
    )

    chunks = []
    for i, doc in enumerate(results["documents"][0]):
        distance = results["distances"][0][i]
        score = 1 - distance  # cosine → similarity
        chunks.append({
            "text": doc,
            "score": round(score, 4),
            "metadata": results["metadatas"][0][i],
            "source": "semantic",
        })
    return sorted(chunks, key=lambda x: x["score"], reverse=True)


async def bm25_search(query: str, user_id: str, top_k: int) -> list[dict]:
    """BM25 keyword-based search over user's document corpus."""
    collection = get_user_collection(user_id)

    # Fetch all docs for this user
    all_docs = collection.get(include=["documents", "metadatas"])
    if not all_docs["documents"]:
        return []

    texts = all_docs["documents"]
    metadatas = all_docs["metadatas"]

    # Tokenize and build BM25 index
    tokenized = [t.lower().split() for t in texts]
    bm25 = BM25Okapi(tokenized)
    query_tokens = query.lower().split()
    scores = bm25.get_scores(query_tokens)

    # Get top_k results
    top_indices = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)[:top_k]

    chunks = []
    for idx in top_indices:
        if scores[idx] > 0:
            chunks.append({
                "text": texts[idx],
                "score": round(float(scores[idx]) / (max(scores) + 1e-8), 4),
                "metadata": metadatas[idx],
                "source": "bm25",
            })
    return chunks


async def hybrid_search(query: str, user_id: str, top_k: int) -> list[dict]:
    """Combine semantic and BM25 results with reciprocal rank fusion."""
    semantic_chunks, bm25_chunks = await asyncio.gather(
        semantic_search(query, user_id, top_k),
        bm25_search(query, user_id, top_k),
    )

    # Reciprocal Rank Fusion (RRF)
    scores: dict[str, float] = {}
    text_map: dict[str, dict] = {}
    k = 60  # RRF constant

    for rank, chunk in enumerate(semantic_chunks):
        key = chunk["text"][:200]
        scores[key] = scores.get(key, 0) + 1 / (k + rank + 1)
        text_map[key] = chunk

    for rank, chunk in enumerate(bm25_chunks):
        key = chunk["text"][:200]
        scores[key] = scores.get(key, 0) + 1 / (k + rank + 1)
        if key not in text_map:
            text_map[key] = chunk

    # Sort by RRF score
    sorted_keys = sorted(scores, key=scores.__getitem__, reverse=True)[:top_k]
    result = []
    for key in sorted_keys:
        chunk = text_map[key].copy()
        chunk["score"] = round(scores[key], 6)
        chunk["source"] = "hybrid"
        result.append(chunk)
    return result


async def rerank(query: str, chunks: list[dict], top_k: int) -> list[dict]:
    """Cross-encoder re-ranking for precision."""
    if not chunks:
        return []

    pairs = [(query, c["text"]) for c in chunks]
    try:
        reranker = await asyncio.to_thread(get_reranker)
        scores = await asyncio.to_thread(reranker.predict, pairs)
    except Exception as e:
        # Never fail a query because the reranker is unavailable; keep fusion order.
        print(f"[Retrieval] Reranker unavailable, using hybrid scores: {e}")
        return chunks[:top_k]

    for i, chunk in enumerate(chunks):
        chunk["rerank_score"] = float(scores[i])

    reranked = sorted(chunks, key=lambda x: x["rerank_score"], reverse=True)[:top_k]
    # Normalize rerank scores to 0-1
    if reranked:
        max_s = max(c["rerank_score"] for c in reranked)
        min_s = min(c["rerank_score"] for c in reranked)
        rng = max_s - min_s + 1e-8
        for c in reranked:
            c["score"] = round((c["rerank_score"] - min_s) / rng, 4)
    return reranked


async def multi_query_retrieval(query: str, user_id: str, top_k: int) -> list[dict]:
    """
    Generate multiple query variations and merge results.
    Good for analytical queries needing broad coverage.
    """
    from app.services.groq_client import call_groq, fast_model

    # Generate 3 query variations
    prompt = f"""Generate 3 different search queries to comprehensively answer: "{query}"
Return only the 3 queries, one per line, no numbering."""

    variations_text = await call_groq(prompt, max_tokens=200, temperature=0.3, model=fast_model())
    variations = [q.strip() for q in variations_text.strip().split("\n") if q.strip()]
    variations = variations[:3] + [query]  # always include original

    # Retrieve for all variations concurrently
    all_results = await asyncio.gather(*[
        hybrid_search(q, user_id, top_k // 2) for q in variations
    ])

    # Merge and deduplicate by text content
    seen: set[str] = set()
    merged: list[dict] = []
    for results in all_results:
        for chunk in results:
            key = chunk["text"][:100]
            if key not in seen:
                seen.add(key)
                merged.append(chunk)

    # Re-rank merged results
    if merged:
        merged = await rerank(query, merged, top_k)
    return merged


async def section_based_retrieval(query: str, user_id: str, top_k: int) -> list[dict]:
    """
    Retrieve larger context windows for summarization queries.
    Uses larger chunk retrieval with minimal filtering.
    """
    # For summarization, we want broader coverage — get more chunks
    chunks = await semantic_search(query, user_id, top_k * 2)
    # Group by document and take top chunks per document
    by_doc: dict[str, list] = {}
    for chunk in chunks:
        doc_id = chunk["metadata"].get("document_id", "unknown")
        by_doc.setdefault(doc_id, []).append(chunk)

    # Take top chunks per document evenly
    result = []
    per_doc = max(1, top_k // max(len(by_doc), 1))
    for doc_chunks in by_doc.values():
        result.extend(doc_chunks[:per_doc])

    return result[:top_k]


async def conversational_retrieval(
    query: str, user_id: str, top_k: int, history: list[dict] | None
) -> list[dict]:
    """
    Context-aware retrieval that incorporates chat history.
    Rewrites the query to be standalone before retrieval.
    """
    if not history:
        return await hybrid_search(query, user_id, top_k)

    if _looks_like_memory_query(query):
        user_turns = [msg for msg in history if msg.get("role") == "user" and msg.get("content")]
        assistant_turns = [msg for msg in history if msg.get("role") == "assistant" and msg.get("content")]

        memory_chunks: list[dict] = []
        if user_turns:
            recent_queries = [msg["content"] for msg in user_turns[-5:]]
            memory_chunks.append({
                "text": "Recent user queries:\n" + "\n".join(
                    f"{idx + 1}. {text}" for idx, text in enumerate(recent_queries)
                ),
                "score": 1.0,
                "metadata": {
                    "filename": "conversation_memory",
                    "source_type": "conversation_history",
                },
                "source": "conversation_memory",
            })

        if assistant_turns:
            recent_answers = [msg["content"] for msg in assistant_turns[-3:]]
            memory_chunks.append({
                "text": "Recent assistant answers:\n" + "\n\n".join(recent_answers),
                "score": 0.85,
                "metadata": {
                    "filename": "conversation_memory",
                    "source_type": "conversation_history",
                },
                "source": "conversation_memory",
            })

        if memory_chunks:
            return memory_chunks[:top_k]

    from app.services.groq_client import call_groq, fast_model

    # Rewrite query with context
    history_text = "\n".join([
        f"{msg['role'].upper()}: {msg['content']}" for msg in history[-4:]
    ])
    prompt = f"""Given this conversation:
{history_text}

Rewrite this follow-up question as a standalone search query: "{query}"
Return only the rewritten query, nothing else."""

    standalone_query = await call_groq(prompt, max_tokens=100, temperature=0.1, model=fast_model())
    standalone_query = standalone_query.strip()

    return await hybrid_search(standalone_query or query, user_id, top_k)
