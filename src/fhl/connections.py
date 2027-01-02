"""Named, human-managed model connections. Flat settings remain the active connection for CLI compatibility."""

import hashlib
import json
import os
import re
import urllib.error
from copy import deepcopy
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fhl import attachments
from fhl import config as fhl_config
from fhl.runtime import auth, providers


class ConnectionRequestError(ValueError):
    def __init__(self, message: str, status: int = 400, *, code: str = "connection") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def require(condition: Any, message: str, status: int = 400) -> None:
    if not condition:
        raise ConnectionRequestError(message, status)


KEYS = {
    name: (f"{spec['label']} API key", spec["api_format"], spec["api_key_env"])
    for name, spec in fhl_config.SERVICES.items()
    if spec.get("api_key_env")
}


def config_of(settings: dict) -> dict:
    return {k: deepcopy(settings[k]) for k in fhl_config.CONNECTION_SETTINGS if k in settings}


def label(config: dict) -> str:
    if config.get("gateway"):
        return "Gateway"
    name, base, env = identity(config)[:3]
    found = fhl_config.service_of(name, base)
    if found and env == identity(fhl_config.SERVICES[found])[2]:
        return fhl_config.SERVICES[found]["label"]
    return "Current connection"


def identity(config: dict) -> tuple:
    if gateway := config.get("gateway"):
        return (None, gateway.get("api_base"), gateway.get("api_key_env"), "api_key", gateway)
    if not config.get("api_format") and not config.get("api_base"):
        config = {**fhl_config.default_route(), **config}
    name = config.get("api_format") or fhl_config.default_api_format()
    prov = providers.get(name)
    base = str(config.get("api_base") or prov.api_base).rstrip("/")
    mode = config.get("auth") or "auto"
    if mode == "auto" and (name != providers.RESPONSES or base != prov.api_base.rstrip("/")):
        mode = "api_key"
    return (name, base, providers.api_key_env(config, prov) or "", mode, config.get("gateway"))


def new_id(config: dict, name: str | None = None, taken: set[str] | None = None, *, custom: bool = False) -> str:
    """A readable connection key, unique among *taken*: the built-in service's short name when the config is that
    service (kimi, kimi-cn), else a slug of *name* or the address."""
    used = taken or set()
    key = None
    if config.get("auth") == "chatgpt":
        key = "chatgpt"
    elif not custom and not config.get("gateway"):
        api_format = str(config.get("api_format") or fhl_config.default_api_format())
        prov = providers.get(api_format)
        base = str(config.get("api_base") or prov.api_base)
        found = fhl_config.service_of(api_format, base)
        if found:
            spec = fhl_config.SERVICES.get(found) or {}
            env = providers.api_key_env(config, prov)
            if not env or env == spec.get("api_key_env"):
                key = found
    if key is None:
        source = name or (config.get("gateway") or {}).get("api_base") or config.get("api_base") or "connection"
        text = str(source).strip()
        key = (
            text
            if re.fullmatch(r"[A-Za-z0-9_-]{1,80}", text)
            else re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "connection"
        )
    candidate, n = key, 2
    while candidate in used:
        suffix = f"-{n}"
        candidate = key[: 80 - len(suffix)] + suffix
        n += 1
    return candidate


def isolated_key_env(cid: str) -> str:
    """The auth.json variable that holds a connection's own key: injective over connection IDs."""
    slug = re.sub(r"[^A-Za-z0-9]", "_", cid).upper()
    digest = hashlib.sha256(cid.encode("utf-8")).hexdigest()[:8].upper()
    return f"FHL_CONNECTION_{slug}_{digest}_API_KEY"


def _legacy_isolated_key_env(cid: str) -> str:
    return f"FHL_CONNECTION_{re.sub(r'[^A-Za-z0-9]', '_', cid).upper()}_API_KEY"


def _was_isolated_key(cid: str, env: str) -> bool:
    return env in (isolated_key_env(cid), _legacy_isolated_key_env(cid))


