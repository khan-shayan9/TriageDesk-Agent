"""Gemini adapter. Builds only allowed models from settings, makes one bounded call and
reports token usage and an estimated cost. The agent never talks to the SDK directly,
and tests replace the model with a scripted one, so they cost nothing."""
import asyncio
import logging
from dataclasses import dataclass
from functools import lru_cache
from langchain_google_genai import ChatGoogleGenerativeAI
from app.config import settings
log = logging.getLogger('llm')

# Paid-tier list prices in USD per 1M tokens (input, output incl. thinking), from
# https://ai.google.dev/gemini-api/docs/pricing, checked 2026-09-21. The free tier is
# $0; these numbers estimate what the same usage would cost on the paid tier.
PRICES_PER_MTOK: dict[str, tuple[float, float]] = {
    'gemini-3.1-flash-lite': (0.25, 1.50),
    'gemini-3.5-flash-lite': (0.30, 2.50),
    'gemini-3.5-flash': (1.50, 9.00),
    'gemini-3.6-flash': (0.75, 3.75),  # 3.6-3.8 Flash: introductory price through 2026-12-31
    'gemini-3.7-flash': (0.75, 3.75),
    'gemini-3.8-flash': (0.75, 3.75),
}
RETRYABLE_MARKERS = ('429', 'RESOURCE_EXHAUSTED', '500', '503', 'UNAVAILABLE', 'INTERNAL', 'DEADLINE')


class ModelUnavailable(Exception):
    """The model produced no reply: not configured, timed out, quota, network or provider error."""
    def __init__(self, message: str, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


@dataclass
class ModelReply:
    text: str
    input_tokens: int | None
    output_tokens: int | None   # includes thinking tokens (billed as output)
    truncated: bool = False     # the reply hit MAX_OUTPUT_TOKENS and was cut off


@lru_cache(maxsize=8)
def get_model(name: str) -> ChatGoogleGenerativeAI:
    """One cached client per allowed model name."""
    if name not in settings.model_choices:
        raise ModelUnavailable(f'model {name!r} is not configured')
    thinking = {'thinking_config': {'thinking_level': settings.thinking_level}} if settings.thinking_level else {}
    return ChatGoogleGenerativeAI(
        model=name,
        api_key=settings.gemini_api_key.get_secret_value(),
        temperature=None,                        # Gemini 3 models use fixed sampling defaults
        max_output_tokens=settings.max_output_tokens,
        response_mime_type='application/json',   # JSON mode; the agent still validates everything
        max_retries=0,                           # every retry must be counted by the agent loop
        timeout=settings.model_timeout_seconds,
        **thinking)


def _describe_error(exc: Exception) -> str:
    text = f'{type(exc).__name__}: {exc}'.replace('\n', ' ')
    key = settings.gemini_api_key.get_secret_value()
    return (text.replace(key, '***') if key else text)[:240]


async def call_model(model, messages: list, timeout: float) -> ModelReply:
    """Make exactly one model call. Any failure becomes ModelUnavailable; nothing is retried here."""
    try:
        reply = await asyncio.wait_for(model.ainvoke(messages), timeout=timeout)
    except TimeoutError as exc:
        raise ModelUnavailable(f'the model did not answer within {timeout:.0f}s', retryable=True) from exc
    except Exception as exc:
        message = _describe_error(exc)
        raise ModelUnavailable(message, retryable=any(marker in message for marker in RETRYABLE_MARKERS)) from exc
    usage = getattr(reply, 'usage_metadata', None) or {}
    finish = (getattr(reply, 'response_metadata', None) or {}).get('finish_reason')
    return ModelReply(text=reply.text, input_tokens=usage.get('input_tokens'), output_tokens=usage.get('output_tokens'),
                      truncated=finish == 'MAX_TOKENS')


def estimate_cost(model_name: str, input_tokens: int | None, output_tokens: int | None) -> float | None:
    """Estimated USD at paid-tier prices; None when the price or the token counts are unknown."""
    price = PRICES_PER_MTOK.get(model_name)
    if price is None or input_tokens is None or output_tokens is None:
        return None
    return round((input_tokens * price[0] + output_tokens * price[1]) / 1_000_000, 6)
