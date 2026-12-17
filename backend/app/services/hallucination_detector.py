"""
Hallucination detection system:
1. Extract factual claims from generated answer
2. Verify each claim against retrieved context
3. Calculate hallucination score
4. Trigger re-generation if score exceeds threshold
"""

import asyncio
from app.schemas.schemas import ClaimResult, ClaimVerification
from app.services.groq_client import call_groq_json, call_groq, fast_model
from app.config.settings import settings

CLAIM_EXTRACTION_PROMPT = """Extract ALL factual claims from this answer as a JSON list.

Answer:
{answer}

A factual claim is any specific assertion of fact (numbers, names, dates, percentages, statements of fact).
Break compound claims into individual atomic claims.

Do NOT extract (these are not facts about the world and cannot be checked against sources):
- statements about the answer itself or its search: what could or could not be found, what the
  sources/documents do or do not contain, that no result reports something
- caveats, disclaimers, uncertainty notes, suggestions, offers or questions to the user

Respond with JSON:
{{
  "claims": ["claim 1", "claim 2", "claim 3"]
}}

If there are no factual claims, return: {{"claims": []}}"""

CLAIM_VERIFICATION_PROMPT = """Verify each numbered claim against the context.
{date_rules}
Context:
---
{context}
---

Claims:
{claims}

For EVERY claim, decide:
- SUPPORTED: the context states it (paraphrases, reformatting of names/dates/numbers and
  obvious restatements count as supported)
- NOT_SUPPORTED: the context does not mention it (potential hallucination)
- CONTRADICTED: the context explicitly says something different

A claim that something is not reported, not mentioned or could not be found in the sources
is SUPPORTED when the context indeed does not report it.

Respond with JSON containing one entry per claim, in order:
{{
  "results": [
    {{"id": 1, "status": "SUPPORTED|NOT_SUPPORTED|CONTRADICTED", "confidence": <float 0.0-1.0>, "supporting_text": "<short quote from context or null>"}}
  ]
}}"""

# Enough for the full answer context (up to 10 chunks of ~1000 chars).
MAX_VERIFICATION_CONTEXT_CHARS = 12000
CLAIMS_PER_VERIFICATION_CALL = 25

REGENERATION_SYSTEM_PROMPT = """You are a precise, factual AI assistant.
CRITICAL INSTRUCTIONS:
1. Answer ONLY based on the provided context
2. Do NOT add any information not explicitly stated in the context
3. If information is not in the context, say "The provided documents do not contain information about this"
4. Do not speculate, infer, or assume
5. Be direct and accurate"""

REGENERATION_PROMPT = """Answer this question based STRICTLY on the context provided.

Context:
{context}

Question: {query}

Previous answer had these hallucinated/unsupported claims - DO NOT include them:
{hallucinated_claims}

Answer only what is explicitly supported by the context above:"""


async def extract_claims(answer: str) -> list[str]:
    """Extract all factual claims from the generated answer."""
    if not answer or len(answer.strip()) < 20:
        return []

    try:
        result = await call_groq_json(
            CLAIM_EXTRACTION_PROMPT.format(answer=answer[:6000]),
            system_prompt="You are a fact extraction expert. Extract atomic factual claims from text.",
            max_tokens=1200,
            temperature=0.0,
            model=fast_model(),
        )
        claims = result.get("claims", [])
        return [c.strip() for c in claims if isinstance(c, str) and c.strip()]
    except Exception as e:
        print(f"[Hallucination] Claim extraction failed: {e}")
        return []


