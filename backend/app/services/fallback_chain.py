"""
Fallback chain: when document retrieval fails, gracefully escalate through:
Level 1: Retry with alternative strategy (handled in graph)
Level 2: Web search (Tavily or DuckDuckGo)
Level 3: LLM general knowledge
Level 4: Abstain with explanation
"""

from datetime import datetime

from app.schemas.schemas import AnswerSource
from app.services.groq_client import call_groq
from app.services.web_search import (
    date_instructions,
    format_results,
    search_web,
    user_now,
)

WEB_SEARCH_SYSTEM = """You are a careful assistant answering from web search results.
Rules:
1. Use ONLY the search results provided. Make clear the information comes from web search, not the user's documents.
2. Check every result is about EXACTLY what was asked (same teams/people/place/event). Ignore results about a different match, event, or entity, even if similar.
3. For time-sensitive questions (today, latest, current, live, scores, results, weather, prices, news), check each result's publish/observation date against the current date. Never present older information as today's or current.
4. If no result covers what was asked for the requested date, say so plainly (e.g. "I couldn't find a result for a match played today, 14 December 2026"), then share the most recent relevant information you did find, clearly labelled with its date.
5. For time-sensitive questions, always state the date (and time, if available) of the information you report. Always name the source.
6. If sources disagree, say so briefly and prefer the most recent, most authoritative source.
7. Every factual sentence must be directly stated in a result. Do not add background, history,
   plans or details from your own knowledge, and do not infer facts a result does not state
   (e.g. don't work out who won from a score, or which team a score belongs to).
8. Copy numbers, scores and names exactly, and keep each one with the team/person/event the
   result attributes it to. Keep the answer short: report what the results say and stop."""

LLM_KNOWLEDGE_SYSTEM = """You are a helpful assistant answering from general knowledge.
IMPORTANT: This answer comes from your general training knowledge, NOT from the user's documents
or from live data. Your knowledge has a cutoff date and you cannot know recent events, live scores,
today's weather, or current prices: for such questions say you don't have up-to-date information
instead of guessing. Be accurate and acknowledge uncertainty."""


def build_web_answer_prompts(
    query: str,
    web_results: list[dict],
    provider: str,
    now: datetime,
) -> tuple[str, str]:
    """(prompt, system_prompt) for answering from web results."""
    prompt = (
        f"Question: {query}\n\n"
        f"Web search results:\n\n{format_results(web_results)}\n\n"
        "Answer the question following the rules."
    )
    system_prompt = (
        f"{WEB_SEARCH_SYSTEM}\n\n{date_instructions(now)}\n"
        f"The search provider used was: {provider}."
    )
    return prompt, system_prompt


def build_llm_knowledge_prompts(query: str, now: datetime) -> tuple[str, str]:
    prompt = (
        f"Question: {query}\n\n"
        "Answer from your general knowledge. Start your response with: "
        "'Live web search was unavailable, so this answer is based on general knowledge "
        "(not from your documents):'"
    )
    return prompt, f"{LLM_KNOWLEDGE_SYSTEM}\n\n{date_instructions(now)}"


async def search_web_results(query: str, now: datetime | None = None) -> tuple[list[dict], str]:
    """Date-aware web search. Returns (results, provider_name)."""
    results, provider, _ = await search_web(query, now or user_now())
    return results, provider


async def fallback_web_search(query: str, now: datetime | None = None) -> tuple[str, AnswerSource, list[dict]]:
    """
    Level 2 fallback: search the web for an answer.
    Returns (answer, source, web_results)
    """
    now = now or user_now()
    web_results, provider = await search_web_results(query, now)

    if not web_results:
        return "", AnswerSource.WEB_SEARCH, []

    prompt, system_prompt = build_web_answer_prompts(query, web_results, provider, now)
    answer = await call_groq(prompt, system_prompt=system_prompt, max_tokens=1000, temperature=0.1)
    return answer, AnswerSource.WEB_SEARCH, web_results


async def fallback_llm_knowledge(query: str, now: datetime | None = None) -> tuple[str, AnswerSource]:
    """
    Level 3 fallback: use LLM's general knowledge.
    """
    prompt, system_prompt = build_llm_knowledge_prompts(query, now or user_now())
    answer = await call_groq(prompt, system_prompt=system_prompt, max_tokens=1000, temperature=0.2)
    return answer, AnswerSource.GENERAL_KNOWLEDGE


def fallback_abstain(query: str, retrieval_attempts: list[str]) -> tuple[str, AnswerSource]:
    """
    Level 4 fallback: honest 'I don't know' response.
    """
    attempts_text = "\n".join(f"- {a}" for a in retrieval_attempts)
    answer = (
        f"I cannot reliably answer this question based on the available documents.\n\n"
        f"**What I searched for:**\n{attempts_text}\n\n"
        f"**Why I could not answer:** The uploaded documents do not appear to contain "
        f"sufficient information to answer: '{query}'\n\n"
        f"**Suggestions:** Try uploading documents that are more relevant to this topic, "
        f"or rephrase your question if you believe the information should be in the uploaded documents."
    )
    return answer, AnswerSource.ABSTAINED
