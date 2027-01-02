"""User settings and global defaults: config.json, service presets, and model metadata cache."""

import contextlib
import json
import os
import re
import sys
import threading
import time
import uuid
from collections.abc import Generator
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

from fhl import modelmetadata
from fhl.runtime import anthropic, auth, providers, sessionconfig
from fhl.runtime.agent import DEFAULT_CONFIG, base_model, plan_signs, supports_persistent

# Default model and service presets.
DEFAULT_MODEL = "gpt-6.1-sol"
DEFAULT_FREE_MODEL = "deepseek-v4.1-flash"
DEFAULT_SERVICE = "opencode-go"
FALLBACK_SERVICE = "opencode-zen"

DEFAULT_MODELS = {
    providers.RESPONSES: DEFAULT_MODEL,
    providers.ANTHROPIC: "claude-opus-5-5",
    providers.CHAT: DEFAULT_FREE_MODEL,
}

DEFAULT_CATALOG_URL = "https://models.dev/api.json"

USER_SETTINGS = (
    "model",
    "reasoning_effort",
    "api_base",
    "auth",
    "api_key_env",
    "bash_timeout_s",
    "request_extra",
    "shell_environment_policy",
    "retry_budget_s",
    "request_max_retries",
    "stream_max_retries",
    "unbounded_connection_retries",
    "stream_idle_timeout_ms",
    "compaction",
    "progress_updates",
    "send_reasoning",
    "image_max_bytes",
    "context_window",
    "max_output_tokens",
    "model_options",
    "service_tier",
    "cache_keepalive_s",
    "cache_keepalive_max",
)

RETRY_BUDGET_S = None

API_FORMAT_SETTINGS = (
    "model",
    "api_base",
    "auth",
    "api_key_env",
    "request_extra",
    "context_window",
    "max_output_tokens",
    "image_max_bytes",
    "model_options",
    "service_tier",
)

# Built-in service presets for `fhl login <service>` (label, api_format, api_key_env, api_base, default_model).
SERVICES: dict[str, dict[str, Any]] = {
    "openai": {
        "label": "OpenAI",
        "api_format": providers.RESPONSES,
        "api_key_env": "OPENAI_API_KEY",
    },
    "anthropic": {
        "label": "Anthropic",
        "api_format": providers.ANTHROPIC,
        "api_key_env": "ANTHROPIC_API_KEY",
    },
    "openrouter": {
        "label": "OpenRouter",
        "api_format": providers.CHAT,
        "api_key_env": "OPENROUTER_API_KEY",
        "api_base": "https://openrouter.ai/api/v1",
        "model": "anthropic/claude-opus-5.5",
    },
    "aimlapi": {
        "label": "AI/ML API",
        "api_format": providers.CHAT,
        "api_key_env": "AIMLAPI_API_KEY",
        "api_base": "https://api.aimlapi.com/v1",
        "model": "anthropic/claude-opus-5.5",
    },
    "opencode-go": {
        "label": "OpenCode Go",
        "api_format": providers.CHAT,
        "api_key_env": "OPENCODE_API_KEY",
        "api_base": "https://opencode.ai/inference/go/openai/v1",
        "model": DEFAULT_FREE_MODEL,
    },
    "opencode-zen": {
        "label": "OpenCode Zen",
        "api_format": providers.CHAT,
        "api_key_env": "OPENCODE_API_KEY",
        "api_base": "https://opencode.ai/zen/v1",
        "model": DEFAULT_FREE_MODEL,
    },
    "gemini": {
        "label": "Google Gemini",
        "api_format": providers.CHAT,
        "api_key_env": "GEMINI_API_KEY",
        "api_base": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-4-neon",
    },
    "deepseek": {
        "label": "DeepSeek",
        "api_format": providers.CHAT,
        "api_key_env": "DEEPSEEK_API_KEY",
        "api_base": "https://api.deepseek.com/v1",
        "model": "deepseek-v4-pro",
    },
    "kimi": {
        "label": "Moonshot Kimi",
        "api_format": providers.CHAT,
        "api_key_env": "MOONSHOT_API_KEY",
        "api_base": "https://api.moonshot.ai/v1",
        "model": "kimi-k3.1-pro",
    },
    "kimi-cn": {
        "label": "Moonshot Kimi (CN)",
        "api_format": providers.CHAT,
        "api_key_env": "MOONSHOT_API_KEY",
        "api_base": "https://api.moonshot.cn/v1",
        "model": "kimi-k3.1-pro",
    },
    "qwen": {
        "label": "Alibaba Qwen",
        "api_format": providers.CHAT,
        "api_key_env": "DASHSCOPE_API_KEY",
        "api_base": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
        "model": "qwen3.8-max",
    },
    "qwen-cn": {
        "label": "Alibaba Qwen (CN)",
        "api_format": providers.CHAT,
        "api_key_env": "DASHSCOPE_API_KEY",
        "api_base": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen3.8-max",
    },
    "zai": {
        "label": "Z.ai GLM",
        "api_format": providers.CHAT,
        "api_key_env": "ZAI_API_KEY",
        "api_base": "https://api.z.ai/api/paas/v4",
        "model": "glm-5.3",
    },
    "zhipu": {
        "label": "Zhipu GLM (CN)",
        "api_format": providers.CHAT,
        "api_key_env": "ZHIPU_API_KEY",
        "api_base": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-5.3",
    },
    "minimax": {
        "label": "MiniMax",
        "api_format": providers.CHAT,
        "api_key_env": "MINIMAX_API_KEY",
        "api_base": "https://api.minimax.io/v1",
        "model": "MiniMax-M3",
    },
    "minimax-cn": {
        "label": "MiniMax (CN)",
        "api_format": providers.CHAT,
        "api_key_env": "MINIMAX_API_KEY",
        "api_base": "https://api.minimax.cn/v1",
        "model": "MiniMax-M3",
    },
    "xai": {
        "label": "xAI",
        "api_format": providers.CHAT,
        "api_key_env": "XAI_API_KEY",
        "api_base": "https://api.x.ai/v1",
        "model": "grok-4.7",
    },
    "groq": {
        "label": "Groq",
        "api_format": providers.CHAT,
        "api_key_env": "GROQ_API_KEY",
        "api_base": "https://api.groq.com/openai/v1",
        "model": "openai/gpt-oss-120b",
    },
    "mistral": {
        "label": "Mistral",
        "api_format": providers.CHAT,
        "api_key_env": "MISTRAL_API_KEY",
        "api_base": "https://api.mistral.ai/v1",
        "model": "mistral-large-4",
    },
    # A Bedrock API key is sent as x-api-key or a bearer token; both routes have no GET /models, and
    # which models an account may call depends on the account and its region, so the model is only a starting point.
    "bedrock": {
        "label": "Amazon Bedrock",
        "api_format": providers.ANTHROPIC,
        "api_key_env": "AWS_BEARER_TOKEN_BEDROCK",
        "api_base": "https://bedrock-runtime.{region}.amazonaws.com/anthropic",
        "region": "us-east-1",
        "model": "global.anthropic.claude-opus-5-5",
    },
    "bedrock-openai": {
        "label": "Bedrock (OpenAI API)",
        "api_format": providers.CHAT,
        "api_key_env": "AWS_BEARER_TOKEN_BEDROCK",
        "api_base": "https://bedrock-runtime.{region}.amazonaws.com/openai/v1",
        "region": "us-east-1",
        "model": "openai.gpt-oss-120b-1:0",
    },
    # Azure names a model by the deployment the person made of it, so the model is asked for ("deployment") and the
    # preset's is only the name offered first. Each key variable is the one its vendor's own API reads.
    "azure": {
        "label": "Azure OpenAI",
        "api_format": providers.RESPONSES,
        "api_key_env": "AZURE_OPENAI_API_KEY",
        "api_base": "https://{resource}.openai.azure.com/openai/v1",
        "model": DEFAULT_MODEL,
        "deployment": True,
    },
    "azure-claude": {
        "label": "Azure Foundry Claude",
        "api_format": providers.ANTHROPIC,
        "api_key_env": "ANTHROPIC_FOUNDRY_API_KEY",
        "api_base": "https://{resource}.services.ai.azure.com/anthropic",
        "model": "claude-opus-5-5",
        "deployment": True,
    },
}