def materialize(settings: dict) -> dict:
    """Migration happens only on an explicit write; merely opening Settings changes no files."""
    data = deepcopy(settings)
    profiles = data.setdefault("connections", {})
    require(isinstance(profiles, dict) and len(profiles) <= 100, "Invalid connection profiles.")
    require(
        all(
            isinstance(cid, str)
            and isinstance(p, dict)
            and isinstance(p.get("name"), str)
            and isinstance(p.get("config"), dict)
            for cid, p in profiles.items()
        ),
        "Each saved connection needs an ID, a name and a configuration object.",
    )
    cid = data.get("active_connection")
    if not cid or cid not in profiles:
        require(len(profiles) < 100, "Choose an active connection in config.json before adding another.")
        config = config_of(data)
        cid = "current" if "current" not in profiles else new_id(config, label(config), set(profiles))
        profiles[cid] = {"name": label(config), "config": config}
        data["active_connection"] = cid
    fhl_config.sync_connection(data)
    return data


def settings_for_session(settings: dict, cid: str) -> dict:
    """Use the saved profile as-is: materialize would overwrite the active profile with flat defaults."""
    profiles = settings.get("connections", {})
    require(isinstance(profiles, dict), "Invalid connection profiles.")
    if cid not in profiles:
        available = ", ".join(sorted(profiles)) or "none"
        raise ConnectionRequestError(f"Unknown connection key {cid!r}. Available keys: {available}.", 404)
    profile = profiles[cid]
    require(isinstance(profile, dict) and isinstance(profile.get("name"), str), "Invalid connection profile.")
    config = profile.get("config")
    require(
        isinstance(config, dict) and (config.get("api_format") or config.get("gateway")),
        "A saved connection needs an API format or gateway.",
    )
    data = {key: value for key, value in settings.items() if key not in fhl_config.CONNECTION_SETTINGS}
    data.update(validate(config))
    data["active_connection"] = cid
    return data


def activate(data: dict, cid: str) -> None:
    require(cid in data["connections"], "Connection not found.", 404)
    # Only the outgoing active connection's profile is brought in step with the flat settings; the incoming one
    # already was (materialize), and copying the flat settings over it would drop a model mutate just wrote.
    if cid != data.get("active_connection"):
        fhl_config.sync_connection(data)
    for key in fhl_config.CONNECTION_SETTINGS:
        data.pop(key, None)
    data.update(deepcopy(data["connections"][cid]["config"]))
    if not data.get("gateway") and not data.get("api_format") and not data.get("api_base"):
        data.update(fhl_config.default_route())
    data["active_connection"] = cid


def switch_api_format(
    settings: dict, name: str, extra: dict, connection_name: str | None = None
) -> tuple[dict, list[str]]:
    data = materialize(settings)
    config = {"api_format": name, **{k: v for k, v in extra.items() if v is not None}}
    changed = identity(config) != identity(config_of(data))
    dropped = [k for k in fhl_config.API_FORMAT_SETTINGS if k in data and k not in extra] if changed else []
    found = next((cid for cid, p in data["connections"].items() if identity(p["config"]) == identity(config)), None)
    if found:
        profile = data["connections"][found]
        profile["config"] = {**profile["config"], **config}
        if connection_name:
            profile["name"] = connection_name
        if found == "current":
            desired = new_id(config, connection_name or profile["name"], set(data["connections"]) - {found})
            if desired != found:
                data["connections"][desired] = data["connections"].pop(found)
                if data.get("active_connection") == found:
                    data["active_connection"] = desired
                found = desired
        activate(data, found)
    else:
        placeholder = data["connections"].get("current")
        if (
            isinstance(placeholder, dict)
            and not placeholder.get("config")
            and data.get("active_connection") == "current"
        ):
            del data["connections"]["current"]
        cid = new_id(config, connection_name, set(data["connections"]))
        data["connections"][cid] = {"name": connection_name or label(config), "config": config}
        activate(data, cid)
    return data, dropped


def remove(cid: str) -> bool:
    """Delete saved connection *cid*. If it was active, another connection takes over or the flat settings clear."""
    saved = fhl_config.read_settings().get("connections")
    if not isinstance(saved, dict) or cid not in saved:
        return False
    with fhl_config._settings_lock():
        data = materialize(fhl_config.read_settings())
        profiles = data["connections"]
        if cid not in profiles:
            return False
        if cid == data["active_connection"]:
            others = [other for other in profiles if other != cid]
            if others:
                activate(data, others[0])
            else:
                for setting in fhl_config.CONNECTION_SETTINGS:
                    data.pop(setting, None)
                data.pop("active_connection", None)
        removed = profiles[cid]
        del profiles[cid]
        _drop_isolated_key_if_unused(profiles, cid, removed["config"])
        fhl_config.write_settings(data)
        return True


