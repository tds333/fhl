"""Provider and login responsibilities: /provider switches saved connections, login creates and updates them."""

import argparse
import io
from types import SimpleNamespace

from test_ui_account_commands import make_ui

from fhl import cli, connections, ui
from fhl import config as fhl_config
from fhl.runtime import auth, providers


def args(**kwargs):
    defaults = {
        "api_key_env": None,
        "default": False,
        "deployment": None,
        "region": None,
        "resource": None,
    }
    defaults.update(kwargs)
    return argparse.Namespace(**defaults)


def test_provider_offers_only_saved_connections(tmp_path, monkeypatch):
    monkeypatch.setenv("MOONSHOT_API_KEY", "shared-key")
    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
    connections.mutate(
        {
            "name": "Work",
            "config": {
                "api_format": providers.CHAT,
                "api_base": "https://work.example/v1",
                "model": "m",
                "auth": "none",
            },
            "default": True,
        }
    )
    before = fhl_config.read_settings()
    obj, calls = make_ui(tmp_path, monkeypatch)

    def pick_work(title, rows, **k):
        calls.extend(("row", name, "") for name, _ in rows)
        return next(i for i, (name, _) in enumerate(rows) if name == "Work")

    obj.select = pick_work

    obj.choose_provider()

    rows = [name for kind, name, *_ in calls if kind == "row"]
    assert "Work" in rows and "Moonshot Kimi" not in rows and "ChatGPT sign-in" not in rows
    assert fhl_config.read_settings() == before


def test_login_creates_and_updates_a_connection(monkeypatch):
    monkeypatch.setattr(cli, "ask_places", lambda a, l: {})
    monkeypatch.setattr(cli, "read_secret", lambda prompt: "sk-deepseek-1")
    assert cli.login_key(args(service="deepseek"), "DeepSeek", providers.CHAT, "DEEPSEEK_API_KEY") == 0
    settings = fhl_config.read_settings()
    assert settings["active_connection"] == "deepseek"
    active = settings["connections"]["deepseek"]
    assert active["name"] == "DeepSeek"
    assert active["config"] == {
        "api_format": providers.CHAT,
        "api_base": "https://api.deepseek.com/v1",
        "api_key_env": "DEEPSEEK_API_KEY",
        "model": "deepseek-v4-pro",
    }
    assert auth.Store().api_keys()["DEEPSEEK_API_KEY"] == "sk-deepseek-1"

    monkeypatch.setattr(cli, "read_secret", lambda prompt: "sk-deepseek-2")
    assert cli.login_key(args(service="deepseek"), "DeepSeek", providers.CHAT, "DEEPSEEK_API_KEY") == 0
    settings = fhl_config.read_settings()
    deepseek = [p for p in settings["connections"].values() if p["config"].get("api_key_env") == "DEEPSEEK_API_KEY"]
    assert len(deepseek) == 1
    assert auth.Store().api_keys()["DEEPSEEK_API_KEY"] == "sk-deepseek-2"