# A service whose key can be copied from another service's key: {service: the service it may copy from}.

# What a preset's address leaves open ("{region}"), filled in at sign-in: the pattern a value must match, so that no
# value can move the address to another host, and how one is described.
PLACES = {
    "region": (
        re.compile(r"[a-z]{2}(?:-[a-z]+)+-\d{1,2}"),
        "a region name like us-east-1",
    ),
    "resource": (
        re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?"),
        "a resource name like my-resource",
    ),
}

# Context windows reported by GET /v1/models on the ChatGPT plan, 2026-10-11; the cache in models.json is preferred.
CONTEXT_WINDOWS = {
    "gpt-6.2-astra": 1050000,
    "gpt-6.2-sol": 1050000,
    "gpt-6.1-terra": 1050000,
    "gpt-6.1-sol": 500000,
    "gpt-6-astra": 272000,
    "gpt-6-sol": 272000,
    "gpt-6-luna": 272000,
    "gpt-5.6-sol": 272000,
    "gpt-5.6-terra": 272000,
    "gpt-5.6-luna": 272000,
    # Anthropic documented model context windows, 2026-11
    "claude-fable-5-2": 1000000,
    "claude-fable-5-1": 1000000,
    "claude-fable-5": 1000000,
    "claude-opus-5-5": 1000000,
    "claude-opus-5": 1000000,
    "claude-opus-4-8": 1000000,
    "claude-opus-4-7": 1000000,
    "claude-opus-4-6": 1000000,
    "claude-sonnet-4-6": 1000000,
    "claude-sonnet-5-5": 1000000,
    "claude-sonnet-5": 1000000,
    "claude-haiku-5-5": 1000000,
    "claude-haiku-4-5": 200000,
    "claude-sonnet-4-5": 200000,
    "claude-opus-4-5": 200000,
    # Mainstream third-party models when GET /models omits a context window.
    "gemini-4-neon": 1048576,
    "gemini-4-hydrogen": 1048576,
    "gemini-4-carbon": 1048576,
    "gemini-4-argon": 1048576,
    "gemini-3.8-flash": 1048576,
    "gemini-3.1-pro-preview": 1048576,
    "gemini-2.5-pro": 1048576,
    "gemini-2.5-flash": 1048576,
    "deepseek-v4-pro": 1048576,
    "deepseek-v4.1-flash": 1048576,
    "deepseek-v4-flash": 1048576,
    "deepseek-chat": 128000,
    "deepseek-reasoner": 128000,
    "kimi-k3.1-pro": 1048576,
    "kimi-k3": 1048576,
    "kimi-k2.7-code": 262144,
    "kimi-k2.6": 262144,
    "qwen4-max": 1000000,
    "qwen3.8-max": 1000000,
    "qwen3.8-flash": 1000000,
    "glm-5.3": 1048576,
    "glm-5.3-flash": 1048576,
    "glm-5": 200000,
    "glm-4.7": 200000,
    "MiniMax-M3": 1000000,
    "MiniMax-M3.1-Flash": 1048576,
    "minimax-m3": 1000000,
    "minimax-m3.1-flash": 1048576,
    "mistral-large-4": 1048576,
    "mistral-large-4-0": 1048576,
    "devstral-2512": 262144,
    "gpt-oss-120b": 131072,
    "grok-4.7": 500000,
    "grok-4.6": 500000,
    "grok-4.5": 500000,
    "grok-4": 256000,
}

