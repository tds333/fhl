"""Offline catalog generation, lookup precedence and connection metadata; no inference calls."""

import io
import json
import runpy
import sys
import urllib.request
from pathlib import Path

import pytest

from fhl import config as fhl_config
from fhl import modelmetadata
from fhl.runtime import auth, providers


def catalog_entry(context=96000, output=12000, **extra):
    return {
        "limit": {"context": context, "output": output},
        "modalities": {"input": ["text", "image"]},
        "reasoning": True,
        **extra,
    }


def test_catalog_conflicts_are_conservative_deterministic_and_exact_ids_win():
    catalog = {
        "a": {
            "models": {
                "same": catalog_entry(96000, 12000),
                "maker/same": catalog_entry(64000, 8000),
                "maker/other": catalog_entry(72000, 9000),
            }
        },
        "b": {"models": {"same": catalog_entry(48000, 16000, reasoning=False, modalities={"input": ["text"]})}},
    }
    result = modelmetadata.build(catalog)
    assert result == modelmetadata.build(dict(reversed(list(catalog.items()))))
    assert "same" not in result  # hosts disagree on every field of the bare ID
    assert result["maker/same"]["context_window"] == 64000
    assert result["other"] == result["maker/other"]
    services = modelmetadata.build_services(catalog)
    assert services["a"]["same"] == {
        "context_window": 96000,
        "max_output_tokens": 12000,
        "input_modalities": ["image", "text"],
        "reasoning": True,
    }
    assert services["b"]["same"]["context_window"] == 48000


@pytest.mark.parametrize("bad", [None, "unknown", True, 0, -1, 1.5, 100_000_001, float("nan")])
def test_invalid_limits_are_not_suggested(bad):
    assert modelmetadata.build({"p": {"models": {"m": {"limit": {"context": bad, "output": bad}}}}}) == {}
    assert modelmetadata.clean({"context_window": bad, "max_output_tokens": bad}) == {}


def test_malformed_catalog_fields_and_private_fields_do_not_escape():
    catalog = {
        "broken": None,
        "no-models": {"models": []},
        "p": {
            "models": {
                "invalid": "bad",
                "empty": {"limit": [], "modalities": [], "reasoning": "true"},
                "good": catalog_entry(api_key="not-metadata", pricing={"input": 42}),
            }
        },
    }
    assert set(modelmetadata.build(catalog)) == {"good"}
    assert set(modelmetadata.build(catalog)["good"]) == {
        "context_window",
        "max_output_tokens",
        "input_modalities",
        "reasoning",
    }


def test_generator_uses_default_locations_without_changing_import_path(tmp_path, monkeypatch):
    root = tmp_path
    script = root / "scripts/model-metadata.py"
    script.parent.mkdir()
    original = Path(__file__).resolve().parents[1] / "scripts/model-metadata.py"
    script.write_text(original.read_text())
    output = root / "src/fhl/data/model-metadata.json"
    output.parent.mkdir(parents=True)
    raw = json.dumps({"p": {"models": {"coder": catalog_entry()}}}).encode()
    monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout: io.BytesIO(raw))
    monkeypatch.setattr(sys, "argv", [str(script)])
    import_path = sys.path.copy()
    runpy.run_path(str(script), run_name="__main__")
    assert sys.path == import_path
    first = output.read_bytes()
    runpy.run_path(str(script), run_name="__main__")
    assert output.read_bytes() == first
    generated = json.loads(first)
    assert generated["source"] == fhl_config.DEFAULT_CATALOG_URL and len(generated["sha256"]) == 64
    assert generated["models"]["coder"]["max_output_tokens"] == 12000
    assert generated["services"]["p"]["coder"]["max_output_tokens"] == 12000
    monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout: io.BytesIO(b"{}"))
    with pytest.raises(SystemExit):
        runpy.run_path(str(script), run_name="__main__")
    assert output.read_bytes() == first


def test_bundle_is_shipped_as_package_data_and_contains_only_valid_metadata():
    root = Path(__file__).resolve().parents[1]
    models = modelmetadata.bundled()
    assert len(models) > 3900
    assert all(value == modelmetadata.clean(value) for value in models.values())
    services = modelmetadata.bundled_services()
    assert services and all(
        all(entry == modelmetadata.clean(entry) for entry in service.values()) for service in services.values()
    )
    assert '"src/fhl/data"' in (root / "pyproject.toml").read_text()
    assert "model-metadata.json" in (root / "THIRD_PARTY_NOTICES.md").read_text()
    assert modelmetadata.lookup("not-a-real-model-123") == {}
    assert all(len(line) <= 120 for line in (root / "src/fhl/data/model-metadata.json").read_text().splitlines())


