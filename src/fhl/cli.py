"""Command line entry point: the interactive session, headless runs and the subcommands."""

import argparse
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from importlib.metadata import version as package_version
from pathlib import Path
from typing import Any, cast

from fhl.runtime import auth, providers
lazy from fhl import bundled, safepath
lazy from fhl import config as fhl_config
lazy from fhl.runtime import agent as runtime
lazy from fhl.runtime import sessionconfig

DIST = "fhl"  # the distribution name; the command and the package are called fhl
SOURCE = "git+https://github.com/tds333/fhl"  # what install.sh and the pip fallback in cmd_update use
CHECK_MODEL = "gpt-6.1-sol"  # live checks use this model by default, not the benchmark model (gpt-6-astra)
# `fhl login <service>` saves an API key under the variable the provider reads it from.
KEY_SERVICES = {
    "openai": ("OpenAI", providers.RESPONSES, "OPENAI_API_KEY"),
    "anthropic": ("Anthropic", providers.ANTHROPIC, "ANTHROPIC_API_KEY"),
    "openrouter": ("OpenRouter", providers.CHAT, "OPENROUTER_API_KEY"),
    "aimlapi": ("AI/ML API", providers.CHAT, "AIMLAPI_API_KEY"),
    "opencode-go": ("OpenCode Go", providers.CHAT, "OPENCODE_API_KEY"),
    "opencode-zen": ("OpenCode Zen", providers.CHAT, "OPENCODE_API_KEY"),
    "gemini": ("Google Gemini", providers.CHAT, "GEMINI_API_KEY"),
    "deepseek": ("DeepSeek", providers.CHAT, "DEEPSEEK_API_KEY"),
    "kimi": ("Moonshot Kimi", providers.CHAT, "MOONSHOT_API_KEY"),
    "kimi-cn": ("Moonshot Kimi (CN)", providers.CHAT, "MOONSHOT_API_KEY"),
    "qwen": ("Alibaba Qwen", providers.CHAT, "DASHSCOPE_API_KEY"),
    "qwen-cn": ("Alibaba Qwen (CN)", providers.CHAT, "DASHSCOPE_API_KEY"),
    "zai": ("Z.ai GLM", providers.CHAT, "ZAI_API_KEY"),
    "zhipu": ("Zhipu GLM (CN)", providers.CHAT, "ZHIPU_API_KEY"),
    "minimax": ("MiniMax", providers.CHAT, "MINIMAX_API_KEY"),
    "minimax-cn": ("MiniMax (CN)", providers.CHAT, "MINIMAX_API_KEY"),
    "xai": ("xAI", providers.CHAT, "XAI_API_KEY"),
    "groq": ("Groq", providers.CHAT, "GROQ_API_KEY"),
    "mistral": ("Mistral", providers.CHAT, "MISTRAL_API_KEY"),
    "bedrock": ("Amazon Bedrock", providers.ANTHROPIC, "AWS_BEARER_TOKEN_BEDROCK"),
    "bedrock-openai": ("Bedrock (OpenAI API)", providers.CHAT, "AWS_BEARER_TOKEN_BEDROCK"),
    "azure": ("Azure OpenAI", providers.RESPONSES, "AZURE_OPENAI_API_KEY"),
    "azure-claude": ("Azure Foundry Claude", providers.ANTHROPIC, "ANTHROPIC_FOUNDRY_API_KEY"),
}
UNTRUSTED_HEADLESS = (
    "This folder is not trusted, so its AGENTS.md and project skills are left out. To load them, "
    "run `fhl` here once and trust the folder."
)
CHECK_TASK = (
    "This is a connectivity check of the fhl harness. Call the bash tool with command "
    "'echo fhl-check && cat check_token.txt' right now, then reply with its output."
)


def reasoning_round_trip(token: str, model: str, api_base: str) -> tuple[bool, str]:
    """Two direct calls: one that needs some reasoning, then one that sends its encrypted reasoning back."""
    import urllib.request

    def call(items: list[dict[str, Any]]) -> dict[str, Any]:
        body = {
            "model": model,
            "instructions": "You are a careful assistant.",
            "store": False,
            "stream": True,
            "reasoning": {"effort": "high"},
            "include": ["reasoning.encrypted_content"],
            "input": items,
        }
        req = urllib.request.Request(
            f"{api_base.rstrip('/')}/responses",
            data=json.dumps(body).encode(),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}",
                "User-Agent": runtime.Agent.user_agent,
            },
        )
        with urllib.request.urlopen(req, timeout=300) as resp:
            return runtime.read_stream(resp)

    def user(text: str) -> dict[str, Any]:
        return {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}

    items = [
        user(
            "A train leaves at 09:47 and arrives at 14:12; a second leg takes 2h55m after a 38-minute wait. "
            "At what time does the trip end? Answer with the time only."
        )
    ]
    first = call(items)
    kept = [
        {k: it[k] for k in ("type", "id", "summary", "encrypted_content") if k in it}
        for it in first.get("output", [])
        if it.get("type") == "reasoning" and it.get("encrypted_content")
    ]
    if not kept:
        return False, "no encrypted reasoning item was returned"
    answer = [
        {"type": "message", "role": "assistant", "content": it.get("content", [])}
        for it in first["output"]
        if it.get("type") == "message"
    ]
    second = call(items + kept + answer + [user("Add 1 hour 5 minutes to that. Time only.")])
    return second.get("status") == "completed", f"{len(kept)} item(s) returned and accepted on the next request"


def plan_line() -> str:
    return f"Using ChatGPT plan · Manage usage: {auth.USAGE_URL}"


def read_secret(prompt: str) -> str:
    """A key typed without echo, or the first line of a pipe; never an argument, which the shell would record."""
    if sys.stdin.isatty():
        import getpass

        return getpass.getpass(prompt).strip()
    return sys.stdin.readline().strip()


def key_target(args: argparse.Namespace) -> tuple[str, str | None, str] | None:
    """What `login`/`logout` act on when it is an API key: (label, API format or None, variable name)."""
    if args.api_key_env:
        return args.api_key_env, None, args.api_key_env
    return KEY_SERVICES.get(args.service)


def save_key(
    label: str,
    api_format: str | None,
    name: str,
    key: str,
    default: bool = False,
    service: str | None = None,
    places: dict[str, str] | None = None,
    model: str | None = None,
) -> tuple[list[str], bool]:
    """Save an API key under *name* in auth.json (nowhere else) and, for a service, create or update its saved
    connection so it is the one new sessions use. Returns what to tell the person, and a legacy default flag."""
    store = auth.Store()
    store.set_api_key(name, key)
    said = [
        (
            f"Saved in {store.path} (only your account can read it). It is used when "
            f"{name} is not set in the environment."
        )
    ]
    if api_format is None:
        return said + [f'Name it in the settings that use it: "api_key_env": "{name}".'], False
    extra = fhl_config.service_settings(service or "", places, model)
    if service == "openai":
        extra["auth"] = "api_key"
    dropped = fhl_config.set_default_api_format(api_format, extra, connection_name=label)
    said.append(
        f"New sessions use {label}"
        + (
            f" (removed the previous connection's {', '.join(dropped)} from {fhl_config.settings_path()})."
            if dropped
            else "."
        )
    )
    return said, False


def read_line(prompt: str, offered: str = "") -> str:
    """A line typed at a terminal, or *offered* when nothing is typed or nobody is there to type it."""
    if not sys.stdin.isatty():
        return offered
    print(f"{prompt} [{offered}]: " if offered else f"{prompt}: ", end="", flush=True)
    return sys.stdin.readline().strip() or offered


def ask_places(args: argparse.Namespace, label: str) -> dict[str, str] | None:
    """The places the service's address leaves open, from the flags or typed at a terminal; None (said why) when one
    is missing or malformed."""
    places: dict[str, str] = {}
    for place, offered in ({} if args.api_key_env else fhl_config.service_places(args.service)).items():
        places[place] = (getattr(args, place, None) or read_line(f"{label} {place}", offered)).strip()
        problem = fhl_config.place_problem(place, places[place])
        if problem:
            print(problem + (f" Pass --{place}." if not places[place] else ""), file=sys.stderr)
            return None
    return places


def login_key(args: argparse.Namespace, label: str, api_format: str | None, name: str) -> int:
    preset = {} if args.api_key_env else fhl_config.SERVICES.get(args.service) or {}
    model = None
    try:
        places = ask_places(args, label)
        if places is None:
            return 1
        if preset.get("deployment"):
            model = (args.deployment or read_line(f"{label} deployment name", str(preset.get("model") or ""))).strip()
    except KeyboardInterrupt:
        print()
        return 1
    try:
        key = ""
        shared = fhl_config.shared_key(args.service or "")
        if shared:
            other_label, other_env, existing = shared
            if sys.stdin.isatty():
                use = read_line(f"Use the {other_label} key ({other_env}) for {label}?", "yes")
                if use.strip().lower() in ("", "y", "yes"):
                    key = existing
            else:
                key = sys.stdin.readline().strip() or existing
        if not key:
            key = read_secret(f"{label} API key (not shown): ")
    except EOFError, KeyboardInterrupt:
        print()
        return 1
    if not key:
        print("No key given; nothing was saved.", file=sys.stderr)
        return 1
    said, other_default = save_key(
        label, api_format, name, key, default=args.default, service=args.service, places=places, model=model
    )
    print("\n".join(said))
    if other_default:
        extra = fhl_config.service_settings(args.service or "", places, model)
        flags = (
            f"--api-format {api_format}"
            + (f" --api-base {extra['api_base']} --api-key-env {name}" if extra.get("api_base") else "")
            + (f" --model {extra['model']}" if preset.get("deployment") else "")
        )
        print(f"Use it with `fhl {flags}`, or make it the default: `fhl login {args.service} --default`.")
    return 0