MODELS_TTL_S = 24 * 3600
CACHE_SCHEMA = 2


def shared_key(service: str) -> tuple[str, str, str] | None:
    """(other label, other variable, key) when another service reads the same api_key_env and has a key saved
    (kimi and kimi-cn, opencode-go and opencode-zen); None when there is none."""
    env = str((SERVICES.get(service) or {}).get("api_key_env") or "")
    if not env:
        return None
    key = str(auth.Store().api_keys().get(env) or os.environ.get(env) or "")
    if not key:
        return None
    other = next(
        (name for name, spec in SERVICES.items() if name != service and str(spec.get("api_key_env") or "") == env),
        None,
    )
    if other is None:
        return None
    return (str(SERVICES[other].get("label") or other), env, key)


class SettingsError(ValueError):
    """config.json is there but cannot be used; the message says where and why."""


def settings_path() -> Path:
    return auth.config_home() / "config.json"


def valid_retry_budget(value: Any) -> bool:
    # The runtime compares waits in floating-point seconds, not whole command timeouts.
    return value is None or (type(value) in (int, float) and 0 <= value <= sys.float_info.max)


def read_settings() -> dict[str, Any]:
    """The person's settings; {} when there is no file. A file that is not a JSON object raises SettingsError, so
    that nothing goes on as if the settings were the defaults (and nothing writes over what is in the file)."""
    path = settings_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as exc:
        raise SettingsError(f"{path} cannot be read ({exc}).") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SettingsError(
            f"{path} is not valid JSON (line {exc.lineno}, column {exc.colno}: {exc.msg}). Fix it, or "
            "move the file away to start from the defaults."
        ) from None
    if not isinstance(data, dict):
        raise SettingsError(
            f"{path} must hold a JSON object ({{...}}), not {type(data).__name__}. Fix it, or move "
            "the file away to start from the defaults."
        )
    from fhl.runtime.compaction import validate

    try:
        validate(data.get("compaction"))
    except ValueError as exc:
        raise SettingsError(f"{path}: {exc}") from None
    if not valid_retry_budget(data.get("retry_budget_s")):
        raise SettingsError(f"{path}: retry_budget_s must be a nonnegative number of seconds or null.")
    for key in ("disabled_skills", "manual_skills"):
        names = data.get(key)
        if names is not None and (not isinstance(names, list) or not all(isinstance(n, str) for n in names)):
            raise SettingsError(f'{path}: "{key}" must be a list of skill names (strings).')
    sessionconfig.normalize(data)
    profiles = data.get("connections")
    if isinstance(profiles, dict):
        for profile in profiles.values():
            if isinstance(profile, dict) and isinstance(profile.get("config"), dict):
                sessionconfig.normalize(profile["config"])
    return data


def load_settings() -> dict[str, Any]:
    """The settings, or {} when the file cannot be used: the command line refuses to start with such a file
    (cli.main), so this only happens when it breaks while a session is open."""
    try:
        return read_settings()
    except SettingsError:
        return {}


def gateway() -> dict[str, Any] | None:
    """The "gateway" setting: one service that serves GPT through the Responses API and Claude through the Messages
    API with one key (such as LiteLLM), e.g. {"api_base": "http://127.0.0.1:4000/v1", "api_key_env": "..."}.
    With it, the model's name picks the API, for new sessions and for /model."""
    gw = load_settings().get("gateway")
    return gw if isinstance(gw, dict) and gw.get("api_base") else None


def gateway_route(model: str, gw: dict[str, Any]) -> dict[str, Any]:
    """Provider settings for *model* through the gateway: Claude models (a name containing "claude-") take the
    Messages API at the base without /v1 (fhl appends /v1/messages), or at gw["anthropic_api_base"]; Gemini models (a name
    containing "gemini-") Chat Completions at the base, since some gateways serve them only there; the rest the
    Responses API. gw["accounts"] (prefix -> account) goes along: the runtime pins those models to that account."""
    base = str(gw["api_base"]).rstrip("/")
    route = {
        "api_key_env": gw.get("api_key_env"),
        "auth": "api_key",
        "accounts": gw.get("accounts"),
    }
    if "claude-" in model:
        return {
            "api_format": providers.ANTHROPIC,
            **route,
            "api_base": gw.get("anthropic_api_base") or (base.removesuffix("/v1")),
        }
    if "gemini-" in model:
        return {"api_format": providers.CHAT, "api_base": base, **route}
    return {"api_format": providers.RESPONSES, "api_base": base, **route}


