"""Prices and context windows of models newer than this release arrive without `fhl models --sync`."""

import json
import time

import pytest

from fhl import config as fhl_config
from fhl import stats
from fhl.runtime import agent, auth, providers


def listing(slug, canonical, cost_in, cost_out, **more):
    return {
        slug: {
            "id": slug,
            "name": slug,
            "canonical_model_id": canonical,
            "limit": {"context": 400_000},
            "cost": {"input": cost_in, "output": cost_out, **more},
        }
    }


CATALOG = {
    "maker": {
        "models": listing(
            "new-model",
            "maker/new-model",
            8,
            40,
            cache_read=0.4,
            cache_write=10,
            tiers=[
                {
                    "input": 16,
                    "output": 60,
                    "cache_read": 0.8,
                    "cache_write": 20,
                    "tier": {"type": "context", "size": 272_000},
                }
            ],
        )
    },
    "cheap-reseller": {"models": listing("new-model", "maker/new-model", 2, 10)},
    "router": {"models": listing("maker/new-model", "maker/new-model", 8.44, 42.2)},
    "host-a": {"models": listing("open-model", "lab/open-model", 1, 2)},
    "host-b": {"models": listing("open-model", "lab/open-model", 1, 2)},
    "host-c": {"models": listing("open-model", "lab/open-model", 3, 6)},
}


@pytest.fixture
def catalog(monkeypatch):
    class Calls(list):
        failing = False

    calls = Calls()

    def get_json(url, token=None, timeout=60):
        if not url.startswith(fhl_config.DEFAULT_CATALOG_URL):
            return {"data": [{"id": "new-model"}]}
        calls.append(url)
        if calls.failing:
            raise OSError("offline")
        return CATALOG

    monkeypatch.setattr(auth, "get_json", get_json)
    monkeypatch.setattr(fhl_config, "CATALOG_AUTO", True)
    monkeypatch.setattr(fhl_config, "_catalog_job", None)
    return calls


def run_sync():
    job = fhl_config.sync_catalog_later()
    if job:
        job.join(10)
    return job


def _cache_path():
    return auth.cache_home() / "models.json"


def test_the_makers_own_price_wins_over_resellers_and_the_common_price_where_there_is_no_maker():
    prices = fhl_config.catalog_prices(CATALOG)
    long = prices["new-model"].pop("long")
    assert prices["new-model"] == pytest.approx(
        {"input": 8e-6, "cached_input": 0.4e-6, "cache_write": 10e-6, "output": 40e-6, "long_above": 272_000}
    )
    assert long == pytest.approx({"input": 16e-6, "cached_input": 0.8e-6, "cache_write": 20e-6, "output": 60e-6})
    assert prices["maker/new-model"]["input"] == pytest.approx(8.44e-6)
    assert prices["open-model"] == pytest.approx(
        {"input": 1e-6, "cached_input": 0.0, "cache_write": 1e-6, "output": 2e-6}
    )


def test_a_start_syncs_the_catalog_and_prices_a_model_this_release_does_not_know(catalog):
    usage = (1_000_000, 0, 0, 1_000_000)
    assert "new-model" not in agent.PRICING and stats.estimate("new-model", *usage) is None
    assert run_sync() is not None and len(catalog) == 1
    assert stats.estimate("new-model", *usage) == pytest.approx(48.0)
    assert fhl_config.context_window("new-model") == 400_000
    cache = fhl_config.models_cache()
    assert cache["catalog_synced"] > 0 and "fetched" not in cache
    assert fhl_config.models_stale()


def test_a_fresh_copy_is_not_read_again_and_a_days_old_one_is(catalog):
    assert run_sync() is not None
    assert run_sync() is None and len(catalog) == 1
    cache = json.loads(_cache_path().read_text())
    _cache_path().write_text(json.dumps({**cache, "catalog_synced": time.time() - fhl_config.CATALOG_TTL_S - 60}))
    assert run_sync() is not None and len(catalog) == 2


def test_a_failed_sync_is_silent_and_waits_an_hour(catalog):
    catalog.failing = True
    assert run_sync() is not None and len(catalog) == 1
    assert "catalog_synced" not in fhl_config.models_cache() and fhl_config.models_cache()["catalog_tried"] > 0
    assert run_sync() is None and len(catalog) == 1
    cache = json.loads(_cache_path().read_text())
    _cache_path().write_text(json.dumps({**cache, "catalog_tried": time.time() - fhl_config.CATALOG_RETRY_S - 60}))
    catalog.failing = False
    assert run_sync() is not None and len(catalog) == 2 and fhl_config.models_cache()["catalog_synced"] > 0


def test_no_catalog_address_turns_it_off(catalog):
    fhl_config.save_setting("model_catalog_url", None)
    assert run_sync() is None and catalog == []


def test_a_services_model_list_keeps_what_the_catalog_gave(catalog):
    assert run_sync() is not None
    fhl_config.refresh_models("fake-token", "https://service.example/v1", providers.CHAT)
    cache = fhl_config.models_cache()
    assert cache["fetched"] > 0 and cache["catalog_synced"] > 0
    assert stats.estimate("new-model", 1_000_000, 0, 0, 1_000_000) == pytest.approx(48.0)
    assert run_sync() is None and len(catalog) == 1


def test_environment_can_turn_background_catalog_sync_off(catalog, monkeypatch):
    monkeypatch.setenv("FHL_NO_CATALOG_SYNC", "1")
    assert run_sync() is None and catalog == []