def remote_sign_in(port: int = auth.DEFAULT_PORT) -> str | None:
    """On a machine reached over SSH, or in a container, the browser that signs in is on another computer, and the
    sign-in ends at 127.0.0.1 on this one, which that browser cannot reach. What to do about it, or None here."""
    if os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"):
        return (
            f"This is a remote machine: the sign-in ends at 127.0.0.1:{port} here. Forward that port from "
            f"your own computer first (ssh -L {port}:127.0.0.1:{port} <this host>), then open the link there."
        )
    if Path("/.dockerenv").exists() or Path("/run/.containerenv").exists():
        return (
            f"This is a container: the sign-in ends at 127.0.0.1:{port} inside it, which your browser cannot "
            "reach. Sign in on your own machine instead (see docs/container.md), or publish the port."
        )
    return None


def login_custom(args: argparse.Namespace) -> int:
    """Create or update a saved connection for a custom server or gateway from --api-format / --api-base."""
    from urllib.parse import urlsplit

    from fhl import connections

    api_format = getattr(args, "api_format", None) or providers.CHAT
    api_base = getattr(args, "api_base", None)
    if not api_base:
        print("--api-base is required for a custom server or gateway.", file=sys.stderr)
        return 1
    try:
        base = connections.endpoint(api_base)
    except connections.ConnectionRequestError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    parsed = urlsplit(base)
    default_name = f"{parsed.hostname}:{parsed.port}" if parsed.port else str(parsed.hostname or base)
    chosen_name = getattr(args, "name", None)
    name = chosen_name.strip() if isinstance(chosen_name, str) and chosen_name.strip() else default_name
    loopback = parsed.hostname in ("127.0.0.1", "localhost", "::1")
    env = getattr(args, "api_key_env", None)
    if not env and not loopback:
        print("Use --api-key-env NAME for a remote server or gateway.", file=sys.stderr)
        return 1
    key = ""
    if env:
        try:
            key = read_secret(f"{name} API key (not shown): ")
        except EOFError, KeyboardInterrupt:
            print()
            return 1
        if not key and not providers.api_key(env):
            print("No key given; nothing was saved.", file=sys.stderr)
            return 1
    config = {
        "api_format": api_format,
        "api_base": base,
        "model": getattr(args, "model", None) or fhl_config.DEFAULT_MODELS.get(api_format),
        **({"auth": "none"} if not env else {"api_key_env": env, "auth": "api_key"}),
    }
    try:
        connections.mutate({"operation": "save", "name": name, "config": config, "default": True}, custom_login=True)
    except connections.ConnectionRequestError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if env and key:
        auth.Store().set_api_key(env, key)
    print(f"Connection {name} saved; new sessions use it.")
    return 0


def login_list() -> int:
    print("Choose how to sign in (`fhl login <service>`; an API key is asked for, never an argument):")
    print(f"  {'chatgpt':<15} ChatGPT sign-in (your ChatGPT plan; opens the browser)")
    for name, (label, _api_format, env) in KEY_SERVICES.items():
        print(f"  {name:<15} {label} (saved as {env})")
    print(
        "Custom server or gateway: fhl login --api-base URL --api-format FORMAT --model ID [--name NAME] [--api-key-env NAME]"
    )
    print("Key for a connection in config.json: fhl login --api-key-env NAME")
    return 0


def cmd_login(args: argparse.Namespace) -> int:
    if getattr(args, "api_base", None) or getattr(args, "api_format", None):
        if getattr(args, "service", None):
            print("Choose either a service preset or --api-format/--api-base.", file=sys.stderr)
            return 1
        return login_custom(args)
    if not getattr(args, "service", None) and not getattr(args, "api_key_env", None):
        return login_list()
    target = key_target(args)
    if target:
        return login_key(args, *target)
    store = auth.Store()
    hint = remote_sign_in(args.port)
    if hint:
        print(hint, file=sys.stderr)
    try:
        acct, first = auth.login(
            store,
            new_account=args.new_account,
            port=args.port,
            open_browser=(lambda url: None) if args.no_browser or hint else None,
        )
    except auth.AuthError as exc:
        print(f"Sign-in failed: {exc}", file=sys.stderr)
        return 1
    print(f"Signed in with ChatGPT as {acct.get('email') or acct['subject']}.")
    if not acct.get("plan_usage"):
        print(
            "Plan usage was not granted, so fhl cannot use your ChatGPT plan with this sign-in. Run "
            "`fhl login chatgpt` again and allow it, or use your own API key (`fhl login openai`)."
        )
        return 1
    if first:
        print(
            "\nYou're using your ChatGPT plan\n"
            "fhl's requests count toward your ChatGPT plan usage. You can cap fhl's weekly share or check "
            f"your usage at {auth.USAGE_URL}\n"
        )
    print(plan_line())
    fhl_config.set_default_api_format(providers.RESPONSES, {"auth": "chatgpt"}, connection_name="ChatGPT sign-in")
    return 0


def logout_key(store: auth.Store, env: str, label: str) -> int:
    from fhl import connections

    used_by = connections.key_references(env)
    if used_by:
        print(
            f"Kept the saved {env} API key: still used by {', '.join(used_by)}. "
            "Remove those connections before removing the key."
        )
        return 0
    print(f"Removed the saved {label} API key." if store.set_api_key(env, None) else f"No {label} API key is saved.")
    return 0


def logout_chatgpt(store: auth.Store) -> int:
    active = store.active()
    if not active or not active.get("refresh_token"):
        print("Not signed in.")
        return 0
    if auth.logout(store):
        print("Signed out; the refresh token was revoked.")
    else:
        print(
            "Signed out locally, but revocation could not be confirmed. To be sure, disconnect fhl in ChatGPT "
            "Settings > Security and login > Sign in with ChatGPT."
        )
    return 0


def logout_connection(store: auth.Store, cid: str, profile: dict[str, Any]) -> int:
    from fhl import connections

    raw = profile.get("config")
    config: dict[str, Any] = raw if isinstance(raw, dict) else {}
    name = str(profile.get("name") or cid)
    envs = connections.key_references_for(config)
    sign_in = connections.uses_sign_in(config)
    connections.remove(cid)
    print(f"Removed connection {name}.")
    if sign_in and not connections.sign_in_referenced():
        logout_chatgpt(store)
    for env in envs:
        used_by = connections.key_references(env)
        if used_by:
            print(f"Kept the saved {env} API key: still used by {', '.join(used_by)}.")
        elif store.set_api_key(env, None):
            print(f"Removed the saved {env} API key.")
            if os.environ.get(env):
                print(f"{env} is still set in the environment and stays in use.")
    return 0


def logout_list(store: auth.Store) -> int:
    from fhl import connections

    profiles = fhl_config.load_settings().get("connections")
    profiles = profiles if isinstance(profiles, dict) else {}
    entries: list[tuple[str, str, str]] = []
    referenced: set[str] = set()
    has_sign_in_connection = False
    for cid, profile in profiles.items():
        if not isinstance(profile, dict) or not isinstance(profile.get("config"), dict):
            continue
        config = profile["config"]
        envs = connections.key_references_for(config)
        referenced.update(envs)
        sign_in = connections.uses_sign_in(config)
        has_sign_in_connection = has_sign_in_connection or sign_in
        detail = "ChatGPT sign-in" if sign_in else (f"uses {', '.join(envs)}" if envs else "no API key")
        entries.append((cid, str(profile.get("name") or cid), detail))
    active = store.active()
    if active and active.get("refresh_token") and not has_sign_in_connection:
        entries.append(("chatgpt", "ChatGPT sign-in", str(active.get("email") or "")))
    orphan_keys = [name for name in sorted(store.api_keys()) if name not in referenced]
    if not entries and not orphan_keys:
        print("Nothing to remove: no saved connection, no ChatGPT sign-in and no saved API key.")
        return 0
    if entries:
        print("Saved connections (remove one with `fhl logout <key or name>`):")
        for cid, label, detail in entries:
            print(f"  {cid}  {label}" + (f" · {detail}" if detail else ""))
    if orphan_keys:
        print("Saved API keys without a connection (`fhl logout --api-key-env NAME`):")
        for name in orphan_keys:
            print(f"  {name}")
    return 0


def cmd_logout(args: argparse.Namespace) -> int:
    store = auth.Store()
    if args.api_key_env:
        return logout_key(store, args.api_key_env, args.api_key_env)
    service = getattr(args, "service", None)
    if not service:
        return logout_list(store)
    profiles = fhl_config.load_settings().get("connections")
    profiles = profiles if isinstance(profiles, dict) else {}
    from fhl import connections

    matches = connections.matches(profiles, service)
    if matches:
        if len(matches) > 1:
            print(
                f"More than one connection matches {service!r}: "
                + ", ".join(f"{cid} ({profiles[cid].get('name')})" for cid in matches),
                file=sys.stderr,
            )
            return 1
        return logout_connection(store, matches[0], profiles[matches[0]])
    if service == "chatgpt" and not connections.sign_in_referenced():
        return logout_chatgpt(store)
    if service in KEY_SERVICES:
        label, _api_format, env = KEY_SERVICES[service]
        return logout_key(store, env, label)
    names = ", ".join(sorted(profiles)) or "(none)"
    print(f"No saved connection named {service!r}. Available connections: {names}.", file=sys.stderr)
    return 1


def new_session_connection(settings: dict[str, Any]) -> str:
    """What new sessions use, in words: the active connection's name, or the service or host at its address."""
    from urllib.parse import urlsplit

    from fhl import connections

    gw = settings.get("gateway")
    if isinstance(gw, dict) and gw.get("api_base"):
        model = str(settings.get("model") or fhl_config.DEFAULT_MODEL)
        route = fhl_config.gateway_route(model, gw)
        name = providers.API_FORMAT_NAMES.get(route["api_format"], route["api_format"])
        return f"{name} (through the gateway in config.json)"
    raw_name = settings.get("api_format")
    name = str(raw_name or fhl_config.default_api_format())
    try:
        prov = providers.get(name)
    except ValueError:
        return name
    default_base = fhl_config.service_settings(fhl_config.default_service()).get("api_base") if not raw_name else None
    base = str(settings.get("api_base") or default_base or prov.api_base).rstrip("/")
    profiles = settings.get("connections")
    profile = profiles.get(settings.get("active_connection")) if isinstance(profiles, dict) else None
    if isinstance(profile, dict) and isinstance(profile.get("name"), str):
        label = profile["name"].strip()
        try:
            same = connections.identity(profile.get("config") or {}) == connections.identity(settings)
        except ValueError:
            same = False
        if label and label != "Current connection" and same:
            return label
    service = fhl_config.service_of(name, base)
    if service:
        return fhl_config.SERVICES[service]["label"]
    if base and base != str(prov.api_base or "").rstrip("/"):
        return urlsplit(base).netloc or base
    return providers.API_FORMAT_NAMES.get(name, name)