@contextlib.contextmanager
def _settings_lock() -> Generator[None]:
    """Serialize config.json and models.json read-modify-write across concurrent fhl processes."""
    home = auth.config_home()
    home.mkdir(parents=True, exist_ok=True)
    with open(home / "config.lock", "a+") as f:
        if fcntl:
            fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl:
                fcntl.flock(f, fcntl.LOCK_UN)


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def write_settings(data: dict[str, Any]) -> None:
    """Through a temporary file, so that an interrupted write leaves the old settings."""
    _atomic_write_json(settings_path(), data)


CONNECTION_SETTINGS = ("api_format", "gateway", "reasoning_effort", *API_FORMAT_SETTINGS)


def sync_connection(data: dict[str, Any]) -> None:
    """Keep the active profile in step with older CLI and Advanced settings writers."""
    cid = data.get("active_connection")
    profiles = data.get("connections", {})
    flat = {k: data[k] for k in CONNECTION_SETTINGS if k in data}
    if flat and cid and isinstance(profiles, dict) and isinstance(profiles.get(cid), dict):
        profiles[cid]["config"] = flat


def model_efforts(config: dict[str, Any], model: str | None = None) -> list[str]:
    """The reasoning efforts to offer for *model* (default: the config's) at the config's service: those the service
    publishes, [] when it cannot be set, and every level but "none" when nothing is known (a gateway, say)."""
    name = str(model if model is not None else config.get("model") or "")
    cached = modelmetadata.clean_efforts(models_cache().get("efforts"))
    found = modelmetadata.efforts([cached, modelmetadata.bundled_efforts()], config.get("api_base"), name)
    levels = list(modelmetadata.DEFAULT_EFFORTS) if found is None else found
    if supports_persistent({**config, "model": name}):
        return [*levels, "persistent"]
    return levels


def fit_effort(effort: Any, efforts: list[str]) -> Any:
    """The offered level nearest to *effort*, a higher one on a tie; thinking is never turned off in its place."""
    if not efforts or effort in efforts:
        return effort
    levels = modelmetadata.LEVELS
    at = levels.index(effort) if effort in levels else levels.index(DEFAULT_CONFIG["reasoning_effort"])
    # A long-running mode is never a nearby level of fixed effort.
    choices = [e for e in efforts if e not in ("none", "persistent")]
    if not choices:
        return "none" if "none" in efforts else effort
    return min(choices, key=lambda e: (abs(levels.index(e) - at), -levels.index(e)))


def model_changes(config: dict[str, Any], model: str, *, previous_model: str | None = None) -> dict[str, Any]:
    """Only explicitly configured per-model options override connection defaults. An effort the model does not take
    becomes the nearest one it does."""
    options = config.get("model_options") or {}
    if not options:
        window = (config.get("model_defaults") or {}).get("context_window")
        changed: dict[str, Any] = {"context_window": window or context_window(model, api_base=config.get("api_base"))}
    else:
        defaults = config.get("model_defaults") or {}
        changed = {
            k: defaults.get(k)
            for k in (
                "context_window",
                "max_output_tokens",
                "image_max_bytes",
                "request_extra",
                "service_tier",
            )
        }
        changed["reasoning_effort"] = defaults.get("reasoning_effort", DEFAULT_CONFIG["reasoning_effort"])
        changed.update({k: v for k, v in (options.get(model) or {}).items() if v is not None})
        if not changed.get("context_window"):
            changed["context_window"] = context_window(model, api_base=config.get("api_base"))
    effort = changed.get("reasoning_effort", config.get("reasoning_effort"))
    # A deliberate model switch can refit the effort. Reopening the same configuration must not
    # silently downgrade Persistent if the connection no longer supports it.
    same_model = model == (config.get("model") if previous_model is None else previous_model)
    if effort == "persistent" and same_model:
        return changed
    fitted = fit_effort(effort, model_efforts({**config, **changed}, model))
    if fitted != effort:
        changed["reasoning_effort"] = fitted
    return changed


def save_setting(key: str, value: Any) -> None:
    """Set one key. Raises SettingsError rather than replace a file it could not read."""
    with _settings_lock():
        data = read_settings()
        data[key] = value
        sync_connection(data)
        write_settings(data)


def save_session_setting(config: dict[str, Any], key: str, value: Any) -> None:
    """A model selected in an older connection must not overwrite a different new-session default."""
    with _settings_lock():
        data = read_settings()
        if data.get("active_connection") and config.get("connection_id") != data["active_connection"]:
            return
        if config.get("gateway") != data.get("gateway"):
            return
        if not config.get("gateway"):
            from fhl.connections import identity

            if identity(config) != identity(data):
                return
        data[key] = value
        sync_connection(data)
        write_settings(data)


def service_places(service: str) -> dict[str, str]:
    """What *service*'s address leaves open, each with the value offered first: a region from the setting the
    vendor's own tools read, else the preset's; nothing for a resource, whose name only the person knows."""
    preset = SERVICES.get(service) or {}
    places = {}
    for place in re.findall(r"\{(\w+)\}", str(preset.get("api_base") or "")):
        names = {"region": ("AWS_REGION", "AWS_DEFAULT_REGION")}.get(place, ())
        value = next(
            (
                os.environ[name].strip()
                for name in names
                if PLACES[place][0].fullmatch(os.environ.get(name, "").strip())
            ),
            "",
        )
        places[place] = value or str(preset.get(place) or "")
    return places


