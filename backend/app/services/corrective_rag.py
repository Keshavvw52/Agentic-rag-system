"""
Corrective RAG (CRAG) implementation:
Evaluates each retrieved chunk, classifies quality, and decides whether to
proceed, refine & retry, or trigger fallback.
"""

from app.schemas.schemas import ChunkLabel
from app.services.groq_client import call_groq_json, call_groq, fast_model

EVAL_SYSTEM = """You are a retrieval quality evaluator.
For each text chunk, determine if it is relevant to answering the query.
Respond with valid JSON only."""

EVAL_PROMPT = """Query: "{query}"

Evaluate how relevant each numbered text chunk is for answering the query.

{chunks}

Labels:
- CORRECT: chunk is directly relevant and useful for answering the query
- AMBIGUOUS: chunk is partially relevant or tangentially related
- INCORRECT: chunk is not relevant to the query

Respond with JSON containing one entry per chunk, in order:
{{
  "results": [
    {{"id": 1, "label": "CORRECT|AMBIGUOUS|INCORRECT", "relevance_score": <float 0.0-1.0>}}
  ]
}}"""

EVAL_CHUNK_CHARS = 700

QUERY_REFINEMENT_PROMPT = """Original query: "{query}"

These are the search results so far (partially relevant):
{chunks_preview}

Refine the query to be more specific and targeted to find better information.
Return only the refined query text, nothing else."""


async def evaluate_retrieval(
    query: str,
    chunks: list[dict],
) -> tuple[list[ChunkLabel], list[float]]:
    """
    Grade every chunk's relevance with one LLM-as-judge call.
    Returns (labels, scores) aligned with `chunks`.
    """
    if not chunks:
        return [], []

    numbered = "\n\n".join(
        f"[Chunk {i + 1}]\n{chunk['text'][:EVAL_CHUNK_CHARS]}"
        for i, chunk in enumerate(chunks)
    )

    try:
        result = await call_groq_json(
            EVAL_PROMPT.format(query=query, chunks=numbered),
            system_prompt=EVAL_SYSTEM,
            max_tokens=100 + 40 * len(chunks),
            temperature=0.0,
            model=fast_model(),
        )
        entries = result.get("results", [])
        if not isinstance(entries, list):
            raise ValueError("Evaluation response has no results list")
    except Exception as e:
        print(f"[CRAG] Batch evaluation failed, marking chunks ambiguous: {e}")
        entries = []

    by_id: dict[int, dict] = {}
    for position, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        try:
            entry_id = int(entry.get("id", position + 1))
        except (TypeError, ValueError):
            entry_id = position + 1
        by_id.setdefault(entry_id, entry)

    labels: list[ChunkLabel] = []
    scores: list[float] = []
    for i in range(1, len(chunks) + 1):
        entry = by_id.get(i, {})
        try:
            label = ChunkLabel(str(entry.get("label", "AMBIGUOUS")).upper())
        except ValueError:
            label = ChunkLabel.AMBIGUOUS
        try:
            score = float(entry.get("relevance_score", 0.5))
        except (TypeError, ValueError):
            score = 0.5
        labels.append(label)
        scores.append(max(0.0, min(1.0, score)))

    return labels, scores


def decide_crag_action(labels: list[ChunkLabel]) -> str:
    """
    Determine action based on chunk label distribution.
    Returns: 'PROCEED', 'RETRY', or 'FALLBACK'
    """
    if not labels:
        return "FALLBACK"

    correct = labels.count(ChunkLabel.CORRECT)
    incorrect = labels.count(ChunkLabel.INCORRECT)
    total = len(labels)

    # Retrieval always returns the top-k chunks across *all* of the user's
    # documents, so most of them are naturally unrelated to a specific
    # question. As in the CRAG paper, a single CORRECT chunk is enough to
    # answer from the documents (irrelevant chunks are filtered out before
    # generation). Only fall back to the web when nothing is relevant.
    if correct >= 1:
        return "PROCEED"
    elif incorrect == total:
        return "FALLBACK"
    else:
        return "RETRY"


async def refine_query(query: str, chunks: list[dict]) -> str:
    """Use LLM to generate a more targeted query based on retrieved chunks."""
    chunks_preview = "\n".join([f"- {c['text'][:150]}..." for c in chunks[:3]])

    refined = await call_groq(
        QUERY_REFINEMENT_PROMPT.format(query=query, chunks_preview=chunks_preview),
        system_prompt="You are a search query optimization expert.",
        max_tokens=100,
        temperature=0.2,
        model=fast_model(),
    )
    return refined.strip() or query


def filter_relevant_chunks(
    chunks: list[dict],
    labels: list[ChunkLabel],
    scores: list[float],
) -> list[dict]:
    """
    Keep only CORRECT and high-scoring AMBIGUOUS chunks.
    Extract relevant sentences from AMBIGUOUS chunks.
    """
    filtered = []
    for chunk, label, score in zip(chunks, labels, scores):
        if label == ChunkLabel.CORRECT:
            filtered.append({**chunk, "crag_label": label.value, "crag_score": score})
        elif label == ChunkLabel.AMBIGUOUS and score >= 0.4:
            # Keep but mark as ambiguous
            filtered.append({**chunk, "crag_label": label.value, "crag_score": score})
        # INCORRECT chunks are discarded

    return filtered