def cmd_status(args: argparse.Namespace) -> int:
    """Every credential fhl could use, without showing any of them."""
    import os

    store = auth.Store()
    acct = store.active()
    signed_in = bool(acct and acct.get("refresh_token"))
    if signed_in:
        print(f"Signed in with ChatGPT as {acct.get('email') or acct['subject']}")
        if acct.get("plan_usage"):
            print(plan_line())
        else:
            print("Plan usage is not enabled for this sign-in; run `fhl login chatgpt` again and allow it.")
        left = float(acct.get("expires_at") or 0) - time.time()
        status = f"valid for {int(left // 60)} min" if left > 0 else "expired"
        print(f"Access token: {status} (refreshed automatically)")
    else:
        print("Not signed in with ChatGPT (`fhl login chatgpt`).")
    saved = store.api_keys()
    settings = fhl_config.load_settings()
    from fhl import connections

    names = {v[2] for v in KEY_SERVICES.values()} | set(saved)
    if isinstance(settings.get("api_key_env"), str):
        names.add(settings["api_key_env"])
    gw = settings.get("gateway")
    if isinstance(gw, dict) and isinstance(gw.get("api_key_env"), str):
        names.add(gw["api_key_env"])
    profiles = settings.get("connections")
    if isinstance(profiles, dict):
        for profile in profiles.values():
            if isinstance(profile, dict) and isinstance(profile.get("config"), dict):
                try:
                    names.update(connections.key_references_for(profile["config"]))
                except AttributeError, KeyError, TypeError, ValueError:
                    continue
    found = [
        (n, "environment" if os.environ.get(n) else "saved") for n in sorted(names) if os.environ.get(n) or n in saved
    ]
    for name, where in found:
        print(f"API key {name}: {where}")
    if not found:
        print("No API keys (`fhl login openai`, `fhl login anthropic`, or the environment).")
    print(f"Default connection: {new_session_connection(settings)}")
    print(f"Credentials: {store.path}")
    return 0 if signed_in or found else 1


def cmd_models(args: argparse.Namespace) -> int:
    """The models available through the default connection (or --api-format), with whatever credential a session would."""
    from fhl import connections

    if getattr(args, "sync", False):
        try:
            count = fhl_config.sync_catalog(url=args.catalog_url or None)
        except Exception as exc:  # noqa: BLE001
            print(f"Could not sync model catalog: {exc}", file=sys.stderr)
            return 1
        if count:
            print(f"Synced {count} model entries into {auth.cache_home() / 'models.json'}.")
        else:
            print("Catalog sync is disabled (`model_catalog_url` is empty/null) or returned no entries.")
        return 0
    settings, gw = fhl_config.load_settings(), None if args.api_format else fhl_config.gateway()
    if args.api_format is None and not settings.get("api_format") and not gw:
        service = fhl_config.default_service()
        extra = fhl_config.service_settings(service)
        name = fhl_config.SERVICES[service]["api_format"]
        prov = providers.get(name)
        mine = True
        base = str(settings.get("api_base") or extra.get("api_base") or "")
        if "api_key_env" in settings:
            key_env = settings.get("api_key_env")
        else:
            inherited = extra.get("api_key_env")
            key_env = inherited if fhl_config.preset_owns_key(name, base, inherited) else None
        auth_mode = settings.get("auth") or "auto"
        env = str(providers.api_key_env({"api_base": base, "api_key_env": key_env}, prov) or "")
    else:
        default_format = settings.get("api_format") or fhl_config.default_api_format()
        name = args.api_format or default_format
        prov = providers.get(name)
        mine = default_format == name  # api_base and the key variable are its own
        gateway_env = (gw or {}).get("api_key_env")
        key_env = gateway_env or (mine and settings.get("api_key_env"))
        auth_mode = "api_key" if gw else (mine and settings.get("auth")) or "auto"
        base = str((gw or {}).get("api_base") or (mine and settings.get("api_base")) or prov.api_base)
        env = str(providers.api_key_env({"api_base": base, "api_key_env": key_env}, prov) or "")
    if not base:
        print('This API format has no default address: set "api_base" in config.json.', file=sys.stderr)
        return 1
    sign_cfg = {"api_format": name, "api_base": base, "api_key_env": key_env, "auth": auth_mode}
    try:
        if runtime.plan_signs(sign_cfg):
            # Not shortened: the server rotates the refresh token before it answers, so a refresh cut off at 5 s
            # leaves a retired token behind and the next refresh signs the person out.
            token = auth.Store().access_token()
            models = auth.list_models(token, base)
            with contextlib.suppress(Exception):  # the cache is an optimization; the list above stands
                fhl_config.refresh_models(token, base, timeout=5)
        else:
            key = None if auth_mode == "none" else providers.request_key(env)
            if auth_mode != "none" and not key and base.rstrip("/") == prov.api_base.rstrip("/"):
                print(fhl_config.credentials_problem({"api_format": name}) or f"Set {env}.", file=sys.stderr)
                return 1
            if name == providers.ANTHROPIC:
                models = [
                    {"slug": m["slug"], "name": m.get("display_name") or m["slug"]}
                    for m in fhl_config.refresh_models(key, base, name, timeout=5)
                ]
            else:
                models = auth.list_models(key, base)
    except Exception as exc:  # noqa: BLE001  (a sign-in problem, the network, a service without a model list)
        _, message = connections.discovery_error(exc)
        print(message, file=sys.stderr)
        return 1
    for m in models:
        print(m["slug"] if m["name"] == m["slug"] else f"{m['slug']}  ({m['name']})")
    return 0


def _tool_outputs(items: list[dict[str, Any]], api_format: str) -> list[str]:
    if api_format == providers.RESPONSES:
        return [str(i.get("output") or "") for i in items if i.get("type") == "function_call_output"]
    if api_format == providers.ANTHROPIC:
        return [
            str(b.get("content") or "")
            for i in items
            if i.get("role") == "user" and isinstance(i.get("content"), list)
            for b in i["content"]
            if isinstance(b, dict) and b.get("type") == "tool_result"
        ]
    return [str(i.get("content") or "") for i in items if i.get("role") == "tool"]


def cmd_check(args: argparse.Namespace) -> int:
    """Live check of a provider or the ChatGPT sign-in: model list, then a tiny agent run that streams, calls bash,
    carries reasoning and harness status messages across requests, and finishes."""
    from fhl import session as sess

    ok = True

    def report(passed: bool, text: str) -> None:
        nonlocal ok
        ok = ok and passed
        print(f"  {'✓' if passed else '✗'} {text}")

    service = getattr(args, "service", None) or ""
    try:
        preset = {**(fhl_config.SERVICES.get(service) or {}), **fhl_config.service_settings(service)}
    except ValueError as exc:  # an Azure resource: only the person can name it
        if not getattr(args, "api_base", None):
            print(f"{exc} Pass --api-base with the service's address.", file=sys.stderr)
            return 2
        preset = {k: v for k, v in (fhl_config.SERVICES.get(service) or {}).items() if k != "api_base"}
    model_arg = getattr(args, "model", None) or getattr(args, "session_model", None)
    overrides = {
        k: v
        for k, v in (
            ("api_format", getattr(args, "api_format", None) or preset.get("api_format")),
            ("api_base", getattr(args, "api_base", None) or preset.get("api_base")),
            ("api_key_env", getattr(args, "api_key_env", None) or preset.get("api_key_env")),
            ("model", model_arg or preset.get("model")),
        )
        if v
    }
    cfg = fhl_config.new_config(Path.cwd(), interactive=False, overrides=overrides)
    api_format = str(cfg.get("api_format") or providers.RESPONSES)
    store = auth.Store()
    acct = store.active()
    use_chatgpt = (
        api_format == providers.RESPONSES
        and str(cfg.get("api_base") or "").rstrip("/") == runtime.DEFAULT_CONFIG["api_base"].rstrip("/")
        and bool(acct and acct.get("refresh_token"))
        and runtime.plan_signs(cfg)
    )
    if use_chatgpt:
        assert acct is not None
        print(f"fhl {package_version('fhl')} check: Sign in with ChatGPT as {acct.get('email') or acct['subject']}")
        print(f"  {plan_line()}")
        print("  This sends a few small requests on your ChatGPT plan.")
        try:
            token = store.access_token()
            models = auth.list_models(token, runtime.DEFAULT_CONFIG["api_base"])
        except Exception as exc:  # noqa: BLE001
            report(False, f"listing models failed: {exc}")
            return 1
        slugs = [m["slug"] for m in models]
        report(bool(slugs), f"{len(slugs)} models available: {', '.join(slugs[:12]) or 'none'}")
        model = model_arg or (CHECK_MODEL if CHECK_MODEL in slugs else (slugs[0] if slugs else None))
        if not model:
            return 1
        run_cfg: dict[str, Any] = {"model": model, "reasoning_effort": args.effort, "auth": "chatgpt", "max_turns": 6}
    else:
        problem = fhl_config.credentials_problem(cfg)
        if problem:
            print(problem, file=sys.stderr)
            return 1
        base = str(cfg.get("api_base") or "")
        env = str(cfg.get("api_key_env") or "")
        try:
            key = providers.request_key(env)
        except auth.NeedLogin as exc:
            print(exc, file=sys.stderr)
            return 1
        print(f"fhl {package_version('fhl')} check: {api_format} at {base}")
        slugs = []
        try:
            listed = fhl_config.refresh_models(key or "", base, api_format)
            slugs = [str(m.get("slug")) for m in listed if m.get("slug")]
            report(bool(slugs), f"{len(slugs)} models listed (sample: {', '.join(slugs[:6]) or 'none'})")
        except Exception as exc:  # noqa: BLE001
            print(f"  · model list skipped ({exc})")
        model = str(cfg.get("model") or (slugs[0] if slugs else ""))
        if not model:
            print("Pass --model MODEL (none configured and model list returned none).", file=sys.stderr)
            return 1
        run_cfg = {**cfg, "model": model, "reasoning_effort": args.effort, "max_turns": 6}

    print(f"  model for the run: {model} (reasoning effort {args.effort})")
    events: Counter[str] = Counter()
    with tempfile.TemporaryDirectory(prefix="fhl-check-") as td:
        sdir, work = Path(td) / "session", Path(td) / "work"
        sdir.mkdir()
        work.mkdir()
        (work / "check_token.txt").write_text("ok\n", encoding="utf-8")
        (sdir / "prompt.md").write_text(bundled.read("prompt.md"), encoding="utf-8")
        (sdir / "task.md").write_text(sess.context_block(work, project=False) + CHECK_TASK + "\n", encoding="utf-8")
        sessionconfig.write(sdir, {**run_cfg, "workdir": str(work)})
        agent = runtime.Agent(sdir)
        agent.log_to_stderr = False
        agent.stream_listener = lambda kind, data: events.update([kind])
        rc = agent.run()
        meta = json.loads((sdir / ".state" / "meta.json").read_text(encoding="utf-8"))
        items = json.loads((sdir / "transcript.json").read_text(encoding="utf-8"))["items"]

    done = meta["status"] == "done"
    report(
        done,
        f"agent run: status {meta['status']} after {meta['model_calls']} model calls"
        + ("" if done else f" — {str(meta.get('finish_summary'))[:600]}"),
    )
    report(
        events["response.completed"] >= 1 and events["response.output_item.done"] >= 1,
        f"streaming: {events['response.completed']} completed responses, {sum(events.values())} events",
    )
    outputs = _tool_outputs(items, api_format)
    report(any("fhl-check" in o for o in outputs), "function tool call (bash) accepted and executed")
    if use_chatgpt:
        try:
            passed, detail = reasoning_round_trip(store.access_token(), model, runtime.DEFAULT_CONFIG["api_base"])
        except Exception as exc:  # noqa: BLE001
            passed, detail = False, f"failed: {exc}"
        report(passed, f"encrypted reasoning round trip: {detail}")
        developer = [i for i in items if i.get("role") == "developer"]
        report(
            bool(developer) and done and meta["model_calls"] >= 2,
            f"developer-role status messages accepted ({len(developer)} in the transcript)",
        )
    else:
        report(
            done and meta["model_calls"] >= 2,
            f"multi-turn tool + status round trip accepted ({meta['model_calls']} model calls)",
        )
    print(
        f"  tokens: input {meta['input_tokens']:,} (cached {meta['cached_tokens']:,}), output {meta['output_tokens']:,}"
    )
    print("All checks passed." if ok and rc == 0 else "Some checks failed.")
    return 0 if ok and rc == 0 else 1


