"""Model metadata catalog lookup and bundled-data fallbacks."""

import json
from pathlib import Path

from fhl import modelmetadata


def test_service_candidates_and_keys(monkeypatch):
    assert modelmetadata.service_candidates(None) == []
    assert modelmetadata.service_candidates("https:///path") == []
    monkeypatch.setattr(modelmetadata, "HOST_PROVIDERS", [("example.com", "provider"), ("api.example.com", "api")])
    assert modelmetadata.service_candidates("api.example.com/v1") == ["api.example.com", "provider", "api"]
    assert modelmetadata.service_key("", fallback=" Fallback ") == "fallback"
    assert modelmetadata.service_key("https://", fallback="X") == "x"
    assert modelmetadata.service_key("https://api.example.com/v1") == "api.example.com"


def test_build_services_ignores_invalid_entries(monkeypatch):
    catalog = {
        "bad": 3,
        "nomodels": {"models": []},
        "skip": {"api": "", "models": {"m": {"limit": {"context": 10}}}},
        "valid": {
            "api": "https://host",
            "models": {
                "bad": [],
                "empty": {},
                "m": {"limit": {"context": 100, "output": 20}, "modalities": {"input": ["text"]}},
            },
        },
    }
    calls = iter(["", "host"])

    def key(api, fallback=""):
        return next(calls, "host")

    monkeypatch.setattr(modelmetadata, "service_key", key)
    built = modelmetadata.build_services(catalog)
    assert "host" in built and built["host"]["m"]["context_window"] == 100


def test_unique_entry_and_service_lookup(monkeypatch):
    services = {
        "one": {"m": {"context_window": 100, "reasoning": True}},
        "two": {"m": {"context_window": 100}},
        "bad": "not a dict",
        "other": {"m": {}},
    }
    assert modelmetadata._unique_entry(services, ["m"]) == {"context_window": 100, "reasoning": True}
    assert modelmetadata._unique_entry(services, ["missing"]) == {}

    monkeypatch.setattr(modelmetadata, "service_candidates", lambda api: ["one"])
    assert modelmetadata.service_lookup(services, "https://one", ["m"])["reasoning"] is True
    monkeypatch.setattr(modelmetadata, "service_candidates", lambda api: ["bad"])
    assert modelmetadata.service_lookup(services, "https://missing", ["m"]) == {}


def test_bundled_fallbacks_and_lookup(monkeypatch):
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: (_ for _ in ()).throw(OSError("missing")))
    modelmetadata._bundled_data.cache_clear()
    modelmetadata.bundled_efforts.cache_clear()
    modelmetadata.bundled_services.cache_clear()
    assert modelmetadata.bundled_efforts() == {}
    assert modelmetadata.bundled_services() == {}

    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: json.dumps({"services": []}))
    modelmetadata._bundled_data.cache_clear()
    modelmetadata.bundled_services.cache_clear()
    assert modelmetadata.bundled_services() == {}
    modelmetadata._bundled_data.cache_clear()
    modelmetadata.bundled_services.cache_clear()
    modelmetadata.bundled_efforts.cache_clear()

    monkeypatch.setattr(modelmetadata, "bundled_services", lambda: {"host": {"m": {"context_window": 10}}})
    monkeypatch.setattr(modelmetadata, "bundled", lambda: {"m": {"context_window": 20}})
    assert modelmetadata.lookup("m", api_base="https://host")["context_window"] == 10
    assert modelmetadata.lookup("m", api_base="https://missing")["context_window"] == 20
    assert modelmetadata.lookup("missing") == {}


def test_unique_entry_drops_fields_the_services_disagree_on():
    services = {
        "one": {"m": {"context_window": 100, "reasoning": True}},
        "two": {"m": {"context_window": 200}},
    }
    assert modelmetadata._unique_entry(services, ["m"]) == {"reasoning": True}


def test_service_keys_and_candidates_include_non_default_ports(monkeypatch):
    assert modelmetadata.service_key("http://127.0.0.1:1234/v1") == "127.0.0.1:1234"
    assert modelmetadata.service_key("http://127.0.0.1:1234/v1") != modelmetadata.service_key(
        "http://127.0.0.1:11434/v1"
    )
    assert modelmetadata.service_key("https://api.example.com:443/v1") == "api.example.com"
    assert modelmetadata.service_key("http://api.example.com:8080/v1") == "api.example.com:8080"
    assert modelmetadata.service_candidates("http://127.0.0.1:1234/v1") == ["127.0.0.1:1234", "127.0.0.1"]
    assert modelmetadata.service_candidates("api.example.com/v1") == ["api.example.com"]


def test_invalid_port_falls_back_to_the_host_and_efforts_needs_a_known_host():
    assert modelmetadata.service_key("http://api.example.com:bad/v1") == "api.example.com"
    assert modelmetadata.efforts([{}], "https:///path", "m") is None


def test_scheme_less_default_ports_normalize_to_the_host():
    assert modelmetadata.service_key("api.example.com:80/v1") == "api.example.com"
    assert modelmetadata.service_key("api.example.com:443/v1") == "api.example.com"
    assert modelmetadata.service_key("api.example.com:8080/v1") == "api.example.com:8080"
    assert modelmetadata.service_candidates("api.example.com:80/v1") == ["api.example.com"]