def test_bundled_metadata_is_read_once_for_all_accessors(monkeypatch):
    entry = {"context_window": 1000, "max_output_tokens": 100, "input_modalities": ["text"]}
    payload = {
        "models": {"m": entry},
        "services": {"svc": {"m": entry}},
        "efforts": {"svc": {"m": "low high"}},
    }
    reads = []

    class Snapshot:
        def joinpath(self, name):
            assert name == "model-metadata.json"
            return self

        def read_text(self, **kwargs):
            reads.append(kwargs)
            return json.dumps(payload)

    for clear in (
        modelmetadata._bundled_data.cache_clear,
        modelmetadata.bundled.cache_clear,
        modelmetadata.bundled_services.cache_clear,
        modelmetadata.bundled_efforts.cache_clear,
    ):
        clear()
    monkeypatch.setattr(modelmetadata.resources, "files", lambda package: Snapshot())
    try:
        assert modelmetadata.bundled_services()["svc"]["m"]["context_window"] == 1000
        assert modelmetadata.bundled()["m"]["context_window"] == 1000
        assert modelmetadata.bundled_efforts() == {"svc": {"m": "low high"}}
        assert len(reads) == 1
    finally:
        for clear in (
            modelmetadata._bundled_data.cache_clear,
            modelmetadata.bundled.cache_clear,
            modelmetadata.bundled_services.cache_clear,
            modelmetadata.bundled_efforts.cache_clear,
        ):
            clear()


def test_cache_and_existing_tables_precede_bundle_and_sessions_respect_overrides(tmp_path, monkeypatch):
    monkeypatch.setattr(
        modelmetadata,
        "bundled",
        lambda: {
            "catalog-coder": {"context_window": 96000, "max_output_tokens": 12000, "reasoning": True},
            "gpt-6-astra": {"context_window": 999999},
        },
    )
    monkeypatch.setattr(modelmetadata, "bundled_services", dict)
    assert fhl_config.context_window("catalog-coder") == 96000
    assert fhl_config.context_window("vendor/catalog-coder") == 96000
    assert fhl_config.context_window("gpt-6-astra") == 272000
    assert fhl_config.model_metadata("catalog-coder")["max_output_tokens"] == 12000
    fhl_config._atomic_write_json(
        auth.cache_home() / "models.json",
        {
            "schema": 2,
            "services": {
                "cache.example": {
                    "models": {
                        "catalog-coder": {
                            "context_window": 42000,
                            "max_output_tokens": 4000,
                            "reasoning": False,
                            "secret": "omit",
                        }
                    }
                }
            },
        },
    )
    assert fhl_config.model_metadata("catalog-coder", api_base="https://cache.example/v1") == {
        "context_window": 42000,
        "max_output_tokens": 4000,
        "reasoning": False,
    }
    cfg = fhl_config.new_config(
        tmp_path, interactive=True, overrides={"model": "catalog-coder", "api_base": "https://cache.example/v1"}
    )
    assert cfg["context_window"] == 42000
    cfg = fhl_config.new_config(
        tmp_path, interactive=True, overrides={"model": "catalog-coder", "context_window": 20000}
    )
    assert cfg["context_window"] == 20000
    fhl_config.model_metadata("catalog-coder")["reasoning"] = "changed"
    assert modelmetadata.lookup("catalog-coder")["reasoning"] is True


def test_unversioned_cache_is_ignored(monkeypatch):
    monkeypatch.setattr(modelmetadata, "bundled", lambda: {"catalog-coder": {"context_window": 96000}})
    fhl_config._atomic_write_json(
        auth.cache_home() / "models.json", {"models": {"catalog-coder": {"context_window": 42000}}}
    )
    assert fhl_config.models_cache() == {}
    assert fhl_config.context_window("catalog-coder") == 96000