def startup_select(title: str, rows: list[tuple[str, str]], **options: Any) -> int | None:
    """A picker shown before the session's own screen exists, in the colours of the terminal it is drawn on."""
    from fhl import style, tui
    from fhl.terminal_theme import TerminalTheme

    setting = fhl_config.load_settings().get("theme")
    if setting in style.PALETTES or not (sys.stdin.isatty() and sys.stdout.isatty()):
        return tui.select(title, rows, style=style.pt_style(style.PALETTES[style.detect(setting)]), **options)
    from prompt_toolkit.input import create_input
    from prompt_toolkit.output import create_output
    from prompt_toolkit.styles import DynamicStyle

    def changed(name: str) -> None:
        style.terminal_background = name
        tui.redraw_questions()

    pt_input, pt_output = create_input(), create_output()
    theme = TerminalTheme(pt_input, pt_output, changed)
    try:
        with pt_input.raw_mode():
            theme.set_auto(True)
            theme.refresh()
            return tui.select(
                title,
                rows,
                style=DynamicStyle(lambda: cast(Any, style.pt_style(style.PALETTES[style.detect(setting)]))),
                input=pt_input,
                output=pt_output,
                **options,
            )
    finally:
        theme.close()


def ask_trust(cwd: Path) -> bool | None:
    """The first time in a folder: whether the person trusts what is in it. None when they backed out."""
    from fhl import session

    rows = [
        ("Yes, I trust this folder", "its AGENTS.md and project skills are loaded"),
        ("No", "its AGENTS.md and project skills are left out"),
    ]
    pick = startup_select(
        "Do you trust the files in this folder?",
        rows,
        filterable=False,
        subtitle=f"{session.project_key(cwd)}\n Either way, commands run with your permissions: fhl "
        "has no sandbox. Use a container for code you do not trust.",
    )
    if pick is None:
        return None
    session.set_trust(cwd, pick == 0)
    return pick == 0


def startup_error(problem: str, code: str, as_json: bool) -> int:
    print(problem, file=sys.stderr)
    if as_json:
        print(json.dumps({"type": "result", "status": "error", "error_code": code, "summary": problem}), flush=True)
    return 2


def _without_session_trust(overrides: dict[str, Any], *, resumed: bool) -> dict[str, Any]:
    if not overrides.get("project_instructions"):
        return overrides
    if resumed:
        print("Ignored for a resumed session: --trust.", file=sys.stderr)
    return {k: v for k, v in overrides.items() if k != "project_instructions"}


def run_print(
    task: str,
    cwd: Path,
    overrides: dict[str, Any],
    as_json: bool = False,
    *,
    cont: bool = False,
    resume: str | None = None,
    fork: bool = False,
    settings: dict[str, Any] | None = None,
) -> int:
    """Headless: one task, activity on stderr, the model's final reply on stdout. With *cont* or *resume* the
    task is the next message of an earlier session; `-` reads the task from standard input."""
    from rich.console import Console

    from fhl import commands, session, ui

    if task.strip() == "-":
        task = sys.stdin.read()
    if not task.strip():
        return startup_error(
            "No task: give it after `fhl run`, or use `fhl run -` and write it to standard input.",
            "empty_task",
            as_json,
        )
    d: Path | None = None
    if resume:
        matches = session.matching_sessions(resume)
        if len(matches) != 1:
            return startup_error(
                f"No single session matches {resume!r} (see `fhl sessions --all`).",
                "session_not_unique" if matches else "session_not_found",
                as_json,
            )
        d = matches[0]
    elif cont or resume is not None:
        found = session.for_cwd(cwd, interactive_only=False)
        if found:
            d = found[0]["path"]
        else:
            print("No earlier session in this directory; starting a new one.", file=sys.stderr)
    if d is not None and fork:  # --fork: go on in a copy; the session picked stays as it was
        before = d.name
        d = session.fork(d)
        print(f"Forked {before} into {d.name}.", file=sys.stderr)
    console = Console(stderr=True, highlight=False)
    json_out = sys.stdout if as_json else None
    if d is not None:
        overrides = _without_session_trust(overrides, resumed=True)
        bound = [k for k in ("api_format", "api_base", "api_key_env") if k in overrides]
        if bound:  # a session keeps the API it was started with
            flags = ", ".join("--" + k.replace("_", "-") for k in bound)
            print(f"Ignored for a resumed session: {flags}.", file=sys.stderr)
        rc, summary = ui.run_headless(
            d,
            console=console,
            json_out=json_out,
            message=task.strip(),
            overrides={k: v for k, v in overrides.items() if k not in bound},
        )
    else:
        trusted = overrides.get("project_instructions") is True or session.trust(cwd) is True
        if not trusted and (session.project_files(cwd) or session.skills(cwd) != session.skills(cwd, project=False)):
            # Nobody is asked here, so without this line the project's instructions would just quietly be missing.
            print(UNTRUSTED_HEADLESS, file=sys.stderr)
        d = session.create(cwd, interactive=False, overrides=overrides, settings=settings)
        agent = runtime.Agent(d)
        agent.load_config()
        problem = fhl_config.credentials_problem(agent.cfg)
        if problem:  # before any request: the service would only answer 401
            from fhl.runtime import calltrace

            shutil.rmtree(d, ignore_errors=True)
            shutil.rmtree(calltrace.trace_dir(d), ignore_errors=True)
            return startup_error(problem, "credentials", as_json)
        # a skill by name (/init and /review are bundled skills) is sent as the note it stands for
        task = commands.expand(cwd, task.strip(), project=trusted, taken=ui.COMMANDS, cfg=agent.cfg) or task.strip()
        (d / "task.md").write_text(
            session.context_block(cwd, project=trusted, cfg=agent.cfg) + task + "\n", encoding="utf-8"
        )
        rc, summary = ui.run_headless(d, console=console, json_out=json_out)
    if summary:
        # the answer is what stdout is for: `x=$(fhl run ...)` must not take an error for one
        print(summary, file=sys.stdout if rc == 0 else sys.stderr)
    return rc


VALUE_OPTIONS = {"--provider", "--model", "--effort", "--api-format", "--api-base", "--api-key-env"}


def first_message(argv: list[str], commands: set[str]) -> tuple[list[str], str | None]:
    """`fhl "fix the failing test"`: a first word that is not a subcommand is treated as the session's first
    message. Returns the arguments without it, and the message."""
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--":
            return argv, None
        if arg.startswith("-"):
            i += 2 if arg in VALUE_OPTIONS else 1
            if arg == "--resume" and i < len(argv) and not argv[i].startswith("-") and argv[i] not in commands:
                i += 1  # its optional session ID
            continue
        if arg in commands:
            return argv, None
        return argv[:i] + argv[i + 1 :], arg
    return argv, None


def parse(parser: argparse.ArgumentParser, argv: list[str]) -> argparse.Namespace:
    """`mcp add NAME -- COMMAND ...`: before Python 3.12 argparse rejects what follows `--` once options came before
    it, so the server's command is taken off first and handed over as it is."""
    cut = argv.index("--") if "--" in argv else -1
    if cut > 0 and "mcp" in argv[:cut]:
        args = parser.parse_args(argv[:cut])
        if getattr(args, "action", None) == "add":
            args.argv = argv[cut + 1 :]
            return args
    return parser.parse_args(argv)


