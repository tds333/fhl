"""Standard terminal model-picker prices distinguish zero from missing rates."""

import json

from fhl import ui


def test_picker_standard_prices_keep_zero_separate_from_missing(isolated_home):
    isolated_home.mkdir(parents=True, exist_ok=True)
    rates = {"input": 2e-6, "cached_input": 0, "output": 1e-5}
    (isolated_home / "models.json").write_text(
        json.dumps({"schema": 2, "catalog": {"services": {"svc": {"atlas": {"pricing": rates}}}}})
    )
    prices = ui.standard_prices(["atlas", "unknown"])
    assert prices == {"atlas": ["$2", "$0", "—", "$10"]}
    assert "read $0" in ui.price_hint(prices["atlas"])
    assert "write —" in ui.price_hint(prices["atlas"])


def test_standard_prices_use_the_connection_service_for_prefixed_ids(isolated_home):
    isolated_home.mkdir(parents=True, exist_ok=True)
    catalog = {
        "services": {
            "openrouter.ai": {
                "openai/gpt-5": {"pricing": {"input": 1e-6, "cached_input": 0, "cache_write": 1e-6, "output": 2e-6}}
            },
            "api.openai.com": {
                "gpt-5": {"pricing": {"input": 2e-6, "cached_input": 0, "cache_write": 2e-6, "output": 4e-6}}
            },
        }
    }
    (isolated_home / "models.json").write_text(json.dumps({"schema": 2, "catalog": catalog}))
    prices = ui.standard_prices(["gpt-5", "openai/gpt-5"], api_base="https://openrouter.ai/api/v1")
    assert "openai/gpt-5" in prices and prices["openai/gpt-5"][0] == "$1"
    assert "gpt-5" not in prices