def test_model_name_comes_from_the_service_list_then_catalog_then_its_id():
    fhl_config._atomic_write_json(
        auth.cache_home() / "models.json",
        {
            "schema": fhl_config.CACHE_SCHEMA,
            "services": {"listed.example": {"models": {"hy4-flash": {"display_name": "Hy4.1 flash"}}}},
            "catalog": {
                "services": {
                    "catalog.example": {"hy4-flash": {"display_name": "Catalog Hy4"}},
                    "other.example": {"hy4-flash": {"display_name": "Other Hy4"}},
                }
            },
        },
    )
    assert fhl_config.model_name("hy4-flash", api_base="https://listed.example/v1") == "Hy4.1 flash"
    assert fhl_config.model_name("hy4-flash", api_base="https://catalog.example/v1") == "Catalog Hy4"
    assert fhl_config.model_name("hy4-flash", api_base="https://unknown.example/v1") == "hy4-flash"
    assert fhl_config.model_name("deepseek-v4.1-flash", api_base="https://listed.example/v1") == "deepseek-v4.1-flash"


def test_sync_uses_same_capabilities_and_keeps_price_support(monkeypatch):
    monkeypatch.setattr(
        auth,
        "get_json",
        lambda *a, **kw: {"p": {"models": {"metadata-test": catalog_entry(cost={"input": 2.0, "output": 8.0})}}},
    )
    assert fhl_config.sync_catalog() == 1
    assert fhl_config.model_metadata("metadata-test") == {
        "context_window": 96000,
        "max_output_tokens": 12000,
        "input_modalities": ["image", "text"],
        "reasoning": True,
    }
    assert fhl_config.models_cache()["catalog"]["services"]["p"]["metadata-test"]["pricing"]["input"] == 2e-6


def test_same_model_on_two_services_keeps_each_window_and_list_values_win(monkeypatch):
    catalog = {
        "small": {"api": "https://small.example/v1", "models": {"shared-coder": catalog_entry(32768, 32768)}},
        "configured": {
            "api": "https://configured.example/v1",
            "models": {"shared-coder": catalog_entry(900000, 100000)},
        },
    }
    monkeypatch.setattr(auth, "get_json", lambda *a, **kw: catalog)
    assert fhl_config.sync_catalog() == 2
    assert fhl_config.context_window("shared-coder", api_base="https://configured.example/v1") == 900000
    assert fhl_config.context_window("shared-coder", api_base="https://small.example/v1") == 32768
    assert fhl_config.context_window("shared-coder", api_base="https://gateway.example/v1") is None
    monkeypatch.setattr(auth, "get_json", lambda *a, **kw: {"data": [{"id": "shared-coder", "context_window": 777000}]})
    fhl_config.refresh_models("t", "https://configured.example/v1", providers.CHAT)
    assert fhl_config.context_window("shared-coder", api_base="https://configured.example/v1") == 777000
    assert fhl_config.context_window("shared-coder", api_base="https://small.example/v1") == 32768
    monkeypatch.setattr(auth, "get_json", lambda *a, **kw: catalog)
    fhl_config.sync_catalog()
    assert fhl_config.context_window("shared-coder", api_base="https://configured.example/v1") == 777000
    assert fhl_config.context_window("shared-coder", api_base="https://small.example/v1") == 32768


def test_bundle_lookup_returns_independent_values_and_missing_snapshot_is_optional(monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(modelmetadata, "bundled", lambda: {"m": {"input_modalities": ["text"]}})
        modelmetadata.lookup("m")["input_modalities"].append("image")
        assert modelmetadata.lookup("m")["input_modalities"] == ["text"]
    with monkeypatch.context() as patch:

        def missing(*args, **kwargs):
            raise FileNotFoundError("snapshot unavailable")

        patch.setattr(Path, "read_text", missing)
        modelmetadata._bundled_data.cache_clear()
        try:
            assert modelmetadata.bundled.__wrapped__() == {}
        finally:
            modelmetadata._bundled_data.cache_clear()


def test_exact_model_metadata_is_not_overwritten_by_aliases():
    exact = modelmetadata.lookup("Aleph-Alpha/Kolibri-1")
    assert exact["max_output_tokens"] == 262144
    assert fhl_config.model_metadata("Aleph-Alpha/Kolibri-1")["max_output_tokens"] == exact["max_output_tokens"]


def test_full_name_lowercase_alias_beats_the_bare_alias(monkeypatch):
    def lookup(name):
        return (
            {"max_output_tokens": 1}
            if name == "hy4-flash"
            else {"max_output_tokens": 2}
            if name == "accounts/fireworks/models/hy4-flash"
            else {}
        )

    monkeypatch.setattr(modelmetadata, "lookup", lookup)
    assert fhl_config.model_metadata("Accounts/fireworks/models/hy4-flash")["max_output_tokens"] == 2
