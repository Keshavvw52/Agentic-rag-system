"""
Date-aware web search for the fallback chain.

Questions about "today", "latest", live scores, results, prices, news or the
weather used to be sent to the search engine verbatim, with no time filter,
and the LLM was never told the current date. Old cached pages (or a
different match entirely) were then presented as today's answer.

This module:
1. Works out the user's current date/time (their timezone).
2. Plans the search with a small LLM call: is the question time-sensitive,
   what precise query (with explicit dates) to send, how recent results
   must be, and whether it is a current-weather question.
3. Uses live data where possible (Open-Meteo for current weather) and
   time-filtered news search otherwise (Tavily / DuckDuckGo).
4. Returns results with their publish dates so the answer can say how
   fresh the information is.
"""

import asyncio
import re
from datetime import datetime
from typing import Any, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from app.config.settings import settings

# ─── Current date ────────────────────────────────────────────────────────────


def user_now(timezone_name: Optional[str] = None) -> datetime:
    """Current time in the user's timezone (falls back to DEFAULT_TIMEZONE)."""
    for name in (timezone_name, settings.DEFAULT_TIMEZONE, "UTC"):
        if not name:
            continue
        try:
            return datetime.now(ZoneInfo(name))
        except (ZoneInfoNotFoundError, ValueError):
            continue
    return datetime.now().astimezone()


def describe_now(now: datetime) -> str:
    """e.g. 'Monday, 14 December 2026, 01:33 (Asia/Kolkata, UTC+05:30)'."""
    offset = now.strftime("%z")
    offset = f"UTC{offset[:3]}:{offset[3:]}" if offset else "UTC"
    tz_name = getattr(now.tzinfo, "key", None) or now.tzname() or ""
    return f"{now.strftime('%A')}, {now.day} {now.strftime('%B %Y, %H:%M')} ({tz_name}, {offset})"


def date_instructions(now: datetime) -> str:
    """System-prompt block that tells the model what 'today' means."""
    return (
        f"Current date and time for the user: {describe_now(now)}.\n"
        "Interpret relative dates (today, yesterday, tomorrow, this week, latest, current) "
        "relative to this date."
    )


# ─── Search planning ─────────────────────────────────────────────────────────

_TIME_SENSITIVE_PATTERN = re.compile(
    r"\b(today|todays|today's|tonight|yesterday|tomorrow|now|right now|current(ly)?|latest|"
    r"live|recent(ly)?|this (week|month|year|morning|evening)|score|scores|result|results|"
    r"won|winner|news|headline|price|prices|rate|rates|stock|weather|temperature|forecast|"
    r"rain|humidity|election|match|fixture|schedule)\b",
    re.IGNORECASE,
)

PLANNER_SYSTEM = """You plan web searches for a question-answering assistant.
You know the current date (given below) and must make searches precise and recent.
Respond with valid JSON only."""

PLANNER_PROMPT = """{date_block}

User question: "{query}"

Return JSON:
{{
  "search_query": "<concise search-engine query; replace relative dates like today/yesterday with the explicit date, e.g. 'India vs Sri Lanka cricket match result 14 December 2026'>",
  "time_sensitive": <true if the answer depends on recent/current events or data (news, scores, match results, prices, weather, schedules, 'latest'), else false>,
  "recency_days": <how many days back results may be, e.g. 1 for today's news/scores, 3 for 'latest match', 7 for 'this week'; null if not time-sensitive>,
  "weather": <null, or if the question asks about CURRENT/TODAY's weather or temperature: {{"city": "<city>", "region": "<state/province or empty>", "country_code": "<ISO-3166 alpha-2 or empty>"}}>
}}"""


def _heuristic_plan(query: str) -> dict[str, Any]:
    time_sensitive = bool(_TIME_SENSITIVE_PATTERN.search(query))
    return {
        "search_query": query,
        "time_sensitive": time_sensitive,
        "recency_days": 3 if time_sensitive else None,
        "weather": None,
    }