def place_problem(place: str, value: str) -> str | None:
    """What is wrong with *value* for an address's *place*, in words for the person; None when nothing is."""
    pattern, what = PLACES[place]
    if not value:
        return f"Enter {what}."
    return None if pattern.fullmatch(value) else f"{value!r} is not {what}."


def service_settings(service: str, places: dict[str, str] | None = None, model: str | None = None) -> dict[str, Any]:
    """What a service sets besides its API format: its address (with *places* filled in), the variable its key is
    saved under and its model (*model*, an Azure deployment's name, else the preset's). Nothing for services that use
    the default API address. ValueError when a place is missing or malformed."""
    preset = SERVICES.get(service) or {}
    if not preset.get("api_base"):
        return {}
    base = str(preset["api_base"])
    for place, offered in service_places(service).items():
        value = str((places or {}).get(place) or offered).strip()
        problem = place_problem(place, value)
        if problem:
            raise ValueError(problem)
        base = base.replace("{" + place + "}", value)
    return {
        "api_base": base,
        **{k: preset[k] for k in ("api_key_env", "model", "auth") if k in preset},
        **({"model": model} if model else {}),
    }


def default_service() -> str:
    """The service new sessions use when none is configured: OpenCode Go when its key is available, else Zen."""
    go = SERVICES[DEFAULT_SERVICE]
    if providers.api_key(str(go.get("api_key_env") or "")):
        return DEFAULT_SERVICE
    return FALLBACK_SERVICE


def default_route() -> dict[str, Any]:
    service = default_service()
    return {
        "api_format": SERVICES[service]["api_format"],
        **service_settings(service),
    }


def default_api_format() -> str:
    return str(default_route()["api_format"])


def service_of(api_format: str, api_base: str) -> str | None:
    """The preset an address belongs to, in whichever region it names; None for an address of the person's own."""
    base = str(api_base or "").rstrip("/")
    for name, spec in SERVICES.items():
        if spec.get("api_format") != api_format:
            continue
        own = str(spec.get("api_base") or providers.get(api_format).api_base).rstrip("/")
        pattern = re.escape(own)
        for place, (allowed, _) in PLACES.items():
            pattern = pattern.replace(re.escape("{" + place + "}"), allowed.pattern)
        if re.fullmatch(pattern, base):
            return name
    return None


def preset_owns_key(api_format: str, api_base: Any, env: Any) -> bool:
    """Whether *env* is the key variable of the built-in preset serving *api_base* for *api_format*."""
    if not isinstance(env, str) or not env:
        return False
    owner = service_of(api_format, str(api_base or ""))
    return owner is not None and SERVICES.get(owner, {}).get("api_key_env") == env


def set_default_api_format(
    name: str, extra: dict[str, Any] | None = None, *, connection_name: str | None = None
) -> list[str]:
    """Make *name* the API format for new sessions (with optional preset keys like api_base / api_key_env / model),
    creating or updating its saved connection. Prior connections are retained; removed active keys are returned."""
    from fhl import connections

    with _settings_lock():
        data = read_settings()
        updated, dropped = connections.switch_api_format(data, name, extra or {}, connection_name)
        write_settings(updated)
        return dropped


def credentials_problem(cfg: dict[str, Any]) -> str | None:
    """Why a session with this config has nothing to sign its requests with, in words for the person. None when it
    has, and for any service but the two public ones: a gateway or a local server may need no key at all."""
    name = str(cfg.get("api_format") or default_api_format())
    prov = providers.get(name)
    mode = str(cfg.get("auth") or "auto")
    base = str(cfg.get("api_base") or prov.api_base).rstrip("/")
    env = str(providers.api_key_env(cfg, prov) or "")
    service = service_of(name, base)
    spec = SERVICES.get(service or "") or {}
    if mode != "none" and spec.get("api_key_env"):
        env = env or str(spec["api_key_env"])
        # A ChatGPT sign-in is the credential for its own endpoint, so the service's API key is not demanded.
        if not providers.api_key(env) and not plan_signs(cfg):
            hint = env if env == spec["api_key_env"] else "the configured key variable"
            return (
                f"No {spec['label']} API key. Save one with `fhl login {service}`, or set {hint}.\n"
                "Other ways: `fhl login chatgpt` (ChatGPT plan), `fhl login openai`, `fhl login anthropic`."
            )
    if mode == "none" or name == providers.CHAT:
        return None
    if base != prov.api_base.rstrip("/"):
        return None
    if name == providers.RESPONSES and mode in ("auto", "chatgpt") and auth.Store().has_login():
        return None  # (only OpenAI's own address gets the sign-in: agent.plan_signs)
    if mode in ("auto", "api_key") and providers.api_key(env):
        return None
    if name == providers.ANTHROPIC:
        hint = "ANTHROPIC_API_KEY" if env == "ANTHROPIC_API_KEY" else "the configured key variable"
        return (
            f"No Anthropic API key. Save one with `fhl login anthropic`, or set {hint}.\n"
            "(Claude subscriptions cannot be used; Claude models need an API key.)"
        )
    if mode == "chatgpt":
        return "Not signed in with ChatGPT. Run `fhl login chatgpt`."
    hint = env if env == "OPENAI_API_KEY" else "the configured key variable"
    return (
        "Not signed in. One of these sets fhl up:\n"
        "  fhl login chatgpt     sign in with ChatGPT (uses your Plus or Pro plan)\n"
        f"  fhl login openai      save an OpenAI API key (or set {hint})\n"
        "  fhl login anthropic   save an Anthropic API key and use Claude models"
    )


