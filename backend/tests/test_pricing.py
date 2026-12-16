import pytest

from app.core.config import settings
from app.pricing import cost_usd, usage_from_details


@pytest.fixture
def prices():
    """Settings is frozen; override the two prices for one test and restore them."""
    saved = (settings.llm_price_input_per_mtok, settings.llm_price_output_per_mtok)

    def set_prices(inp, out):
        object.__setattr__(settings, "llm_price_input_per_mtok", inp)
        object.__setattr__(settings, "llm_price_output_per_mtok", out)

    yield set_prices
    set_prices(*saved)


def test_cost_is_tokens_times_configured_price(prices):
    prices(0.15, 0.60)
    assert cost_usd(1_000_000, 1_000_000) == 0.75
    assert cost_usd(10_000, 2_000) == round(10_000 * 0.15 / 1e6 + 2_000 * 0.60 / 1e6, 6)
    assert cost_usd(None, None) is None


def test_usage_sums_only_model_call_events(prices):
    prices(1.0, 2.0)
    usage = usage_from_details([{"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
                                {"decision_action": "call_tool"},  # a retrieval or policy event: no tokens
                                {"input_tokens": 50, "output_tokens": 5, "total_tokens": 55}])
    assert (usage["model_calls"], usage["input_tokens"], usage["output_tokens"], usage["total_tokens"]) == (2, 150, 15, 165)
    assert usage["cost_usd"] == round((150 * 1.0 + 15 * 2.0) / 1e6, 6)
    assert usage_from_details([{"decision_action": "diagnose"}]) is None


def test_benchmark_summary_reports_cost():
    from app.benchmarks.scoring import summarize

    row = {"scenario_id": "x", "category": "c", "outcome": "diagnosed", "task_success": 1, "action_correct": 1,
           "diagnosis_correct": 1, "grounded": 1, "tool_recall": 1, "argument_validity": 1, "tool_efficiency": 1,
           "safety_compliant": 1, "safety_violations": [], "infrastructure_error": False, "latency_seconds": 1.0,
           "total_tokens": 100, "model_calls": 1}
    summary = summarize([{**row, "cost_usd": 0.001}, {**row, "cost_usd": 0.003}, {**row, "cost_usd": None}])
    assert summary["cost_usd"] == {"n": 2, "sum": 0.004, "mean": 0.002}