def pick_session(cwd: Path, wanted: str | None, latest: bool) -> Path | None:
    from fhl import session

    if wanted:
        root = session.sessions_dir()
        matches = sorted(d for d in root.iterdir() if d.is_dir() and d.name.startswith(wanted)) if root.is_dir() else []
        if len(matches) != 1:
            print(
                f"No single session matches {wanted!r}." if not matches else f"{wanted!r} is ambiguous.",
                file=sys.stderr,
            )
            return None
        return matches[0]
    found = session.for_cwd(cwd)
    if not found:
        print("No earlier session in this directory; starting a new one.", file=sys.stderr)
        return None
    if latest:
        return found[0]["path"]
    from fhl import ui

    pick = startup_select("Resume a session", ui.session_rows(found), subtitle="Esc starts a new session")
    return found[pick]["path"] if pick is not None else None


def run_interactive(
    cwd: Path, args: argparse.Namespace, overrides: dict[str, Any], *, settings: dict[str, Any] | None = None
) -> int:
    if not sys.stdin.isatty():
        print('The interactive session needs a terminal; use `fhl run "<task>"` for scripts.', file=sys.stderr)
        return 2
    from fhl import session, ui

    d = pick_session(cwd, args.resume or None, args.cont) if (args.cont or args.resume is not None) else None
    if d is None and args.resume:
        return 1
    resumed = d is not None
    if d is not None and getattr(args, "fork", False):  # --fork: go on in a copy; the session picked stays as it was
        before = d.name
        d = session.fork(d)
        print(f"Forked {before} into {d.name}.", file=sys.stderr)
    if d is not None:
        cwd = session.resume_cwd(d, cwd)
    if d is None:
        if not overrides.get("project_instructions") and session.trust(cwd) is None and ask_trust(cwd) is None:
            return 0
        d = session.create(cwd, interactive=True, overrides=overrides, settings=settings)
    overrides = _without_session_trust(overrides, resumed=resumed)
    app = ui.Interactive(d, cwd, first=getattr(args, "first", None), overrides=overrides)
    if resumed:
        bound = [k for k in ("api_format", "api_base", "api_key_env") if k in overrides]
        if bound:  # the transcript uses the session’s API format
            flags = ", ".join("--" + k.replace("_", "-") for k in bound)
            print(f"Ignored for a resumed session: {flags}.", file=sys.stderr)
        # model and effort apply to it, without becoming defaults
        session.apply_run_overrides(app.agent.cfg, {k: v for k, v in overrides.items() if k not in bound})
    return app.run()


def cmd_sessions(args: argparse.Namespace) -> int:
    from fhl import session

    if args.action in ("rm", "export"):
        d = session.find(args.id) if args.id else None
        if d is None:
            print(f"No single session matches {args.id!r} (see `fhl sessions`).", file=sys.stderr)
            return 1
        if args.action == "export":
            from fhl import export

            html = args.html or bool(args.output and args.output.lower().endswith((".html", ".htm")))
            text = export.export_html(d) if html else session.export_markdown(d)
            if args.output:
                Path(args.output).write_text(text, encoding="utf-8")
                print(f"Exported to {args.output}")
            else:
                print(text)
            return 0
        if not args.yes:
            title = session.info(d).get("title") or "untitled"
            try:
                if input(f"Delete session {d.name} ({title})? [y/N] ").lower() != "y":
                    return 1
            except EOFError:
                print("No answer; nothing was deleted (use -y).", file=sys.stderr)
                return 1
        from fhl.runtime import calltrace

        try:
            with session.locked(d):
                safepath.remove(session.sessions_dir(), d)
                trace = calltrace.trace_dir(d)
                with contextlib.suppress(OSError):
                    safepath.remove(trace.parent, trace)
        except (OSError, RuntimeError) as exc:
            print(exc, file=sys.stderr)
            return 1
        print(f"Deleted {d.name}")
        return 0
    rows = session.all_sessions()
    if not args.all:
        rows = [r for r in rows if r.get("cwd") == str(Path.cwd())]
    for r in rows[: args.limit]:
        m = r.get("meta") or {}
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["updated"]))
        where = f"  {r.get('cwd')}" if args.all else ""
        print(
            f"{r['id']}  {when}  {m.get('model_calls', 0):>4} calls  {m.get('input_tokens', 0) / 1e6:>6.2f}M in  "
            f"{(r.get('title') or '(untitled)')[:60]}{where}"
        )
    if not rows:
        print("No sessions here yet." if not args.all else "No sessions yet.")
    return 0


def cmd_trace(args: argparse.Namespace) -> int:
    """What every model call of a session was sent and got back, from its log/trace (see runtime/calltrace.py)."""
    import json

    from fhl import session
    from fhl.runtime import calltrace

    if args.id:
        d = session.find(args.id)
    else:
        here = session.for_cwd(Path.cwd(), interactive_only=False)
        d = Path(here[0]["path"]) if here else None
    if d is None:
        print(
            f"No single session matches {args.id!r} (see `fhl sessions`)."
            if args.id
            else "No session here yet (pass a session ID).",
            file=sys.stderr,
        )
        return 1
    r = calltrace.Reader(calltrace.trace_dir(d))
    if not r.requests:
        print(f"{d.name} has no call trace: sessions record one from this version of fhl on.", file=sys.stderr)
        return 1
    if args.request is not None:
        if args.request not in r.requests:
            print(f"No request {args.request}; this session has 1 to {max(r.requests)}.", file=sys.stderr)
            return 1
        text = json.dumps(r.body(args.request), indent=1, ensure_ascii=False) + "\n"
        if args.output:
            Path(args.output).write_text(text, encoding="utf-8")
            print(
                f"Request {args.request} written to {args.output}"
                + ("" if r.check(args.request) else " (it does NOT match the recorded hash)")
            )
        else:
            sys.stdout.write(text)
        return 0
    if args.verify:
        bad = [n for n in r.requests if not r.check(n)]
        print(
            f"{len(r.requests) - len(bad)} of {len(r.requests)} requests rebuild exactly as sent"
            + (f"; these do not: {', '.join(map(str, bad))}" if bad else "")
        )
        return 1 if bad else 0
    edits: dict[int, list[dict]] = {}
    for ev in r.edits:
        edits.setdefault(ev["turn"], []).append(ev)
    size = sum(f.stat().st_size for f in calltrace.trace_dir(d).iterdir()) / 1e6
    failed = sum(1 for rs in r.responses.values() for x in rs if not x.get("ok"))
    print(
        f"{d.name} · {len(r.requests)} requests ({failed} failed) · {sum(map(len, edits.values()))} context edits · "
        f"trace {size:.1f} MB"
    )
    print(f"{'#':>4}  {'turn':>4}  {'items':>5}  {'new':>4}  outcome")
    for n, rec in r.requests.items():
        for ev in edits.pop(rec["turn"] - 1, []):  # an edit recorded in turn t is first sent with turn t + 1
            print(
                f"      edit ({ev['when']}): {len(ev['removed'])} items removed, {len(ev['added'])} written, "
                f"{len(ev['after'])} in the transcript after it"
            )
        outs = r.responses.get(n) or [{}]
        o = outs[-1]
        u = o.get("usage") or {}
        what = (
            f"ok · {u.get('input_tokens', 0):,} in, {u.get('output_tokens', 0):,} out"
            if o.get("ok")
            else f"failed: {o.get('status') or o.get('error_type') or 'no answer'}"
            if o
            else "no outcome (cut short)"
        )
        print(f"{n:>4}  {rec['turn']:>4}  {rec['items']:>5}  {len(rec['add']):>4}  {what}")
    print("fhl trace ID --request N prints a request exactly as sent; --verify checks them all.")
    return 0