def models_cache() -> dict[str, Any]:
    try:
        data = json.loads((auth.cache_home() / "models.json").read_text(encoding="utf-8"))
    except FileNotFoundError, ValueError:
        return {}
    # An unversioned cache mixed every host's entry for a model ID and cannot tell where a value came from.
    return data if isinstance(data, dict) and data.get("schema") == CACHE_SCHEMA else {}


def _cache_root(cache: dict[str, Any] | None) -> dict[str, Any]:
    if cache is None:
        return models_cache()
    return cache if isinstance(cache, dict) and cache.get("schema") == CACHE_SCHEMA else {}


def _service_layers(root: dict[str, Any]) -> list[dict[str, Any]]:
    """Cached model-list entries, catalog entries and bundled metadata, each keyed by service then model."""
    listed: dict[str, Any] = {}
    raw = root.get("services")
    if isinstance(raw, dict):
        for service, data in raw.items():
            if isinstance(service, str) and isinstance(data, dict) and isinstance(data.get("models"), dict):
                listed[service] = data["models"]
    catalog: dict[str, Any] = {}
    raw = root.get("catalog")
    services = raw.get("services") if isinstance(raw, dict) else None
    if isinstance(services, dict):
        catalog = {k: v for k, v in services.items() if isinstance(k, str) and isinstance(v, dict)}
    return [listed, catalog, modelmetadata.bundled_services()]


def _lookup_names(model: str) -> list[str]:
    raw = str(model or "")
    plain = raw.split("@", 1)[0]
    bm = base_model(raw)
    bare = plain.rsplit("/", 1)[-1].split(":", 1)[0]
    return list(dict.fromkeys(n for n in (raw, plain, bm, bm.lower(), bare, bare.lower(), plain.lower()) if n))


def _clear_pricing_cache() -> None:
    from fhl.runtime import agent as runtime_agent

    runtime_agent._models_json.cache_clear()


def refresh_models(
    token: str | None, api_base: str, api_format: str = providers.RESPONSES, timeout: float = 60
) -> list[dict[str, Any]]:
    """Fetch the model list with its metadata (context windows) and cache it under this service."""
    if api_format == providers.ANTHROPIC:
        # One page is enough for discovery; following pagination could issue unbounded requests.
        key = token if token is not None else providers.api_key(providers.Anthropic.api_key_env)
        models = anthropic.list_models(key or "", api_base, timeout=timeout)
    else:
        data = auth.get_json(f"{api_base.rstrip('/')}/models", token, timeout=timeout)
        models = data.get("models") or [
            {
                "slug": m.get("id"),
                "display_name": m.get("name") or m.get("display_name"),
                "context_window": (
                    m.get("context_window")
                    or m.get("context_length")
                    or m.get("max_model_len")
                    or m.get("input_token_limit")
                    or (m.get("top_provider") or {}).get("context_length")
                ),
            }
            for m in data.get("data") or []
            if isinstance(m, dict)
        ]
    with _settings_lock():
        cache = models_cache()
        services = cache.get("services")
        services = dict(services) if isinstance(services, dict) else {}
        service = modelmetadata.service_key(api_base) or "default"
        current = services.get(service)
        current = current if isinstance(current, dict) else {}
        stored = current.get("models")
        known = dict(stored) if isinstance(stored, dict) else {}
        for m in models:
            if not m.get("slug"):
                continue
            existing = known.get(m["slug"])
            prev = existing if isinstance(existing, dict) else {}
            known[m["slug"]] = {
                **prev,
                **{
                    k: m.get(k)
                    for k in (
                        "display_name",
                        "context_window",
                        "visibility",
                        "input_modalities",
                    )
                    if m.get(k) is not None
                },
            }
        services[service] = {"fetched": time.time(), "models": known}
        _atomic_write_json(
            auth.cache_home() / "models.json",
            {**cache, "schema": CACHE_SCHEMA, "fetched": time.time(), "services": services},
        )
    _clear_pricing_cache()
    return models


def _catalog_price(cost: Any, tiers: bool = True) -> dict[str, Any] | None:
    if not (
        isinstance(cost, dict)
        and isinstance(cost.get("input"), (int, float))
        and isinstance(cost.get("output"), (int, float))
    ):
        return None
    inp = float(cost["input"]) / 1e6
    read, write = cost.get("cache_read"), cost.get("cache_write")
    price: dict[str, Any] = {
        "input": inp,
        "cached_input": float(read) / 1e6 if isinstance(read, (int, float)) else 0.0,
        "cache_write": float(write) / 1e6 if isinstance(write, (int, float)) else inp,
        "output": float(cost["output"]) / 1e6,
    }
    steps = [
        t
        for t in cost.get("tiers") or []
        if isinstance(t, dict)
        and isinstance(t.get("tier"), dict)
        and t["tier"].get("type") == "context"
        and isinstance(t["tier"].get("size"), int)
    ]
    long = _catalog_price(steps[0], tiers=False) if tiers and len(steps) == 1 else None
    if long:
        price.update(long=long, long_above=steps[0]["tier"]["size"])
    return price