def matches(profiles: dict, target: str) -> list[str]:
    valid = {
        cid: p
        for cid, p in profiles.items()
        if isinstance(p, dict) and isinstance(p.get("name"), str) and isinstance(p.get("config"), dict)
    }
    if target in valid:
        return [target]
    return [cid for cid, p in valid.items() if p["name"] == target] or [
        cid for cid, p in valid.items() if p["name"].casefold() == target.casefold()
    ]


def uses_sign_in(config: dict) -> bool:
    from fhl.runtime.agent import plan_signs

    return not config.get("gateway") and plan_signs(config)


def sign_in_referenced() -> bool:
    profiles = fhl_config.read_settings().get("connections")
    if not isinstance(profiles, dict):
        return False
    return any(
        uses_sign_in(p["config"])
        for p in profiles.values()
        if isinstance(p, dict) and isinstance(p.get("config"), dict)
    )


def key_references_for(config: dict) -> list[str]:
    if gateway := config.get("gateway"):
        env = gateway.get("api_key_env")
    elif config.get("auth") == "none" or uses_sign_in(config):
        return []
    else:
        prov = providers.get(config.get("api_format") or fhl_config.default_api_format())
        env = providers.api_key_env(config, prov)
    return [env] if env else []


def key_references(env: str) -> list[str]:
    """Names of saved connections whose configuration uses *env* for its API key."""
    profiles = fhl_config.read_settings().get("connections")
    if not isinstance(profiles, dict):
        return []
    found = []
    for cid, profile in profiles.items():
        if not isinstance(profile, dict) or not isinstance(profile.get("config"), dict):
            continue
        if env in key_references_for(profile["config"]):
            found.append(str(profile.get("name") or cid))
    return found


def credential(config: dict) -> dict:
    gateway = config.get("gateway")
    if gateway:
        config = fhl_config.gateway_route(config.get("model", ""), gateway)
    prov = providers.get(config.get("api_format") or providers.RESPONSES)
    mode = config.get("auth") or "auto"
    env = (gateway or {}).get("api_key_env") or providers.api_key_env(config, prov) or ""
    source = ""
    if mode == "none":
        source = "none"
    elif gateway and not env:
        source = "none"  # a keyless gateway may need no credential at all
    else:
        from fhl.runtime.agent import plan_signs

        if plan_signs(config):
            source = "sign-in" if auth.Store().has_login() else ""
        elif os.environ.get(env):
            source = "environment"
        elif auth.Store().api_keys().get(env):
            source = "saved"
    return {"source": source, "variable": env, "ready": bool(source), "saved": bool(auth.Store().api_keys().get(env))}


def service_preset(name: str, spec: dict) -> dict:
    """A built-in service as the connection picker offers it. An address that leaves places open ("{region}") comes
    with them, their patterns and the template, filled in with what is known so far; the picker asks for the rest
    and fills the template itself (validate() refuses an address left open)."""
    config = {k: v for k, v in spec.items() if k not in ("label", "region", "deployment")}
    try:
        config.update(fhl_config.service_settings(name))
    except ValueError:  # an Azure resource: only the person knows its name
        pass
    places = {
        place: {"value": value, "pattern": fhl_config.PLACES[place][0].pattern, "what": fhl_config.PLACES[place][1]}
        for place, value in fhl_config.service_places(name).items()
    }
    result = {
        "id": name,
        "name": spec["label"],
        "config": {**config, "auth": spec.get("auth", "api_key")},
        **({"places": places, "address": spec["api_base"]} if places else {}),
        **({"deployment": True} if spec.get("deployment") else {}),
    }
    return result