def cmd_skills(args: argparse.Namespace) -> int:
    """The skills a session started here would be told about, and where they are looked for; `--sync` copies the
    bundled skills into the shared directory."""
    from fhl import session

    if getattr(args, "sync", False):
        target = auth.data_home() / "skills"
        failed = session.sync_bundled_skills()
        if failed:
            print(f"Could not sync bundled skills into {target}: {', '.join(failed)}", file=sys.stderr)
            return 1
        print(f"Synced bundled skills into {target}.")
        return 0
    from rich.console import Console
    from rich.text import Text

    from fhl import style

    cwd = Path.cwd()
    trusted = session.trust(cwd) is True
    session.sync_bundled_skills()
    found = session.skills(cwd, project=trusted)
    palette = style.PALETTES[style.detect(fhl_config.load_settings().get("theme"))]
    console = Console(theme=style.rich_theme(palette), highlight=False)
    for s in found:
        line = Text()
        line.append(s["name"], style="accent")
        line.append(f"  {s['path']}")
        console.print(line, soft_wrap=True)
        console.print(Text(f"    {s['description'][:100]}"), soft_wrap=True)
    if not found:
        print("No skills. A skill is a directory with a SKILL.md that opens with `name:` and `description:`, in:")
        for d in session.skill_dirs(cwd, project=trusted):
            print(f"  {d}")
    if not trusted:
        print("This folder is not trusted, so its own skills are left out.")
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    """The person's MCP servers: list, add, remove; and what the model runs from bash: tools, call."""
    import re

    from fhl import mcp

    settings = fhl_config.read_settings()
    servers = settings.get("mcp_servers")
    raw: dict[str, Any] = servers if isinstance(servers, dict) else {}
    known = mcp.servers(settings)
    action = args.action or "list"
    if action == "list":
        from fhl import mcp_oauth

        for name, spec in known.items():
            tag = " (persistent)" if spec.get("persistent") else ""
            if spec.get("url") and mcp_oauth.entry(name, str(spec["url"])):
                tag += " (signed in)"
            print(f"{name}  {mcp.describe(spec)}{tag}")
        if not known:
            print(
                "No MCP servers. Add one with `fhl mcp add NAME -- COMMAND [ARGS...]` or `fhl mcp add NAME --url URL`."
            )
        return 0
    if action == "add":
        pairs = {}
        for kind, items in (("env", args.env), ("headers", args.header)):
            bad = [i for i in items if "=" not in i]
            if bad:
                print(f"{bad[0]!r} is not NAME=VALUE.", file=sys.stderr)
                return 2
            pairs[kind] = dict(i.split("=", 1) for i in items)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", args.server):
            print("A server's name is letters, digits, `_`, `.` and `-`.", file=sys.stderr)
            return 2
        if bool(args.url) == bool(args.argv):
            print("Give either --url URL or, after `--`, the command that starts the server.", file=sys.stderr)
            return 2
        spec = (
            {"url": args.url, **({"headers": pairs["headers"]} if pairs["headers"] else {})}
            if args.url
            else {
                "command": args.argv[0],
                "args": args.argv[1:],
                **({"env": pairs["env"]} if pairs["env"] else {}),
                **({"persistent": True} if getattr(args, "persistent", False) else {}),
            }
        )
        fhl_config.save_setting("mcp_servers", {**raw, args.server: spec})
        print(
            f"Added {args.server}: {mcp.describe(spec)}\nNew sessions are told about it; "
            f"`fhl mcp tools {args.server}` checks that it answers."
        )
        return 0
    if action == "remove":
        if args.server not in raw:
            print(f"No MCP server is called {args.server!r}.", file=sys.stderr)
            return 1
        from fhl import mcp_oauth

        fhl_config.save_setting("mcp_servers", {k: v for k, v in raw.items() if k != args.server})
        mcp_oauth.forget(args.server)
        print(f"Removed {args.server}.")
        return 0
    if action == "logout":
        from fhl import mcp_oauth

        print(f"Signed out of {args.server}." if mcp_oauth.forget(args.server) else f"Not signed in to {args.server}.")
        return 0
    spec = known.get(args.server)
    if spec is None:
        print(
            f"No MCP server is called {args.server!r}"
            + (f"; there are: {', '.join(known)}." if known else "; none is set up (`fhl mcp add`)."),
            file=sys.stderr,
        )
        return 2
    if action == "_daemon":
        return mcp.serve_daemon(args.server, spec)
    if action == "login":
        from fhl import mcp_oauth

        if not spec.get("url") or "_acp_socket" in spec:
            print(f"{args.server} is not reached over HTTP, so there is nothing to sign in to.", file=sys.stderr)
            return 2
        if any(str(k).lower() == "authorization" for k in spec.get("headers") or {}):
            print(
                f"{args.server} has an Authorization header in config.json, which is used instead of a sign-in.",
                file=sys.stderr,
            )
            return 2
        try:
            done = mcp_oauth.login(
                args.server, spec, open_browser=not args.no_browser, port=args.port, timeout=args.timeout
            )
        except (mcp_oauth.OAuthError, mcp.McpError) as exc:
            print(f"{args.server}: {exc}", file=sys.stderr)
            return 1
        left = "; it is renewed by itself" if done["refreshable"] else "; sign in again when it stops working"
        print(f"Signed in to {args.server}{left}.\n`fhl mcp tools {args.server}` checks that it answers.")
        return 0
    try:
        if action == "call":
            text = sys.stdin.read() if args.arguments == "-" else args.arguments
            try:
                arguments = json.loads(text or "{}")
            except ValueError as exc:
                print(f"The arguments are not valid JSON ({exc}).", file=sys.stderr)
                return 2
            if not isinstance(arguments, dict):
                print('The arguments must be a JSON object, e.g. \'{"path": "README.md"}\'.', file=sys.stderr)
                return 2
        with mcp.open_client(args.server, spec, timeout=args.timeout) as client:
            if action == "call":
                result = client.call(args.tool, arguments)
                print(mcp.result_text(result))
                return 1 if result.get("isError") else 0
            tools = client.tools()
            if args.json:
                print(json.dumps(tools, ensure_ascii=False, indent=1))
            elif args.tool:
                tool = next((t for t in tools if t["name"] == args.tool), None)
                if tool is None:
                    print(
                        f"{args.server} has no tool {args.tool!r}; it has: {', '.join(t['name'] for t in tools)}.",
                        file=sys.stderr,
                    )
                    return 1
                print(
                    f"{tool['name']}\n{str(tool.get('description') or '').strip()}\n\nInput schema:\n"
                    + json.dumps(tool.get("inputSchema") or {}, ensure_ascii=False, indent=1)
                )
            else:
                for t in tools:
                    first = (str(t.get("description") or "").strip().splitlines() or [""])[0]
                    print(f"{t['name']}  {first[:160]}")
                if not tools:
                    print(f"{args.server} offers no tools.")
    except mcp.McpError as exc:
        print(f"{args.server}: {exc}", file=sys.stderr)
        return 1
    return 0


def _dir_bytes(path: Path) -> int:
    total = 0
    if not path.exists():
        return 0
    if path.is_file():
        try:
            return path.stat().st_size
        except OSError:
            return 0
    for root, _, files in os.walk(path):
        for name in files:
            try:
                total += (Path(root) / name).stat().st_size
            except OSError:
                pass
    return total


