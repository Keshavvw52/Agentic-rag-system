"""
Confidence scoring system: 4-factor weighted confidence score.
Components: retrieval_relevance, faithfulness, context_coverage, coherence
Formula: 0.3 * retrieval_relevance + 0.3 * faithfulness + 0.2 * context_coverage + 0.2 * coherence
"""

from app.schemas.schemas import ConfidenceBreakdown, ConfidenceLabel, ClaimResult, ClaimVerification
from app.services.groq_client import call_groq_json, fast_model
from app.config.settings import settings

QUALITY_PROMPT = """Evaluate an answer produced by a document question-answering system.

Question: {query}

Context the answer was based on:
---
{context}
---

Answer:
---
{answer}
---

Rate two things from 0.0 to 1.0:
- coverage_score: does the context contain enough information to fully answer the question?
  (1.0 = fully, 0.5 = partially, 0.0 = not at all)
- coherence_score: is the answer well-structured, clear, and directly addressing the question?
  (1.0 = excellent, 0.5 = partial or unclear, 0.0 = incoherent, off-topic, or a refusal)

Respond with JSON: {{"coverage_score": <float>, "coherence_score": <float>, "reasoning": "<brief>"}}"""


async def compute_confidence(
    query: str,
    answer: str,
    chunks: list[dict],
    claim_results: list[ClaimResult],
    hallucination_score: float,
) -> ConfidenceBreakdown:
    """
    Compute the full multi-factor confidence score.
    """
    context = "\n\n".join(c["text"] for c in chunks[:10])

    # 1. Retrieval Relevance: average of chunk scores
    retrieval_relevance = _compute_retrieval_relevance(chunks)

    # 2. Faithfulness: inverse of hallucination score. With no verified
    # claims there is no evidence either way, so don't award a perfect score.
    if claim_results:
        faithfulness = max(0.0, 1.0 - hallucination_score)
    else:
        faithfulness = 0.5

    # 3. Context Coverage and 4. Coherence (one LLM call)
    coverage_score, coherence_score = await _compute_quality(query, context, answer)

    # Weighted formula
    final_score = (
        0.3 * retrieval_relevance
        + 0.3 * faithfulness
        + 0.2 * float(coverage_score)
        + 0.2 * float(coherence_score)
    )
    final_score = round(min(1.0, max(0.0, final_score)), 4)

    # Determine label
    label = _get_confidence_label(final_score)

    return ConfidenceBreakdown(
        retrieval_relevance=round(retrieval_relevance, 4),
        faithfulness=round(faithfulness, 4),
        context_coverage=round(float(coverage_score), 4),
        coherence=round(float(coherence_score), 4),
        final_score=final_score,
        label=label,
    )


def _compute_retrieval_relevance(chunks: list[dict]) -> float:
    """
    Average relevance of the chunks the answer was built from.

    Prefers the LLM judge's relevance score (crag_score). The raw retrieval
    scores are min-max normalised per query (the weakest chunk is always 0),
    which made this factor look poor even for good retrievals.
    """
    if not chunks:
        return 0.0
    scores = [float(c.get("crag_score", c.get("score", 0.5))) for c in chunks]
    return max(0.0, min(1.0, sum(scores) / len(scores)))


async def _compute_quality(query: str, context: str, answer: str) -> tuple[float, float]:
    """LLM-based context coverage and answer coherence, in a single call."""
    try:
        result = await call_groq_json(
            QUALITY_PROMPT.format(query=query, context=context[:6000], answer=answer[:3000]),
            system_prompt="You are an answer quality evaluator.",
            max_tokens=200,
            temperature=0.0,
            model=fast_model(),
        )
        coverage = float(result.get("coverage_score", 0.5))
        coherence = float(result.get("coherence_score", 0.5))
        return max(0.0, min(1.0, coverage)), max(0.0, min(1.0, coherence))
    except Exception as e:
        print(f"[Confidence] Quality scoring failed: {e}")
        return 0.5, 0.5


def _get_confidence_label(score: float) -> ConfidenceLabel:
    """Map confidence score to label."""
    if score >= settings.CONFIDENCE_THRESHOLD_HIGH:
        return ConfidenceLabel.HIGH
    elif score >= settings.CONFIDENCE_THRESHOLD_MEDIUM:
        return ConfidenceLabel.MEDIUM
    elif score >= settings.CONFIDENCE_THRESHOLD_LOW:
        return ConfidenceLabel.LOW
    else:
        return ConfidenceLabel.VERY_LOW