def overview() -> dict:
    data = fhl_config.read_settings()
    presets = [service_preset(name, spec) for name, spec in fhl_config.SERVICES.items()]
    profiles = data.get("connections")
    profiles = profiles if isinstance(profiles, dict) else {}
    items = [
        {
            "id": cid,
            "name": p["name"],
            "config": p["config"],
            "credential": credential(p["config"]),
            "default_model": fhl_config.DEFAULT_MODELS.get(p["config"].get("api_format") or providers.RESPONSES),
            "models": p.get("models") if isinstance(p.get("models"), list) else None,
        }
        for cid, p in profiles.items()
        if isinstance(p, dict) and isinstance(p.get("name"), str) and isinstance(p.get("config"), dict)
    ]
    presets[:0] = [
        {
            "id": "custom",
            "name": "Custom compatible service",
            "config": {"api_format": providers.CHAT, "auth": "api_key"},
        },
        {"id": "chatgpt", "name": "ChatGPT sign-in", "config": {"api_format": providers.RESPONSES, "auth": "chatgpt"}},
        {
            "id": "ollama",
            "name": "Ollama (local)",
            "config": {"api_format": providers.CHAT, "api_base": "http://localhost:11434/v1", "auth": "none"},
        },
        {
            "id": "lmstudio",
            "name": "LM Studio (local)",
            "config": {"api_format": providers.CHAT, "api_base": "http://localhost:1234/v1", "auth": "none"},
        },
    ]
    return {"active": data.get("active_connection"), "items": items, "presets": presets}


def custom_server_defaults(base: str) -> tuple[str, bool]:
    """Return the default connection name and whether the validated endpoint is loopback."""
    parsed = urlsplit(base)
    name = f"{parsed.hostname}:{parsed.port}" if parsed.port else str(parsed.hostname or base)
    return name, parsed.hostname in ("127.0.0.1", "localhost", "::1")


def endpoint(value: Any) -> str:
    require(isinstance(value, str), "An endpoint must be a URL.")
    try:
        parsed = urlsplit(value)
        _ = parsed.port  # urlsplit defers port validation until access.
    except ValueError:
        raise ConnectionRequestError("Invalid endpoint URL.") from None
    require(
        parsed.scheme in ("http", "https")
        and parsed.hostname
        and not parsed.username
        and not parsed.password
        and not parsed.query
        and not parsed.fragment,
        "Use an http(s) endpoint without credentials, query parameters or fragments.",
    )
    require(
        parsed.scheme == "https" or parsed.hostname in ("127.0.0.1", "localhost", "::1"),
        "Remote endpoints must use HTTPS. HTTP is allowed only on loopback.",
    )
    return value.rstrip("/")