def test_kimi_and_kimi_cn_share_one_api_key(monkeypatch):
    monkeypatch.setattr(cli, "ask_places", lambda a, l: {})
    monkeypatch.setattr(cli, "read_secret", lambda prompt: "sk-moonshot-shared")
    monkeypatch.setattr(cli.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(cli, "read_line", lambda prompt, offered="": "yes")
    assert cli.login_key(args(service="kimi"), *cli.KEY_SERVICES["kimi"]) == 0

    prompts = []
    monkeypatch.setattr(cli, "read_line", lambda prompt, offered="": prompts.append(prompt) or "yes")
    assert cli.login_key(args(service="kimi-cn"), *cli.KEY_SERVICES["kimi-cn"]) == 0
    assert prompts and "Moonshot Kimi" in prompts[0] and "MOONSHOT_API_KEY" in prompts[0]
    assert auth.Store().api_keys()["MOONSHOT_API_KEY"] == "sk-moonshot-shared"

    service_profiles = [p for p in fhl_config.read_settings()["connections"].values() if p["config"].get("api_key_env")]
    assert {p["name"] for p in service_profiles} == {"Moonshot Kimi", "Moonshot Kimi (CN)"}
    assert {p["config"]["api_key_env"] for p in service_profiles} == {"MOONSHOT_API_KEY"}


def test_logout_keeps_a_key_still_used_by_another_connection(monkeypatch, capsys):
    monkeypatch.setattr(cli, "ask_places", lambda a, l: {})
    monkeypatch.setattr(cli, "read_secret", lambda prompt: "sk-moonshot-shared")
    monkeypatch.setattr(cli.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(cli, "read_line", lambda prompt, offered="": "yes")
    assert cli.login_key(args(service="kimi"), *cli.KEY_SERVICES["kimi"]) == 0
    assert cli.login_key(args(service="kimi-cn"), *cli.KEY_SERVICES["kimi-cn"]) == 0

    assert cli.cmd_logout(args(service="kimi")) == 0
    out = capsys.readouterr().out
    assert "Kept" in out and "MOONSHOT_API_KEY" in out and "Moonshot Kimi (CN)" in out
    assert auth.Store().api_keys()["MOONSHOT_API_KEY"] == "sk-moonshot-shared"
    assert "kimi" not in fhl_config.read_settings()["connections"]
    assert cli.cmd_logout(args(service="kimi-cn")) == 0
    assert "Removed" in capsys.readouterr().out
    assert "MOONSHOT_API_KEY" not in auth.Store().api_keys()


def setup_shared_kimi(monkeypatch):
    monkeypatch.setattr(cli, "ask_places", lambda a, l: {})
    monkeypatch.setattr(cli, "read_secret", lambda prompt: "sk-moonshot-shared")
    monkeypatch.setattr(cli.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(cli, "read_line", lambda prompt, offered="": "yes")
    assert cli.login_key(args(service="kimi"), *cli.KEY_SERVICES["kimi"]) == 0
    assert cli.login_key(args(service="kimi-cn"), *cli.KEY_SERVICES["kimi-cn"]) == 0


def test_interactive_logout_removes_one_connection_and_keeps_shared_key(tmp_path, monkeypatch):
    setup_shared_kimi(monkeypatch)
    obj, calls = make_ui(tmp_path, monkeypatch)
    obj.logout = ui.Interactive.logout.__get__(obj, type(obj))

    def pick_kimi(title, rows, **k):
        return next(i for i, (label, _) in enumerate(rows) if label == "Moonshot Kimi")

    obj.select = pick_kimi

    obj.logout()

    profiles = fhl_config.read_settings()["connections"]
    assert "kimi" not in profiles and "kimi-cn" in profiles
    assert auth.Store().api_keys()["MOONSHOT_API_KEY"] == "sk-moonshot-shared"
    assert any(
        "Kept the saved MOONSHOT_API_KEY" in c[1] and "Moonshot Kimi (CN)" in c[1] for c in calls if c[0] == "say"
    )


def test_interactive_logout_removes_the_key_when_the_last_connection_goes(tmp_path, monkeypatch):
    setup_shared_kimi(monkeypatch)
    connections.remove("kimi")
    obj, _calls = make_ui(tmp_path, monkeypatch)
    obj.logout = ui.Interactive.logout.__get__(obj, type(obj))

    obj.logout()  # one connection left: no question

    assert "kimi-cn" not in fhl_config.read_settings()["connections"]
    assert "MOONSHOT_API_KEY" not in auth.Store().api_keys()


def test_cli_logout_removes_the_chatgpt_connection(monkeypatch, capsys):
    fhl_config.set_default_api_format(providers.RESPONSES, {"auth": "chatgpt"}, connection_name="ChatGPT sign-in")
    assert "chatgpt" in fhl_config.read_settings()["connections"]

    class Store:
        def active(self):
            return {"refresh_token": "r"}

    monkeypatch.setattr(cli.auth, "Store", lambda: Store())
    monkeypatch.setattr(cli.auth, "logout", lambda store: True)
    assert cli.cmd_logout(args(service="chatgpt")) == 0
    assert "Signed out" in capsys.readouterr().out
    assert "chatgpt" not in fhl_config.read_settings()["connections"]


def test_cli_logout_without_argument_lists_connections_without_removing(tmp_path, monkeypatch, capsys):
    setup_shared_kimi(monkeypatch)
    before = fhl_config.read_settings()

    assert cli.cmd_logout(args(service=None)) == 0

    out = capsys.readouterr().out
    assert "kimi" in out and "kimi-cn" in out and "fhl logout" in out
    assert fhl_config.read_settings() == before
    assert auth.Store().api_keys()["MOONSHOT_API_KEY"] == "sk-moonshot-shared"


def test_cli_logout_removes_any_saved_connection_key(monkeypatch, capsys):
    monkeypatch.setattr(cli, "read_secret", lambda prompt: "sk-gw")
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO("sk-gw\n"))
    assert (
        cli.cmd_login(
            args(
                api_format=providers.CHAT,
                api_base="https://gw.example/v1",
                api_key_env="GATEWAY_API_KEY",
                model="gw-model",
            )
        )
        == 0
    )
    assert "gw-example" in fhl_config.read_settings()["connections"]

    assert cli.cmd_logout(args(service="gw-example")) == 0
    out = capsys.readouterr().out
    assert "gw.example" in out and "GATEWAY_API_KEY" in out
    assert "gw-example" not in fhl_config.read_settings()["connections"]
    assert auth.Store().api_keys() == {}


def test_cli_logout_accepts_a_connection_name_and_reports_unknown(monkeypatch, capsys):
    setup_shared_kimi(monkeypatch)
    assert cli.cmd_logout(args(service="Moonshot Kimi (CN)")) == 0
    profiles = fhl_config.read_settings()["connections"]
    assert "kimi-cn" not in profiles and "kimi" in profiles
    assert auth.Store().api_keys()["MOONSHOT_API_KEY"] == "sk-moonshot-shared"
    capsys.readouterr()

    assert cli.cmd_logout(args(service="missing")) == 1
    out = capsys.readouterr()
    assert "No saved connection" in out.err and "kimi" in out.err


def test_empty_provider_has_no_synthetic_connection(tmp_path, monkeypatch):
    obj, calls = make_ui(tmp_path, monkeypatch)
    obj.choose_provider()
    assert not fhl_config.read_settings()
    assert any("No saved connections" in c[1] for c in calls if c[0] == "say")


def test_logout_argument_never_falls_back_to_only_choice(tmp_path, monkeypatch):
    obj, _ = make_ui(tmp_path, monkeypatch)
    connections.mutate(
        {
            "name": "Work",
            "config": {"api_format": providers.CHAT, "auth": "none", "api_base": "http://localhost/v1"},
            "default": True,
        }
    )
    before = fhl_config.read_settings()
    obj.command("/logout nonexistent")
    assert fhl_config.read_settings() == before
    obj.command("/logout work")
    assert "Work" not in fhl_config.read_settings()["connections"]


def test_gateway_logout_leaves_unrelated_key():
    store = auth.Store()
    store.set_api_key("OPENCODE_API_KEY", "unused")
    gateway = {"api_base": "https://gw.example/v1", "api_key_env": "GW_KEY"}
    cid = connections.mutate({"name": "Office", "config": {"gateway": gateway, "model": "m"}, "default": True})["id"]
    assert cli.main(["logout", cid]) == 0
    assert "OPENCODE_API_KEY" in store.api_keys()


def test_openai_key_login_does_not_use_chatgpt(monkeypatch):
    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
    monkeypatch.setattr(cli, "read_secret", lambda prompt: "unused")
    assert cli.main(["login", "openai"]) == 0
    assert fhl_config.read_settings()["auth"] == "api_key"


def test_shared_sign_in_is_not_revoked(tmp_path, monkeypatch):
    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
    monkeypatch.setattr(auth.Store, "active", lambda self: {"refresh_token": True})
    revoked = []
    monkeypatch.setattr(auth, "logout", lambda store: revoked.append(True))
    for name in ("First", "Second", "Third"):
        connections.mutate(
            {"name": name, "config": {"api_format": providers.RESPONSES, "auth": "chatgpt"}, "default": True}
        )
    assert cli.main(["logout", "First"]) == 0
    obj, _ = make_ui(tmp_path, monkeypatch)
    obj.command("/logout Second")
    assert not revoked


def test_logout_skips_malformed_profiles_and_lists_unattached_credentials(tmp_path, monkeypatch, capsys):
    fhl_config.write_settings({"connections": {"broken": {}}})
    assert not connections.key_references("TEAM_KEY")
    obj, calls = make_ui(tmp_path, monkeypatch)
    obj.logout()
    assert "Nothing to remove" in calls[-1][1]
    assert cli.cmd_logout(args()) == 0
    assert "Nothing to remove" in capsys.readouterr().out
    monkeypatch.setattr(auth.Store, "api_keys", lambda self: {"TEAM_KEY": "present"})
    assert cli.cmd_logout(args()) == 0
    out = capsys.readouterr().out
    assert "TEAM_KEY" in out and "Saved connections" not in out
    monkeypatch.setattr(auth.Store, "active", lambda self: {"refresh_token": True})
    assert cli.cmd_logout(args()) == 0
    assert "ChatGPT sign-in" in capsys.readouterr().out


def test_logout_refuses_ambiguous_names_and_referenced_keys(capsys):
    profile = {"name": "Team", "config": {"api_format": providers.CHAT, "api_key_env": "TEAM_KEY"}}
    fhl_config.write_settings({"connections": {"one": profile, "two": profile}})
    assert cli.cmd_logout(args(service="Team")) == 1
    assert "one (Team), two (Team)" in capsys.readouterr().err
    assert cli.cmd_logout(args(api_key_env="TEAM_KEY")) == 0
    assert "still used by Team" in capsys.readouterr().out


def test_interactive_logout_revokes_last_sign_in_only_once(tmp_path, monkeypatch):
    obj, calls = make_ui(tmp_path, monkeypatch)
    config = {"api_format": providers.RESPONSES, "auth": "chatgpt"}
    fhl_config.write_settings(
        {**config, "active_connection": "personal", "connections": {"personal": {"name": "Personal", "config": config}}}
    )
    obj.revoke_chatgpt = lambda store: calls.append(("revoke",))
    obj.logout()
    obj.remove_connection("personal")
    assert calls.count(("revoke",)) == 1
    assert not fhl_config.read_settings().get("connections")
