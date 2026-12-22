"""Small, offline model capabilities shared by catalog sync and the connection editor."""

import json
import urllib.parse
from functools import lru_cache
from pathlib import Path
from typing import Any

LIMITS = ("context_window", "max_output_tokens")
# fhl's reasoning effort levels, in order; "none" turns thinking off where a model allows that.
LEVELS = ("none", "low", "medium", "high", "xhigh", "max")
DEFAULT_EFFORTS = ("low", "medium", "high", "xhigh", "max")  # what a model without published levels is offered
# A service decides which levels a model takes, so they are kept per service: by the host of its API address, or by
# the catalog's provider name where the catalog gives no address. Several names may serve one host, tried in order.
HOST_PROVIDERS = (
    ("api.openai.com", "openai"),
    ("chatgpt.com", "openai"),
    ("api.anthropic.com", "anthropic"),
    ("generativelanguage.googleapis.com", "google"),
    ("api.x.ai", "xai"),
    ("api.groq.com", "groq"),
    ("api.mistral.ai", "mistral"),
    ("amazonaws.com", "amazon-bedrock"),
    ("openai.azure.com", "azure"),
    ("services.ai.azure.com", "azure-cognitive-services"),
    ("services.ai.azure.com", "azure"),
)


def clean(value: Any) -> dict[str, Any]:
    """Only public, well-formed capability fields may reach the connection editor."""
    if not isinstance(value, dict):
        return {}
    result = {k: value[k] for k in LIMITS if type(value.get(k)) is int and 0 < value[k] <= 100_000_000}
    modalities = value.get("input_modalities")
    if isinstance(modalities, list) and modalities and all(isinstance(m, str) and m for m in modalities):
        result["input_modalities"] = sorted(set(modalities))
    if type(value.get("reasoning")) is bool:
        result["reasoning"] = value["reasoning"]
    return result


def capabilities(info: dict[str, Any]) -> dict[str, Any]:
    raw_limit = info.get("limit")
    limits = raw_limit if isinstance(raw_limit, dict) else {}
    raw_modalities = info.get("modalities")
    modalities = raw_modalities if isinstance(raw_modalities, dict) else {}
    return clean(
        {
            "context_window": limits.get("context"),
            "max_output_tokens": limits.get("output"),
            "input_modalities": modalities.get("input"),
            "reasoning": info.get("reasoning"),
        }
    )


def service_key(api_base: Any, *, fallback: str = "") -> str:
    """The service a model list belongs to: the API host, or the catalog provider name without an address."""
    raw = str(api_base or "").strip()
    if raw:
        parsed = urllib.parse.urlparse(raw if "://" in raw else "//" + raw)
        host = (parsed.hostname or "").lower()
        if host:
            return host
    return str(fallback or "").strip().lower()


def service_candidates(api_base: Any) -> list[str]:
    """Lookup keys for the service at *api_base*: its host and the catalog provider names for that host."""
    raw = str(api_base or "").strip()
    if not raw:
        return []
    parsed = urllib.parse.urlparse(raw if "://" in raw else "//" + raw)
    host = (parsed.hostname or "").lower()
    if not host:
        return []
    names = [host]
    names += [name for suffix, name in HOST_PROVIDERS if host == suffix or host.endswith("." + suffix)]
    return list(dict.fromkeys(names))