async def plan_web_search(query: str, now: datetime) -> dict[str, Any]:
    """LLM-planned search (fast model), with a keyword heuristic as fallback."""
    from app.services.groq_client import call_groq_json, fast_model

    plan = _heuristic_plan(query)
    try:
        result = await call_groq_json(
            PLANNER_PROMPT.format(date_block=date_instructions(now), query=query),
            system_prompt=PLANNER_SYSTEM,
            max_tokens=250,
            temperature=0.0,
            model=fast_model(),
        )
        search_query = str(result.get("search_query") or "").strip()
        if search_query:
            plan["search_query"] = search_query[:300]
        if isinstance(result.get("time_sensitive"), bool):
            plan["time_sensitive"] = result["time_sensitive"] or plan["time_sensitive"]
        recency = result.get("recency_days")
        if isinstance(recency, (int, float)) and recency > 0:
            plan["recency_days"] = int(min(recency, 365))
        elif plan["time_sensitive"] and not plan["recency_days"]:
            plan["recency_days"] = 3
        weather = result.get("weather")
        if isinstance(weather, dict) and str(weather.get("city") or "").strip():
            plan["weather"] = {
                "city": str(weather.get("city")).strip(),
                "region": str(weather.get("region") or "").strip(),
                "country_code": str(weather.get("country_code") or "").strip().upper(),
            }
    except Exception as e:
        print(f"[WebSearch] Planner failed, using heuristic plan: {e}")
    return plan


# ─── Live weather (Open-Meteo, no API key) ───────────────────────────────────

_WEATHER_CODES = {
    0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Fog", 48: "Depositing rime fog", 51: "Light drizzle", 53: "Drizzle",
    55: "Dense drizzle", 61: "Slight rain", 63: "Rain", 65: "Heavy rain",
    71: "Slight snow", 73: "Snow", 75: "Heavy snow", 80: "Rain showers",
    81: "Rain showers", 82: "Violent rain showers", 95: "Thunderstorm",
    96: "Thunderstorm with hail", 99: "Thunderstorm with heavy hail",
}

# Common alternate names the geocoder may not resolve to the intended city.
_CITY_ALIASES = {"gurgaon": "Gurugram", "bombay": "Mumbai", "calcutta": "Kolkata",
                 "madras": "Chennai", "bangalore": "Bengaluru"}


async def _geocode(client: httpx.AsyncClient, city: str, region: str, country_code: str) -> Optional[dict]:
    candidates: list[dict] = []
    names = [city]
    alias = _CITY_ALIASES.get(city.lower())
    if alias:
        names.insert(0, alias)
    for name in names:
        resp = await client.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": name, "count": 10, "format": "json"},
        )
        resp.raise_for_status()
        candidates.extend(resp.json().get("results") or [])
    if not candidates:
        return None
    if country_code:
        in_country = [c for c in candidates if c.get("country_code", "").upper() == country_code]
        candidates = in_country or candidates
    region_l = region.lower()

    def rank(c: dict) -> tuple:
        region_match = bool(region_l) and region_l in " ".join(
            str(c.get(k, "")) for k in ("admin1", "admin2")
        ).lower()
        return (region_match, c.get("population") or 0)

    return max(candidates, key=rank)


async def fetch_current_weather(weather: dict, now: datetime) -> list[dict]:
    """Live current weather as a single search-result-like dict ([] on failure)."""
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            place = await _geocode(client, weather["city"], weather.get("region", ""), weather.get("country_code", ""))
            if not place:
                return []
            resp = await client.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": place["latitude"],
                    "longitude": place["longitude"],
                    "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m",
                    "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                    "timezone": "auto",
                    "forecast_days": 1,
                },
            )
            resp.raise_for_status()
            data = resp.json()
        cur, daily = data.get("current", {}), data.get("daily", {})
        name = ", ".join(str(p) for p in (place.get("name"), place.get("admin1"), place.get("country")) if p)
        condition = _WEATHER_CODES.get(cur.get("weather_code"), "Unknown conditions")

        def first(key: str):
            values = daily.get(key) or [None]
            return values[0]

        content = (
            f"Live weather for {name} (observed {cur.get('time')} local time):\n"
            f"- Temperature: {cur.get('temperature_2m')} °C (feels like {cur.get('apparent_temperature')} °C)\n"
            f"- Conditions: {condition}\n"
            f"- Humidity: {cur.get('relative_humidity_2m')}%\n"
            f"- Wind: {cur.get('wind_speed_10m')} km/h\n"
            f"- Today's forecast ({first('time')}): min {first('temperature_2m_min')} °C, "
            f"max {first('temperature_2m_max')} °C, "
            f"chance of rain {first('precipitation_probability_max')}%"
        )
        return [{
            "title": f"Current weather in {name}",
            "url": "https://open-meteo.com/",
            "content": content,
            "published_date": cur.get("time"),
            "score": 1.0,
        }]
    except Exception as e:
        print(f"[WebSearch] Live weather lookup failed: {e}")
        return []