def validate_advanced(values: dict) -> None:
    for key, value in values.items():
        if value is None:
            continue
        if key == "compaction":
            from fhl.runtime.compaction import validate

            validate(value)
        elif key == "api_base":
            endpoint(value)
        elif key == "gateway":
            require(
                isinstance(value, dict) and set(value) <= {"api_base", "api_key_env", "accounts", "anthropic_api_base"},
                "Gateway uses api_base, api_key_env, accounts and optional anthropic_api_base.",
            )
            endpoint(value.get("api_base"))
            if "anthropic_api_base" in value:
                endpoint(value["anthropic_api_base"])
            accounts = value.get("accounts", {})
            require(
                isinstance(accounts, dict)
                and len(accounts) <= 100
                and all(isinstance(k, str) and isinstance(v, str) for k, v in accounts.items()),
                "Gateway accounts must map model prefixes to account names.",
            )
            api_key_env = value.get("api_key_env", "OPENAI_API_KEY")
            require(
                isinstance(api_key_env, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", api_key_env),
                "Choose the environment variable containing the gateway key.",
            )
        elif key == "api_format":
            from fhl.runtime import providers

            require(isinstance(value, str) and value in providers.API_FORMATS, "Unknown API format.")
        elif key == "auth":
            require(value in ("auto", "chatgpt", "api_key", "google", "none"), "Unknown authentication method.")
        elif key == "api_key_env":
            require(
                isinstance(value, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value),
                "Choose the environment variable containing the API key.",
            )
        elif key == "service_tier":
            require(
                isinstance(value, str) and 0 < len(value) <= 100 and not any(c.isspace() for c in value),
                "Service tier must be a nonempty name, or null to leave it unspecified.",
            )
        elif key in ("context_window", "max_output_tokens"):
            require(type(value) is int and 1 <= value <= 100_000_000, f"Invalid {key} token limit.")
        elif key == "image_max_bytes":
            require(
                type(value) is int and attachments.OUTPUT_MIN <= value <= attachments.OUTPUT_MAX,
                "Invalid image byte limit.",
            )
        elif key == "model_options":
            require(isinstance(value, dict) and len(value) <= 200, "Model options must be an object of model IDs.")
            allowed = {
                "context_window",
                "max_output_tokens",
                "image_max_bytes",
                "reasoning_effort",
                "request_extra",
                "service_tier",
            }
            for model, options in value.items():
                require(
                    isinstance(model, str)
                    and 0 < len(model) <= 1000
                    and isinstance(options, dict)
                    and set(options) <= allowed,
                    "Invalid model options.",
                )
                validate_advanced(options)
        elif key in ("request_extra", "shell_environment_policy"):
            require(isinstance(value, dict), f"{key} must be a JSON object.")
        elif key == "retry_budget_s":
            require(fhl_config.valid_retry_budget(value), f"{key} must be 0 or more seconds.")
        elif key == "bash_timeout_s":
            require(type(value) in (int, float) and 1 <= value <= 86400, f"{key} must be 1–86400 seconds.")
        elif key in ("request_max_retries", "stream_max_retries"):
            require(type(value) is int and 0 <= value <= 100, f"{key} must be 0–100 retries.")
        elif key == "stream_idle_timeout_ms":
            require(type(value) is int and 1 <= value <= 86400000, f"{key} must be 1–86400000 milliseconds.")
        elif key == "unbounded_connection_retries":
            require(type(value) is bool, f"{key} must be true or false.")
        else:
            require(isinstance(value, str) and len(value) <= 1000, f"Invalid {key}.")


def validate(config: Any) -> dict:
    require(
        isinstance(config, dict) and set(config) <= set(fhl_config.CONNECTION_SETTINGS), "Unknown connection setting."
    )
    require(len(json.dumps(config)) <= 100_000, "Connection is too large.")
    validate_advanced(config)
    config = {k: deepcopy(v) for k, v in config.items() if v is not None}
    explicit = set(config)
    if not config.get("gateway") and not config.get("api_format"):
        route = fhl_config.default_route()
        config = {**route, **config}
        inherited = config.get("api_key_env")
        same_base = str(config.get("api_base") or "").rstrip("/") == str(route.get("api_base") or "").rstrip("/")
        if (
            "api_key_env" not in explicit
            and inherited == route.get("api_key_env")
            and not same_base
            and not fhl_config.preset_owns_key(str(route.get("api_format") or ""), config.get("api_base"), inherited)
        ):
            # A preset's key variable belongs to the presets that use that variable; a custom address must name its own key.
            config.pop("api_key_env", None)
    require(
        config.get("auth") != "none" or config.get("api_format") != providers.ANTHROPIC,
        "Anthropic Messages currently requires an API key; use an API-key connection.",
    )
    if config.get("auth") == "chatgpt":
        require(
            config.get("api_format") == providers.RESPONSES
            and not config.get("gateway")
            and (config.get("api_base") or "https://api.openai.com/v1").rstrip("/") == "https://api.openai.com/v1",
            "ChatGPT sign-in requires the official OpenAI Responses endpoint.",
        )
    if config.get("api_base"):
        require("{" not in str(config["api_base"]), "Fill in the region or resource in the service's address.")
        config["api_base"] = endpoint(config["api_base"])
    return config


def clean_models(models: Any) -> list[str]:
    """The model list a connection saves: nonempty IDs without control characters, de-duplicated in order,
    within the same bounds as the rest of a connection. The error names the limit and the offending count."""
    require(isinstance(models, list), "models is a list of model IDs.")
    clean = []
    seen: set[str] = set()
    for name in models:
        require(isinstance(name, str), "models is a list of model IDs.")
        name = name.strip()
        if not name:
            continue
        require(len(name) <= 1000, f"Each model ID is 1-1000 characters (got {len(name)}).")
        require(
            not any(ord(c) < 32 or ord(c) == 127 for c in name),
            "Each model ID must be a single line without control characters.",
        )
        if name not in seen:
            seen.add(name)
            clean.append(name)
    require(len(clean) <= 1000, f"models is a list of up to 1000 model IDs (got {len(clean)}).")
    require(
        len(json.dumps(clean)) <= 100_000,
        f"models is a list whose JSON is up to 100000 characters (got {len(json.dumps(clean))}).",
    )
    return clean


def saved_models(cfg: dict) -> list[str] | None:
    """The model list saved for the connection a config names, when the profile still describes the same
    service: an old session whose profile's endpoint was edited keeps discovering, as does a config without
    a connection or with a gateway that changed."""
    profiles = fhl_config.load_settings().get("connections")
    profile = profiles.get(cfg.get("connection_id")) if isinstance(profiles, dict) else None
    models = profile.get("models") if isinstance(profile, dict) else None
    if not isinstance(models, list) or not models or not all(isinstance(m, str) and m for m in models):
        return None
    config = profile.get("config") if isinstance(profile, dict) else None
    if not isinstance(config, dict):
        return None
    if cfg.get("gateway") != config.get("gateway"):
        return None
    if not cfg.get("gateway") and identity(cfg) != identity(config):
        return None
    return list(models)


def _drop_isolated_key_if_unused(profiles: dict, cid: str, old_config: dict[str, Any]) -> None:
    env = old_config.get("api_key_env")
    if not isinstance(env, str) or not _was_isolated_key(cid, env):
        return
    if any(
        isinstance(p, dict) and isinstance(p.get("config"), dict) and env in key_references_for(p["config"])
        for p in profiles.values()
    ):
        return
    auth.Store().set_api_key(env, None)


def mutate(request: dict, *, custom_login: bool = False) -> dict:
    operation = request.get("operation", "save")
    require(operation in ("save", "activate", "delete", "models"), "Unknown connection operation.")
    for flag in ("default", "remove_key", "confirm"):
        require(flag not in request or type(request[flag]) is bool, f"{flag} must be true or false.")
    cid = request.get("id")
    require(cid is None or isinstance(cid, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", cid), "Invalid connection ID.")
    config = validate(request.get("config")) if operation == "save" else None
    if operation == "save":
        assert config is not None
        name = request.get("name")
        require(isinstance(name, str) and 0 < len(name.strip()) <= 80, "Name the connection (1–80 characters).")
        assert isinstance(name, str)
        key = request.get("key")
        require(key is None or isinstance(key, str) and 0 < len(key.strip()) <= 20000, "Invalid API key.")
        key = key if isinstance(key, str) else None
        require(not (key and request.get("remove_key")), "Choose either replacing or removing the key.")
        require(
            config.get("auth") not in ("chatgpt", "none") or not (key or request.get("remove_key")),
            "This connection does not use an API key.",
        )
    models = clean_models(request.get("models")) if operation == "models" else None
    if operation == "models":
        require(cid is not None, "Choose a connection.")
    check_required = False
    with fhl_config._settings_lock():
        data = materialize(fhl_config.read_settings())
        profiles = data["connections"]
        if cid:
            require(cid in profiles, "Connection not found.", 404)
        if operation == "save":
            assert config is not None
            if custom_login:
                # Re-login updates the model, not another server with a similar name.
                cid = next(
                    (
                        i
                        for i, p in profiles.items()
                        if p["name"] == name.strip() and identity(p["config"]) == identity(config)
                    ),
                    None,
                )
                if data["active_connection"] == "current" and not profiles["current"]["config"]:
                    del profiles["current"]
            if cid == data["active_connection"] or request.get("default") is True:
                require(
                    config.get("model")
                    or fhl_config.DEFAULT_MODELS.get(config.get("api_format") or providers.RESPONSES),
                    "Choose a default model before using this connection for new conversations.",
                )
            require(cid or len(profiles) < 100, "At most 100 connections may be saved.")
            cid = cid or new_id(config, name, set(profiles), custom=custom_login)
            # Custom connections get isolated credentials unless the person explicitly shares a variable; a
            # sign-in or a server needing no key is not given one.
            if (
                not config.get("api_key_env")
                and not config.get("gateway")
                and cid != "current"
                and config.get("auth") not in ("chatgpt", "none")
            ):
                config["api_key_env"] = isolated_key_env(cid)
            previous = profiles.get(cid)
            check_required = (
                previous is None
                or identity(previous["config"]) != identity(config)
                or bool(key)
                or request.get("remove_key", False)
            )
            if key or request.get("remove_key"):
                env = (config.get("gateway") or {}).get("api_key_env")
                if not config.get("gateway"):
                    env = providers.api_key_env(config, providers.get(config["api_format"]))
                # never under the provider's own name for another address: that would replace the provider's key
                require(env, "Name the environment variable that holds the key for this address.")
                assert isinstance(env, str)
                auth.Store().set_api_key(env, key.strip() if key else None)
            if cid == data["active_connection"]:
                for setting in fhl_config.CONNECTION_SETTINGS:
                    data.pop(setting, None)
                data.update(deepcopy(config))
            profile = {"name": name.strip(), "config": config}
            # a rename or model save keeps a saved list; an endpoint or key change drops it
            if (
                previous
                and isinstance(previous.get("models"), list)
                and previous["models"]
                and identity(previous["config"]) == identity(config)
            ):
                profile["models"] = list(previous["models"])
            profiles[cid] = profile
            if isinstance(previous, dict):
                _drop_isolated_key_if_unused(profiles, cid, previous.get("config"))
            if request.get("default") is True:
                activate(data, cid)
        elif operation == "activate":
            require(cid is not None, "Choose a connection.")
            assert cid is not None
            config = profiles[cid]["config"]
            if request.get("model") is not None:
                # A pick from the grouped picker for a connection without a default model: only the model is
                # set on the stored profile, never a config snapshot from the client (edits made elsewhere survive).
                require(
                    isinstance(request["model"], str) and 0 < len(request["model"].strip()) <= 200,
                    "Choose a model (1–200 characters).",
                )
                config = deepcopy(config)
                config["model"] = request["model"].strip()
                profiles[cid]["config"] = config
            require(
                config.get("model") or fhl_config.DEFAULT_MODELS.get(config.get("api_format") or providers.RESPONSES),
                "Choose a default model before using this connection for new conversations.",
            )
            activate(data, cid)
        elif operation == "models":
            # Saving none removes the key: with a list and without one are the only two states.
            if models:
                profiles[cid]["models"] = models
            else:
                profiles[cid].pop("models", None)
        else:
            require(
                cid is not None and cid != data["active_connection"],
                "Choose another default connection before deleting this one.",
                409,
            )
            require(request.get("confirm") is True, "Confirm connection removal.")
            assert isinstance(cid, str)
            removed = profiles[cid]
            del profiles[cid]
            _drop_isolated_key_if_unused(profiles, cid, removed["config"])
        # Removing a connection never removes a shared key or changes existing sessions.
        try:
            fhl_config.write_settings(data)
        except OSError:
            require(
                False,
                "Could not save the connection. A submitted credential change may already be saved; "
                "check disk permissions and try again.",
                500,
            )
    return {"id": cid, "ok": True, "check_required": check_required}


def picker_config(cid: str | None, cwd: Path) -> dict:
    """The config a new session would get were *cid* active: the models route answers what a saved connection's
    picker shows without activating it. The active connection's gateway and overrides must not leak into it."""
    data = materialize(fhl_config.read_settings())
    require(isinstance(cid, str) and cid in data["connections"], "Connection not found.", 404)
    config = data["connections"][cid]["config"]
    cfg = fhl_config.new_config(
        cwd,
        interactive=True,
        overrides={"api_format": config.get("api_format") or fhl_config.default_api_format()},
    )
    # Do not let the active connection's gateway or model overrides leak into the selected connection.
    for key in (*fhl_config.CONNECTION_SETTINGS, "accounts", "model_defaults", "connection_id"):
        cfg.pop(key, None)
    prov = providers.get(config.get("api_format") or fhl_config.default_api_format())
    cfg.update(api_format=prov.name, api_base=prov.api_base, api_key_env=None, auth="auto", gateway=None)
    cfg.update(config)
    cfg["api_key_env"] = providers.api_key_env(cfg, prov)  # the provider's own key only at the provider's own address
    # A profile without an explicit model runs the provider's default (new_config sets it); current answers it.
    cfg.setdefault("model", fhl_config.DEFAULT_MODELS.get(prov.name))
    gw = config.get("gateway")
    if gw:
        cfg.update(fhl_config.gateway_route(str(config.get("model") or fhl_config.DEFAULT_MODEL), gw))
    cfg["connection_id"] = cid
    return cfg


def models(request: dict, cwd: Path) -> dict:
    from fhl import ui

    cfg = picker_config(request.get("id"), cwd)
    try:
        names = ui.list_models(cfg)
        cache = fhl_config.models_cache()
        return {
            "models": names,
            "current": cfg.get("model"),
            "metadata": {
                name: fhl_config.model_metadata(name, api_base=cfg.get("api_base"), cache=cache) for name in names
            },
        }
    except Exception as exc:  # noqa: BLE001  (discovery_error classifies it)
        code, message = discovery_error(exc)
        raise ConnectionRequestError(message, 502, code="discovery_" + code) from None


class DiscoveryGuidance(LookupError):
    """fhl's own model-discovery advice, rather than an untrusted service error."""


def discovery_error(exc: Exception) -> tuple[str, str]:
    if isinstance(exc, DiscoveryGuidance):
        return "credentials", str(exc)
    # Only known categories and numeric status codes leave the server: third-party text can contain credentials.
    status = exc.code if isinstance(exc, urllib.error.HTTPError) else getattr(exc, "status_code", None)
    if type(status) is int:
        if status == 401:
            return "unauthorized", "Authentication failed (HTTP 401). Check the API key or sign in again."
        if status == 403:
            return "forbidden", "Access denied (HTTP 403). Check this credential's permissions."
        if status in (404, 405):
            return "unsupported", (
                f"Model list endpoint not found or unsupported (HTTP {status}). "
                "Check the address; a model ID can still be entered manually."
            )
        if status in (408, 504):
            return "timeout", "Connection check timed out. Try again later."
        return "http", f"The service could not list models (HTTP {status}). Try again later."
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(reason, TimeoutError) or type(reason).__name__ == "APITimeoutError":
        return "timeout", "Connection check timed out. Try again later."
    if isinstance(exc, (auth.NeedLogin, LookupError)):
        return "credentials", "Credentials are unavailable. Check the key variable or sign in again."
    if isinstance(exc, auth.AuthError):
        return "signin", "Could not refresh the sign-in. Check the network or sign in again."
    if isinstance(exc, (urllib.error.URLError, ConnectionError, OSError)) or type(exc).__name__ == "APIConnectionError":
        return "network", "Could not reach the service. Check the address, network and TLS certificates."
    return "unknown", (
        "Could not load models. This service may not support model discovery; a model ID can still be entered manually."
    )


def preset(service: str) -> dict[str, Any]:
    """Settings that distinguish *service* from others using the same API format."""
    if service == "chatgpt":
        return {"auth": "auto"}
    if service == "openai":
        return {"auth": "api_key"}
    return fhl_config.service_settings(service)


def credentials() -> list[dict[str, Any]]:
    """Every credential fhl could use; never the credentials themselves."""
    store = auth.Store()
    acct = store.active() or {}
    signed_in = bool(acct.get("refresh_token") and acct.get("plan_usage"))
    rows = [
        {
            "id": "chatgpt",
            "label": "ChatGPT",
            "present": signed_in,
            "source": "sign-in" if signed_in else "",
            "detail": str(acct.get("email") or acct.get("plan") or "") if signed_in else "",
            "primary": True,
        }
    ]
    rows[0]["name"] = "ChatGPT"
    saved = store.api_keys()
    for name, (label, prov, env) in KEYS.items():
        source = "environment" if os.environ.get(env) else "saved" if saved.get(env) else ""
        rows.append(
            {
                "id": name,
                "label": label,
                "name": fhl_config.SERVICES[name]["label"],
                "present": bool(source),
                "source": source,
                "detail": env,
                "api_format": prov,
                "primary": name in ("openai", "anthropic"),
            }
        )
    return rows