def _fmt_bytes(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024  # ty: ignore[invalid-assignment]
    return f"{n} B"  # pragma: no cover


def _proxy_display(value: str) -> str:
    """Remove user information from a proxy URL before it is shown in a support diagnostic."""
    import re

    scheme = re.match(r"[A-Za-z][A-Za-z0-9+.-]*://", value)
    start = scheme.end() if scheme else 0
    # Up to the last "@", as urllib reads a proxy: a password may hold "#", "?", "/" or "@" without being encoded,
    # and such a setting works. Nothing is parsed, so a malformed value is shown rather than stopping the check.
    at = value.rfind("@")
    return f"{value[:start]}***{value[at:]}" if at >= start else value


def cmd_doctor(args: argparse.Namespace) -> int:
    """Offline environment and security self-check: zero API calls, zero cost."""
    import os as _os
    import stat

    ok = True

    def row(passed: bool | None, label: str, detail: str) -> None:
        nonlocal ok
        if passed is False:
            ok = False
        mark = "✓" if passed is True else "!" if passed is None else "✗"
        print(f"  {mark} {label:<16} {detail}")

    print(f"fhl {package_version('fhl')} doctor ({sys.platform}, Python {sys.version.split()[0]})")
    # 1. Git (needed for /undo snapshots and @file indexing)
    git_bin = shutil.which("git")
    if git_bin:
        ver = subprocess.run(
            [git_bin, "--version"], check=False, capture_output=True, text=True, timeout=5
        ).stdout.strip()
        row(True, "git", ver)
    else:
        row(None, "git", "not found (/undo snapshots disabled)")
    # 2. Shell
    shell_bin = shutil.which("bash") or shutil.which("sh")
    row(bool(shell_bin), "shell", shell_bin or "neither bash nor sh found on PATH")
    # 3. Credentials & private file permissions
    cfg = fhl_config.new_config(Path.cwd(), interactive=True)
    prob = fhl_config.credentials_problem(cfg)
    row(
        prob is None,
        "credentials",
        "configured" if prob is None else "not configured — run `fhl login` or set an API key",
    )
    home = auth.data_home()
    config_home = auth.config_home()
    for fname in ("auth.json",):
        fp = config_home / fname
        if fp.exists():
            mode = stat.S_IMODE(fp.stat().st_mode)
            safe = (mode & 0o077) == 0
            row(safe, fname, f"mode {oct(mode)}" + ("" if safe else f" (too open; run `chmod 600 {fp}`)"))
    # 4. Proxy & tools
    proxies = [
        f"{k}={_proxy_display(_os.environ[k])}"
        for k in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY")
        if _os.environ.get(k)
    ]
    row(True, "proxy", ", ".join(proxies) if proxies else "none")
    editor = _os.environ.get("VISUAL") or _os.environ.get("EDITOR") or "unset"
    clip = "osascript" if sys.platform == "darwin" else shutil.which("wl-paste") or shutil.which("xclip") or "none"
    row(True, "tools", f"editor={editor}, clipboard={clip}, node={'yes' if shutil.which('node') else 'no'}")
    # 5. Disk usage under the data home
    sizes = {name: _dir_bytes(home / name) for name in ("sessions", "trace", "snapshots", "trash")}
    total = sum(sizes.values())
    parts = ", ".join(f"{k} {_fmt_bytes(v)}" for k, v in sizes.items() if v)
    detail = f"{_fmt_bytes(total)} ({parts})" if parts else "0 B (empty)"
    row(None if total > 1_000_000_000 else True, "disk", detail + (" — run `fhl gc`" if total > 1e9 else ""))
    # 6. -v: where this folder's instructions and skills come from
    if getattr(args, "verbose", False):
        from fhl import session

        cwd = Path.cwd()
        level = session.trust(cwd)
        trusted = level is True
        state = {True: "trusted", False: "not trusted", None: "not asked yet"}[level]
        print(f"  instructions and skills for {cwd}:")
        print(f"    trust     {state}" + ("" if trusted else " (project instructions and skills are left out)"))
        own = session.user_file()
        print(f"    user      {own if own else 'no AGENTS.md'}")
        label = "project" if trusted else "left out"
        for f in session.project_files(cwd) or ["none"]:
            print(f"    {label:<9} {f}")
        session.sync_bundled_skills()
        by_dir: dict[Path, list[str]] = {}
        for s in session.skills(cwd, project=trusted):
            skill = Path(s["path"])
            by_dir.setdefault(skill.parent.parent.resolve(), []).append(f"{skill.parent.name}/{skill.name}")
        active = session.skill_dirs(cwd, project=trusted)
        for d in session.skill_dirs(cwd, project=True):
            print(f"    {'skills':<9} {d}" + ("" if d in active else " (left out)"))
            for rel in by_dir.get(d.resolve(), []):
                print(f"    {'':<9} {rel}")
    return 0 if ok else 1


def cmd_gc(args: argparse.Namespace) -> int:
    """Reclaim disk space under the data home (old trash, orphan traces, stale snapshots, rotated logs, old outputs)."""
    from fhl import session

    home = auth.data_home()
    cutoff = time.time() - max(0.0, float(args.days)) * 86400.0
    dry = bool(args.dry_run)
    freed = 0
    actions: list[str] = []

    def remove(path: Path, label: str) -> None:
        """Remove *path*, which must be inside fhl's home through real folders only: a link on the way (a
        session's log/ pointing elsewhere, say) is never followed, and a link itself is removed, not its target."""
        nonlocal freed
        try:
            safepath.check_within(home, path)
        except safepath.OutsideRoot, OSError:
            actions.append(f"  skipped {label}: it is reached through a link or is not under {home}")
            return
        size = 0 if path.is_symlink() else _dir_bytes(path)
        if dry:
            freed += size
            actions.append(f"  would remove {label} ({_fmt_bytes(size)})")
            return
        try:
            safepath.remove(home, path)
        except (safepath.OutsideRoot, OSError) as exc:
            actions.append(f"  could not remove {label}: {exc}")
            return
        freed += size
        actions.append(f"  removed {label} ({_fmt_bytes(size)})")

    # 1. Trash entries older than --days
    trash = home / "trash"
    trashed_ids: set[str] = set()
    if trash.is_dir():
        for entry in sorted(trash.iterdir()):
            try:
                try:
                    trashed_at = (entry / session.TRASHED_AT).stat().st_mtime
                except FileNotFoundError, NotADirectoryError:
                    trashed_at = entry.stat().st_mtime
                if trashed_at < cutoff:
                    remove(entry, f"trash/{entry.name}")
                else:
                    # A session in the trash can still be moved back, so its trace stays with it. A name clash in
                    # the trash adds "-<unix time>" to the session's name.
                    name = entry.name
                    trashed_ids.add(name)
                    head, _, tail = name.rpartition("-")
                    if head and tail.isdigit() and len(tail) == 10:
                        trashed_ids.add(head)
            except OSError:
                pass
    # 2. Orphaned traces (session deleted)
    sess_dir = session.sessions_dir()
    known_ids = {d.name for d in sess_dir.iterdir() if d.is_dir()} if sess_dir.is_dir() else set()
    known_ids |= trashed_ids
    trace_root = home / "trace"
    if trace_root.is_dir():
        for entry in sorted(trace_root.iterdir()):
            if entry.is_dir() and entry.name not in known_ids:
                remove(entry, f"trace/{entry.name} (orphaned)")
    # 3. Large tool outputs in sessions older than --days
    if sess_dir.is_dir():
        for entry in sorted(sess_dir.iterdir()):
            out_dir = entry / "log" / "outputs"
            if not out_dir.is_dir():
                continue
            try:
                mtime = (
                    (entry / ".state" / "meta.json").stat().st_mtime
                    if (entry / ".state" / "meta.json").exists()
                    else entry.stat().st_mtime
                )
            except OSError:
                continue
            if mtime < cutoff and any(out_dir.iterdir()):
                remove(out_dir, f"sessions/{entry.name}/log/outputs")
    # Reconcile references after trash collection: recoverable sessions still need their snapshots.
    from fhl import snapshot_gc

    for repo in snapshot_gc.repositories(home):
        actions.extend(snapshot_gc.maintain(repo, dry=dry, remove=remove, missing_before=cutoff))
    if actions:
        print("\n".join(actions))
        print(f"{'Would free' if dry else 'Freed'} {_fmt_bytes(freed)}.")
    else:
        print(f"Nothing to clean (threshold: {args.days:g} days).")
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    from fhl import stats

    by = stats.collect(args.days)
    print(f"Token use in the last {args.days:g} days (fhl sessions; Codex and Claude Code from their local logs)")
    for line in stats.report(by, args.by_model):
        print(line)
    if not by:
        print("Nothing recorded in this period.")
    return 0


def update_command(prefix: Path, package_file: Path) -> list[str] | None:
    """How to upgrade this installation, judged by what installed it; None for a source checkout."""
    if "site-packages" not in package_file.resolve().parts:
        return None
    if (prefix / "uv-receipt.toml").exists():
        return ["uv", "tool", "upgrade", DIST]
    if (prefix / "pipx_metadata.json").exists():
        return ["pipx", "upgrade", DIST]
    # pip keeps an installation from a Git URL whose version has not changed, which is most new commits
    return [sys.executable, "-m", "pip", "install", "--upgrade", "--force-reinstall", SOURCE]


def cmd_update(args: argparse.Namespace) -> int:
    import fhl

    cmd = update_command(Path(sys.prefix), Path(fhl.__file__))
    if cmd is None:
        print(
            f"fhl {package_version('fhl')} runs from a source checkout at {Path(fhl.__file__).resolve().parents[2]}; "
            "update it with git pull."
        )
        return 0
    if not shutil.which(cmd[0]) and not Path(cmd[0]).is_absolute():
        print(f"fhl was installed with {cmd[0]}, which is not on PATH. Run: {' '.join(cmd)}", file=sys.stderr)
        return 1
    print(f"fhl {package_version('fhl')}: {' '.join(cmd)}")
    return subprocess.call(cmd)


def main(argv: list[str] | None = None) -> int:
    raw = sys.argv[1:] if argv is None else list(argv)
    if sys.platform == "win32" and not any(a in ("-h", "--help", "--version") for a in raw):
        print(
            "fhl does not run natively on Windows yet (it requires POSIX bash).\n"
            "Run fhl inside WSL2 instead:\n"
            "  1. PowerShell: wsl --install\n"
            "  2. Inside WSL2: "
            "curl -LsSf https://raw.githubusercontent.com/tds333/fhl/main/install.sh | sh",
            file=sys.stderr,
        )
        return 2
    parser = argparse.ArgumentParser(
        prog="fhl",
        description="An agent harness that leaves the decisions to the model. "
        "Run without a command for an interactive session in the current directory.",
    )
    trust_help = "load project instructions and skills for a new session without saving folder trust"
    parser.add_argument("--trust", action="store_true", help=trust_help)
    parser.add_argument("--version", action="version", version=f"fhl {package_version('fhl')}")
    parser.add_argument(
        "-c",
        "--continue",
        dest="cont",
        action="store_true",
        help="continue the most recent session in this directory",
    )
    parser.add_argument(
        "--resume",
        nargs="?",
        const="",
        metavar="SESSION",
        help="resume a session by ID (prefix), or pick one from this directory",
    )
    parser.add_argument(
        "--fork",
        dest="fork",
        action="store_true",
        help="with --resume or -c: go on in a copy of the session, leaving it as it was",
    )
    parser.add_argument("--model", dest="session_model", help="model for this session")
    parser.add_argument(
        "--effort",
        dest="session_effort",
        choices=["none", "low", "medium", "high", "xhigh", "max", "persistent"],
        help="reasoning effort for this session",
    )
    parser.add_argument("--provider", metavar="KEY", help="start session with this saved provider connection key")
    # Keep accepting API options before subcommands, but not for interactive sessions.
    parser.add_argument("--api-format", choices=list(providers.API_FORMATS), help=argparse.SUPPRESS)
    parser.add_argument("--api-base", help=argparse.SUPPRESS)
    parser.add_argument("--api-key-env", help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser(
        "login",
        help="Sign in to ChatGPT (`login chatgpt`) or save an API key (`login <service>`); lists choices without one",
    )
    p.add_argument(
        "service",
        nargs="?",
        choices=["chatgpt", *KEY_SERVICES],
        help="chatgpt signs in through the browser; openai, anthropic and other services ask for an API key; "
        "omit to list the choices",
    )
    p.add_argument(
        "--api-format",
        choices=list(providers.API_FORMATS),
        help="API format of a custom server or gateway (with --api-base)",
    )
    p.add_argument("--api-base", help="address of a custom server or gateway, e.g. http://localhost:11434/v1")
    p.add_argument("--model", help="starting model for a custom server or gateway")
    p.add_argument("--name", help="connection name for a custom server or gateway; used as its key when valid")
    p.add_argument(
        "--api-key-env",
        metavar="NAME",
        help="save a key under this variable's name, for a gateway or another service "
        'that config.json names with "api_key_env"',
    )
    p.add_argument("--default", action="store_true", help="make this the default connection")
    p.add_argument("--region", help="the region of a regional service (bedrock: default AWS_REGION or us-east-1)")
    p.add_argument("--resource", help="the resource name in an Azure service's address (azure, azure-claude)")
    p.add_argument("--deployment", help="the deployment name an Azure service calls the model by")
    p.add_argument("--new-account", action="store_true", help="register another ChatGPT account")
    p.add_argument("--port", type=int, default=auth.DEFAULT_PORT, help="local callback port (default 1455)")
    p.add_argument("--no-browser", action="store_true", help="print the sign-in link instead of opening a browser")
    p.set_defaults(func=cmd_login)
    p = sub.add_parser(
        "logout",
        help="remove a saved connection (and its unused key), sign out of ChatGPT, or list what can be removed",
    )
    p.add_argument("service", nargs="?", help="connection key or name to remove, or chatgpt to sign out")
    p.add_argument("--api-key-env", metavar="NAME", help="remove the key saved under this variable's name")
    p.set_defaults(func=cmd_logout)
    sub.add_parser("status", help="show the default connection, sign-in and available API keys").set_defaults(
        func=cmd_status
    )
    p = sub.add_parser("models", help="list the models you can use, or sync pricing/context windows")
    p.add_argument(
        "--sync",
        action="store_true",
        help="refresh models.json context windows and pricing from the model catalog (models.dev)",
    )
    p.add_argument("--catalog-url", help="override the catalog JSON URL for --sync")
    p.set_defaults(func=cmd_models)
    p = sub.add_parser("sessions", help="list, export or delete sessions")
    p.add_argument("action", nargs="?", choices=["list", "export", "rm"], default="list")
    p.add_argument("id", nargs="?", help="session ID (a unique prefix is enough)")
    p.add_argument("--all", action="store_true", help="list sessions from every directory")
    p.add_argument("--limit", type=int, default=30)
    p.add_argument("-o", "--output", help="export: write to this file instead of stdout (.html for a web page)")
    p.add_argument("--html", action="store_true", help="export: a self-contained web page instead of Markdown")
    p.add_argument("-y", "--yes", action="store_true", help="rm: do not ask")
    p.set_defaults(func=cmd_sessions)
    p = sub.add_parser("trace", help="what each model call of a session was sent and got back")
    p.add_argument("id", nargs="?", help="session ID (a unique prefix; default: the latest session here)")
    p.add_argument("--request", type=int, help="print request N exactly as it was sent (JSON)")
    p.add_argument("--verify", action="store_true", help="rebuild every request and check it against its hash")
    p.add_argument("-o", "--output", help="--request: write to this file instead of stdout")
    p.set_defaults(func=cmd_trace)
    p = sub.add_parser("skills", help="list the skills a session here is told about, or sync the bundled ones")
    p.add_argument("--sync", action="store_true", help="copy the bundled skills into $FHL_DATA_HOME/skills and exit")
    p.set_defaults(func=cmd_skills)
    p = sub.add_parser("mcp", help="MCP servers: list, add, remove; `tools` and `call` reach one from a command")
    p.set_defaults(func=cmd_mcp)
    m = p.add_subparsers(dest="action")
    m.add_parser("list", help="the servers in config.json")
    a = m.add_parser("add", help="add a server: `add NAME -- COMMAND [ARGS...]` or `add NAME --url URL`")
    a.add_argument("server", metavar="NAME")
    a.add_argument("--url", help="a server reached over HTTP")
    a.add_argument(
        "--header",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="a header for --url; ${VAR} is taken from the environment at each call",
    )
    a.add_argument(
        "--env",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="a variable for the server's process; ${VAR} is taken from the environment at each call",
    )
    a.add_argument(
        "--persistent",
        action="store_true",
        help="keep a stdio server running in the background across calls (idle timeout 5 min)",
    )
    a.add_argument("argv", nargs="*", metavar="COMMAND", help="after `--`: the command that starts the server")
    m.add_parser("remove", help="remove a server").add_argument("server", metavar="NAME")
    lg = m.add_parser("login", help="sign in to a server that asks for OAuth; the token is kept and renewed")
    lg.add_argument("server", metavar="NAME")
    lg.add_argument("--no-browser", action="store_true", help="print the sign-in link instead of opening a browser")
    lg.add_argument("--port", type=int, default=0, help="local port for the browser to come back to (default: any)")
    lg.add_argument("--timeout", type=float, default=300.0, help="seconds to wait for the sign-in (default 300)")
    m.add_parser("logout", help="forget a server's sign-in").add_argument("server", metavar="NAME")
    d_mcp = m.add_parser("_daemon", help=argparse.SUPPRESS)
    d_mcp.add_argument("server", metavar="NAME")
    t = m.add_parser("tools", help="a server's tools; with a tool's name, its description and input schema")
    t.add_argument("server", metavar="NAME")
    t.add_argument("tool", nargs="?")
    t.add_argument("--json", action="store_true", help="every tool with its schema, as JSON")
    c = m.add_parser("call", help='call a tool: `call NAME TOOL \'{"key": "value"}\'` (`-` reads the JSON from stdin)')
    c.add_argument("server", metavar="NAME")
    c.add_argument("tool")
    c.add_argument("arguments", nargs="?", default="{}")
    for x in (t, c):
        x.add_argument("--timeout", type=float, default=120.0, help="seconds to wait for the server (default 120)")
    p = sub.add_parser("stats", help="token use: fhl, and Codex and Claude Code from their local logs")
    p.add_argument("--days", type=float, default=7, help="period in days (default 7)")
    p.add_argument("--by-model", action="store_true", help="one row per tool and model")
    p.set_defaults(func=cmd_stats)
    p = sub.add_parser("doctor", help="offline environment and security self-check (no API calls)")
    p.add_argument("-v", "--verbose", action="store_true", help="also show where instructions and skills come from")
    p.set_defaults(func=cmd_doctor)
    p = sub.add_parser("gc", help="reclaim disk space under the data home (old trash, orphan traces, snapshots)")
    p.add_argument(
        "--days", type=float, default=30, help="clean trash and outputs older than this many days (default 30)"
    )
    p.add_argument("--dry-run", action="store_true", help="show what would be removed without deleting anything")
    p.set_defaults(func=cmd_gc)
    sub.add_parser("update", help="upgrade fhl with the tool that installed it (uv, pipx or pip)").set_defaults(
        func=cmd_update
    )
    p = sub.add_parser(
        "run",
        help="run TASK without the interactive UI, activity on stderr and the summary on stdout",
    )
    p.add_argument("--trust", action="store_true", default=argparse.SUPPRESS, help=trust_help)
    p.add_argument("run_task", metavar="TASK", help="the task; `-` reads it from standard input")
    p.add_argument(
        "--json",
        action="store_true",
        help="print one JSON event per line on stdout (text, tool_start, tool_end, context_edit, ..., then result)",
    )
    p.add_argument(
        "-c",
        "--continue",
        dest="cont",
        action="store_true",
        default=argparse.SUPPRESS,
        help="TASK is the next message of the most recent session in this directory",
    )
    p.add_argument(
        "--resume",
        nargs="?",
        const="",
        default=argparse.SUPPRESS,
        metavar="SESSION",
        help="TASK is the next message of a session given by ID (prefix), or pick one from this directory",
    )
    p.add_argument(
        "--fork",
        dest="fork",
        action="store_true",
        default=argparse.SUPPRESS,
        help="with --resume or -c: go on in a copy of the session, leaving it as it was",
    )
    p.add_argument(
        "--provider",
        metavar="KEY",
        default=argparse.SUPPRESS,
        help="saved provider connection key for a new run (does not change the default)",
    )
    p.add_argument("--model", dest="session_model", default=argparse.SUPPRESS, help="model for this session")
    p.add_argument(
        "--effort",
        dest="session_effort",
        choices=["none", "low", "medium", "high", "xhigh", "max", "persistent"],
        default=argparse.SUPPRESS,
        help="reasoning effort for this session",
    )
    p.add_argument(
        "--api-format",
        choices=list(providers.API_FORMATS),
        default=argparse.SUPPRESS,
        help="the API format: OpenAI Responses (ChatGPT sign-in or OPENAI_API_KEY), Anthropic "
        "(ANTHROPIC_API_KEY), or OpenAI-compatible Chat Completions (--api-base)",
    )
    p.add_argument(
        "--api-base",
        default=argparse.SUPPRESS,
        help="API base URL, e.g. https://openrouter.ai/api/v1 for --api-format openai-chat",
    )
    p.add_argument(
        "--api-key-env",
        default=argparse.SUPPRESS,
        help="environment variable that holds the API key",
    )
    p = sub.add_parser("check", help="live check of a provider or sign-in with a tiny agent run")
    p.add_argument("service", nargs="?", choices=[*KEY_SERVICES], help="service preset (e.g. gemini, deepseek)")
    p.add_argument("--api-format", default=argparse.SUPPRESS, choices=list(providers.API_FORMATS))
    p.add_argument("--api-base", default=argparse.SUPPRESS, help="API base URL")
    p.add_argument("--api-key-env", default=argparse.SUPPRESS, help="environment variable holding the API key")
    p.add_argument("--model", help=f"model slug (default: preset model, or {CHECK_MODEL} on ChatGPT)")
    p.add_argument("--effort", default="low", choices=["low", "medium", "high"], help="reasoning effort (default low)")
    p.set_defaults(func=cmd_check)
    commands = set(sub.choices)
    rest, first = first_message(sys.argv[1:] if argv is None else list(argv), commands)
    args = parse(parser, rest)
    args.first = first
    if args.command is None:
        for name in ("api_format", "api_base", "api_key_env"):
            if getattr(args, name) is not None:
                parser.error(f"--{name.replace('_', '-')} is not available interactively; use --provider KEY instead")
    elif args.command != "run" and args.provider is not None:
        parser.error("--provider is only available for interactive sessions and run")
    if args.command == "run":
        if first is not None:
            parser.error("give the task once")
        args.task = args.run_task
        args.command = None
    json_run = getattr(args, "task", None) is not None and getattr(args, "json", False) and not args.command
    try:
        settings = fhl_config.read_settings()
    except fhl_config.SettingsError as exc:  # going on would mean the defaults, and writing over the file
        return startup_error(str(exc), "invalid_settings", json_run)
    if args.command:
        return int(args.func(args))
    session_settings = None
    if args.provider is not None:
        from fhl import connections

        if args.cont or args.resume is not None:
            return startup_error("--provider cannot be used with -c or --resume.", "invalid_request", json_run)
        if any(value is not None for value in (args.api_format, args.api_base, args.api_key_env)):
            return startup_error(
                "--provider cannot be used with --api-format, --api-base or --api-key-env.", "invalid_request", json_run
            )
        try:
            session_settings = connections.settings_for_session(settings, args.provider)
        except connections.ConnectionRequestError as exc:
            return startup_error(str(exc), "invalid_request" if exc.status == 404 else "invalid_settings", json_run)
    cwd = Path.cwd()
    overrides = {
        k: v
        for k, v in (
            ("project_instructions", args.trust),
            ("model", args.session_model),
            ("reasoning_effort", args.session_effort),
            ("api_format", args.api_format),
            ("api_base", args.api_base),
            ("api_key_env", args.api_key_env),
        )
        if v
    }
    if args.api_format == "openai-chat" and not (args.api_base and args.session_model):
        return startup_error(
            "--api-format openai-chat needs --api-base and --model (for example --api-base https://openrouter.ai/api/v1 "
            "--model <model id> --api-key-env OPENROUTER_API_KEY).",
            "invalid_request",
            json_run,
        )
    if args.session_effort and not (args.cont or args.resume is not None):
        probe = fhl_config.new_config(
            cwd,
            interactive=False,
            settings=session_settings,
            overrides={k: v for k, v in overrides.items() if k != "reasoning_effort"},
        )
        offered = fhl_config.model_efforts(probe)
        if args.session_effort not in offered:
            problem = (
                f"{probe.get('model')} takes the reasoning effort {', '.join(offered)}."
                if offered
                else f"The reasoning effort of {probe.get('model')} cannot be set."
            )
            return startup_error(problem, "invalid_request", json_run)
    if getattr(args, "task", None) is not None:
        return run_print(
            args.task,
            cwd,
            overrides,
            getattr(args, "json", False),
            cont=args.cont,
            resume=args.resume,
            fork=args.fork,
            settings=session_settings,
        )
    return run_interactive(cwd, args, overrides, settings=session_settings)


if __name__ == "__main__":
    sys.exit(main())