async def verify_claims(
    claims: list[str],
    context: str,
    current_date: str | None = None,
) -> list[ClaimResult]:
    """
    Verify claims against the context, many claims per LLM call.

    One call per claim used to fire dozens of concurrent requests, hit the
    provider's rate limits, and count every failed request as a
    hallucination. Claims that could not be verified because of an error
    are now left out of the results (and the score) instead.
    """
    if not claims:
        return []

    context = context[:MAX_VERIFICATION_CONTEXT_CHARS]
    date_rules = ""
    if current_date:
        date_rules = (
            f"\nThe current date is {current_date}. A claim that presents information as "
            "today's/current/latest is only SUPPORTED if the context shows it is from that date; "
            "if the context shows it is from an earlier date, mark it CONTRADICTED.\n"
        )
    batches = [
        claims[i:i + CLAIMS_PER_VERIFICATION_CALL]
        for i in range(0, len(claims), CLAIMS_PER_VERIFICATION_CALL)
    ]
    batch_results = await asyncio.gather(
        *[_verify_claim_batch(batch, context, date_rules) for batch in batches],
        return_exceptions=True,
    )

    claim_results: list[ClaimResult] = []
    for batch, result in zip(batches, batch_results):
        if isinstance(result, Exception):
            print(f"[Hallucination] Verification batch failed, {len(batch)} claims left unverified: {result}")
            continue
        claim_results.extend(result)
    return claim_results


async def _verify_claim_batch(claims: list[str], context: str, date_rules: str = "") -> list[ClaimResult]:
    numbered = "\n".join(f"{i + 1}. {claim}" for i, claim in enumerate(claims))
    last_error: Exception | None = None

    for _ in range(2):
        try:
            result = await call_groq_json(
                CLAIM_VERIFICATION_PROMPT.format(context=context, claims=numbered, date_rules=date_rules),
                system_prompt="You are a fact verification expert. Check if claims are supported by context.",
                max_tokens=150 + 60 * len(claims),
                temperature=0.0,
            )
            entries = result.get("results", [])
            if not isinstance(entries, list):
                raise ValueError("Verification response has no results list")

            by_id: dict[int, dict] = {}
            for position, entry in enumerate(entries):
                if not isinstance(entry, dict):
                    continue
                try:
                    entry_id = int(entry.get("id", position + 1))
                except (TypeError, ValueError):
                    entry_id = position + 1
                by_id.setdefault(entry_id, entry)

            results: list[ClaimResult] = []
            for i, claim in enumerate(claims, start=1):
                entry = by_id.get(i)
                if entry is None:
                    continue  # model skipped it: unverified, not a hallucination
                status_str = str(entry.get("status", "NOT_SUPPORTED")).upper()
                try:
                    status = ClaimVerification(status_str)
                except ValueError:
                    status = ClaimVerification.NOT_SUPPORTED
                try:
                    confidence = float(entry.get("confidence", 0.5))
                except (TypeError, ValueError):
                    confidence = 0.5
                supporting = entry.get("supporting_text")
                results.append(ClaimResult(
                    claim=claim,
                    status=status,
                    supporting_chunk=supporting if isinstance(supporting, str) else None,
                    confidence=max(0.0, min(1.0, confidence)),
                ))
            return results
        except Exception as e:
            last_error = e

    raise last_error or RuntimeError("Claim verification failed")


def calculate_hallucination_score(claim_results: list[ClaimResult]) -> float:
    """
    hallucination_score = (unsupported + contradicted) / total_claims
    Score 0 = no hallucinations, 1 = fully hallucinated.
    """
    if not claim_results:
        return 0.0

    unsupported = sum(
        1 for c in claim_results
        if c.status in (ClaimVerification.NOT_SUPPORTED, ClaimVerification.CONTRADICTED)
    )
    return round(unsupported / len(claim_results), 4)


async def regenerate_answer(
    query: str,
    context: str,
    claim_results: list[ClaimResult],
) -> str:
    """
    Re-generate the answer with stricter grounding instructions,
    explicitly avoiding previously hallucinated claims.
    """
    hallucinated = [
        c.claim for c in claim_results
        if c.status in (ClaimVerification.NOT_SUPPORTED, ClaimVerification.CONTRADICTED)
    ]

    hallucinated_list = "\n".join(f"- {c}" for c in hallucinated) if hallucinated else "None identified"

    new_answer = await call_groq(
        REGENERATION_PROMPT.format(
            context=context,
            query=query,
            hallucinated_claims=hallucinated_list,
        ),
        system_prompt=REGENERATION_SYSTEM_PROMPT,
        max_tokens=1500,
        temperature=0.0,
    )
    return new_answer.strip()