# ─── Web search providers ────────────────────────────────────────────────────

async def _tavily_search(query: str, recency_days: Optional[int]) -> list[dict]:
    try:
        from tavily import AsyncTavilyClient

        client = AsyncTavilyClient(api_key=settings.TAVILY_API_KEY)
        if recency_days:
            # News mode returns dated articles from the requested window.
            response = await client.search(query, max_results=6, topic="news", days=max(1, recency_days))
            results = response.get("results", [])
            if len(results) < 2:
                time_range = "day" if recency_days <= 1 else "week" if recency_days <= 7 else "month"
                response = await client.search(query, max_results=6, time_range=time_range)
                results += response.get("results", [])
            return results
        response = await client.search(query, max_results=5)
        return response.get("results", [])
    except Exception as e:
        print(f"[WebSearch] Tavily search failed: {e}")
        return []


async def _duckduckgo_search(query: str, recency_days: Optional[int]) -> list[dict]:
    try:
        from duckduckgo_search import DDGS

        timelimit = None
        if recency_days:
            timelimit = "d" if recency_days <= 1 else "w" if recency_days <= 7 else "m"

        def _search():
            with DDGS() as ddgs:
                if timelimit:
                    news = list(ddgs.news(query, timelimit=timelimit, max_results=6))
                    if news:
                        return [
                            {"content": r.get("body", ""), "url": r.get("url", ""),
                             "title": r.get("title", ""), "published_date": r.get("date")}
                            for r in news
                        ]
                return [
                    {"content": r.get("body", ""), "url": r.get("href", ""), "title": r.get("title", "")}
                    for r in ddgs.text(query, timelimit=timelimit, max_results=5)
                ]

        return await asyncio.to_thread(_search)
    except Exception as e:
        print(f"[WebSearch] DuckDuckGo search failed: {e}")
        return []


async def search_web(query: str, now: datetime) -> tuple[list[dict], str, dict]:
    """
    Plan and run a date-aware web search.
    Returns (results, provider_name, plan).
    """
    plan = await plan_web_search(query, now)
    results: list[dict] = []
    provider = "none"

    if plan.get("weather"):
        results = await fetch_current_weather(plan["weather"], now)
        if results:
            provider = "open-meteo (live weather)"

    search_query = plan["search_query"]
    recency = plan.get("recency_days") if plan.get("time_sensitive") else None

    if not results and settings.USE_TAVILY and settings.TAVILY_API_KEY:
        results = await _tavily_search(search_query, recency)
        if results:
            provider = "tavily"
    if not results:
        results = await _duckduckgo_search(search_query, recency)
        if results:
            provider = "duckduckgo"

    # Drop duplicates by URL, keep order.
    seen: set[str] = set()
    unique: list[dict] = []
    for r in results:
        key = r.get("url") or r.get("content", "")[:100]
        if key not in seen:
            seen.add(key)
            unique.append(r)

    print(f"[WebSearch] '{search_query}' time_sensitive={plan.get('time_sensitive')} "
          f"recency={recency} provider={provider} results={len(unique)}")
    return unique[:6], provider, plan


def format_results(results: list[dict]) -> str:
    blocks = []
    for i, r in enumerate(results, start=1):
        published = r.get("published_date") or "unknown"
        blocks.append(
            f"[Result {i}] {r.get('title', '')}\n"
            f"Source: {r.get('url', 'web')}\n"
            f"Published: {published}\n"
            f"{(r.get('content') or r.get('snippet') or '')[:1500]}"
        )
    return "\n\n".join(blocks)


def results_as_chunks(results: list[dict]) -> list[dict]:
    """Web results in the chunk format used for verification/confidence."""
    chunks = []
    for r in results:
        published = r.get("published_date") or "unknown"
        chunks.append({
            "text": (
                f"Title: {r.get('title', '')}\n"
                f"Published: {published}\n"
                f"{(r.get('content') or r.get('snippet') or '')[:1500]}"
            ),
            "score": float(r.get("score") or 0.5),
            "metadata": {"source": r.get("url", ""), "filename": r.get("url", "web")},
        })
    return chunks