def _merge(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Merge capabilities reported under one model ID: smallest window, shared modalities, all reasoning."""
    merged: dict[str, Any] = {}
    for key in LIMITS:
        values = [entry[key] for entry in entries if key in entry]
        if values:
            merged[key] = min(values)
    inputs = [set(entry["input_modalities"]) for entry in entries if "input_modalities" in entry]
    if inputs:
        merged["input_modalities"] = sorted(set.intersection(*inputs))
    reasoning = [entry["reasoning"] for entry in entries if "reasoning" in entry]
    if reasoning:
        merged["reasoning"] = all(reasoning)
    return clean(merged)


def _merge_agreed(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Keep only fields every entry agrees on; a global fallback must not choose one host's value."""
    merged: dict[str, Any] = {}
    for key in LIMITS:
        values = {entry[key] for entry in entries if key in entry}
        if len(values) == 1:
            merged[key] = next(iter(values))
    inputs = {tuple(entry["input_modalities"]) for entry in entries if "input_modalities" in entry}
    if len(inputs) == 1:
        merged["input_modalities"] = list(next(iter(inputs)))
    reasoning = {entry["reasoning"] for entry in entries if "reasoning" in entry}
    if len(reasoning) == 1:
        merged["reasoning"] = next(iter(reasoning))
    return clean(merged)


def _models(groups: dict[str, list[dict[str, Any]]], merge: Any = _merge) -> dict[str, dict[str, Any]]:
    """Exact IDs win; bare aliases are added only when they cannot shadow an exact ID in the same service."""
    aliases: dict[str, list[dict[str, Any]]] = {}
    for name, entries in groups.items():
        bare = name.rsplit("/", 1)[-1]
        if bare and bare not in groups:
            aliases.setdefault(bare, []).extend(entries)
    result = {}
    for name, entries in sorted({**groups, **aliases}.items()):
        merged = merge(entries)
        if merged:
            result[name] = merged
    return result


def build(catalog: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Global capabilities keyed by model ID; ambiguous hosts are merged conservatively.

    Prefer build_services for a concrete connection: a model served by two hosts can have a different window on
    each, and a global minimum must not decide the configured host's window.
    """
    groups: dict[str, list[dict[str, Any]]] = {}
    for provider in catalog.values():
        models = provider.get("models") if isinstance(provider, dict) else None
        if not isinstance(models, dict):
            continue
        for name, info in models.items():
            if isinstance(name, str) and name and isinstance(info, dict):
                entry = capabilities(info)
                if entry:
                    groups.setdefault(name, []).append(entry)
    return _models(groups, _merge_agreed)


def build_services(catalog: dict[str, Any]) -> dict[str, dict[str, dict[str, Any]]]:
    """Capabilities per service and model ID; limits are merged only between providers on the same service."""
    services: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for provider_name, provider in sorted(catalog.items()):
        if not isinstance(provider, dict):
            continue
        models = provider.get("models")
        if not isinstance(models, dict):
            continue
        service = service_key(provider.get("api"), fallback=str(provider_name))
        if not service:
            continue
        groups = services.setdefault(service, {})
        for name, info in models.items():
            if isinstance(name, str) and name and isinstance(info, dict):
                entry = capabilities(info)
                if entry:
                    groups.setdefault(name, []).append(entry)
    return {service: _models(groups) for service, groups in sorted(services.items()) if groups}


def effort_levels(options: Any) -> str | None:
    """A model's levels as one string ("low high max"); "" when its reasoning cannot be set, None when unknown.
    A model that can only turn thinking on or off gets "none high": off, and on at the default level."""
    if not isinstance(options, list):
        return None
    if not options:
        return ""
    levels: set[str] = set()
    toggle = known = False
    for option in options:
        if isinstance(option, dict) and option.get("type") == "effort" and isinstance(option.get("values"), list):
            known = True
            levels.update(v for v in option["values"] if v in LEVELS)
        elif isinstance(option, dict) and option.get("type") == "toggle":
            known = toggle = True
    if not known:  # a token budget only: fhl has no setting for it
        return None
    if toggle:
        levels.add("none")
        if levels == {"none"}:
            levels.add("high")
    return " ".join(level for level in LEVELS if level in levels)


def clean_efforts(value: Any) -> dict[str, dict[str, str]]:
    if not isinstance(value, dict):
        return {}
    return {
        service: {
            name: levels
            for name, levels in models.items()
            if isinstance(name, str) and isinstance(levels, str) and all(level in LEVELS for level in levels.split())
        }
        for service, models in value.items()
        if isinstance(service, str) and isinstance(models, dict)
    }


def build_efforts(catalog: dict[str, Any]) -> dict[str, dict[str, str]]:
    """{service: {model: levels}}, the service being an API host or, without an address, the provider's name."""
    result: dict[str, dict[str, str]] = {}
    for name, provider in sorted(catalog.items()):
        models = provider.get("models") if isinstance(provider, dict) else None
        if not isinstance(models, dict):
            continue
        api = provider.get("api")
        host = urllib.parse.urlparse(api).hostname if isinstance(api, str) else None
        service = result.setdefault(host or str(name), {})
        for model, info in models.items():
            levels = effort_levels(info.get("reasoning_options")) if isinstance(info, dict) else None
            if isinstance(model, str) and levels is not None:
                if model in service:  # two providers on one host: only the levels both accept
                    levels = " ".join(v for v in service[model].split() if v in levels.split())
                service[model] = levels
    return {service: models for service, models in result.items() if models}


def efforts(tables: list[dict[str, dict[str, str]]], api_base: Any, model: str) -> list[str] | None:
    """The levels the service at *api_base* publishes for *model*: [] when they cannot be set, None when unknown."""
    host = (urllib.parse.urlparse(str(api_base or "")).hostname or "").lower()
    if not host or not model:
        return None
    services = service_candidates(api_base)
    plain = model.split("@", 1)[0]
    names = list(dict.fromkeys((model, plain, plain.rsplit("/", 1)[-1], plain + "@default")))
    for table in tables:
        for service in services:
            found = table.get(service) or {}
            for name in names:
                if name in found:
                    return found[name].split()
    return None


@lru_cache(maxsize=1)
def bundled_efforts() -> dict[str, dict[str, str]]:
    try:
        path = Path(__file__).parent / "data" / "model-metadata.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        return clean_efforts(data.get("efforts") if isinstance(data, dict) else None)
    except OSError, ValueError:
        return {}


@lru_cache(maxsize=1)
def bundled() -> dict[str, dict[str, Any]]:
    # No refresh here: installing, building and using fhl must not depend on the catalog service being up.
    try:
        path = Path(__file__).parent / "data" / "model-metadata.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        models = data.get("models") if isinstance(data, dict) else None
        return {name: clean(info) for name, info in models.items()} if isinstance(models, dict) else {}
    except OSError, ValueError:
        return {}


@lru_cache(maxsize=1)
def bundled_services() -> dict[str, dict[str, dict[str, Any]]]:
    try:
        path = Path(__file__).parent / "data" / "model-metadata.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        services = data.get("services") if isinstance(data, dict) else None
        if not isinstance(services, dict):
            return {}
        return {
            service: {name: clean(info) for name, info in models.items() if isinstance(name, str)}
            for service, models in services.items()
            if isinstance(service, str) and isinstance(models, dict)
        }
    except OSError, ValueError:
        return {}


def _unique_entry(services: dict[str, Any], names: list[str]) -> dict[str, Any]:
    """Fields that every service publishing one of *names* agrees on; empty when services disagree."""
    found: list[dict[str, Any]] = []
    for models in services.values():
        if not isinstance(models, dict):
            continue
        for name in names:
            entry = models.get(name)
            if isinstance(entry, dict) and entry:
                found.append(entry)
                break
    if not found:
        return {}
    result: dict[str, Any] = {}
    for key in set().union(*found):
        values = [entry[key] for entry in found if key in entry]
        if values and all(value == values[0] for value in values):
            result[key] = values[0]
    return result


def service_lookup(services: dict[str, Any], api_base: Any, names: list[str]) -> dict[str, Any]:
    """The entry for one of *names* at the service of *api_base*. Without an address, all services must agree."""
    candidates = service_candidates(api_base)
    if not candidates:
        return _unique_entry(services, names)
    for service in candidates:
        models = services.get(service)
        if not isinstance(models, dict):
            continue
        for name in names:
            entry = models.get(name)
            if isinstance(entry, dict) and entry:
                return entry
    return {}


def lookup(model: str, *, api_base: Any = None) -> dict[str, Any]:
    if api_base is not None:
        entry = service_lookup(bundled_services(), api_base, [model])
        if entry:
            return clean(entry)
    return clean(bundled().get(model))
