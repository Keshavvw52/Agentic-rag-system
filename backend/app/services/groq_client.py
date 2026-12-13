import json
import asyncio
from typing import Any, AsyncIterator, Optional
from groq import AsyncGroq, NotFoundError, BadRequestError
from app.config.settings import settings

_groq_client: AsyncGroq | None = None

# Models discovered to be unavailable (retired / no access) during this process.
_unavailable_models: set[str] = set()


def get_groq_client() -> AsyncGroq:
    global _groq_client
    if _groq_client is None:
        if not settings.GROQ_API_KEY:
            raise RuntimeError("GROQ_API_KEY is not configured")
        _groq_client = AsyncGroq(api_key=settings.GROQ_API_KEY)
    return _groq_client


def fast_model() -> str:
    """Smaller model for judging/classification calls.

    Groq rate limits are per model, so routing the many small evaluation
    calls here keeps the main model's quota for writing answers.
    """
    return settings.GROQ_FAST_MODEL or settings.GROQ_MODEL


def _candidate_models(model: Optional[str]) -> list[str]:
    """Requested model first, then configured fallbacks, skipping known-dead ones."""
    ordered: list[str] = []
    for m in [model or settings.GROQ_MODEL, settings.GROQ_MODEL, *settings.GROQ_FALLBACK_MODELS]:
        if m and m not in ordered and m not in _unavailable_models:
            ordered.append(m)
    return ordered or [model or settings.GROQ_MODEL]


def _is_model_unavailable(exc: Exception) -> bool:
    if isinstance(exc, NotFoundError):
        return True
    if isinstance(exc, BadRequestError):
        text = str(exc).lower()
        return "decommissioned" in text or "model_not_found" in text or "does not exist" in text
    return False


def _completion_kwargs(model: str, max_tokens: int) -> dict[str, Any]:
    """Model-specific request options."""
    kwargs: dict[str, Any] = {"max_tokens": max_tokens}
    if model.startswith("openai/gpt-oss"):
        # Reasoning tokens count toward max_tokens; keep reasoning light and
        # leave headroom so the visible answer is never truncated to empty.
        kwargs["reasoning_effort"] = "low"
        kwargs["max_tokens"] = max_tokens + 512
    elif model.startswith("qwen/"):
        kwargs["reasoning_effort"] = "none"
    return kwargs


async def call_groq(
    prompt: str,
    system_prompt: str = "You are a helpful AI assistant.",
    max_tokens: int = 1000,
    temperature: float = 0.1,
    model: Optional[str] = None,
    retries: int = 3,
) -> str:
    """Basic LLM call returning text."""
    client = get_groq_client()
    last_exc: Exception | None = None

    for candidate in _candidate_models(model):
        for attempt in range(retries):
            try:
                response = await client.chat.completions.create(
                    model=candidate,
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": prompt},
                    ],
                    temperature=temperature,
                    **_completion_kwargs(candidate, max_tokens),
                )
                return response.choices[0].message.content or ""
            except Exception as e:
                last_exc = e
                if _is_model_unavailable(e):
                    print(f"[Groq] Model '{candidate}' unavailable, trying next fallback model")
                    _unavailable_models.add(candidate)
                    break
                if attempt == retries - 1:
                    raise
                await asyncio.sleep(2 ** attempt)

    if last_exc:
        raise last_exc
    return ""


async def call_groq_stream(
    prompt: str,
    system_prompt: str = "You are a helpful AI assistant.",
    max_tokens: int = 1000,
    temperature: float = 0.1,
    model: Optional[str] = None,
    retries: int = 3,
) -> AsyncIterator[str]:
    """Basic LLM call returning streamed text chunks."""
    client = get_groq_client()
    last_exc: Exception | None = None

    for candidate in _candidate_models(model):
        for attempt in range(retries):
            yielded = False
            try:
                stream = await client.chat.completions.create(
                    model=candidate,
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": prompt},
                    ],
                    temperature=temperature,
                    stream=True,
                    **_completion_kwargs(candidate, max_tokens),
                )

                async for chunk in stream:
                    if not chunk.choices:
                        continue
                    delta = getattr(chunk.choices[0], "delta", None)
                    content = getattr(delta, "content", None)
                    if content:
                        yielded = True
                        yield content
                return
            except Exception as e:
                last_exc = e
                # Never retry after partial output: the caller already received text.
                if yielded:
                    raise
                if _is_model_unavailable(e):
                    print(f"[Groq] Model '{candidate}' unavailable, trying next fallback model")
                    _unavailable_models.add(candidate)
                    break
                if attempt == retries - 1:
                    raise
                await asyncio.sleep(2 ** attempt)

    if last_exc:
        raise last_exc


async def call_groq_json(
    prompt: str,
    system_prompt: str = "You are a helpful AI assistant. Always respond with valid JSON.",
    max_tokens: int = 1000,
    temperature: float = 0.1,
    model: Optional[str] = None,
) -> dict[str, Any]:
    """LLM call that parses and returns JSON."""
    json_system = f"{system_prompt}\nIMPORTANT: Respond ONLY with valid JSON. No markdown, no explanation, no code fences."
    raw = await call_groq(prompt, json_system, max_tokens, temperature, model)

    # Clean any markdown fencing
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
    raw = raw.strip()

    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # Try to extract JSON object from the response
        import re
        match = re.search(r'\{.*\}', raw, re.DOTALL)
        if match:
            return json.loads(match.group())
        raise ValueError(f"Could not parse JSON from LLM response: {raw[:200]}")


async def call_groq_with_context(
    query: str,
    context: str,
    system_prompt: str,
    max_tokens: int = 1500,
    temperature: float = 0.1,
) -> str:
    """Generate an answer given a query and retrieved context."""
    prompt = f"""CONTEXT:
{context}

QUESTION: {query}

Answer based on the context above."""

    return await call_groq(prompt, system_prompt, max_tokens, temperature)


async def call_groq_with_context_stream(
    query: str,
    context: str,
    system_prompt: str,
    max_tokens: int = 1500,
    temperature: float = 0.1,
) -> AsyncIterator[str]:
    """Generate an answer from retrieved context and stream text chunks."""
    prompt = f"""CONTEXT:
{context}

QUESTION: {query}

Answer based on the context above."""

    async for chunk in call_groq_stream(prompt, system_prompt, max_tokens, temperature):
        yield chunk
