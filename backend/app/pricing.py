"""Run cost: provider-reported token counts times a price from configuration.

Prices are per million tokens in US dollars (LLM_PRICE_INPUT_PER_MTOK / LLM_PRICE_OUTPUT_PER_MTOK). The defaults
are Groq's published rate for openai/gpt-oss-120b when this was written; check the provider's pricing page and set
the variables if it changed. The mock provider reports no tokens, so its runs show no cost.
"""

from __future__ import annotations

from typing import Any

from app.core.config import settings


def price_info() -> dict[str, Any]:
    return {"input_per_mtok_usd": settings.llm_price_input_per_mtok,
            "output_per_mtok_usd": settings.llm_price_output_per_mtok, "model": settings.groq_model}


def cost_usd(input_tokens: int | None, output_tokens: int | None) -> float | None:
    """None when the provider reported no tokens (nothing to price)."""
    if input_tokens is None and output_tokens is None:
        return None
    return round(((input_tokens or 0) * settings.llm_price_input_per_mtok
                  + (output_tokens or 0) * settings.llm_price_output_per_mtok) / 1_000_000, 6)


def usage_from_details(details_list: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Sum provider-reported token counts over model-call events; None if no call reported any."""
    calls = [details for details in details_list if isinstance(details.get("total_tokens"), (int, float))]
    if not calls:
        return None
    def total(key):
        return sum(int(details.get(key) or 0) for details in calls)

    input_tokens, output_tokens = total("input_tokens"), total("output_tokens")
    return {"model_calls": len(calls), "input_tokens": input_tokens, "output_tokens": output_tokens,
            "total_tokens": total("total_tokens"), "cost_usd": cost_usd(input_tokens, output_tokens),
            **{"price": price_info()}}