def catalog_prices(raw: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """One price for each model name in the catalog, preferring the maker's own listing over resellers."""
    offers: dict[str, list[tuple[bool, str]]] = {}
    for pid, prov in raw.items():
        models = prov.get("models") if isinstance(prov, dict) else None
        for slug, info in models.items() if isinstance(models, dict) else ():
            price = _catalog_price(info.get("cost")) if isinstance(info, dict) else None
            if not price:
                continue
            maker = str(info.get("canonical_model_id") or "").partition("/")[0] == str(pid)
            for key in dict.fromkeys((str(slug), str(slug).rsplit("/", 1)[-1])):
                offers.setdefault(key, []).append((maker, json.dumps(price, sort_keys=True)))
    prices = {}
    for key, found in offers.items():
        asked = [price for maker, price in found if maker] or [price for _, price in found]
        prices[key] = json.loads(max(dict.fromkeys(asked), key=asked.count))
    return prices


def sync_catalog(url: str | None = None, timeout: float = 15.0) -> int:
    """Sync model context windows and per-token pricing from an external JSON catalog (default: models.dev/api.json)
    into models.json, grouped by service. Returns the number of updated service-model entries; returns 0 if
    catalog sync is disabled."""
    settings = load_settings()
    target = url if url is not None else settings.get("model_catalog_url", DEFAULT_CATALOG_URL)
    if not target:
        return 0
    raw = auth.get_json(str(target), timeout=timeout)
    if not isinstance(raw, dict):
        return 0
    services = modelmetadata.build_services(raw)
    efforts = modelmetadata.build_efforts(raw)
    prices = catalog_prices(raw)
    for provider_name, prov in sorted(raw.items()):
        if not isinstance(prov, dict):
            continue
        models = prov.get("models")
        if not isinstance(models, dict):
            continue
        service = modelmetadata.service_key(prov.get("api"), fallback=str(provider_name))
        if not service:
            continue
        target_models = services.setdefault(service, {})
        exact = set(models)
        for slug, info in models.items():
            if not isinstance(slug, str) or not isinstance(info, dict):
                continue
            entry: dict[str, Any] = {}
            if info.get("name"):
                entry["display_name"] = str(info["name"])
            bare = slug.rsplit("/", 1)[-1]
            keys = [slug] if not bare or bare == slug or bare in exact else [slug, bare]
            for key in keys:
                priced = dict(entry)
                price = prices.get(key) or prices.get(slug) or prices.get(bare)
                if price:
                    priced["pricing"] = dict(price)
                if priced:
                    target_models.setdefault(key, {}).update(priced)
    services = {service: models for service, models in services.items() if models}
    count = sum(len(models) for models in services.values())
    if not services:
        return 0
    with _settings_lock():
        cache = models_cache()
        _atomic_write_json(
            auth.cache_home() / "models.json",
            {
                **cache,
                "schema": CACHE_SCHEMA,
                "catalog_synced": time.time(),
                "catalog": {"synced": time.time(), "services": services},
                "efforts": efforts or cache.get("efforts") or {},
            },
        )
    _clear_pricing_cache()
    return count


CATALOG_TTL_S = 24 * 3600  # prices and windows of new models arrive within a day
CATALOG_RETRY_S = 3600  # offline or blocked: not asked again at every start
CATALOG_AUTO = True  # off in tests: nothing there may reach the network
_catalog_lock = threading.Lock()
_catalog_job: threading.Thread | None = None


def catalog_due() -> bool:
    """Whether the catalog is due: enabled, older than a day, and not tried unsuccessfully within an hour."""
    if os.environ.get("FHL_NO_CATALOG_SYNC"):
        return False
    if not load_settings().get("model_catalog_url", DEFAULT_CATALOG_URL):
        return False
    cache, now = models_cache(), time.time()

    def since(key: str) -> float:
        value = cache.get(key)
        return now - float(value) if isinstance(value, (int, float)) else now

    return since("catalog_synced") > CATALOG_TTL_S and since("catalog_tried") > CATALOG_RETRY_S


def sync_catalog_later() -> threading.Thread | None:
    """Sync the catalog in the background where due; a failure is silent and waits an hour."""
    global _catalog_job
    with _catalog_lock:
        if not CATALOG_AUTO or (_catalog_job and _catalog_job.is_alive()) or not catalog_due():
            return None

        def work() -> None:
            try:
                done = sync_catalog(timeout=10)
            except Exception:  # noqa: BLE001  (offline, blocked or not JSON)
                done = 0
            if not done:
                try:
                    with _settings_lock():
                        cache = models_cache()
                        _atomic_write_json(
                            auth.cache_home() / "models.json",
                            {**cache, "schema": CACHE_SCHEMA, "catalog_tried": time.time()},
                        )
                except OSError:
                    pass

        _catalog_job = threading.Thread(target=work, name="fhl-catalog", daemon=True)
        _catalog_job.start()
        return _catalog_job


def models_stale() -> bool:
    return time.time() - float(models_cache().get("fetched") or 0) > MODELS_TTL_S


def context_window(model: str, *, api_base: Any = None, cache: dict[str, Any] | None = None) -> int | None:
    root = _cache_root(cache)
    names = _lookup_names(model)
    layers = _service_layers(root)
    # Successfully fetched lists and catalog entries describe the configured service; the hand-maintained table is
    # still preferred over the offline bundle, as before.
    for table in layers[:2]:
        entry = modelmetadata.service_lookup(table, api_base, names)
        window = modelmetadata.clean(entry).get("context_window")
        if window:
            return window
    for name in names:
        if name in CONTEXT_WINDOWS:
            return CONTEXT_WINDOWS[name]
    entry = modelmetadata.service_lookup(layers[2], api_base, names)
    window = modelmetadata.clean(entry).get("context_window")
    if window:
        return window
    for name in names:
        entry = modelmetadata.lookup(name)
        if entry.get("context_window"):
            return int(entry["context_window"])
    return None


def model_name(model: str, *, api_base: Any = None, cache: dict[str, Any] | None = None) -> str:
    """The model's display name from the cached model lists or catalog, else its ID."""
    root = _cache_root(cache)
    names = _lookup_names(model)
    for table in _service_layers(root):
        entry = modelmetadata.service_lookup(table, api_base, names)
        name = entry.get("display_name") if isinstance(entry, dict) else None
        if isinstance(name, str) and name.strip():
            return name.strip()
    return model


def model_metadata(model: str, *, api_base: Any = None, cache: dict[str, Any] | None = None) -> dict[str, Any]:
    root = _cache_root(cache)
    raw = str(model or "")
    plain = raw.split("@", 1)[0]
    bm = base_model(raw)
    bare = plain.rsplit("/", 1)[-1].split(":", 1)[0]
    names = [n for n in dict.fromkeys((bare.lower(), bare, bm.lower(), bm, plain.lower(), plain, raw)) if n]
    metadata: dict[str, Any] = {}
    for name in names:
        metadata.update(modelmetadata.lookup(name))
    lookup_names = list(reversed(names))
    for table in reversed(_service_layers(root)):
        metadata.update(modelmetadata.clean(modelmetadata.service_lookup(table, api_base, lookup_names)))
    window = context_window(model, api_base=api_base, cache=root)
    if window:
        metadata["context_window"] = window
    return modelmetadata.clean(metadata)


def new_config(
    cwd: Path, *, interactive: bool, overrides: dict[str, Any] | None = None, settings: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The config.json a session started in *cwd* now would get: the settings, the gateway's route, the overrides."""
    if settings is None:
        settings = load_settings()
    ov = overrides or {}
    gw = settings.get("gateway")
    gw = gw if isinstance(gw, dict) and gw.get("api_base") else None
    if ov.get("api_format"):
        gw = None
    route = None
    if gw:
        model = str(ov.get("model") or settings.get("model") or DEFAULT_MODEL)
        route = {"model": model, **gateway_route(model, gw)}
    explicit_api_format = (route or {}).get("api_format") or ov.get("api_format") or settings.get("api_format")
    default_extra: dict[str, Any] = {}
    if not explicit_api_format:
        service = default_service()
        default_extra = {
            "api_format": SERVICES[service]["api_format"],
            **service_settings(service),
        }
    name = explicit_api_format or default_extra["api_format"]
    prov = providers.get(name)
    config: dict[str, Any] = {
        "api_format": name,
        "model": DEFAULT_MODELS.get(name),
        "reasoning_effort": DEFAULT_CONFIG["reasoning_effort"],
        "workdir": str(cwd),
        "auth": "auto",
        "api_key_env": None,
        "retry_budget_s": RETRY_BUDGET_S,
    }
    if prov.api_base:
        config["api_base"] = prov.api_base
    config.update(default_extra)
    same = bool(route) or not explicit_api_format or (settings.get("api_format") or default_api_format()) == name
    config.update({k: v for k, v in settings.items() if k in USER_SETTINGS and (same or k not in API_FORMAT_SETTINGS)})
    config.update(route or {})
    if (
        not route
        and "api_key_env" not in settings
        and "api_key_env" not in ov
        and config.get("api_key_env")
        and config["api_key_env"] == default_extra.get("api_key_env")
        and str(config.get("api_base") or "").rstrip("/") != str(default_extra.get("api_base") or "").rstrip("/")
        and not preset_owns_key(name, config.get("api_base"), config["api_key_env"])
    ):
        # A preset's key variable belongs to the presets that use that variable; a custom address must name its own key.
        config["api_key_env"] = None
    if interactive:
        config.update(max_turns=None, reasoning_summary="auto")  # no turn cap: the person can interrupt any time
        # Someone is watching: tell them what is happening unless they said no. Headless runs keep the runtime's off.
        config.setdefault("progress_updates", True)
    config["gateway"] = gw
    config["connection_id"] = settings.get("active_connection") or "current"
    config["model_defaults"] = {
        k: ov.get(k, config.get(k))
        for k in (
            "reasoning_effort",
            "context_window",
            "max_output_tokens",
            "image_max_bytes",
            "request_extra",
            "service_tier",
        )
    }
    previous_model = str(config.get("model") or "")
    model = str(ov.get("model") or config.get("model") or "")
    config.update(model_changes({**config, **ov}, model, previous_model=previous_model))
    config.update(ov)
    config.setdefault(
        "context_window",
        context_window(str(config["model"]), api_base=config.get("api_base")) if config.get("model") else None,
    )
    if config.get("reasoning_effort") != "persistent":
        config["reasoning_effort"] = fit_effort(config.get("reasoning_effort"), model_efforts(config))
    # Last, once the address is settled: the provider's own key only goes to the provider's own address.
    config["api_key_env"] = providers.api_key_env(
        config, providers.get(config.get("api_format") or default_api_format())
    )
    return config
