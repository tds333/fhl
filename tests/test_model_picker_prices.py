"""Standard terminal model-picker prices distinguish zero from missing rates."""

import json

from fhl import ui


def test_picker_standard_prices_keep_zero_separate_from_missing(isolated_home):
    isolated_home.mkdir(parents=True, exist_ok=True)
    rates = {"input": 0, "output": 1e-5}
    (isolated_home / "models.json").write_text(
        json.dumps({"schema": 2, "catalog": {"services": {"svc": {"atlas": {"pricing": rates}}}}})
    )
    prices = ui.standard_prices(["atlas", "unknown"])
    assert prices == {"atlas": ["0.00$", "10.00$"]}
    assert ui.price_hint(prices["atlas"]) == "0.00$ / 10.00$"


def test_picker_price_hint_shows_only_in_and_out_separated_by_a_slash():
    assert ui.price_hint(["2.00$", "—"]) == "2.00$ / —"
    assert ui.price_hint(None) == ""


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
    assert "openai/gpt-5" in prices and prices["openai/gpt-5"][0] == "1.00$"
    assert "gpt-5" not in prices


def test_picker_prices_round_up_to_two_decimals(isolated_home):
    isolated_home.mkdir(parents=True, exist_ok=True)
    rates = {"input": 6.2e-8, "output": 2.9e-7}
    (isolated_home / "models.json").write_text(
        json.dumps({"schema": 2, "catalog": {"services": {"svc": {"atlas": {"pricing": rates}}}}})
    )
    prices = ui.standard_prices(["atlas"])
    assert ui.price_hint(prices["atlas"]) == "0.07$ / 0.29$"
